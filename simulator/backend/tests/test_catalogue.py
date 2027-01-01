from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from app.catalogue.pilot import (
    SPEC_SOURCE,
    catalogue_checksum,
    load_pinned_catalogue,
    pilot_records,
)

ROOT = Path(__file__).resolve().parents[3]


def _tradelens_config():
    path = ROOT / "app" / "config.py"
    spec = importlib.util.spec_from_file_location("tradelens_config_ref", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_pinned_catalogue_checksum_and_unique_keys():
    data = load_pinned_catalogue()
    assert data["checksum"] == catalogue_checksum(data["instruments"])
    keys = [item["key"] for item in data["instruments"]]
    assert len(keys) == 30
    assert len(keys) == len(set(keys))
    assert data["source"]["commit"] == "ec995e7"


def test_pinned_catalogue_matches_tradelens_source():
    reference = _tradelens_config()
    pinned = {item["key"]: item for item in load_pinned_catalogue()["instruments"]}
    assert set(pinned) == set(reference.INSTRUMENTS)
    for key, (deriv_symbol, display_name) in reference.INSTRUMENTS.items():
        assert pinned[key]["deriv_symbol"] == deriv_symbol
        assert pinned[key]["display_name"] == display_name
        assert pinned[key]["market_class"] == reference.market(key)


def test_pilot_set_is_narrow_and_explicit():
    data = load_pinned_catalogue()
    assert data["pilot_keys"] == ["v10", "eurusd"]
    records = pilot_records()
    assert [r["source_key"] for r in records] == ["v10", "eurusd"]
    by_key = {r["source_key"]: r for r in records}
    assert by_key["v10"]["market_class"] == "synthetic"
    assert by_key["v10"]["deriv_symbol"] == "R_10"
    assert by_key["eurusd"]["market_class"] == "forex"
    assert by_key["eurusd"]["deriv_symbol"] == "frxEURUSD"
    assert "not a broker contract specification" in SPEC_SOURCE
    for record in records:
        spec = record["spec"]
        assert spec["contract_size"] > 0
        assert spec["tick_size"] > 0
        assert spec["volume_min"] > 0
        assert 0 < spec["volume_step"] <= spec["volume_max"]
        assert 0 < spec["margin_rate"] < 1
        assert spec["spread_price"] >= 0
        assert spec["execution_model"] == "ohlc_conservative"
        assert record["identity_verified"] is True
        assert record["tradable"] is True


def test_eurusd_spread_matches_tradelens_reference():
    reference = _tradelens_config()
    record = next(r for r in pilot_records() if r["source_key"] == "eurusd")
    assert record["spec"]["spread_price"] == reference.SPREADS["eurusd"]
