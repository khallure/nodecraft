"""Module entrypoint supporting `python -m nodecraft`."""

from __future__ import annotations

from nodecraft.app import main

if __name__ == "__main__":
    raise SystemExit(main())
