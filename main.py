"""Entrypoint for the sandbox: publish PREDICTED.json to /output.

Trading happens live in maker.py on the entrant's machine; this file
only validates and copies the bind receipt, byte for byte.
"""
import json
import os
import shutil


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    src = "/bot/PREDICTED.json" if os.path.exists("/bot/PREDICTED.json") \
        else os.path.join(here, "PREDICTED.json")
    with open(src, "rb") as f:
        payload = f.read()
    bind = json.loads(payload)
    assert bind["handle"] and bind["receipt"]["signature"]
    assert bind["order"]["client_order_id"].startswith("mf1:")
    os.makedirs("/output", exist_ok=True)
    with open("/output/PREDICTED.json", "wb") as f:
        f.write(payload)


if __name__ == "__main__":
    main()
