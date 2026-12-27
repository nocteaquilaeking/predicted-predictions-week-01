"""Sandbox entrypoint for Archipelago Calm Odds (predicted-predictions-week-01).

The make.fun sandbox is offline and holds no secrets. Its only job here is to
hand the grader the bind receipt: copy PREDICTED.json from the repository
root (/bot in the sandbox) to /output/PREDICTED.json, byte for byte, so two
sandbox runs produce identical output. The live bot is bot.py, which runs on
the entrant's own machine against api.predicted.gg.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys


def receipt_paths() -> tuple[Path, Path]:
    """Where the receipt sits and where the grader expects it.

    MAKEFUN_BOT_DIR / MAKEFUN_OUTPUT_DIR let a local run point at a checkout
    and a scratch folder; in the sandbox they default to /bot and /output.
    """
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    return bot_dir / "PREDICTED.json", output_dir / "PREDICTED.json"


def main() -> int:
    src, dst = receipt_paths()
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    except OSError as exc:
        print(f"could not copy {src} to {dst}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
