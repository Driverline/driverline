# Options: reading the result of open trades

Why: AutoTrading counts a trade as open until Deriv reports its result. If TradeLens cannot ask Deriv (the log shows `settle failed`), the trade stays "open" and the "most open trades" limit blocks every new trade.

- One connection per Deriv account per check (was one per contract), at most every 45 s automatically. A manual Refresh results is never throttled.
- The log now shows the reason: the exception name and HTTP status only. The address (it holds a one-time code), token and codes are never logged.
- The Options page shows the reason in "Why nothing is trading yet" while open trades cannot be read.
- **Release trades I cannot verify** (`POST /api/options/trades/release`): the member's own open trades older than 10 minutes are marked `unverified` with no profit. Nothing is sent to Deriv, totals are not guessed, and an event is logged.
- Not changed: the edge check, stake caps, session and daily limits, real-account rules.
