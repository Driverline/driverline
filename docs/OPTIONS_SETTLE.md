# Options: reading the result of open trades

Why: AutoTrading counts a trade as open until Deriv reports its result. If TradeLens cannot ask Deriv (the log shows `settle failed`), the trade stays "open" and the "most open trades" limit blocks every new trade.

- One connection per Deriv account per check (was one per contract), at most every 45 s automatically. A manual Refresh results is never throttled.
- The log now shows the reason: the exception name and HTTP status only. The address (it holds a one-time code), token and codes are never logged.
- The Options page shows the reason in "Why nothing is trading yet" while open trades cannot be read.
- **Release trades I cannot verify** (`POST /api/options/trades/release`): the member's own open trades older than 10 minutes are marked `unverified` with no profit. Nothing is sent to Deriv, totals are not guessed, and an event is logged.
- Not changed: the edge check, stake caps, session and daily limits, real-account rules.

## Too many requests (HTTP 429), found 1 Dec 2026
The logs showed `settle failed: InvalidStatus (HTTP 429)`: Deriv refuses new connections when it is asked too often. The loop used to open one public connection per symbol every 20 s (up to 10) plus proposals and result checks.
- Candles are reused for 55 s (`CLOSES_TTL`): they are 1-minute candles, so asking every 20 s gained nothing.
- Result checks run at most every 60 s, and only when a trade is open.
- After any 429 every Deriv call from this feature pauses for 120 s (`BACKOFF_SECS`), then resumes on its own. A manual Refresh results during the pause answers "wait a minute".
- Other errors do not start a pause. Rules, limits and the edge check are unchanged.

## Refusal diagnostics

When Deriv refuses the one-time code request or the connection handshake while results are read, one log line is written:
`[deriv-options] refused at <stage>: <ExceptionName> status=<code> headers[retry-after=..., ...] body[<first 160 chars>]`.
Only a fixed list of rate-limit headers is printed. The connection address (it holds a one-time code), the token and request headers are never logged.
Search Render logs for `refused at` to see which step is refused and what Deriv says (for example a Retry-After value).

## Burst limit (what the diagnostic found)

Deriv's connection step answered `429 RateLimit` with `Retry-After: 1` (via Cloudflare): a short burst limit, not a long ban.
- A result check that gets this refusal now waits the hinted time (+0.5 s, at most 5 s) and tries again, up to 3 times.
- The pause after a 429 follows Retry-After (5x, at least 15 s, at most 120 s) instead of always 120 s.
- Price-history connections are spaced 0.4 s apart so a cycle over ten symbols is no longer a burst.

## Reading a contract answer

A contract counts as closed when Deriv says `is_sold` (number or text), a status of won/lost/sold, or `is_expired` with a sell price. Profit comes from `profit`, else sell price minus buy price.
When Deriv answers without an error but the contract does not count as closed, one log line shows the status fields it sent (`contract not closed per Deriv: flags=... has=...`), never ids or text.
The "Release trades I cannot verify" button shows whenever a trade has been open and unread for more than 10 minutes, not only after an error.

## Root cause of "result never read" (found from the logs)

Deriv's new API sends contract amounts as text (`"profit": "-1.00"`), while the old reading code accepted only numbers. Deriv had marked the
contract sold with a won/lost status, but TradeLens found no usable profit, so it kept the trade open. Amounts are now read from text as well.
Garbage values are still never guessed.
