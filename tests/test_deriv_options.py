"""Integration tests for Deriv options (app/deriv_options.py): access, settings, risk limits, martingale steps, edge gate, AutoTrading cycle.
Run: python3 tests/test_deriv_options.py   (own process, temp SQLite database, no network; Deriv calls are replaced by fakes).
When starlette is not installed a tiny stand-in is used so the module can still be exercised."""
import asyncio
import os
import sys
import tempfile
import time
import types
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    import starlette  # noqa: F401
except ImportError:
    class _HTTP(Exception):
        def __init__(self, status_code, detail=None):
            self.status_code, self.detail = status_code, detail

    class _Any:
        def __init__(self, *a, **k):
            pass
    for _n, _kw in (("starlette", {}), ("starlette.exceptions", {"HTTPException": _HTTP}),
                    ("starlette.responses", {k: _Any for k in ("JSONResponse", "RedirectResponse", "Response", "HTMLResponse")}),
                    ("starlette.routing", {"Route": _Any, "Mount": _Any})):
        m = types.ModuleType(_n)
        m.__dict__.update(_kw)
        sys.modules[_n] = m
for _n in ("httpx", "websockets", "pywebpush", "psycopg", "psycopg.rows"):
    try:
        __import__(_n)
    except ImportError:
        m = types.ModuleType(_n)
        m.__dict__.update({"AsyncClient": object, "HTTPError": Exception, "WebSocketException": Exception, "connect": None})
        sys.modules[_n] = m
os.environ.update(DRIVERLINE_SECRET="s" * 40, DERIV_OPTIONS="1")
os.environ.pop("DATABASE_URL", None)

from app import auth, dbx  # noqa: E402
dbx.SQLITE_PATH = Path(tempfile.mkdtemp()) / "t.db"
from app import deriv_options as O  # noqa: E402
from app import deriv_trade as DT  # noqa: E402
from app import options_logic as L  # noqa: E402

_seq = [0]


def mk(tier):
    _seq[0] += 1
    with closing(auth.db()) as con:
        uid = con.insert("INSERT INTO users(email,pw_hash,tier,created_at) VALUES(?,?,?,?)", (f"o{_seq[0]}@t.example", "h", tier, "2026-01-01T00:00:00"))
        con.commit()
    return {"id": uid, "tier": tier, "blocked": 0}


def run(c):
    return asyncio.new_event_loop().run_until_complete(c)


CFG = dict(L.DEFAULTS, strategy="rsi", symbols=["v100"], martingale=True, ack_martingale=True, stake=1.0, mg_mult=2.0, mg_steps=3,
           max_stake=10, daily_loss=20, require_edge=False, session_sl=0, session_tp=0)
DOWN = [1000.0 - i * 0.7 for i in range(120)]      # a steady fall: RSI is oversold, so the RSI strategy says Rise
ACCT = {"id": "DOT1", "type": "demo", "currency": "USD", "balance": 1000.0, "status": "active"}


