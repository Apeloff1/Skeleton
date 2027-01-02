#!/usr/bin/env python3
"""Compatibility entry point for the read-only Jeeves console catalog.

For example, run python -m skeleton.jeeves.local_model_console_capability_cli plan --hardware snes
"""

from skeleton.jeeves.local_model_console_capability_cli_v2 import main

if __name__ == "__main__":
    raise SystemExit(main())
