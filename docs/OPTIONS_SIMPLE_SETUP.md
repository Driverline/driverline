# Options: simple setup and "why nothing is trading"

Page-only change (`static/options.html`). No server rule, limit, edge check or database change.

- **Quick setup**: Careful / Standard / Active buttons fill the stake (percent of balance, capped), session stop and target, daily loss limit, trades per day, open trades and pause-after-losses from the account balance. Martingale is switched off by every level. The detailed fields are under **Advanced settings** and stay editable.
- **Why nothing is trading yet**: a box in the AutoTrading card listing what stops it from the saved settings and the stored backtest: no session running, no symbols ticked, or the edge check is on and the chosen strategy has no passing backtest row. It is advice only; the server still decides every trade.
- The edge-check tick-box is outside Advanced settings, with clearer wording. Real accounts always require the edge check (unchanged).