class Opt(unittest.TestCase):
    def setUp(self):
        import json
        self.user = mk("admin")
        O._closes_cache.clear()
        O._backoff["until"] = 0
        self.bought, self.quote_ratio = [], 0.85
        with closing(O.db()) as con:
            O._save_row(con, self.user["id"], cfg=json.dumps(CFG), auto_on=1, account_id="DOT1", account_type="demo",
                        session_started=int(time.time()) - 5, session_ends=int(time.time()) + 3000, reset_at=int(time.time()) - 10)

        async def closes(code, bars):
            return list(DOWN)

        async def proposal(code, contract):
            return {"ask": contract["amount"], "payout": contract["amount"] * (1 + self.quote_ratio), "longcode": "x"}

        async def buy(app_id, token, account_id, code, contract, max_price):
            self.bought.append(contract)
            return {"contract_id": 100 + len(self.bought), "buy_price": contract["amount"]}

        async def settle(uid, app_id, token):
            return None

        async def accounts(uid, app_id, token):
            return [dict(ACCT, type=getattr(self, "acct_type", "demo"))]
        self.saved = (O._closes, O._proposal, O._buy, O._settle_open, DT._accounts, DT._load_token, DT._enabled)
        O._closes, O._proposal, O._buy, O._settle_open, DT._accounts = closes, proposal, buy, settle, accounts
        DT._load_token = lambda uid: "tok"
        DT._enabled = lambda: (True, "app")

    def tearDown(self):
        O._closes, O._proposal, O._buy, O._settle_open, DT._accounts, DT._load_token, DT._enabled = self.saved

    def cycle(self):
        run(O._auto_user(self.user["id"], {}))

    def rows(self):
        with closing(O.db()) as con:
            return [dict(r) for r in con.execute("SELECT * FROM opt_trades WHERE user_id=? ORDER BY id", (self.user["id"],)).fetchall()]

    def finish(self, tid, profit):
        with closing(O.db()) as con:
            con.execute("UPDATE opt_trades SET result_status=?, profit=?, closed_at=? WHERE id=?", ("won" if profit > 0 else "lost", profit, int(time.time()), tid))
            con.commit()

    def test_access_modes(self):
        free, admin = mk("free"), mk("admin")
        self.assertFalse(O.access(free)["page"])
        self.assertTrue(O.access(admin)["page"] and O.access(admin)["auto"])
        with closing(O.db()) as con:
            con.execute("INSERT INTO opt_meta(k,v) VALUES('mode','public') ON CONFLICT(k) DO UPDATE SET v='public'")
            con.commit()
        try:
            self.assertTrue(O.access(free)["page"])
            self.assertFalse(O.access(free)["auto"])        # AutoTrading is never public
        finally:
            with closing(O.db()) as con:
                con.execute("UPDATE opt_meta SET v='testers' WHERE k='mode'")
                con.commit()

    def test_martingale_chain_and_reset(self):
        self.cycle()
        r = self.rows()
        self.assertEqual((len(r), r[0]["stake"], r[0]["step"], r[0]["contract_type"]), (1, 1.0, 0, "CALL"))
        self.cycle()
        self.assertEqual(len(self.rows()), 1, "one open trade at a time")
        self.finish(r[0]["id"], -1.0)
        self.cycle()
        r = self.rows()
        self.assertEqual((r[1]["stake"], r[1]["step"]), (2.0, 1))
        self.finish(r[1]["id"], -2.0)
        self.cycle()
        r = self.rows()
        self.assertEqual((r[2]["stake"], r[2]["step"]), (4.0, 2))
        self.finish(r[2]["id"], -4.0)
        self.cycle()
        r = self.rows()
        self.assertEqual((r[3]["stake"], r[3]["step"]), (1.0, 0), "after the last step the chain starts again from the base stake")
        self.finish(r[3]["id"], 0.85)
        self.cycle()
        self.assertEqual(self.rows()[4]["step"], 0)

    def test_daily_loss_limit_stops_trading(self):
        with closing(O.db()) as con:
            for i in range(3):
                tid = con.insert("INSERT INTO opt_trades(user_id,account_id,account_type,symbol,strategy,contract_type,duration,stake,step,source,status,"
                                 "result_status,profit,created_at,closed_at,contract_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (self.user["id"], "DOT1", "demo", "v100", "rsi", "CALL", 3, 7.0, 0, "auto", "placed", "lost", -7.0,
                                  int(time.time()) - 60, int(time.time()) - 30, str(i)))
            con.commit()
        self.cycle()
        self.assertEqual(len(self.rows()), 3, "21 USD already lost today against a 20 USD limit")
        with closing(O.db()) as con:
            self.assertIn("Daily loss", con.execute("SELECT last_note FROM opt_settings WHERE user_id=?", (self.user["id"],)).fetchone()["last_note"])

    def test_session_stop_and_target(self):
        self.cycle()
        t = self.rows()[0]
        with closing(O.db()) as con:
            con.execute("UPDATE opt_settings SET cfg=? WHERE user_id=?", (__import__("json").dumps(dict(CFG, session_sl=1.0)), self.user["id"]))
            con.commit()
        self.finish(t["id"], -1.0)
        self.cycle()
        with closing(O.db()) as con:
            self.assertEqual(con.execute("SELECT auto_on FROM opt_settings WHERE user_id=?", (self.user["id"],)).fetchone()["auto_on"], 0)
        self.assertEqual(len(self.rows()), 1)

    def test_real_account_needs_proven_edge(self):
        self.acct_type = "real"
        self.cycle()
        self.assertEqual(self.rows(), [], "no stored backtest: no real-money trade")
        with closing(O.db()) as con:
            con.execute("INSERT INTO opt_validation(strategy,symbol,duration,n,wins,hit,ratio,breakeven,lower,ev,edge,bars,updated_at) "
                        "VALUES('rsi','v100',3,500,330,0.66,0.85,0.54,0.62,0.2,1,5000,1)")
            con.commit()
        self.cycle()
        self.assertEqual(len(self.rows()), 1, "a proven edge that still beats break-even at today's payout")
        self.finish(self.rows()[0]["id"], 0.85)
        self.quote_ratio = 0.5                       # the payout fell: break-even is now 66.7%, above the proven 62%
        self.cycle()
        self.assertEqual(len(self.rows()), 1)

    def test_expired_connection_ends_session(self):
        DT._load_token = lambda uid: None
        self.cycle()
        with closing(O.db()) as con:
            r = con.execute("SELECT auto_on, last_note FROM opt_settings WHERE user_id=?", (self.user["id"],)).fetchone()
        self.assertEqual(r["auto_on"], 0)
        self.assertIn("connection", r["last_note"])

    def test_candles_are_reused_for_a_minute(self):
        calls = []
        base = O._closes

        async def counting(code, bars):
            calls.append(code)
            return await base(code, bars)
        O._closes = counting
        try:
            for _ in range(3):
                self.cycle()
        finally:
            O._closes = base
        self.assertEqual(calls.count("R_100"), 1)                   # three cycles, one request for the same symbol

    def test_a_429_pauses_every_call_to_deriv(self):
        class TooMany(Exception):
            response = types.SimpleNamespace(status_code=429)
        O._note_limit(TooMany("x"))
        self.assertTrue(O._backing_off())
        called = []

        async def closes(code, bars):
            called.append(code)
            return list(DOWN)
        O._closes = closes
        self.cycle()
        self.assertEqual(called, [])                                 # nothing was asked while backing off
        self.assertEqual(len(self.rows()), 0)
        O._backoff["until"] = 0
        self.cycle()
        self.assertEqual(len(self.rows()), 1)                        # and it carries on afterwards

    def test_other_errors_do_not_start_a_pause(self):
        O._note_limit(RuntimeError("x"))
        self.assertFalse(O._backing_off())


