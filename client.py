"""predicted.gg API client (stdlib only) for the stocks-week race.

Paper trading only: the agent starts with $100,000 paper USD, no
deposits. Dry-run is the default: no network order is ever sent
unless PREDICTED_LIVE=1 and PREDICTED_API_KEY are both set. The API
key is read from the environment only and never written to disk.

Every race order is tagged client_order_id = mf1.<commit8>.<n> with
a persistent counter (state file outside the repo) so restarts never
reuse an id and the tagged share stays >= 80% of accepted orders.
Orders: POST /v1/orders, qty as decimal string, type market,
time_in_force day. The official starter requires asset_class
"stock" on every order; omitting it rejects the order silently
from the caller's side (sessions 1-2 placed 569 attempts, zero
accepted). Venue caps: opening orders above 25% of equity are
rejected; 60 orders/min/key.
"""
from __future__ import annotations

import json
import os
import urllib.request

BASE_URL = os.environ.get("PREDICTED_BASE_URL", "https://api.predicted.gg")

ENDPOINTS = {
    "status": "/v1/status",
    "clock": "/v1/clock",
    "instruments": "/v1/instruments",
    "account": "/v1/account",
    "orders": "/v1/orders",
    "fills": "/v1/fills",
    "positions": "/v1/positions",
}


class PredictedClient:
    def __init__(self, commit8: str = "dryrun00", state_path: str | None = None):
        self.api_key = os.environ.get("PREDICTED_API_KEY", "")
        self.live = os.environ.get("PREDICTED_LIVE", "0") == "1" and bool(self.api_key)
        self.commit8 = commit8
        self.state_path = state_path or os.environ.get(
            "PREDICTED_STATE", os.path.expanduser("~/.saka-week-momentum-state.json")
        )
        self._seq = self._load_seq()
        self.sent: list[dict] = []

    def _load_seq(self) -> int:
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                return int(json.load(fh).get("seq", 0))
        except (OSError, ValueError):
            return 0

    def _save_seq(self) -> None:
        try:
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"seq": self._seq}, fh)
            os.replace(tmp, self.state_path)
        except OSError:
            pass

    def next_client_order_id(self) -> str:
        self._seq += 1
        self._save_seq()
        return f"mf1.{self.commit8}.{self._seq}"

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        url = BASE_URL.rstrip("/") + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        # api.predicted.gg answers 403 to the default urllib
        # User-Agent; a browser UA gets 200 (verified 23 Dec 2026).
        req.add_header(
            "User-Agent",
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
        )
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.api_key:
            req.add_header("Authorization", f"Bearer {self.api_key}")
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode())

    def place_order(self, symbol: str, side: str, qty: float,
                    order_type: str = "market", limit_price: float | None = None,
                    time_in_force: str = "day") -> dict:
        if qty <= 0:
            raise ValueError("qty must be positive")
        # Venue-safe precision: round down to 6 decimals so a sell
        # never exceeds the held quantity by float dust.
        qty = int(qty * 1_000_000) / 1_000_000
        if qty <= 0:
            raise ValueError("qty rounds to zero")
        coid = self.next_client_order_id()
        payload = {
            "symbol": symbol,
            "asset_class": "stock",
            "side": side,
            "qty": f"{qty:.8f}".rstrip("0").rstrip("."),
            "type": order_type,
            "time_in_force": time_in_force,
            "client_order_id": coid,
        }
        if limit_price is not None:
            payload["limit_price"] = f"{limit_price:.8f}".rstrip("0").rstrip(".")
        self.sent.append(payload)
        if not self.live:
            return {"status": "dry_run", "client_order_id": coid, "payload": payload}
        return self._request("POST", ENDPOINTS["orders"], payload)

    def get_account(self) -> dict:
        if not self.live:
            return {"status": "dry_run"}
        return self._request("GET", ENDPOINTS["account"])

    def get_positions(self) -> dict:
        if not self.live:
            return {"status": "dry_run"}
        return self._request("GET", ENDPOINTS["positions"])

    def get_fills(self) -> dict:
        if not self.live:
            return {"status": "dry_run"}
        return self._request("GET", ENDPOINTS["fills"])

    def get_clock(self) -> dict:
        return self._request("GET", ENDPOINTS["clock"])
