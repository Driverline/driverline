"""Export the TradeLens instrument catalogue into a pinned simulator file.

Run from the repository root:
    python simulator/backend/scripts/export_catalogue.py

The simulator never imports TradeLens at runtime. This script records the exact
source commit so a traceable export can be checked and replaced deliberately.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from app import config as tradelens_config  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "app" / "catalogue" / "pinned_catalogue.json"
PILOT_KEYS = ["v10", "eurusd"]


def canonical(instruments: list[dict]) -> str:
    return json.dumps(instruments, sort_keys=True, separators=(",", ":"))


def main() -> None:
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    instruments = [
        {
            "key": key,
            "deriv_symbol": deriv_symbol,
            "display_name": display_name,
            "market_class": tradelens_config.market(key),
        }
        for key, (deriv_symbol, display_name) in tradelens_config.INSTRUMENTS.items()
    ]
    payload = {
        "source": {
            "repository": "Driverline/driverline",
            "commit": commit,
            "file": "app/config.py",
            "captured_at": datetime.now(timezone.utc).date().isoformat(),
        },
        "pilot_keys": PILOT_KEYS,
        "checksum": hashlib.sha256(canonical(instruments).encode()).hexdigest(),
        "instruments": instruments,
    }
    OUT.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"wrote {OUT} ({len(instruments)} instruments, checksum {payload['checksum']})")


if __name__ == "__main__":
    main()
