"""Synthetic ONLY: exercise real settings/DPAPI and replay ledger across reinstall.

Invoked by the acceptance host only after a verified candidate install, on a
disposable Windows account with no prior data. Never copy real user data.
"""
import argparse
from pathlib import Path

from reflexmesh.runtime.request_ledger import RequestLedger
from reflexmesh.workbench import core

TASK_ID = "installer-acceptance-synthetic-operation"
CHAIN_ID = "installer-acceptance-synthetic-chain"
KEY = "synthetic-dpapi-not-an-api-key"
FIXTURES = {
    "operator-browser/acceptance-profile.txt": b"synthetic browser profile file",
    "sessions/example/downloads/statement.txt": b"synthetic statement",
    "sessions/example/attempt/result.json": b'{"attempt_status":"incomplete"}',
}


def probe(root: Path, chrome: str, *, seed: bool):
    if root != core.data_root():
        raise ValueError("Acceptance data must use the actual default data directory")
    ledger = RequestLedger(root / "requests.sqlite3")
    settings = core.Settings(provider="jev", model="synthetic", chrome=chrome)
    if seed:
        # Exclusive root creation: do not touch an existing user's settings.
        root.mkdir(parents=True, exist_ok=False)
        core.save_settings(root / "settings.json", settings, KEY, True)
        if ledger.claim(TASK_ID, 1, CHAIN_ID) is not None:
            raise RuntimeError("Initial synthetic admission unexpectedly refused")
        for name, value in FIXTURES.items():
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as stream:
                stream.write(value)
        return
    actual, key, remember = core.load_settings(root / "settings.json", core.Settings())
    if actual != settings or key != KEY or not remember:
        raise RuntimeError("Settings or DPAPI key did not survive reinstall")
    if ledger.claim(TASK_ID, 1, "must-not-replay") != {
        "revision": 1, "chain_id": CHAIN_ID, "state": "admitted_unknown",
    }:
        raise RuntimeError("Durable operation identity did not survive reinstall")
    for name, value in FIXTURES.items():
        if (root / name).read_bytes() != value:
            raise RuntimeError("Synthetic operator data did not survive reinstall")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--chrome", required=True)
    parser.add_argument("--seed", action="store_true")
    args = parser.parse_args()
    probe(args.data, args.chrome, seed=args.seed)
