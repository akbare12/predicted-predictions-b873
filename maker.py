"""Maker Spread Lab: underdog-side maker quoting on predicted.gg.

Deliberately different book from a favourite-side desk: this bot quotes
the cheap side of each binary (mid <= 0.50), improves aggressively
toward the mid (half the spread, capped at 0.01, while keeping at
least 0.005 of round-trip capture), ranks legs by 24h volume, runs
more and smaller legs (10 legs, 2.8% cap, 25% deploy target), and
flattens fast (3h inventory limit, 0.03 adverse trigger, 12-minute
sell-quote repricing, 25-minute stale-buy cancellation). Contracts
resolving within 14 days are never quoted: the cheap side of a
near-term binary is a lottery ticket, not spread capture.

Modes: scan | probe | scale | manage | flatten | status. Probe orders
are small ($450) and exist to measure the maker fill rate; scaling
only follows legs whose probe actually filled. Every order carries
client_order_id mf1.<commit8>.<n> from a persisted counter.

Standard library only; HTTP goes through curl subprocess because the
venue connection is unreliable under urllib on this network. Key from
CT_API_KEY or gitignored agent-secret.json, never printed/committed.
"""
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg")
GAMMA = "https://gamma-api.polymarket.com"
HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "maker-state.json")
COMMIT8 = os.environ.get("RACE_COMMIT8", "")

DEPLOY_PCT = float(os.environ.get("DEPLOY_PCT", "25"))
MAX_LEGS = int(os.environ.get("MAX_LEGS", "10"))
LEG_CAP_PCT = float(os.environ.get("LEG_CAP_PCT", "2.8"))
PROBE_USD = float(os.environ.get("PROBE_USD", "450"))
MIN_CAPTURE = float(os.environ.get("MIN_CAPTURE", "0.005"))
MIN_DAYS_TO_END = float(os.environ.get("MIN_DAYS_TO_END", "14"))
SELL_TTL_MIN = float(os.environ.get("SELL_TTL_MIN", "12"))
BUY_TTL_MIN = float(os.environ.get("BUY_TTL_MIN", "25"))
HARD_FLATTEN_H = float(os.environ.get("HARD_FLATTEN_H", "3"))
ADVERSE = float(os.environ.get("ADVERSE", "0.03"))
MIN_FILL_RATE = float(os.environ.get("MIN_FILL_RATE", "0.2"))
MAX_SAME_END_DAY = int(os.environ.get("MAX_SAME_END_DAY", "3"))


def key():
    if os.environ.get("CT_API_KEY"):
        return os.environ["CT_API_KEY"]
    with open(os.path.join(HERE, "agent-secret.json")) as f:
        return json.load(f)["api_key"]


def call(method, url, body=None, auth=None):
    cmd = ["curl", "-s", "--retry", "4", "--retry-all-errors",
           "--max-time", "60", "-X", method]
    if auth:
        cmd += ["-H", "Authorization: Bearer " + auth]
    if body is not None:
        cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
    out = subprocess.check_output(cmd + [url])
    return json.loads(out) if out.strip() else {}


def load():
    if os.path.exists(STATE):
        with open(STATE) as f:
            return json.load(f)
    return {"n": 0, "legs": {}}


def save(state):
    with open(STATE + ".tmp", "w") as f:
        json.dump(state, f, indent=1)
    os.replace(STATE + ".tmp", STATE)


def tag(state):
    if not re.fullmatch(r"[0-9a-f]{8}", COMMIT8):
        raise SystemExit("set RACE_COMMIT8 to the frozen commit prefix")
    state["n"] += 1
    save(state)
    return f"mf1.{COMMIT8}.{state['n']}"


