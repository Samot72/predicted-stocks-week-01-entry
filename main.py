"""Sandbox entrypoint for predicted-stocks-week-01 (program/v1, Python 3.13).

The make.fun sandbox is network-isolated with env_secrets: false. The only
scored artefact is PREDICTED.json, the bind-by-receipt file linking this
entry to a fresh predicted.gg agent, so this program copies it byte-for-byte
from the repository root (/bot) to /output/PREDICTED.json and does nothing
else. The live trading bot (live_bot.py) runs on the entrant's own machine.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    src = bot_dir / "PREDICTED.json"
    if not src.exists():  # local checkout fallback; sandbox always has /bot
        src = Path(__file__).resolve().parent / "PREDICTED.json"
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(src, output_dir / "PREDICTED.json")
    except OSError as exc:
        print(f"PREDICTED.json could not be copied: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
