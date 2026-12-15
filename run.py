#!/usr/bin/env python3
"""Convenience launcher: ``python run.py`` is the same as ``python -m ytdpro``."""

import multiprocessing

if __name__ == "__main__":
    # Downloads run in child processes. In a packaged build a child is this
    # same executable, and freeze_support() turns it into the child before
    # anything (Qt included) is imported.
    multiprocessing.freeze_support()
    from ytdpro.app import main

    raise SystemExit(main())