def squash(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


def universe(auth):
    inst = call("GET", API + "/v1/instruments?asset_class=prediction"
                "&resolution_status=open&limit=200", auth=auth)["items"]
    gamma = []
    for off in range(0, 1000, 100):
        page = call("GET", GAMMA + "/markets?active=true&closed=false"
                    f"&limit=100&offset={off}&order=volume24hr&ascending=false")
        gamma += page
        if len(page) < 100:
            break
    by_q = {squash(m["question"]): m for m in gamma if m.get("question")}
    rows = []
    for it in inst:
        m = by_q.get(squash(it["name"]))
        if not m or not it.get("tradable") or it.get("close_only"):
            continue
        try:
            bid, ask = float(m["bestBid"]), float(m["bestAsk"])
            vol = float(m.get("volume24hr") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if it["outcome_side"] == "no":
            bid, ask = 1 - ask, 1 - bid
        if 0 < bid < ask < 1:
            rows.append({"sym": it["symbol"], "q": it["name"], "bid": bid,
                         "ask": ask, "mid": (bid + ask) / 2,
                         "spread": ask - bid, "vol": vol,
                         "end": m.get("endDate") or "",
                         "inc": float(it["price_increment"])})
    return rows


def improve(row):
    """Aggressive improvement: half the spread, capped, capture floored."""
    inc, spread = row["inc"], row["spread"]
    imp = min(0.01, math.floor(spread / 2 / inc) * inc)
    while imp > 0 and spread - 2 * imp < MIN_CAPTURE:
        imp = round(imp - inc, 6)
    if spread - 2 * imp < MIN_CAPTURE - 1e-9:
        return None
    return round(imp, 6)


def picks(rows):
    now = datetime.now(timezone.utc)
    out, seen = [], set()
    # Volume first: the cheap side only fills where flow actually trades.
    for row in sorted(rows, key=lambda r: -r["vol"]):
        if row["mid"] > 0.50 or row["mid"] < 0.08:
            continue
        if row["spread"] < 0.01 - 1e-9 or row["vol"] < 40000:
            continue
        imp = improve(row)
        if imp is None:
            continue
        try:
            end = datetime.fromisoformat(row["end"].replace("Z", "+00:00"))
            if (end - now).total_seconds() / 86400 < MIN_DAYS_TO_END:
                continue
        except ValueError:
            pass
        if row["q"] in seen:
            continue
        # Correlated expiry clusters (e.g. a slate of same-day politics
        # markets) get capped so one news day cannot fill every leg.
        end_day = row["end"][:10]
        if sum(1 for c in out if c["end"][:10] == end_day) >= MAX_SAME_END_DAY:
            continue
        seen.add(row["q"])
        out.append(dict(row, imp=imp, capture=row["spread"] - 2 * imp))
        if len(out) >= MAX_LEGS:
            break
    return out


def px_str(px, inc):
    dec = max(0, -int(math.log10(inc)))
    return f"{round(px / inc) * inc:.{dec}f}"


def order(auth, state, sym, side, qty, px, inc):
    body = {"client_order_id": tag(state), "symbol": sym,
            "asset_class": "prediction", "side": side,
            "qty": f"{qty:.2f}", "type": "limit",
            "limit_price": px_str(px, inc), "time_in_force": "gtc"}
    resp = call("POST", API + "/v1/orders", body, auth=auth)
    o = resp.get("order", resp)
    print(f"{body['client_order_id']} {side} {sym} qty={body['qty']} "
          f"px={body['limit_price']} id={o.get('id')} {o.get('status')} "
          f"filled={o.get('filled_qty')}")
    return o


def cancel(auth, oid):
    try:
        call("DELETE", f"{API}/v1/orders/{oid}", auth=auth)
        print(f"cancel {oid}")
    except Exception as exc:
        print(f"cancel {oid} failed: {exc}")


def equity(auth):
    return float(call("GET", API + "/v1/account", auth=auth)["equity"])


def held(auth):
    data = call("GET", API + "/v1/positions", auth=auth)
    items = data.get("items", data if isinstance(data, list) else [])
    return {p["symbol"]: float(p["qty"]) for p in items if float(p.get("qty", 0)) > 0}


def open_orders(auth):
    data = call("GET", API + "/v1/orders?status=open&limit=200", auth=auth)
    return data.get("items", data if isinstance(data, list) else [])


def refresh(auth, state):
    for leg in state["legs"].values():
        if leg.get("buy_id"):
            data = call("GET", f"{API}/v1/orders/{leg['buy_id']}", auth=auth)
            o = data.get("order", data)
            leg["filled"] = float(o.get("filled_qty") or 0)
            leg["buy_status"] = o.get("status")
    save(state)


def cmd_scan(auth, state):
    rows = universe(auth)
    print(f"matched {len(rows)}")
    for c in picks(rows):
        print(f"{c['sym']} bid={c['bid']:.3f} ask={c['ask']:.3f} mid={c['mid']:.3f} "
              f"spread={c['spread']:.3f} imp={c['imp']} capture={c['capture']:.3f} "
              f"vol={int(c['vol'])} end={c['end']}")


def cmd_probe(auth, state):
    print(f"equity {equity(auth):.2f}")
    for c in picks(universe(auth)):
        if c["sym"] in state["legs"]:
            continue
        px = c["bid"] + c["imp"]
        o = order(auth, state, c["sym"], "buy", max(5.0, PROBE_USD / px), px, c["inc"])
        state["legs"][c["sym"]] = {
            "q": c["q"], "inc": c["inc"], "imp": c["imp"],
            "buy_id": o.get("id"), "buy_px": px, "buy_ts": time.time(),
            "filled": 0.0, "sell_id": None, "sell_ts": 0,
            "stage": "probe", "scaled": False}
        save(state)


def cmd_scale(auth, state):
    refresh(auth, state)
    legs = state["legs"]
    filled = [s for s, l in legs.items() if l["filled"] > 0]
    rate = len(filled) / max(len(legs), 1)
    print(f"probe fill rate {len(filled)}/{len(legs)} ({rate:.0%})")
    if rate < MIN_FILL_RATE:
        print("fill rate under gate: no scale-up")
        return
    eq = equity(auth)
    per_leg = min(eq * LEG_CAP_PCT / 100, eq * DEPLOY_PCT / 100 / max(len(legs), 1))
    quotes = {c["sym"]: c for c in picks(universe(auth))}
    for sym in filled:
        leg = legs[sym]
        if leg["scaled"] or sym not in quotes:
            continue
        add = per_leg - leg["filled"] * leg["buy_px"]
        if add >= 150:
            c = quotes[sym]
            px = c["bid"] + c["imp"]
            o = order(auth, state, sym, "buy", add / px, px, c["inc"])
            leg.setdefault("scale_ids", []).append(o.get("id"))
        leg["scaled"] = True
        save(state)
    print(f"deploy target {DEPLOY_PCT}% per-leg cap {per_leg:.0f}")


def cmd_manage(auth, state):
    refresh(auth, state)
    pos = held(auth)
    quotes = {r["sym"]: r for r in universe(auth)}
    now = time.time()
    for sym, leg in state["legs"].items():
        q, qty = quotes.get(sym), pos.get(sym, 0.0)
        if qty > 0 and q:
            age_h = (now - leg["buy_ts"]) / 3600
            if age_h >= HARD_FLATTEN_H or leg["buy_px"] - q["bid"] >= ADVERSE:
                if leg["sell_id"]:
                    cancel(auth, leg["sell_id"])
                o = order(auth, state, sym, "sell", qty, q["bid"], leg["inc"])
                leg.update(sell_id=o.get("id"), sell_ts=now, stage="flattening")
            elif not leg["sell_id"] or (now - leg["sell_ts"]) / 60 >= SELL_TTL_MIN:
                if leg["sell_id"]:
                    cancel(auth, leg["sell_id"])
                imp = improve(q)
                px = q["ask"] - (imp if imp is not None else leg["imp"])
                px = max(px, leg["buy_px"] + leg["inc"])
                o = order(auth, state, sym, "sell", qty, px, leg["inc"])
                leg.update(sell_id=o.get("id"), sell_ts=now, stage="selling")
            save(state)
        elif qty == 0 and leg.get("buy_status") in ("open", "partially_filled") \
                and (now - leg["buy_ts"]) / 60 >= BUY_TTL_MIN:
            cancel(auth, leg["buy_id"])
            leg["stage"] = "buy_expired"
            save(state)
    cmd_status(auth, state)


def cmd_flatten(auth, state):
    for o in open_orders(auth):
        if o.get("side") == "buy":
            cancel(auth, o["id"])
    quotes = {r["sym"]: r for r in universe(auth)}
    for sym, qty in held(auth).items():
        q = quotes.get(sym)
        inc = state["legs"].get(sym, {}).get("inc", 0.01)
        order(auth, state, sym, "sell", qty, q["bid"] if q else 0.01, inc)


def cmd_status(auth, state):
    acct = call("GET", API + "/v1/account", auth=auth)
    print(f"equity {acct['equity']} cash {acct['cash']} realized {acct.get('realized_pnl')} "
          f"unrealized {acct.get('unrealized_pnl')} fees {acct.get('fees_total')}")
    for sym, qty in held(auth).items():
        print(f"pos {sym} qty={qty}")
    for o in open_orders(auth):
        print(f"open {o.get('client_order_id')} {o.get('side')} {o.get('symbol')} "
              f"qty={o.get('qty')} filled={o.get('filled_qty')} px={o.get('limit_price')}")
    for sym, leg in state["legs"].items():
        print(f"leg {sym} {leg.get('stage')} filled={leg.get('filled')} buy_px={leg.get('buy_px')}")


if __name__ == "__main__":
    auth, state = key(), load()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    {"scan": cmd_scan, "probe": cmd_probe, "scale": cmd_scale,
     "manage": cmd_manage, "flatten": cmd_flatten,
     "status": cmd_status}[cmd](auth, state)
