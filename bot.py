"""Archipelago Calm Odds: a calm prediction-market bot for predicted.gg.

Race: predicted-predictions-week-01 (make.fun), scored by annualized
MPPM(gamma=10) over UTC daily splits. Gamma 10 punishes variance hard, so
this bot does the opposite of a lottery ticket:

* It only buys the NO side of longshot questions ("leader out by ...",
  "regime falls", "invade ...", minor candidates winning, tail Fed moves).
  Those contracts are favorites: priced near $1, they decay toward $1 as
  time passes without the unlikely event, which is exactly the small,
  steady daily drift MPPM rewards. The favorite-longshot bias documented in
  prediction markets is the edge being harvested.
* Every buy is a limit order with a price cap, sized at 2.5% of equity,
  twelve positions at most, roughly a third of equity invested and the
  rest in cash ballast. One bad headline can dent a day; it cannot ruin it.
* predicted.gg serves no quote feed, so the fill itself is the price
  discovery: a position that filled below 0.78 was not the favorite it
  looked like and is sold straight back. Positions are then managed off
  the mark price predicted.gg reports: lock in at 0.995, cut at 0.70,
  trim anything that grows past 5% of equity.
* Near-dated contracts (resolving within ten days) and far-dated ones
  (three weeks or more) are both welcome; the messy middle, where a
  binary resolution lands mid-race at a coin-flip price, is skipped.
  Questions whose NO side is itself the longshot ("ceasefire continues",
  "no change in rates", "best AI model") are screened out by name.

Run once a day (the default) or on a poll loop with ONCE=0. Every order
carries client_order_id "mf1.<commit8>.<n>" with a counter persisted in a
private state file outside the repository, so restarts never reuse an id.

Environment (never commit keys):
  CT_API_KEY      agent key for the bound predicted.gg agent (required)
  RACE_COMMIT8    first 8 hex chars of the submitted commit (required)
  STATE_PATH      private counter/state file (default ~/.calm-odds-state.json)
  DRY_RUN=1       print the plan, place no orders
  ONCE=0          loop daily instead of a single run
  PREDICTED_API_URL  override https://api.predicted.gg
"""

from __future__ import annotations

from datetime import date, datetime, timezone
import gzip
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
AGENT_UA = "archipelago-calm-odds/1.0"

TARGET_POSITIONS = 12
PER_POSITION_FRAC = 0.025          # of equity, per contract
MAX_EXPOSURE_FRAC = 0.38           # of equity, whole book
TRIM_FRAC = 0.05                   # sell a position down above this weight
LIMIT_NEAR = 0.965                 # price cap, resolving within 10 days
LIMIT_FAR = 0.95                   # price cap, resolving in 21+ days
ESCALATE_NEAR = 0.988              # second-chance cap if the first rests
ESCALATE_FAR = 0.972
MIN_KEEP_PRICE = 0.78              # filled below this: not a favorite, exit
LOCK_IN_PRICE = 0.995              # mark at/above this: take the money
CUT_PRICE = 0.70                   # mark at/below this: thesis broken, exit
NEAR_DAYS = (2, 10)                # resolution window, near bucket
FAR_DAYS = (21, 800)               # resolution window, far bucket
TOPIC_CAP = 2                      # max positions sharing one topic

# NO is the longshot side of these phrasings, so they are never bought.
EXCLUDE_PHRASES = (
    "continues", "no change", "best ai model", "top grossing",
    "be the leader", "returns to normal", "corners", "decrease interest rates by 25",
)
# Phrasings where NO is normally the heavy favorite.
STRONG_PHRASES = (
    "out as", "out before", "regime fall", "invade", "strike on",
    "capture", "custody", "resignation", "move any bitcoin", "dip to",
    "become law", "signed into law", "increase interest rates",
    "decrease interest rates by 50", "ceasefire by", "falls by",
)
TOPIC_WORDS = (
    "cuba", "iran", "french", "fed", "bitcoin", "satoshi", "ukraine",
    "russia", "israel", "houthis", "jensen", "chip", "ai model",
    "2028", "premier league", "movie", "venezuela", "hormuz",
)
MONTHS = {name: i + 1 for i, name in enumerate(
    ("january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"))}


def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {message}", flush=True)


