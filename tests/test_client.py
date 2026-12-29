import io
import json
import unittest
from unittest.mock import patch
from fivesocket import FiveSocket, FiveSocketError


class FakeResponse:
    def __init__(self, payload: dict, status: int = 200):
        self.status = status
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class ClientTests(unittest.TestCase):
    def test_requires_api_key(self):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(ValueError):
                FiveSocket()

    def test_get_candles_builds_query_and_auth_header(self):
        client = FiveSocket(api_key="mt5_live_test")
        captured = {}

        def fake_urlopen(req, timeout=30.0):
            captured["url"] = req.full_url
            captured["auth"] = req.get_header("Authorization")
            return FakeResponse({"candles": [{"open": "1.1000"}]})

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = client.get_candles("acc_123", symbol="EURUSD", timeframe="M15", count=50)

        self.assertEqual(res["candles"][0]["open"], "1.1000")
        self.assertIn("symbol=EURUSD", captured["url"])
        self.assertIn("timeframe=M15", captured["url"])
        self.assertIn("count=50", captured["url"])
        self.assertEqual(captured["auth"], "Bearer mt5_live_test")

    def test_a_starting_account_is_an_error_not_data(self):
        client = FiveSocket(api_key="mt5_live_test")
        pending = {"error": {"code": "account_warming", "message": "The account is starting"}}
        with patch("urllib.request.urlopen", return_value=FakeResponse(pending, 202)):
            with self.assertRaises(FiveSocketError) as raised:
                client.get_balance("acc_123")
            self.assertEqual(raised.exception.status, 202)
            self.assertEqual(raised.exception.code, "account_warming")
            self.assertEqual(client.get_command("acc_123", "cmd_99"), pending)

    def test_submit_order_polls_commit_unknown(self):
        client = FiveSocket(api_key="mt5_live_test")
        calls = []

        def fake_urlopen(req, timeout=30.0):
            calls.append((req.get_method(), req.full_url, req.get_header("Idempotency-key")))
            if len(calls) == 1:
                return FakeResponse({"outcome": "commit_unknown", "commandId": "cmd_99"})
            return FakeResponse({"outcome": "filled", "commandId": "cmd_99"})

        with patch("urllib.request.urlopen", side_effect=fake_urlopen), patch("time.sleep"):
            res = client.submit_order("acc_123", symbol="EURUSD", side="buy", volume="0.10")

        self.assertEqual(res["outcome"], "filled")
        self.assertEqual(calls[0][0], "POST")
        self.assertTrue(calls[0][2])
        self.assertIn("/execution/commands/cmd_99", calls[1][1])

    def test_http_error_parses_code_and_message(self):
        import urllib.error

        client = FiveSocket(api_key="mt5_live_test")
        body = json.dumps({"error": {"code": "prop_limit_exceeded", "message": "Daily loss limit reached"}}).encode()
        err = urllib.error.HTTPError("https://api.fivesocket.com/v1/accounts", 409, "Conflict", {}, io.BytesIO(body))

        with patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(FiveSocketError) as ctx:
                client.list_accounts()

        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "prop_limit_exceeded")

    def test_symbols_execution_symbols_and_positions_preserve_commission(self):
        client = FiveSocket(api_key="mt5_live_test")
        seen = []
        commission = {
            "status": "available",
            "roundTripPerLot": {"amount": "7", "currency": "USD"},
            "currencyDigits": 2,
            "rules": [],
        }

        def fake_urlopen(req, timeout=30.0):
            seen.append(req.full_url)
            if "/execution/symbols" in req.full_url:
                return FakeResponse({"data": [{"symbol": "EURUSD", "commission": commission}], "missing": []})
            if "/symbols" in req.full_url:
                return FakeResponse({"data": [{"symbol": "EURUSD", "commission": commission}], "missing": []})
            return FakeResponse({"positions": [{"id": "101", "symbol": "EURUSD", "commission": "-0.04"}]})

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            symbols = client.list_symbols("acc_123", symbols=["EURUSD", "XAUUSD"])
            exec_symbols = client.list_execution_symbols("acc_123", symbols=["EURUSD"])
            positions = client.list_positions("acc_123")

        self.assertEqual(symbols["data"][0]["commission"], commission)
        self.assertEqual(exec_symbols["data"][0]["commission"], commission)
        self.assertEqual(positions["positions"][0]["commission"], "-0.04")
        self.assertIn("symbols=EURUSD%2CXAUUSD", seen[0])
        self.assertIn("/v1/accounts/acc_123/execution/symbols?symbols=EURUSD", seen[1])

    def test_list_symbols_calls_symbol_list_endpoint(self):
        client = FiveSocket(api_key="mt5_live_test")
        urls = []

        def fake_urlopen(req, timeout=30.0):
            urls.append(req.full_url)
            return FakeResponse({"data": [{"symbol": "XAUUSDm"}], "total": 1, "nextCursor": None})

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = client.list_symbols("acc_123", search="gold", limit=10, cursor="c1")
            client.get_symbols("acc_123", ["EURUSD", "XAUUSDm"])
            client.list_symbols("acc_123", ["EURUSD", "XAUUSDm"])
            client.list_symbols("acc_123", symbols=["EURUSD", "XAUUSDm"])

        self.assertEqual(res["total"], 1)
        self.assertIn("/v1/accounts/acc_123/symbols/list?", urls[0])
        self.assertIn("search=gold", urls[0])
        self.assertIn("limit=10", urls[0])
        self.assertIn("cursor=c1", urls[0])
        self.assertIn("/v1/accounts/acc_123/symbols?symbols=EURUSD%2CXAUUSDm", urls[1])
        self.assertIn("/v1/accounts/acc_123/symbols?symbols=EURUSD%2CXAUUSDm", urls[2])
        self.assertIn("/v1/accounts/acc_123/symbols?symbols=EURUSD%2CXAUUSDm", urls[3])


if __name__ == "__main__":
    unittest.main()
