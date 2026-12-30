"""Reading and writing Rocksmith 2014 PSARC archives, and re-keying SNG charts.

Ported from the Swift core of https://github.com/glebb/rocksmithconvert (GPL-3.0),
itself based on https://github.com/0x0L/rocksmith (MIT).

Archives are untrusted input: every size and offset is checked before use.
"""

import re
import struct
import zlib
from dataclasses import dataclass
from hashlib import md5
from typing import BinaryIO, Iterator, List, Optional, Tuple, Union

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

try:  # recent versions of cryptography moved CFB here
    from cryptography.hazmat.decrepit.ciphers.modes import CFB
except ImportError:
    CFB = modes.CFB

STOCK_MAGIC = b"PSAR"
NATIVE_MAGIC = b"PSXR"  # RS Extended Range packages (7/8-string guitar, 5/6-string bass)
VERSION = 0x00010004
BLOCK_SIZE = 65536
FLAG_ENCRYPTED_TOC = 4
HEADER = struct.Struct(">4sI4sIIIII")
ENTRY_SIZE = 30

MAX_ENTRIES = 100_000
MAX_TOC_SIZE = 64 << 20
MAX_LISTING_SIZE = 16 << 20
MAX_LOADED_ENTRY = 256 << 20

# Publicly known keys, the same in every Rocksmith tool.
TOC_KEY = bytes.fromhex("C53DB23870A1A2F71CAE64061FDD0E1157309DC85204D4C5BFDF25090DF2572C")
TOC_IV = bytes.fromhex("E915AA018FEF71FC508132E4BB4CEB42")
SNG_KEYS = {
    "mac": bytes.fromhex("9821330E34B91F70D0A48CBD625993126970CEA09192C0E6CDA676CC9838289D"),
    "pc": bytes.fromhex("CB648DF3D12A16BF71701414E69619EC171CCA5D2A142E3E59DE7ADDA18A3A30"),
}

SNG_MAGIC = 74
SNG_FLAGS_PLAIN = 1
SNG_HEADER_SIZE = 24  # magic, flags, 16-byte IV
SNG_MAX_SIZE = 64 << 20


class PsarcError(ValueError):
    """The file is not a PSARC archive this tool can read, or it is damaged."""


def _inflate(data: bytes, expected: int, what: str, must_end: bool = False) -> Tuple[bytes, int]:
    """Inflates to exactly ``expected`` bytes; also returns how much input was used.

    ``must_end`` also requires the stream's end marker, which some tools leave out."""
    stream = zlib.decompressobj()
    try:
        out = stream.decompress(data, expected + 1)
    except zlib.error as error:
        raise PsarcError(f"damaged data in {what} ({error})") from None
    if len(out) != expected or (must_end and not stream.eof):
        raise PsarcError(f"damaged data in {what} (wrong size)")
    return out, len(data) - len(stream.unused_data)


# ---------------------------------------------------------------- archive


@dataclass(frozen=True)
class Entry:
    """One file inside an archive."""

    name: str
    length: int
    offset: int
    blocks: Tuple[int, ...]  # stored block sizes as written in the archive; 0 means 65536

    @property
    def stored_size(self) -> int:
        return sum(size or BLOCK_SIZE for size in self.blocks)


