import json
import os
import threading
import time
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from fivesocket import mt5

try:
    import numpy as np
except ImportError:
    np = None


EPOCH = 1735689600
TICKET = 2**63 + 123
AT = "2025-01-01T00:00:00.123Z"
END = EPOCH + 86400
BALANCE = {
    "login": "123456", "server": "Example-Demo", "balance": "101.25", "credit": "0",
    "profit": "-1.25", "equity": "100", "margin": "3", "marginFree": "97",
    "leverage": "100", "name": "Example", "currency": "USD", "company": "Example",
}
CAPABILITIES = {
    "tradeAllowed": False, "tradeExpert": True, "tradeMode": 0, "marginMode": 2,
    "fifoClose": False, "limitOrders": 200,
}
COMMISSION = {
    "status": "available",
    "roundTripPerLot": {"amount": "7", "currency": "USD"},
    "currencyDigits": 2,
    "rules": [{
        "charged": "instant",
        "entry": "in_out",
        "direction": "both",
        "appliesTo": "all",
        "rangeBy": "volume",
        "tiers": [{
            "mode": "money",
            "currency": "USD",
            "per": "volume",
            "value": "3.5",
            "min": "0",
            "max": "0",
            "from": "0",
            "to": "1000",
        }],
    }],
}
SYMBOL = {
    "symbol": "EURUSD", "digits": 5, "point": "0.00001", "contractSize": "100000",
    "tickValue": "1", "tickSize": "0.00001", "currencyBase": "EUR",
    "currencyProfit": "USD", "currencyMargin": "EUR", "commission": COMMISSION,
}
EXEC_SYMBOL = SYMBOL | {
    "bid": "1.11", "ask": "1.12", "spreadPoints": 1000, "volumeStep": "0.01",
    "tradeMode": 4, "fillingMode": 3, "orderMode": 127, "tickObservedAt": AT,
    "tradeCalcMode": 0, "swapMode": 0, "swapLong": "-0.1", "swapShort": "0",
    "tripleRolloverDay": 3, "marginInitial": {"status": "unavailable", "reason": "not_reported"},
    "tickValueLoss": "1.01",
}
POSITION = {
    "id": str(TICKET), "identifier": "31", "symbol": "EURUSD", "side": "buy", "volume": "0.01",
    "openPrice": "1.1", "currentPrice": "1.11", "profit": "10", "openedAt": AT,
    "stopLoss": "1.0", "swap": "0", "magic": "18446744073709551615",
}
ORDER = {
    "id": "41", "positionId": "31", "symbol": "EURUSD", "rawType": 6, "rawState": 4,
    "rawReason": 3, "volumeInitial": "0.01", "volumeCurrent": "0", "priceOpen": "1.20",
    "stopLimitPrice": "1.19", "setupAt": AT, "doneAt": AT, "magic": "42", "comment": "x",
}
DEAL = {
    "id": "51", "orderId": "41", "positionId": "31", "symbol": "EURUSD", "rawType": 99,
    "rawEntry": 2, "rawReason": 3, "volume": "0.01", "price": "1.1", "profit": "0",
    "commission": "-1", "swap": "0", "fee": "-0.2", "magic": "42", "time": AT,
}
BARS = [
    {
        "openTime": f"2025-01-01T0{hour}:00:00.000Z", "serverClockOffsetSeconds": offset,
        "open": "1.11", "high": "1.13", "low": "1.10", "close": "1.12",
        "tickVolume": "23", "spread": 2, "realVolume": "0",
    }
    for hour, offset in enumerate((3600, 3600, 7200, 7200))
]


def linked(account, login="••3456", server="Example-Demo", status="active"):
    return {"id": account, "login": login, "server": server, "status": status, "readOnly": True}


