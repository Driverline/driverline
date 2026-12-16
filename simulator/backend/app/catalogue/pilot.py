from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

CATALOGUE_DIR = Path(__file__).resolve().parent
PINNED_PATH = CATALOGUE_DIR / "pinned_catalogue.json"

# Pilot specifications are simulation policy, not broker contract specifications.
# Identity (TradeLens key -> Deriv symbol -> display name -> class) is pinned from
# the approved repository commit and checked by tests. Values below set simulator
# behaviour for the pilot only. They must be reviewed before production use.
SPEC_SOURCE = (
    "simulator-policy-v1; identity pinned to TradeLens app/config.py; "
    "not a broker contract specification"
)
SPEC_VERSION = "2026-12-16.policy1"

PILOT_SPECS: dict[str, dict[str, Any]] = {
    "v10": {
        "quote_currency": "USD",
        "settlement_currency": "USD",
        "contract_size": 1.0,
        "tick_size": 0.001,
        "price_precision": 3,
        "volume_min": 0.1,
        "volume_step": 0.1,
        "volume_max": 50.0,
        "margin_rate": 0.02,
        "spread_price": 0.02,
        "commission_per_lot_round_turn": 0.0,
        "swap_long_per_lot_per_day": 0.0,
        "swap_short_per_lot_per_day": 0.0,
        "execution_model": "ohlc_conservative",
        "sample_start_price": 6500.0,
        "sample_minute_vol": 0.00045,
        "sample_seed": 101,
    },
    "eurusd": {
        "quote_currency": "USD",
        "settlement_currency": "USD",
        "contract_size": 100000.0,
        "tick_size": 0.00001,
        "price_precision": 5,
        "volume_min": 0.01,
        "volume_step": 0.01,
        "volume_max": 50.0,
        "margin_rate": 0.01,
        # Matches TradeLens app/config.py SPREADS["eurusd"].
        "spread_price": 0.00015,
        "commission_per_lot_round_turn": 0.0,
        "swap_long_per_lot_per_day": 0.0,
        "swap_short_per_lot_per_day": 0.0,
        "execution_model": "ohlc_conservative",
        "sample_start_price": 1.0850,
        "sample_minute_vol": 0.00012,
        "sample_seed": 202,
    },
}


def canonical_instruments(instruments: list[dict[str, Any]]) -> str:
    return json.dumps(instruments, sort_keys=True, separators=(",", ":"))


def catalogue_checksum(instruments: list[dict[str, Any]]) -> str:
    return hashlib.sha256(canonical_instruments(instruments).encode()).hexdigest()


@lru_cache
def load_pinned_catalogue() -> dict[str, Any]:
    data = json.loads(PINNED_PATH.read_text())
    actual = catalogue_checksum(data["instruments"])
    if actual != data["checksum"]:
        raise ValueError(
            f"Pinned catalogue checksum mismatch: expected {data['checksum']}, got {actual}. "
            "Do not use an unreviewed catalogue export."
        )
    keys = [item["key"] for item in data["instruments"]]
    if len(keys) != len(set(keys)):
        raise ValueError("Pinned catalogue has duplicate TradeLens keys")
    return data


def pinned_by_key() -> dict[str, dict[str, Any]]:
    return {item["key"]: item for item in load_pinned_catalogue()["instruments"]}


def pilot_records() -> list[dict[str, Any]]:
    catalogue = load_pinned_catalogue()
    by_key = {item["key"]: item for item in catalogue["instruments"]}
    records = []
    for key in catalogue["pilot_keys"]:
        if key not in PILOT_SPECS:
            raise ValueError(f"Pilot key {key!r} has no approved simulator policy specification")
        source = by_key[key]
        spec = dict(PILOT_SPECS[key])
        records.append(
            {
                "source_key": key,
                "deriv_symbol": source["deriv_symbol"],
                "display_name": source["display_name"],
                "market_class": source["market_class"],
                "quote_currency": spec["quote_currency"],
                "spec_version": SPEC_VERSION,
                "spec_source": SPEC_SOURCE,
                "spec": spec,
                "identity_verified": True,
                "tradable": True,
                "active": True,
            }
        )
    return records