class Archive:
    """Read-only view of an archive in an open, seekable binary file."""

    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream
        file_size = stream.seek(0, 2)
        stream.seek(0)
        header = stream.read(HEADER.size)
        if len(header) < HEADER.size:
            raise PsarcError("not a PSARC archive")
        magic, version, compression, toc_size, entry_size, count, block_size, flags = HEADER.unpack(header)
        if magic not in (STOCK_MAGIC, NATIVE_MAGIC):
            raise PsarcError("not a PSARC archive")
        if (version, compression, entry_size, block_size) != (VERSION, b"zlib", ENTRY_SIZE, BLOCK_SIZE):
            raise PsarcError("unsupported kind of PSARC archive")
        if not 1 <= count <= MAX_ENTRIES:
            raise PsarcError("damaged archive (entry count)")
        z_start = count * ENTRY_SIZE
        if not HEADER.size + z_start <= toc_size <= min(file_size, MAX_TOC_SIZE):
            raise PsarcError("damaged or incomplete archive (table of contents)")

        self.magic: bytes = magic
        self.toc_encrypted = bool(flags & FLAG_ENCRYPTED_TOC)
        toc = stream.read(toc_size - HEADER.size)
        if self.toc_encrypted:
            toc = _toc_cipher().decryptor().update(toc)

        z_count = (len(toc) - z_start) // 2
        z_sizes = struct.unpack_from(f">{z_count}H", toc, z_start)
        raw = []
        for i in range(count):
            base = i * ENTRY_SIZE
            z_index = int.from_bytes(toc[base + 16 : base + 20], "big")
            length = int.from_bytes(toc[base + 20 : base + 25], "big")
            offset = int.from_bytes(toc[base + 25 : base + 30], "big")
            blocks = -(-length // BLOCK_SIZE)
            if z_index + blocks > z_count:
                raise PsarcError("damaged archive (block index)")
            entry = Entry("", length, offset, z_sizes[z_index : z_index + blocks])
            if offset < toc_size or offset + entry.stored_size > file_size:
                raise PsarcError("damaged or incomplete archive (data past the end of the file)")
            raw.append(entry)

        # Entry 0 lists the names of all the others.
        if raw[0].length > MAX_LISTING_SIZE:
            raise PsarcError("damaged archive (file listing)")
        try:
            names = re.split(r"\r\n|\r|\n", self.read(raw[0]).decode("utf-8"))
        except UnicodeDecodeError:
            raise PsarcError("damaged archive (file listing)") from None
        if len(names) < count - 1:
            raise PsarcError("damaged archive (file listing is too short)")
        self.entries: List[Entry] = [
            Entry(name, e.length, e.offset, e.blocks) for name, e in zip(names, raw[1:])
        ]

    @property
    def is_native(self) -> bool:
        """True for an RS Extended Range package."""
        return self.magic == NATIVE_MAGIC

    def stored_blocks(self, entry: Entry) -> Iterator[Tuple[bytes, bytes]]:
        """Yields (stored bytes, decompressed bytes) per block, checking each one."""
        remaining = entry.length
        position = entry.offset
        for size in entry.blocks:
            stored = size or BLOCK_SIZE
            expected = min(BLOCK_SIZE, remaining)
            self._stream.seek(position)
            block = self._stream.read(stored)
            if len(block) != stored:
                raise PsarcError("the file ended early")
            # A block that compression would not shrink is stored as it is.
            data = block if stored == expected else _inflate(block, expected, entry.name or "file listing")[0]
            yield block, data
            position += stored
            remaining -= expected

    def read(self, entry: Entry) -> bytes:
        """Returns one entry decompressed. Meant for small entries, not audio."""
        if entry.length > MAX_LOADED_ENTRY:
            raise PsarcError(f"{entry.name} is too large")
        return b"".join(data for _, data in self.stored_blocks(entry))


def _toc_cipher() -> Cipher:
    return Cipher(algorithms.AES(TOC_KEY), CFB(TOC_IV))


# An output entry: new contents, or an entry copied unchanged from the source archive.
Payload = Union[bytes, Entry]


def write_archive(source: Archive, items: List[Tuple[str, Payload]], out: BinaryIO) -> None:
    """Writes ``items`` as an archive of the same kind as ``source``.

    Copied entries keep their stored blocks, so audio is never recompressed.
    """
    listing = "\n".join(name for name, _ in items).encode("utf-8")
    prepared = []  # (name digest, length, block sizes, new chunks or None, source entry or None)
    for digest, payload in [(bytes(16), listing)] + [(md5(n.encode("utf-8")).digest(), p) for n, p in items]:
        if isinstance(payload, Entry):
            prepared.append((digest, payload.length, payload.blocks, None, payload))
            continue
        chunks = []
        for start in range(0, len(payload), BLOCK_SIZE):
            raw = payload[start : start + BLOCK_SIZE]
            packed = zlib.compress(raw, 9)
            chunks.append(packed if len(packed) < len(raw) else raw)
        prepared.append((digest, len(payload), tuple(len(c) % BLOCK_SIZE for c in chunks), chunks, None))

    toc_size = HEADER.size + ENTRY_SIZE * len(prepared) + 2 * sum(len(p[2]) for p in prepared)
    toc = bytearray()
    z_table = bytearray()
    offset, z_index = toc_size, 0
    for digest, length, blocks, _, _ in prepared:
        toc += digest + struct.pack(">I", z_index) + length.to_bytes(5, "big") + offset.to_bytes(5, "big")
        z_table += struct.pack(f">{len(blocks)}H", *blocks)
        offset += sum(size or BLOCK_SIZE for size in blocks)
        z_index += len(blocks)
    table = bytes(toc + z_table)
    if source.toc_encrypted:
        table = _toc_cipher().encryptor().update(table)

    flags = FLAG_ENCRYPTED_TOC if source.toc_encrypted else 0
    out.write(HEADER.pack(source.magic, VERSION, b"zlib", toc_size, ENTRY_SIZE, len(prepared), BLOCK_SIZE, flags))
    out.write(table)
    for _, _, _, chunks, entry in prepared:
        if entry is not None:
            for stored, _ in source.stored_blocks(entry):
                out.write(stored)
        else:
            out.writelines(chunks)


# ---------------------------------------------------------------- SNG charts


def rekey_sng(sng: bytes, source: str, target: str) -> bytes:
    """Returns an SNG chart encrypted for ``target`` ("mac" or "pc").

    Only the encryption changes; the chart data and its trailing signature are
    kept. Empty placeholders and unencrypted charts are returned as they are.
    """
    if not sng:
        return sng
    if len(sng) <= SNG_HEADER_SIZE + 4:
        raise PsarcError("chart file is too short")
    if struct.unpack_from("<II", sng) == (SNG_MAGIC, SNG_FLAGS_PLAIN):
        _sng_payload_size(sng[SNG_HEADER_SIZE:])  # raises if damaged
        return sng

    iv = sng[8:SNG_HEADER_SIZE]
    # Try the other key too, for packages that were put together wrongly.
    for platform in (source, target):
        plain = _sng_crypt(sng[SNG_HEADER_SIZE:], platform, iv)
        size = _sng_payload_size_or_none(plain)
        if size is not None:
            end = SNG_HEADER_SIZE + size
            return sng[:SNG_HEADER_SIZE] + _sng_crypt(plain[:size], target, iv) + sng[end:]
    raise PsarcError("chart cannot be decrypted with the PC or the Mac key")


def decrypt_sng(sng: bytes, platform: str) -> bytes:
    """Returns the decompressed chart data of an SNG encrypted for ``platform``."""
    plain = _sng_crypt(sng[SNG_HEADER_SIZE:], platform, sng[8:SNG_HEADER_SIZE])
    return zlib.decompress(plain[4 : _sng_payload_size(plain)])


def _sng_crypt(data: bytes, platform: str, iv: bytes) -> bytes:
    return Cipher(algorithms.AES(SNG_KEYS[platform]), modes.CTR(iv)).encryptor().update(data)


def _sng_payload_size(plain: bytes) -> int:
    """Size of the length field plus zlib stream, checked by inflating it."""
    (length,) = struct.unpack_from("<I", plain)
    if length > SNG_MAX_SIZE:
        raise PsarcError("damaged chart")
    return 4 + _inflate(plain[4:], length, "chart", must_end=True)[1]


def _sng_payload_size_or_none(plain: bytes) -> Optional[int]:
    try:
        return _sng_payload_size(plain)
    except PsarcError:
        return None
