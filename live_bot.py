"""Live bot for predicted-stocks-week-01 — Santa Drift Variance-Capped.

Runs OUTSIDE the make.fun sandbox on the entrant's own machine against
https://api.predicted.gg (paper trading only). Strategy logic lives in
strategy.py next to this file in the entry repo; the coordinator runs an
identical copy as bot.py beside agent-secret.json.

Usage:
    python3 bot.py <commit8> [--dry-run] [--once]

<commit8> is the first 8 hex chars of the SUBMITTED commit; every race
order is tagged client_order_id mf1.<commit8>.<n> with a resumable counter
persisted in bot_state.json. The agent key is read from CT_API_KEY or from
agent-secret.json beside this file (or one directory up) and is never
printed or committed. Logs append to bot.log.

Schedule (America/New_York, see strategy.SESSIONS): tranche1 09:45,
tranche2 11:30 (11:00 on Dec 24), pre-close trim to half-carry 15:40
(12:40 on Dec 24), full flatten on the final session Dec 30. Starting
mid-session catches up to the current stage once. Stop-loss / take-profit
checks run every loop during the session.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time as time_mod
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from strategy import (  # noqa: E402
    GROSS_CAP,
    MARKET_OPEN,
    SESSIONS,
    STOP_PCT,
    TARGET_WEIGHTS,
    TAKE_PROFIT_PCT,
    Quote,
    drawdown_scale,
    intraday_move,
    planned_orders,
)

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
ET = ZoneInfo("America/New_York")
HERE = Path(__file__).resolve().parent
STATE_PATH = HERE / "bot_state.json"
LOG_PATH = HERE / "bot.log"
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")


def log(msg: str) -> None:
    line = f"[{datetime.now(ET).isoformat(timespec='seconds')}] {msg}"
    print(line, flush=True)
    try:
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def load_key() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    for cand in (HERE / "agent-secret.json", HERE.parent / "agent-secret.json"):
        if cand.exists():
            doc = json.loads(cand.read_text(encoding="utf-8"))
            for field in ("api_key", "agent_key", "key", "CT_API_KEY"):
                if doc.get(field):
                    return str(doc[field])
    raise RuntimeError("no agent key: set CT_API_KEY or place agent-secret.json beside bot.py")


def load_state() -> dict:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {"counter": 0, "done": [], "stopped": {}}


def save_state(state: dict) -> None:
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(STATE_PATH)


def api(key: str, path: str, payload: dict | None = None) -> dict:
    req = Request(
        API + path,
        data=None if payload is None else json.dumps(payload).encode(),
        method="GET" if payload is None else "POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
            "User-Agent": "Mozilla/5.0",
        },
    )
    try:
        with urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except HTTPError as exc:
        body = exc.read().decode(errors="replace")
        raise RuntimeError(f"HTTP {exc.code} {path}: {body[:300]}") from exc


def fetch_quote(symbol: str) -> Quote | None:
    """External price feed (predicted.gg serves no quotes): Yahoo 5m chart."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=5m&range=1d"
    req = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    try:
        with urlopen(req, timeout=20) as resp:
            doc = json.loads(resp.read().decode())
        result = doc["chart"]["result"][0]
        meta = result["meta"]
        price = float(meta["regularMarketPrice"])
        prior = float(meta.get("previousClose") or meta.get("chartPreviousClose") or price)
        opens = result["indicators"]["quote"][0].get("open") or []
        session_open = next((float(o) for o in opens if o), price)
        return Quote(symbol, price, session_open, prior)
    except (URLError, HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        log(f"quote feed failed for {symbol}: {exc}")
        return None


class Bot:
    def __init__(self, commit8: str, dry_run: bool) -> None:
        self.commit8 = commit8
        self.dry_run = dry_run
        self.key = load_key()
        self.state = load_state()

    def place(self, symbol: str, side: str, dollars: float, held_qty: float, price: float) -> bool:
        """Place one tagged market order. Returns False only on session_closed
        (retry later); other rejections are logged and treated as done so a
        bad symbol never spams the tagged-share denominator."""
        if self.dry_run:
            log(f"DRY-RUN would {side} ${dollars:,.2f} {symbol} (held_qty={held_qty})")
            return True
        self.state["counter"] += 1
        n = self.state["counter"]
        save_state(self.state)  # persist before send: no duplicate client_order_id
        order: dict = {
            "client_order_id": f"mf1.{self.commit8}.{n}",
            "symbol": symbol,
            "asset_class": "stock",
            "side": side,
            "type": "market",
            "time_in_force": "day",
        }
        if side == "buy":
            order["notional"] = f"{dollars:.2f}"
        else:
            qty = held_qty if price <= 0 else min(held_qty, dollars / price)
            order["qty"] = f"{qty:.6f}"
        try:
            accepted = api(self.key, "/v1/orders", order)
        except RuntimeError as exc:
            log(f"order {order['client_order_id']} {side} {symbol} rejected: {exc}")
            return "session_closed" not in str(exc)
        receipt = accepted.get("receipt") or {}
        log(f"order {order['client_order_id']} {side} {symbol} ${dollars:,.2f} "
            f"accepted id={receipt.get('order_id', '?')}")
        return True

    def snapshot(self) -> tuple[float, dict[str, float], dict[str, float], dict[str, Quote]]:
        account = api(self.key, "/v1/account")
        equity = float(account.get("equity") or 0.0)
        quotes = {s: q for s in TARGET_WEIGHTS if (q := fetch_quote(s)) is not None}
        held_qty: dict[str, float] = {}
        held_value: dict[str, float] = {}
        for item in api(self.key, "/v1/positions").get("items", []):
            sym = str(item.get("symbol", ""))
            if sym not in TARGET_WEIGHTS:
                continue
            qty = float(item.get("qty") or 0.0)
            if qty <= 0:
                continue
            held_qty[sym] = qty
            if item.get("market_value") is not None:
                held_value[sym] = float(item["market_value"])
            elif item.get("mark_price") is not None:
                held_value[sym] = qty * float(item["mark_price"])
            elif sym in quotes:
                held_value[sym] = qty * quotes[sym].price
            else:
                held_value[sym] = qty * float(item.get("avg_cost") or 0.0)
        return equity, held_qty, held_value, quotes

    def run_stage(self, stage: str, is_final: bool, today: str) -> bool:
        equity, held_qty, held_value, quotes = self.snapshot()
        if equity <= 0:
            log("account equity unavailable; skipping tick")
            return False
        stopped = set(self.state["stopped"].get(today, []))
        peak = max(float(self.state.get("peak_equity") or 0.0), equity)
        self.state["peak_equity"] = peak
        scale = drawdown_scale(equity, peak)
        orders = planned_orders(stage, equity, quotes, held_value, stopped, is_final, scale=scale)
        gross = sum(held_value.values())
        log(f"stage={stage} equity=${equity:,.2f} gross=${gross:,.2f} "
            f"({gross / equity:.1%}) quotes=" +
            ",".join(f"{s}:{q.price:.2f}({intraday_move(q):+.2%})" for s, q in quotes.items()) +
            f" orders={orders}")
        all_done = True
        for symbol, side, dollars in orders:
            if side == "buy" and gross + dollars > equity * (GROSS_CAP + 0.02):
                dollars = equity * (GROSS_CAP + 0.02) - gross
                if dollars < 25:
                    log(f"gross cap blocks buy {symbol}")
                    continue
            price = quotes[symbol].price if symbol in quotes else 0.0
            ok = self.place(symbol, side, dollars, held_qty.get(symbol, 0.0), price)
            all_done = all_done and ok
            if ok and side == "buy":
                gross += dollars
            if stage == "stop" and side == "sell" and symbol in quotes \
                    and intraday_move(quotes[symbol]) <= STOP_PCT:
                self.state["stopped"].setdefault(today, [])
                if symbol not in self.state["stopped"][today]:
                    self.state["stopped"][today].append(symbol)
        if not self.dry_run:
            save_state(self.state)
        return all_done

    def tick(self) -> bool:
        """One scheduling tick. Returns True when the race is finished."""
        now = datetime.now(ET)
        today = now.date()
        session = SESSIONS.get(today)
        if session is None:
            if today > max(SESSIONS):
                log("past final session; bot finished")
                return True
            return False
        t1, t2, trim_at, is_final = session
        clock = now.time()
        done = set(self.state["done"])
        key = lambda stage: f"{today}:{stage}"  # noqa: E731

        def do(stage: str) -> None:
            if self.run_stage(stage, is_final, str(today)) and not self.dry_run:
                self.state["done"].append(key(stage))
                save_state(self.state)

        if clock >= trim_at:
            if key("trim") not in done:
                do("trim")
            return is_final and key("trim") in set(self.state["done"])
        if clock < MARKET_OPEN:
            return False
        # Stop-loss / take-profit sweep before any scheduled tranche.
        equity, held_qty, held_value, quotes = self.snapshot()
        needs_stop = any(
            sym in held_qty and sym in quotes and (
                intraday_move(quotes[sym]) <= STOP_PCT
                or (intraday_move(quotes[sym]) >= TAKE_PROFIT_PCT
                    and key(f"tp:{sym}") not in done))
            for sym in TARGET_WEIGHTS
        )
        if needs_stop:
            if self.run_stage("stop", is_final, str(today)) and not self.dry_run:
                for sym in TARGET_WEIGHTS:
                    if sym in quotes and intraday_move(quotes[sym]) >= TAKE_PROFIT_PCT:
                        self.state["done"].append(key(f"tp:{sym}"))
                save_state(self.state)
            return False
        if clock >= t2 and key("tranche2") not in done:
            do("tranche2")
        elif clock >= t1 and key("tranche1") not in done and key("tranche2") not in done:
            do("tranche1")
        return False


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    dry_run = "--dry-run" in sys.argv
    once = "--once" in sys.argv
    if len(args) != 1 or not COMMIT8_RE.match(args[0].lower()):
        print("usage: python3 bot.py <commit8> [--dry-run] [--once]", file=sys.stderr)
        return 2
    bot = Bot(args[0].lower(), dry_run)
    log(f"bot start commit8={bot.commit8} dry_run={dry_run} counter={bot.state['counter']}")
    while True:
        try:
            finished = bot.tick()
        except Exception as exc:  # keep the week-long bot alive across blips
            log(f"tick error: {exc}")
            finished = False
        if finished or once:
            log("bot exit")
            return 0
        time_mod.sleep(45)


if __name__ == "__main__":
    raise SystemExit(main())