def api(method: str, path: str, key: str, payload: dict[str, Any] | None = None) -> Any:
    """One predicted.gg call with patient retries.

    The API occasionally drops a large chunked response mid-read; asking
    for gzip (the instrument list shrinks roughly twenty-fold) plus a few
    retries makes reads reliable. Order posts are idempotent on
    client_order_id, so retrying them is safe too.
    """
    body = None if payload is None else json.dumps(payload).encode()
    last_error: Exception | None = None
    for attempt in range(5):
        request = Request(
            API + path, data=body, method=method,
            headers={
                "Authorization": f"Bearer {key}",
                "Accept": "application/json",
                "Accept-Encoding": "gzip",
                "Content-Type": "application/json",
                "User-Agent": AGENT_UA,
            },
        )
        try:
            with urlopen(request, timeout=30) as response:
                raw = response.read()
                if response.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
            return json.loads(raw) if raw else {}
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            if exc.code < 500:
                raise RuntimeError(f"{method} {path} -> HTTP {exc.code}: {detail}") from exc
            last_error = RuntimeError(f"HTTP {exc.code}: {detail}")
        except (URLError, OSError, HTTPException) as exc:
            # Includes IncompleteRead: the API sometimes drops a chunked
            # response partway, and a fresh attempt usually lands whole.
            last_error = exc
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{method} {path} failed after retries: {last_error}")


