# TradeLens Trading Simulator — Market Data Licensing Impact Audit

Recorded: 2026-12-19. Status: Phase 1 code is complete. No new Deriv API data may be imported into permanent storage until written permission or a licence is reviewed.

## 1. Summary

The simulator stores imported and generated market data as immutable dataset versions. Deriv API Users Terms restrict storage of API content and allow caching for up to 24 hours. The simulator therefore treats Deriv-originated data as restricted until a licence or written permission is approved.

No production TradeLens application was changed.

## 2. Existing market-data mechanisms

| Mechanism | Source | Storage | Retention | Notes |
|---|---|---|---|---|
| Sample datasets | `app/market_data.py`: `build_sample_candles`, `ensure_sample_datasets` | `sim_market_candles` and session dataset references | Permanent internal | Generated synthetic data. Labelled `SAMPLE`. Not historical market data. |
| Candle import | `app/dataset_import.py`: `import_rows`, `import_csv_file` | `sim_market_candles`, optional S3-compatible archive | Permanent | Source types: `deriv_history`, `broker_export`, `imported`. |
| Tick import | `app/dataset_import.py`: `import_tick_rows`, `import_tick_csv_file` | `sim_market_ticks`, optional S3-compatible archive | Permanent | Attached only to a non-sample dataset version. |
| Dataset selection | `dataset_import.latest_dataset` | Database query | Permanent | Prefers the newest valid dataset. A session stores `dataset_id`, so the dataset is version-locked for that session. |
| Archive storage | `app/object_storage.py` | S3-compatible bucket, key `datasets/...` | Permanent when configured | Stores canonical CSV. |
| Chart and replay | `api.py`, `clock.py`, `timeframes.py` | Read-only queries by `dataset_id` | Permanent read | Uses only released bars and ticks. Does not create market data. |

## 3. Components that assume permanent storage of Deriv API data

- `sim_datasets.source_type = 'deriv_history'`.
- `sim_market_candles` rows attached to a Deriv-originated dataset.
- `sim_market_ticks` rows attached to a Deriv-originated dataset.
- Optional archive objects for Deriv-originated datasets.
- `latest_dataset`, which can select a Deriv-originated dataset for a new session.
- Admin import routes and CLI importers, which can store Deriv-originated CSV data.

Transformed, aggregated, or indicator-derived values are still derived from the stored source data. They do not create a separate licence exemption.

## 4. Affected data and remediation

- Existing sample datasets are internally generated. They remain usable for development and testing.
- Any dataset with `source_type = 'deriv_history'` is treated as restricted pending licence review.
- Broker-exported data depends on the operator's own licence. The simulator cannot verify the source licence.
- Remediation plan:
  1. Do not import additional Deriv API data into permanent storage.
  2. Do not redistribute or reuse potentially non-compliant datasets.
  3. Add provider and licence metadata to every dataset.
  4. Add retention classification and retention controls.
  5. Require a licence reference for Deriv API and licensed historical data.
  6. Keep generated scenarios and synthetic fixtures separate from licensed or restricted data.
  7. Make dataset selection category-aware so data from different licensing categories is not treated as interchangeable.

## 5. Retention classes

- `permanent_internal`: internally generated sample or scenario data.
- `permanent_licensed`: data with an approved licence reference.
- `ephemeral_24h_cache`: short-lived Deriv API cache only, if approved.
- `restricted_pending_permission`: Deriv-originated data awaiting written permission.

## 6. Unresolved dependencies

- Written permission or a licence from Deriv for permanent historical storage, versioning, replay, and educational use.
- Owner approval of pilot trading specifications.
- Any licensed historical data provider contract, if Deriv permission is not granted.