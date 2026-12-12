#!/usr/bin/env python3
"""Orbit bridge for Mac — launcher (the real code lives in orbit_bridge.py)."""
import orbit_update

orbit_update.recover()   # before anything an interrupted update may have left half replaced

from orbit_bridge import main  # noqa: E402

if __name__ == "__main__":
    main()