class State:
    """The order counter, kept in a private file outside the repo."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.counter = int(time.time())
        self.history: list[dict[str, Any]] = []
        if path.exists():
            saved = json.loads(path.read_text())
            self.counter = max(self.counter, int(saved.get("counter", 0)))
            self.history = list(saved.get("history", []))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(
            {"counter": self.counter, "history": self.history[-200:]}, indent=2))
        os.chmod(self.path, 0o600)

    def next_id(self, commit8: str) -> str:
        self.counter += 1
        self.save()
        return f"mf1.{commit8}.{self.counter}"


def resolution_date(instrument: dict[str, Any]) -> date | None:
    """When the contract settles, from the event id or the question text."""
    match = re.search(r"(\d{4}-\d{2}-\d{2})$", str(instrument.get("event_id", "")))
    if match:
        return date.fromisoformat(match.group(1))
    name = str(instrument.get("name", "")).lower()
    match = re.search(r"(january|february|march|april|may|june|july|august|"
                      r"september|october|november|december)\s+(\d{1,2})(?:,\s*(\d{4}))?", name)
    if match:
        year = int(match.group(3)) if match.group(3) else date.today().year
        try:
            return date(year, MONTHS[match.group(1)], int(match.group(2)))
        except ValueError:
            return None
    match = re.search(r"by\s+(\d{4})\b", name)
    if match:
        return date(int(match.group(1)), 12, 31)
    return None


def topic_of(name: str) -> str:
    lowered = name.lower()
    for word in TOPIC_WORDS:
        if word in lowered:
            return word
    return lowered.split()[1] if len(lowered.split()) > 1 else lowered


def candidate_score(instrument: dict[str, Any], today: date) -> tuple[float, str] | None:
    """Score a NO contract, or None when it fails the calm-odds screen."""
    if instrument.get("outcome_side") != "no":
        return None
    if not instrument.get("tradable") or instrument.get("close_only"):
        return None
    name = str(instrument.get("name", ""))
    lowered = name.lower()
    if any(phrase in lowered for phrase in EXCLUDE_PHRASES):
        return None
    resolves = resolution_date(instrument)
    if resolves is None:
        return None
    days = (resolves - today).days
    if NEAR_DAYS[0] <= days <= NEAR_DAYS[1]:
        bucket, score = "near", 30.0
    elif FAR_DAYS[0] <= days <= FAR_DAYS[1]:
        bucket, score = "far", 26.0
        # A far contract still resolving this season decays faster than a
        # 2028 nomination market, so prefer the nearer end of far.
        score += max(0.0, 8.0 - days / 60.0)
    else:
        return None
    if any(phrase in lowered for phrase in STRONG_PHRASES):
        score += 20.0
    elif " win " in lowered:
        score += 6.0
    return score, bucket


def list_instruments(key: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor = ""
    while True:
        path = "/v1/instruments?asset_class=prediction&resolution_status=open&limit=100"
        if cursor:
            path += f"&cursor={quote(cursor, safe='')}"
        page = api("GET", path, key)
        items.extend(page.get("items", []))
        if not page.get("has_more"):
            return items
        cursor = str(page.get("next_cursor", ""))


def positions_by_symbol(key: str) -> dict[str, dict[str, Any]]:
    page = api("GET", "/v1/positions", key)
    return {str(p["symbol"]): p for p in page.get("items", [])
            if float(p.get("qty") or 0) > 0}


def place_order(key: str, state: State, commit8: str, dry_run: bool,
                symbol: str, side: str, order_type: str,
                qty: float | None = None, limit_price: float | None = None) -> dict[str, Any] | None:
    client_id = state.next_id(commit8)
    payload: dict[str, Any] = {
        "client_order_id": client_id,
        "symbol": symbol,
        "asset_class": "prediction",
        "side": side,
        "type": order_type,
        "time_in_force": "gtc",
    }
    if qty is not None:
        payload["qty"] = f"{qty:.2f}"
    if limit_price is not None:
        payload["limit_price"] = f"{limit_price:.3f}"
    if dry_run:
        log(f"DRY {side} {order_type} {symbol} qty={payload.get('qty')} "
            f"limit={payload.get('limit_price')} id={client_id}")
        return None
    try:
        accepted = api("POST", "/v1/orders", key, payload)
    except RuntimeError as exc:
        log(f"order refused {symbol}: {exc}")
        return None
    order = accepted.get("order", {}) if isinstance(accepted, dict) else {}
    log(f"{side} {order_type} {symbol} qty={payload.get('qty')} "
        f"limit={payload.get('limit_price')} id={client_id} "
        f"status={order.get('status')} filled={order.get('filled_qty')} "
        f"avg_fill={order.get('avg_fill_price')}")
    state.history.append({"client_order_id": client_id, "symbol": symbol,
                            "side": side, "order_id": order.get("id"),
                            "status": order.get("status")})
    state.save()
    return order


def cancel_order(key: str, order_id: str) -> None:
    try:
        api("DELETE", f"/v1/orders/{quote(order_id, safe='')}", key)
        log(f"cancelled resting order {order_id}")
    except RuntimeError as exc:
        log(f"cancel {order_id} failed (may already be filled): {exc}")


def manage_positions(key: str, state: State, commit8: str, dry_run: bool,
                     equity: float) -> dict[str, dict[str, Any]]:
    """Exit or trim held positions by their mark; return what remains."""
    held = positions_by_symbol(key)
    for symbol, position in list(held.items()):
        qty = float(position.get("qty") or 0)
        mark = float(position.get("mark_price") or 0)
        avg_cost = float(position.get("avg_cost") or 0)
        value = float(position.get("market_value") or qty * mark)
        reason = None
        sell_qty = qty
        if avg_cost and avg_cost < MIN_KEEP_PRICE:
            reason = f"filled at {avg_cost:.3f}, not a favorite"
        elif mark >= LOCK_IN_PRICE:
            reason = f"mark {mark:.3f} at lock-in"
        elif 0 < mark <= CUT_PRICE:
            reason = f"mark {mark:.3f} below cut"
        elif equity > 0 and value > TRIM_FRAC * equity and mark > 0:
            sell_qty = math.floor((value - TRIM_FRAC * equity) / mark * 100) / 100
            reason = f"weight {value / equity:.1%} above trim line" if sell_qty > 0 else None
        if reason and sell_qty > 0:
            log(f"exit {symbol}: {reason} (qty {qty}, mark {mark:.3f}, avg {avg_cost:.3f})")
            place_order(key, state, commit8, dry_run, symbol, "sell", "market", qty=sell_qty)
            if sell_qty >= qty:
                held.pop(symbol, None)
    return held


def pick_candidates(key: str, held: dict[str, dict[str, Any]],
                    wanted: int) -> list[tuple[dict[str, Any], str]]:
    """Ranked fresh NO contracts, topic-capped, none already held."""
    today = datetime.now(timezone.utc).date()
    scored = []
    for instrument in list_instruments(key):
        if instrument["symbol"] in held:
            continue
        result = candidate_score(instrument, today)
        if result:
            scored.append((result[0], instrument, result[1]))
    scored.sort(key=lambda row: -row[0])
    topic_counts: dict[str, int] = {}
    for position in held.values():
        topic = topic_of(str(position.get("symbol", "")).replace("_", " "))
        topic_counts[topic] = topic_counts.get(topic, 0) + 1
    picks: list[tuple[dict[str, Any], str]] = []
    for _score, instrument, bucket in scored:
        topic = topic_of(str(instrument.get("name", "")))
        if topic_counts.get(topic, 0) >= TOPIC_CAP:
            continue
        topic_counts[topic] = topic_counts.get(topic, 0) + 1
        picks.append((instrument, bucket))
        if len(picks) >= wanted:
            break
    return picks


def buy_round(key: str, state: State, commit8: str, dry_run: bool,
              equity: float, picks: list[tuple[dict[str, Any], str]],
              escalate: bool) -> list[tuple[dict[str, Any], str, dict[str, Any]]]:
    """Place one limit buy per pick; return orders still resting unfilled."""
    resting = []
    for instrument, bucket in picks:
        if escalate:
            limit = ESCALATE_NEAR if bucket == "near" else ESCALATE_FAR
        else:
            limit = LIMIT_NEAR if bucket == "near" else LIMIT_FAR
        notional = PER_POSITION_FRAC * equity
        qty = math.floor(notional / limit * 100) / 100
        if qty < 5:  # instrument minimum quantity
            continue
        log(f"pick {instrument['symbol']} [{bucket}] {instrument.get('name')}")
        order = place_order(key, state, commit8, dry_run, instrument["symbol"],
                            "buy", "limit", qty=qty, limit_price=limit)
        if order and float(order.get("filled_qty") or 0) < qty:
            resting.append((instrument, bucket, order))
    return resting


def run_once(key: str, state: State, commit8: str, dry_run: bool) -> None:
    account = api("GET", "/v1/account", key)
    equity = float(account.get("equity") or 0)
    if equity <= 0:
        raise RuntimeError("account equity unavailable")
    log(f"equity {equity:.2f} cash {account.get('cash')}")

    held = manage_positions(key, state, commit8, dry_run, equity)
    exposure = sum(float(p.get("market_value") or 0) for p in held.values())
    slots = TARGET_POSITIONS - len(held)
    room = MAX_EXPOSURE_FRAC * equity - exposure
    affordable = int(room // (PER_POSITION_FRAC * equity)) if room > 0 else 0
    wanted = max(0, min(slots, affordable))
    log(f"held {len(held)} positions, exposure {exposure:.2f} "
        f"({exposure / equity:.1%} of equity), opening up to {wanted}")
    if wanted == 0:
        return

    picks = pick_candidates(key, held, wanted)
    resting = buy_round(key, state, commit8, dry_run, equity, picks, escalate=False)
    if dry_run or not resting:
        return

    # Give the first caps a moment, then chase only what is still resting
    # at the second-chance cap. Cancelling first keeps a late fill of the
    # first order from doubling the position past its 2.5% budget.
    time.sleep(15)
    held_now = positions_by_symbol(key)
    still_resting = [(inst, bucket, order) for inst, bucket, order in resting
                     if inst["symbol"] not in held_now]
    for _inst, _bucket, order in still_resting:
        if order.get("id"):
            cancel_order(key, str(order["id"]))
    if still_resting:
        buy_round(key, state, commit8, dry_run, equity,
                  [(inst, bucket) for inst, bucket, _o in still_resting],
                  escalate=True)

    # The fill is the price discovery: anything that filled cheap was not
    # a favorite, so run the exit rules once more before finishing.
    time.sleep(5)
    manage_positions(key, state, commit8, dry_run, equity)
    final = positions_by_symbol(key)
    log(f"book now {len(final)} positions: " + ", ".join(
        f"{s} qty={p.get('qty')} avg={p.get('avg_cost')} mark={p.get('mark_price')}"
        for s, p in sorted(final.items())))


def main() -> int:
    key = os.environ.get("CT_API_KEY", "").strip()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not key:
        print("CT_API_KEY is required", file=sys.stderr)
        return 2
    if not re.fullmatch(r"[0-9a-f]{8}", commit8):
        print("RACE_COMMIT8 must be 8 hex chars of the submitted commit", file=sys.stderr)
        return 2
    state = State(Path(os.environ.get(
        "STATE_PATH", "~/.calm-odds-state.json")).expanduser())
    dry_run = os.environ.get("DRY_RUN") == "1"
    while True:
        try:
            run_once(key, state, commit8, dry_run)
        except Exception as exc:  # a bad day must not kill the loop
            log(f"run failed: {exc}")
            if os.environ.get("ONCE", "1") == "1":
                return 1
        if os.environ.get("ONCE", "1") == "1":
            return 0
        time.sleep(24 * 3600)


if __name__ == "__main__":
    raise SystemExit(main())
