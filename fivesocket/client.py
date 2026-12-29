from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any


class FiveSocketError(Exception):
    def __init__(self, status: int, code: str | None, message: str, body: Any = None):
        super().__init__(f"HTTP {status} ({code or 'error'}): {message}")
        self.status = status
        self.code = code
        self.message = message
        self.body = body


class FiveSocket:
    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = "https://api.fivesocket.com",
        timeout: float = 30.0,
    ):
        key = api_key or os.environ.get("FIVESOCKET_KEY")
        if not key:
            raise ValueError("Pass api_key or set FIVESOCKET_KEY in the environment.")
        self.api_key = key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _open(self, request):
        return urllib.request.urlopen(request, timeout=self.timeout)

    def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        *,
        with_status: bool = False,
    ) -> Any:
        url = f"{self.base_url}{path}"
        if params:
            cleaned = {k: v for k, v in params.items() if v is not None}
            if cleaned:
                url = f"{url}?{urllib.parse.urlencode(cleaned)}"

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
            "User-Agent": "fivesocket-python/0.2.6",
        }
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._open(req) as resp:
                raw = resp.read().decode("utf-8")
                parsed = json.loads(raw) if raw else None
                if with_status:
                    return resp.status, parsed, resp.headers.get("Retry-After")
                if method == "GET" and "/execution/" not in path and resp.status == 202 and isinstance(parsed, dict):
                    pending = parsed.get("error")
                    if isinstance(pending, dict):
                        raise FiveSocketError(202, pending.get("code"), str(pending.get("message") or "The account is not ready yet. Try again shortly."), parsed)
                return parsed
        except urllib.error.HTTPError as err:
            raw = err.read().decode("utf-8", errors="replace")
            parsed: Any = None
            code: str | None = None
            message = raw or err.reason
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    err_obj = parsed.get("error") if isinstance(parsed.get("error"), dict) else parsed
                    code = err_obj.get("code")
                    message = err_obj.get("message") or message
            except ValueError:
                pass
            if with_status:
                return err.code, parsed, err.headers.get("Retry-After")
            raise FiveSocketError(err.code, code, str(message), parsed) from None

    def list_accounts(self) -> Any:
        return self._request("GET", "/v1/accounts")

    def get_snapshot(self, account_id: str) -> Any:
        return self._request("GET", f"/v1/accounts/{account_id}/snapshot")

    def get_balance(self, account_id: str) -> Any:
        return self._request("GET", f"/v1/accounts/{account_id}/balance")

    def list_positions(self, account_id: str) -> Any:
        return self._request("GET", f"/v1/accounts/{account_id}/positions")

    def list_trades(self, account_id: str, limit: int | None = None) -> Any:
        return self._request("GET", f"/v1/accounts/{account_id}/trades", params={"limit": limit})

    def list_symbols(
        self,
        account_id: str,
        search: str | list[str] | tuple[str, ...] | None = None,
        limit: int | None = None,
        cursor: str | None = None,
        *,
        symbols: str | list[str] | tuple[str, ...] | None = None,
    ) -> Any:
        if symbols is not None:
            return self.get_symbols(account_id, symbols)
        if isinstance(search, (list, tuple)):
            return self.get_symbols(account_id, search)
        return self._request(
            "GET",
            f"/v1/accounts/{account_id}/symbols/list",
            params={"search": search, "limit": limit, "cursor": cursor},
        )

    def search_symbols(
        self,
        account_id: str,
        search: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Any:
        return self.list_symbols(account_id, search=search, limit=limit, cursor=cursor)

    def get_symbols(self, account_id: str, symbols: str | list[str] | tuple[str, ...]) -> Any:
        joined = symbols if isinstance(symbols, str) else ",".join(symbols)
        return self._request(
            "GET",
            f"/v1/accounts/{account_id}/symbols",
            params={"symbols": joined},
        )

    def list_execution_symbols(self, account_id: str, symbols: str | list[str] | tuple[str, ...]) -> Any:
        joined = symbols if isinstance(symbols, str) else ",".join(symbols)
        return self._request(
            "GET",
            f"/v1/accounts/{account_id}/execution/symbols",
            params={"symbols": joined},
        )

    def get_candles(
        self,
        account_id: str,
        symbol: str,
        timeframe: str = "H1",
        count: int | None = 200,
        from_iso: str | None = None,
        to_iso: str | None = None,
    ) -> Any:
        return self._request(
            "GET",
            f"/v1/accounts/{account_id}/candles",
            params={
                "symbol": symbol,
                "timeframe": timeframe,
                "count": count,
                "from": from_iso,
                "to": to_iso,
            },
        )

    def get_prop_status(self, account_id: str) -> Any:
        return self._request("GET", f"/v1/accounts/{account_id}/prop-status")

    def run_backtest(self, account_id: str, payload: dict[str, Any]) -> Any:
        return self._request("POST", f"/v1/accounts/{account_id}/backtests", body=payload)

    def list_working_orders(self, account_id: str) -> Any:
        return self._request("GET", f"/v1/accounts/{account_id}/execution/orders")

    def get_command(self, account_id: str, command_id: str) -> Any:
        return self._request("GET", f"/v1/accounts/{account_id}/execution/commands/{command_id}")

    def submit_order(
        self,
        account_id: str,
        *,
        symbol: str,
        side: str,
        volume: str,
        order_type: str = "market",
        client_order_id: str | None = None,
        price: str | None = None,
        stop_loss: str | None = None,
        take_profit: str | None = None,
        idempotency_key: str | None = None,
        poll_commit_unknown: bool = True,
        poll_attempts: int = 8,
        poll_interval_seconds: float = 1.5,
    ) -> Any:
        cid = client_order_id or f"py-{uuid.uuid4().hex[:16]}"
        idem = idempotency_key or str(uuid.uuid4())
        body: dict[str, Any] = {
            "clientOrderId": cid,
            "symbol": symbol,
            "side": side,
            "type": order_type,
            "volume": str(volume),
        }
        if price is not None:
            body["price"] = str(price)
        if stop_loss is not None:
            body["stopLoss"] = str(stop_loss)
        if take_profit is not None:
            body["takeProfit"] = str(take_profit)

        result = self._request(
            "POST",
            f"/v1/accounts/{account_id}/execution/orders",
            body=body,
            idempotency_key=idem,
        )
        if (
            poll_commit_unknown
            and isinstance(result, dict)
            and result.get("outcome") == "commit_unknown"
            and result.get("commandId")
        ):
            cmd_id = result["commandId"]
            for _ in range(poll_attempts):
                time.sleep(poll_interval_seconds)
                latest = self.get_command(account_id, cmd_id)
                if isinstance(latest, dict) and latest.get("outcome") != "commit_unknown":
                    return latest
        return result

    def close_position(
        self,
        account_id: str,
        position_id: str,
        volume: str | None = None,
        idempotency_key: str | None = None,
    ) -> Any:
        body: dict[str, Any] = {}
        if volume is not None:
            body["volume"] = str(volume)
        return self._request(
            "POST",
            f"/v1/accounts/{account_id}/execution/positions/{position_id}/close",
            body=body,
            idempotency_key=idempotency_key or str(uuid.uuid4()),
        )
