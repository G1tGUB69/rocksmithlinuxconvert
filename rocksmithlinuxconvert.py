#!/usr/bin/env python3
"""Starts the converter: the window by default, the command line with --to."""

import sys

from rsconvert.cli import main

if __name__ == "__main__":
    sys.exit(main())
