"""Write PREDICTED.json: bind Maker Spread Lab to its make.fun entry.

The bind is a resting BTC-USD limit buy at $1 carrying the
deterministic mf1:<base32> nonce derived from competition slug,
make.fun account id and predicted.gg agent id. It never fills.

Usage: MAKEFUN_ACCOUNT_ID=<id> python3 bind.py
"""
import base64
import hashlib
import json
import os
import re
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg")


def nonce(account_id, agent_id):
    raw = f"makefun predicted bind v1\npredicted-predictions-week-01\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(raw.encode()).digest()
    return "mf1:" + base64.b32encode(digest).decode().lower().rstrip("=")[:40]


def main():
    with open(os.path.join(HERE, "agent-secret.json")) as f:
        secret = json.load(f)
    n = nonce(os.environ["MAKEFUN_ACCOUNT_ID"], secret["agent_id"])
    assert re.fullmatch(r"mf1:[a-z2-7]{40}", n)
    body = {"client_order_id": n, "symbol": "BTC-USD", "asset_class": "crypto",
            "side": "buy", "qty": "0.0001", "type": "limit",
            "limit_price": "1", "time_in_force": "gtc"}
    out = subprocess.check_output([
        "curl", "-s", "--retry", "4", "--retry-all-errors", "--max-time", "60",
        "-X", "POST", "-H", "Authorization: Bearer " + secret["api_key"],
        "-H", "Content-Type: application/json", "-d", json.dumps(body),
        API + "/v1/orders"])
    resp = json.loads(out)
    order, receipt = resp.get("order", resp), resp.get("receipt", {})
    if not receipt.get("signature"):
        raise SystemExit("no signed receipt: " + json.dumps(resp)[:300])
    if order.get("client_order_id") != n:
        raise SystemExit("bind order does not carry the nonce")
    with open(os.path.join(HERE, "PREDICTED.json"), "w") as f:
        json.dump({"handle": secret["handle"], "order": order,
                   "receipt": receipt}, f, indent=1)
    print(f"bound {secret['handle']} {n} order={order.get('id')}")


if __name__ == "__main__":
    main()