class Settle(unittest.TestCase):
    """Reading the results of open contracts: one connection per account, a safe reason when Deriv cannot be asked, and releasing stuck trades."""
    def setUp(self):
        self.user = mk("admin")
        self.uid = self.user["id"]
        O._last_settle.pop(self.uid, None)
        O._settle_problem.pop(self.uid, None)
        self.calls = []
        self.saved = O._check_many

    def tearDown(self):
        O._check_many = self.saved

    def trade(self, cid, account="DOT1", age=3600):
        with closing(O.db()) as con:
            tid = con.insert("INSERT INTO opt_trades(user_id,account_id,account_type,symbol,strategy,contract_type,stake,source,status,contract_id,created_at) "
                             "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (self.uid, account, "demo", "v100", "calm", "ACCU", 1.0, "auto", "placed", str(cid), int(time.time()) - age))
            con.commit()
            return tid

    def row(self, tid):
        with closing(O.db()) as con:
            return dict(con.execute("SELECT * FROM opt_trades WHERE id=?", (tid,)).fetchone())

    def test_one_connection_for_all_open_contracts_of_an_account(self):
        a, b = self.trade(111), self.trade(222)

        async def fake(app_id, token, account_id, ids):
            self.calls.append((account_id, list(ids)))
            return [(111, True, 0.52, "won"), (222, False, None, "open")]
        O._check_many = fake
        run(O._settle_open(self.uid, "app", "tok"))
        self.assertEqual(self.calls, [("DOT1", [111, 222])])
        self.assertEqual((self.row(a)["result_status"], self.row(a)["profit"]), ("won", 0.52))
        self.assertIsNone(self.row(b)["result_status"])

    def test_failure_is_remembered_without_the_address_and_cleared_by_a_success(self):
        self.trade(111)

        class Boom(Exception):
            response = types.SimpleNamespace(status_code=503)

        async def bad(*a):
            raise Boom("wss://secret.example/?otp=ONE-TIME-CODE")
        O._check_many = bad
        run(O._settle_open(self.uid, "app", "tok"))
        when, text = O._settle_problem[self.uid]
        self.assertEqual(text, "Boom (HTTP 503)")
        self.assertNotIn("ONE-TIME", text)

        async def good(*a):
            self.calls.append(1)
            return []
        O._check_many = good
        run(O._settle_open(self.uid, "app", "tok"))                  # within SETTLE_EVERY: the automatic check waits
        self.assertEqual(self.calls, [])
        run(O._settle_open(self.uid, "app", "tok", force=True))      # a manual check is never throttled
        self.assertEqual(self.calls, [1])
        self.assertNotIn(self.uid, O._settle_problem)

    def test_release_only_touches_own_old_open_trades_and_leaves_profit_empty(self):
        old, fresh = self.trade(111, age=3600), self.trade(222, age=60)
        other = mk("admin")["id"]
        with closing(O.db()) as con:
            theirs = con.insert("INSERT INTO opt_trades(user_id,account_id,account_type,symbol,strategy,contract_type,stake,source,status,contract_id,created_at) "
                                "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (other, "DOT9", "demo", "v10", "calm", "ACCU", 1.0, "auto", "placed", "333", int(time.time()) - 7200))
            con.commit()
        self.assertEqual(O._release(self.uid), 1)
        self.assertEqual((self.row(old)["result_status"], self.row(old)["profit"]), ("unverified", None))
        self.assertIsNone(self.row(fresh)["result_status"])
        self.assertIsNone(self.row(theirs)["result_status"])
        with closing(O.db()) as con:
            st = O._stats(con, self.uid, "DOT1", dict(L.DEFAULTS), {}, int(time.time()))
        self.assertEqual(st["open_n"], 1)                            # only the fresh one still counts as open


class Diag(unittest.TestCase):
    """The refusal log line says where and why Deriv refused, and never contains the one-time address or a token."""
    def run_diag(self, exc):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            O._diag("connection handshake", exc)
        return buf.getvalue()

    def test_status_headers_and_body_are_logged(self):
        class H(dict):
            def get(self, k, d=None):
                return dict.get(self, k, d)
        class R:
            status_code = 429
            headers = H({"retry-after": "30", "server": "cloudflare", "authorization": "Bearer SECRET"})
            body = b"Too   many\nrequests"
        class E(Exception):
            response = R()
        out = self.run_diag(E())
        self.assertIn("status=429", out)
        self.assertIn("retry-after=30", out)
        self.assertIn("server=cloudflare", out)
        self.assertIn("body[Too many requests]", out)
        self.assertIn("connection handshake", out)
        self.assertNotIn("SECRET", out)                      # only listed headers are ever printed

    def test_address_in_the_error_text_is_not_printed(self):
        out = self.run_diag(RuntimeError("wss://ws.example/websockets/v3?otp=ONETIMECODE failed"))
        self.assertNotIn("ONETIMECODE", out)
        self.assertIn("RuntimeError", out)

    def test_no_response_does_not_crash(self):
        self.assertIn("headers[none]", self.run_diag(ValueError("x")))


class Retry(unittest.TestCase):
    """A short Deriv refusal (429 with Retry-After) is waited out, and the pause after a 429 follows Deriv's own hint."""
    def setUp(self):
        self.saved = (O._check_once, asyncio.sleep)
        self.slept = []

        async def fast(sec):
            self.slept.append(sec)
        O.asyncio.sleep = fast

    def tearDown(self):
        O._check_once = self.saved[0]
        O.asyncio.sleep = self.saved[1]
        O._backoff["until"] = 0

    def too_many(self, after="1"):
        class E(Exception):
            response = types.SimpleNamespace(status_code=429, headers={"retry-after": after})
        return E("x")

    def test_one_refusal_is_retried_and_succeeds(self):
        n = []

        async def once(*a):
            n.append(1)
            if len(n) == 1:
                raise self.too_many()
            return [(1, True, 1.01, "sold")]
        O._check_once = once
        out = asyncio.run(O._check_many("a", "t", "acct", [1]))
        self.assertEqual(out, [(1, True, 1.01, "sold")])
        self.assertEqual((len(n), self.slept), (2, [1.5]))

    def test_gives_up_after_three_tries_and_other_errors_are_not_retried(self):
        n = []

        async def always(*a):
            n.append(1)
            raise self.too_many("2")
        O._check_once = always
        with self.assertRaises(Exception):
            asyncio.run(O._check_many("a", "t", "acct", [1]))
        self.assertEqual(len(n), 3)

        m = []

        async def other(*a):
            m.append(1)
            raise RuntimeError("boom")
        O._check_once = other
        with self.assertRaises(RuntimeError):
            asyncio.run(O._check_many("a", "t", "acct", [1]))
        self.assertEqual(len(m), 1)

    def test_pause_follows_retry_after_with_a_floor(self):
        O._note_limit(self.too_many("1"))
        self.assertTrue(15 - 2 <= O._backoff["until"] - O._now() <= 15 + 2)
        O._backoff["until"] = 0
        O._note_limit(self.too_many("60"))
        self.assertTrue(O._backoff["until"] - O._now() <= O.BACKOFF_SECS + 1)


class Reading(unittest.TestCase):
    """How a contract answer from Deriv is read."""
    def r(self, **c):
        return O._contract_result({"proposal_open_contract": c})

    def test_sold_with_profit_is_closed(self):
        self.assertEqual(self.r(is_sold=1, status="sold", profit=1.01), (True, 1.01, "sold"))

    def test_text_flags_and_missing_profit(self):
        self.assertEqual(self.r(is_sold="1", buy_price=1, sell_price=2.01), (True, 1.01, ""))
        self.assertEqual(self.r(is_sold="0", status="open", profit=0.2)[0], False)      # the text "0" is not true
        self.assertEqual(self.r(status="won", profit=1.5)[0], True)
        self.assertEqual(self.r(is_expired=1, sell_price=0, buy_price=1), (True, -1.0, ""))


    def test_amounts_sent_as_text_are_read(self):
        # what Deriv's new API really sends: status and flags fine, amounts as text
        self.assertEqual(self.r(is_sold=1, status="lost", profit="-1.00", sell_price="0.00", buy_price="1.00"), (True, -1.0, "lost"))
        self.assertEqual(self.r(is_sold=1, status="won", profit="1.01"), (True, 1.01, "won"))
        self.assertEqual(self.r(is_sold=1, status="sold", buy_price="1.00", sell_price="2.01"), (True, 1.01, "sold"))
        self.assertEqual(self.r(is_sold=1, status="sold", profit="n/a")[0], False)       # garbage is never guessed

    def test_open_contract_is_not_closed_and_shape_is_safe(self):
        self.assertEqual(self.r(is_sold=0, status="open", profit=0.1)[0], False)
        out = O._shape({"proposal_open_contract": {"status": "open", "is_sold": 0, "profit": 0.1, "contract_id": 22417465039, "longcode": "secret text"}})
        self.assertIn("status", out)
        self.assertNotIn("22417465039", out)
        self.assertNotIn("secret", out)
        self.assertIn("keys=", O._shape({"error": {}}))


if __name__ == "__main__":
    unittest.main()