@contextmanager
def http_server(respond, *, capture_body=False):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def handle_request(self):
            path = urlsplit(self.path)
            requests.append((self.command, path.path, parse_qs(path.query), self.headers.get("Authorization")))
            if capture_body:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else None
                status, body = respond(self.command, path.path, body, self.headers.get("Idempotency-Key"))
            else:
                status, body = respond(path.path, parse_qs(path.query))
            self.send_response(status)
            if status == 302:
                self.send_header("Location", "/redirect-target")
            self.end_headers()
            try:
                self.wfile.write(json.dumps(body).encode())
            except (BrokenPipeError, ConnectionResetError):
                pass

        do_GET = handle_request
        do_POST = handle_request
        do_PATCH = handle_request
        do_DELETE = handle_request

    class Server(ThreadingHTTPServer):
        daemon_threads = False
        block_on_close = True

    with Server(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()


class MT5Tests(unittest.TestCase):
    def setUp(self):
        self.accounts = [linked("demo")]
        self.responses = {}
        self.environment = patch.dict(os.environ, {"FIVESOCKET_KEY": "test-key"}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.addCleanup(mt5.shutdown)
        server = http_server(self.respond)
        self.url, self.requests = server.__enter__()
        self.addCleanup(server.__exit__, None, None, None)

    def respond(self, path, query):
        if path in self.responses:
            response = self.responses[path]
            return response(query) if callable(response) else response
        if path == "/v1/accounts":
            return 200, {"data": self.accounts}
        endpoint = path.split("/", 4)[-1]
        if endpoint == "balance":
            return 200, BALANCE
        if endpoint == "execution/capabilities":
            return 200, CAPABILITIES
        if endpoint == "positions":
            other = POSITION | {"id": "32", "symbol": "XAUUSD", "side": "sell"}
            return 200, {"positions": [POSITION | {"commission": "-0.04"}, other], "serverClockOffsetSeconds": 7200}
        if endpoint == "execution/orders":
            return 200, {"data": [ORDER | {"rawState": 1, "doneAt": None}], "serverClockOffsetSeconds": None}
        if endpoint == "execution/orders/41":
            return 200, {"source": "history", "order": ORDER, "deals": [DEAL], "serverClockOffsetSeconds": 7200}
        if endpoint.startswith("execution/orders/"):
            return 404, {"error": {"code": "order_not_found"}}
        if endpoint == "orders":
            return 200, {"data": [ORDER], "nextCursor": None, "serverClockOffsetSeconds": 7200}
        if endpoint == "deals":
            if query.get("cursor") == ["step"]:
                return 200, {"data": [DEAL | {"id": "52", "symbol": "XAUUSD"}], "nextCursor": None}
            return 200, {"data": [DEAL], "nextCursor": "step", "serverClockOffsetSeconds": 7200}
        if endpoint in ("symbols", "execution/symbols"):
            data = [EXEC_SYMBOL if endpoint.startswith("execution/") else SYMBOL]
            if "EURUSD" not in query.get("symbols", [""])[0].split(","):
                data = []
            return 200, {"data": data, "missing": [], "serverClockOffsetSeconds": 7200}
        if endpoint == "candles":
            return self.candles(query)
        return 404, {"error": {"code": "invalid_request"}}

    @staticmethod
    def candles(query):
        if "count" in query:
            return 200, {"data": BARS[-int(query["count"][0]):], "nextTo": None, "serverClockOffsetSeconds": 7200}
        start = query["from"][0]
        end = query["to"][0]
        bars = [bar for bar in BARS if start <= bar["openTime"] < end]
        return 200, {
            "data": bars[-2:], "nextTo": bars[-2]["openTime"] if len(bars) > 2 else None,
            "serverClockOffsetSeconds": 7200,
        }

    def initialize(self, *args, **kwargs):
        self.assertTrue(mt5.initialize(*args, base_url=self.url, **kwargs), mt5.last_error())

    def test_initialization_and_shutdown(self):
        self.assertIsNone(mt5.account_info())
        self.assertEqual(mt5.last_error()[0], mt5.RES_E_INTERNAL_FAIL_INIT)
        self.initialize()
        self.assertEqual([entry[1] for entry in self.requests], ["/v1/accounts", "/v1/accounts/demo/balance"])
        self.assertEqual({entry[3] for entry in self.requests}, {"Bearer test-key"})
        self.assertEqual(mt5.last_error(), (mt5.RES_S_OK, "Success"))
        self.assertIsNone(mt5.shutdown())
        self.assertIsNone(mt5.positions_total())
        with patch.dict(os.environ, {"FIVESOCKET_ACCOUNT_ID": "linked"}):
            self.initialize()
        self.assertEqual(self.requests[-1][1], "/v1/accounts/linked/balance")

    def test_account_selection_checks_full_login_and_ambiguity(self):
        self.accounts = [linked("one"), linked("two"), linked("disabled", status="disabled")]
        self.responses["/v1/accounts/two/balance"] = (200, BALANCE | {"login": "623456"})
        self.initialize(None, 123456, server="example-demo")
        self.assertTrue(mt5.login(623456))
        self.assertEqual(self.requests[-1][1], "/v1/accounts/two/balance")
        self.assertEqual(mt5.account_info().login, 623456)
        self.responses["/v1/accounts/two/balance"] = (200, BALANCE)
        self.assertFalse(mt5.login(login=123456))
        self.assertIn("Multiple accounts", mt5.last_error()[1])
        self.assertTrue(mt5.login(login=123456, account_id="one"))
        self.assertFalse(mt5.initialize(base_url=self.url, login=623456))
        self.assertEqual(mt5.last_error()[0], mt5.RES_E_NOT_FOUND)

    def test_password_or_terminal_path_fails_without_network(self):
        for function, args, kwargs in (
            (mt5.initialize, ("terminal.exe",), {}),
            (mt5.initialize, (), {"portable": True}),
            (mt5.initialize, (), {"password": "do-not-send"}),
            (mt5.login, (123456, "do-not-send", "Example-Demo"), {}),
        ):
            with self.assertRaisesRegex(mt5.UnsupportedFunctionError, function.__name__):
                function(*args, **kwargs)
        self.assertEqual(self.requests, [])
        self.assertNotIn("do-not-send", str(mt5.last_error()))

    def test_account_info_with_and_without_execution_scope(self):
        self.initialize()
        account = mt5.account_info()
        self.assertEqual(account._asdict()["balance"], 101.25)
        self.assertIs(account.trade_allowed, False)
        self.assertEqual(account.margin_mode, 2)
        self.assertIsNone(account.margin_level)
        self.responses["/v1/accounts/demo/execution/capabilities"] = (403, {"error": {"code": "insufficient_scope"}})
        self.assertIsNone(mt5.account_info().trade_allowed)
        self.assertEqual(mt5.last_error()[0], mt5.RES_S_OK)

    def test_symbols_and_partial_quote(self):
        self.initialize()
        self.responses["/v1/accounts/demo/symbols/list"] = lambda query: (
            (200, {"data": [{"symbol": "XAUUSDm", "description": "Gold", "path": "Metals\\XAUUSDm", "tradable": True, "tradeMode": 4}], "total": 2, "nextCursor": None})
            if query.get("cursor") == ["c1"]
            else (200, {"data": [{"symbol": "EURUSD", "description": "Euro", "path": "Forex\\EURUSD", "tradable": True, "tradeMode": 4}], "total": 2, "nextCursor": "c1"})
        )
        self.assertEqual(mt5.symbols_total(), 2)
        self.assertEqual([s.name for s in mt5.symbols_get()], ["EURUSD", "XAUUSDm"])
        self.assertEqual([s.name for s in mt5.symbols_get("*XAU*")], ["XAUUSDm"])
        self.assertEqual(mt5.symbols_get("EURUSD,MISSING")[0].name, "EURUSD")
        result = mt5.symbol_info(symbol="EURUSD")
        self.assertEqual(result._asdict()["bid"], 1.11)
        self.assertEqual(result.trade_calc_mode, 0)
        self.assertIsNone(result.margin_initial)
        self.assertEqual(result.trade_tick_value_loss, 1.01)
        self.assertEqual(result.commission, COMMISSION)
        self.assertEqual(mt5.symbol_info_commissions("EURUSD"), COMMISSION)
        self.assertIsNone(mt5.symbol_info_commissions("MISSING"))
        self.assertEqual(mt5.last_error()[0], mt5.RES_E_NOT_FOUND)
        self.assertIsNone(result.select)
        tick = mt5.symbol_info_tick("EURUSD")
        self.assertEqual(tick._asdict(), {
            "time": EPOCH + 7200, "time_msc": (EPOCH + 7200) * 1000 + 123,
            "bid": 1.11, "ask": 1.12, "last": None, "volume": None, "flags": None, "volume_real": None,
        })
        self.assertIsNone(mt5.symbol_info("MISSING"))
        self.assertEqual(mt5.last_error()[0], mt5.RES_E_NOT_FOUND)
        self.responses["/v1/accounts/demo/execution/symbols"] = (403, {"error": {"code": "insufficient_scope"}})
        self.assertIsNone(mt5.symbol_info("EURUSD").bid)
        self.assertIsNone(mt5.symbol_info_tick("EURUSD"))
        self.assertEqual(mt5.last_error()[0], mt5.RES_E_AUTH_FAILED)

    def test_positions_and_working_orders(self):
        self.initialize()
        self.assertEqual(mt5.positions_total(), 2)
        position = mt5.positions_get(ticket=TICKET)[0]
        self.assertEqual(position.identifier, 31)
        self.assertEqual(position.magic, 2**64 - 1)
        self.assertEqual(position.time_msc, EPOCH * 1000 + 123)
        self.assertEqual(position.commission, -0.04)
        other_position = mt5.positions_get(ticket=32)[0]
        self.assertIsNone(other_position.commission)
        self.assertIsNone(position.time_update)
        self.assertEqual(mt5.positions_get("EURUSD", ticket=999), (position,))
        self.assertEqual(mt5.positions_get(group="*,!*USD,EUR*"), (position,))
        self.assertEqual(mt5.positions_get(group="?URUSD"), ())
        self.assertEqual(mt5.positions_get(ticket=1234), ())
        self.assertEqual(mt5.orders_total(), 1)
        order = mt5.orders_get(group="EUR*", ticket=41)[0]
        self.assertEqual(order._asdict()["price_stoplimit"], 1.19)
        self.assertIsNone(order.time_done)
        self.assertIsNone(order.type_filling)
        self.assertEqual(mt5.orders_get(symbol="XAUUSD"), ())

    def test_history_ranges_pagination_and_ticket(self):
        self.initialize()
        self.assertEqual(mt5.history_deals_total(EPOCH, END), 2)
        self.assertEqual(self.requests[-1][2], {"cursor": ["step"], "limit": ["1000"]})
        deal, = mt5.history_deals_get(date_from=EPOCH, date_to=END, group="EUR*")
        self.assertEqual((deal.type, deal.entry, deal.reason), (99, 2, 3))
        self.assertEqual(deal.time_msc, EPOCH * 1000 + 123)
        self.assertEqual(mt5.history_deals_get(ticket=41), (deal,))
        self.assertEqual(mt5.history_deals_get(EPOCH, END, position=31, group="EUR*"), (deal,))
        self.assertEqual(mt5.history_orders_total(EPOCH, END), 1)
        order, = mt5.history_orders_get(EPOCH, END, "EUR*")
        self.assertEqual(mt5.history_orders_get(ticket=41), (order,))
        self.assertEqual(mt5.history_orders_get(EPOCH, END, position=31), (order,))
        self.assertEqual(mt5.history_orders_get(ticket=999), ())
        self.assertEqual(mt5.history_orders_get(EPOCH, EPOCH), ())

    def test_history_windows_and_failed_page(self):
        self.initialize()
        self.assertEqual(mt5.history_deals_total(EPOCH, EPOCH + 90 * 86400), 2)
        queries = [entry[2] for entry in self.requests if entry[1].endswith("/deals") and "from" in entry[2]]
        self.assertEqual(len(queries), 2)
        self.assertEqual(queries[0]["to"], queries[1]["from"])
        self.responses["/v1/accounts/demo/deals"] = lambda query: (
            (410, {"error": {"code": "cursor_expired"}}) if "cursor" in query else
            (200, {"data": [DEAL], "nextCursor": "step"})
        )
        self.assertIsNone(mt5.history_deals_get(EPOCH, END))
        self.assertIn("cursor_expired", mt5.last_error()[1])

    @unittest.skipIf(np is None, "requires NumPy")
    def test_rates_dtype_order_count_and_per_bar_offsets(self):
        self.initialize()
        by_pos = mt5.copy_rates_from_pos(symbol="EURUSD", timeframe=mt5.TIMEFRAME_H1, start_pos=1, count=3)
        self.assertEqual(by_pos["time"].tolist(), [EPOCH + 7200, EPOCH + 14400, EPOCH + 18000])
        self.assertEqual(by_pos.dtype.descr, [
            ("time", "<i8"), ("open", "<f8"), ("high", "<f8"), ("low", "<f8"), ("close", "<f8"),
            ("tick_volume", "<u8"), ("spread", "<i4"), ("real_volume", "<u8"),
        ])
        self.assertEqual(by_pos["real_volume"].tolist(), [0, 0, 0])
        np.testing.assert_array_equal(mt5.copy_rates_from_pos("EURUSD", mt5.TIMEFRAME_H1, 0, 4), by_pos)
        np.testing.assert_array_equal(mt5.copy_rates_from_pos("EURUSD", mt5.TIMEFRAME_H1, 2, 2), by_pos[:2])
        self.assertEqual(mt5.copy_rates_from_pos("EURUSD", mt5.TIMEFRAME_H1, 0, 1).size, 0)
        date_from = datetime.fromtimestamp(EPOCH + 7200, timezone.utc)
        date_to = datetime.fromtimestamp(EPOCH + 18000, timezone.utc)
        np.testing.assert_array_equal(mt5.copy_rates_range("EURUSD", mt5.TIMEFRAME_H1, date_from, date_to), by_pos)
        np.testing.assert_array_equal(mt5.copy_rates_from("EURUSD", mt5.TIMEFRAME_H1, EPOCH + 14400, 2), by_pos[:2])
        with self.assertRaisesRegex(mt5.UnsupportedFunctionError, "1,000"):
            mt5.copy_rates_from_pos("EURUSD", mt5.TIMEFRAME_H1, 1, 1001)

    @unittest.skipIf(np is None, "requires NumPy")
    def test_copy_from_clamps_to_available_history_once(self):
        self.initialize()

        def candles(query):
            if query["from"][0] < BARS[0]["openTime"]:
                return 422, {"error": {"code": "insufficient_history", "details": {"earliestAvailable": BARS[0]["openTime"]}}}
            return self.candles(query)

        self.responses["/v1/accounts/demo/candles"] = candles
        result = mt5.copy_rates_from("EURUSD", mt5.TIMEFRAME_H1, EPOCH + 18000, 10)
        self.assertEqual(result["time"].tolist(), [EPOCH + 3600, EPOCH + 7200, EPOCH + 14400, EPOCH + 18000])

    def test_missing_numpy_and_unsupported_timeframe(self):
        self.initialize()
        with patch.dict("sys.modules", {"numpy": None}):
            with self.assertRaisesRegex(mt5.UnsupportedFunctionError, r"copy_rates_from.*fivesocket\[numpy\]"):
                mt5.copy_rates_from("EURUSD", mt5.TIMEFRAME_H1, EPOCH, 5)
        with self.assertRaisesRegex(mt5.UnsupportedFunctionError, "copy_rates_range"):
            mt5.copy_rates_range("EURUSD", mt5.TIMEFRAME_W1, EPOCH, END)

    def test_api_errors_redirect_timeout_and_secret_redaction(self):
        self.initialize(timeout=100)
        endpoint = "/v1/accounts/demo/positions"
        self.responses[endpoint] = (401, {"error": {"code": "invalid_api_key", "message": "test-key"}})
        self.assertIsNone(mt5.positions_get())
        self.assertEqual(mt5.last_error(), (mt5.RES_E_AUTH_FAILED, "positions_get: invalid_api_key"))
        self.responses[endpoint] = (202, {"error": {"code": "account_warming"}})
        self.assertIsNone(mt5.positions_total())
        self.assertIn("account_warming", mt5.last_error()[1])
        self.responses[endpoint] = (302, {})
        self.assertIsNone(mt5.positions_total())
        self.assertEqual(self.requests[-1][1], endpoint)

        def delayed(query):
            time.sleep(0.2)
            return 200, {"positions": []}

        self.responses[endpoint] = delayed
        self.assertIsNone(mt5.positions_get())
        self.assertEqual(mt5.last_error()[0], mt5.RES_E_INTERNAL_FAIL_TIMEOUT)

    def test_unsupported_calls_make_no_request(self):
        self.initialize()
        self.requests.clear()
        for function, args, kwargs in (
            (mt5.order_check, ({},), {}),
            (mt5.order_calc_margin, (0, "EURUSD", 1, 1), {}),
            (mt5.order_calc_profit, (0, "EURUSD", 1, 1, 2), {}),
            (mt5.terminal_info, (), {}),
            (mt5.version, (), {}),
            (mt5.symbol_select, ("EURUSD", True), {}),
            (mt5.copy_ticks_from, ("EURUSD", EPOCH, 1, mt5.COPY_TICKS_ALL), {}),
            (mt5.copy_ticks_range, ("EURUSD", EPOCH, END, mt5.COPY_TICKS_ALL), {}),
            (mt5.market_book_add, ("EURUSD",), {}),
            (mt5.market_book_get, ("EURUSD",), {}),
            (mt5.market_book_release, ("EURUSD",), {}),
            (mt5.history_deals_get, (), {"position": 31}),
            (mt5.history_orders_get, (), {"position": 31}),
        ):
            with self.assertRaisesRegex(mt5.UnsupportedFunctionError, function.__name__):
                function(*args, **kwargs)
        self.assertEqual(mt5.last_error()[0], mt5.RES_E_UNSUPPORTED)
        self.assertEqual(self.requests, [])


if __name__ == "__main__":
    unittest.main()
