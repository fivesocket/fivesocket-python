import http.client
import json
import time
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import urlsplit
from unittest.mock import patch

from fivesocket import mt5
from test_mt5 import BALANCE, POSITION, TICKET, http_server


ACCOUNT = "/v1/accounts/linked"
EXECUTION = f"{ACCOUNT}/execution"
COMMAND_ID = "7280b13c-40ee-4d86-b68d-5bb6e8f4cd3b"
COMMAND_PATH = f"{EXECUTION}/commands/{COMMAND_ID}"
RESULT = {
    "commandId": COMMAND_ID, "outcome": "accepted", "status": "filled",
    "retcode": 10009, "retcodeExternal": 12, "retcodeDescription": "Broker confirmed",
    "dealId": "123", "orderId": str(TICKET), "volume": "0.1",
    "price": "1.25", "bid": "1.24", "ask": "1.26",
}
UNKNOWN = RESULT | {"outcome": "commit_unknown", "status": "unknown", "retcode": None}
MARKET = {"action": mt5.TRADE_ACTION_DEAL, "type": mt5.ORDER_TYPE_BUY, "symbol": "EURUSD", "volume": 0.1}


class MT5OrderTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.responses = {}
        server = http_server(self.respond, capture_body=True)
        self.url, _ = server.__enter__()
        self.addCleanup(server.__exit__, None, None, None)
        self.addCleanup(mt5.shutdown)
        self.initialize()

    def initialize(self, **kwargs):
        self.assertTrue(mt5.initialize(
            api_key="fixture", account_id="linked", base_url=self.url, **kwargs,
        ), mt5.last_error())
        self.calls.clear()

    def respond(self, method, path, body, key):
        self.calls.append((method, path, body, key))
        if (method, path) in self.responses:
            response = self.responses[method, path]
            return response() if callable(response) else response
        if path == f"{ACCOUNT}/balance":
            return 200, BALANCE
        if path == f"{ACCOUNT}/positions":
            return 200, {"positions": [POSITION]}
        return 200, RESULT

    def assert_mutation(self, method, endpoint, expected_body):
        writes = [call for call in self.calls if call[0] != "GET"]
        self.assertEqual(len(writes), 1)
        actual_method, path, body, key = writes[0]
        self.assertEqual((actual_method, path), (method, EXECUTION + endpoint))
        self.assertRegex(key, r"^[a-f0-9]{32}$")
        if expected_body is not None and "clientOrderId" in expected_body:
            self.assertRegex(body["clientOrderId"], r"^[a-f0-9]{24}$")
            self.assertEqual(body["clientOrderId"], key[:24])
            expected_body = expected_body | {"clientOrderId": key[:24]}
        self.assertEqual(body, expected_body)
        return key

    def test_market_buy_result_fields_and_decimals(self):
        result = mt5.order_send(MARKET | {
            "magic": 2**64 - 1, "deviation": 0, "type_filling": mt5.ORDER_FILLING_IOC,
            "sl": Decimal("1.234567890123456789"), "tp": 1.4,
        })
        key = self.assert_mutation("POST", "/orders", {
            "clientOrderId": None, "symbol": "EURUSD", "side": "buy", "type": "market",
            "volume": "0.1", "magic": str(2**64 - 1), "deviationPoints": 0, "fillPolicy": "ioc",
            "stopLoss": "1.234567890123456789", "takeProfit": "1.4",
        })
        self.assertEqual(result[:-1], (10009, 123, TICKET, 0.1, 1.25, 1.24, 1.26, "Broker confirmed", 0, 12))
        self.assertEqual(result.request.action, mt5.TRADE_ACTION_DEAL)
        self.assertEqual(result.request.symbol, "EURUSD")
        self.assertEqual(result.command_id, COMMAND_ID)
        self.assertEqual(result.idempotency_key, key)
        self.assertEqual(mt5.last_error(), (mt5.RES_S_OK, "Success"))

    def test_market_sell_and_fresh_key_per_call(self):
        request = MARKET | {"type": mt5.ORDER_TYPE_SELL}
        first, second = mt5.order_send(request), mt5.order_send(request)
        self.assertEqual([call[2]["side"] for call in self.calls], ["sell", "sell"])
        self.assertNotEqual(first.idempotency_key, second.idempotency_key)
        self.assertNotEqual(self.calls[0][2]["clientOrderId"], self.calls[1][2]["clientOrderId"])

    def test_close_checks_side_and_symbol_then_sends_ticket_volume(self):
        result = mt5.order_send(MARKET | {"position": TICKET, "type": mt5.ORDER_TYPE_SELL, "volume": "0.010"})
        self.assertEqual(result.retcode, mt5.TRADE_RETCODE_DONE)
        self.assertEqual(self.calls[0], ("GET", f"{ACCOUNT}/positions", None, None))
        self.assert_mutation("POST", f"/positions/{TICKET}/close", {"clientOrderId": None, "volume": "0.010"})

    def test_close_wrong_side_makes_no_write(self):
        result = mt5.order_send(MARKET | {"position": TICKET})
        self.assertEqual(result.retcode, mt5.TRADE_RETCODE_INVALID_ORDER)
        self.assertEqual([call[0] for call in self.calls], ["GET"])

    def test_limit_stop_and_stop_limit_orders(self):
        for order_type, side, kind in (
            (mt5.ORDER_TYPE_BUY_LIMIT, "buy", "limit"), (mt5.ORDER_TYPE_SELL_LIMIT, "sell", "limit"),
            (mt5.ORDER_TYPE_BUY_STOP, "buy", "stop"), (mt5.ORDER_TYPE_SELL_STOP, "sell", "stop"),
            (mt5.ORDER_TYPE_BUY_STOP_LIMIT, "buy", "stop_limit"),
            (mt5.ORDER_TYPE_SELL_STOP_LIMIT, "sell", "stop_limit"),
        ):
            with self.subTest(order_type=order_type):
                self.calls.clear()
                self.responses["POST", EXECUTION + "/orders"] = (
                    200, RESULT | {"status": "placed", "retcode": 10008},
                )
                extra = {"stoplimit": 1.125} if kind == "stop_limit" else {}
                result = mt5.order_send(MARKET | extra | {
                    "action": mt5.TRADE_ACTION_PENDING, "type": order_type, "price": 1.2,
                    "volume": 1e-7, "sl": 0, "type_time": mt5.ORDER_TIME_DAY,
                })
                expected = {
                    "clientOrderId": None, "symbol": "EURUSD", "side": side, "type": kind,
                    "volume": "0.0000001", "price": "1.2", "timeInForce": "day",
                }
                if extra:
                    expected["stopLimitPrice"] = "1.125"
                self.assert_mutation("POST", "/orders", expected)
                self.assertEqual(result.retcode, mt5.TRADE_RETCODE_PLACED)

    def test_modify_position_stops(self):
        result = mt5.order_send({"action": mt5.TRADE_ACTION_SLTP, "position": TICKET, "sl": 0, "tp": 1.31})
        self.assertEqual(result.retcode, mt5.TRADE_RETCODE_DONE)
        self.assert_mutation("PATCH", f"/positions/{TICKET}", {"stopLoss": None, "takeProfit": "1.31"})

    def test_modify_pending_order(self):
        result = mt5.order_send({
            "action": mt5.TRADE_ACTION_MODIFY, "order": 31, "price": 1.1, "stoplimit": 1.01, "tp": 0,
            "type_time": mt5.ORDER_TIME_SPECIFIED,
            "expiration": datetime(2027, 1, 1, 2, tzinfo=timezone(timedelta(hours=2))),
        })
        self.assertEqual(result.retcode, mt5.TRADE_RETCODE_DONE)
        self.assert_mutation("PATCH", "/orders/31", {
            "price": "1.1", "stopLimitPrice": "1.01", "takeProfit": None,
            "timeInForce": "specified", "expiresAt": "2027-01-01T00:00:00Z",
        })

    def test_cancel_pending_order(self):
        result = mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": 31})
        self.assertEqual(result.retcode, mt5.TRADE_RETCODE_DONE)
        self.assert_mutation("DELETE", "/orders/31", None)

    def test_unmapped_requests_fail_locally(self):
        variants = (
            MARKET | {"action": mt5.TRADE_ACTION_CLOSE_BY, "position": 31, "position_by": 32},
            MARKET | {"action": mt5.TRADE_ACTION_PENDING},
            MARKET | {"price": 1.23},
            MARKET | {"volume": float("nan")},
            MARKET | {"comment": "strategy A"},
            MARKET | {"symbol": None},
            MARKET | {"unknown": 42},
            MARKET | {"type_filling": mt5.ORDER_FILLING_BOC},
            MARKET | {"type_time": mt5.ORDER_TIME_SPECIFIED},
            {"action": mt5.TRADE_ACTION_MODIFY, "order": 31},
            {"action": mt5.TRADE_ACTION_SLTP, "position": 31},
        )
        for request in variants:
            with self.subTest(request=request):
                result = mt5.order_send(request)
                self.assertEqual(mt5.last_error()[0], mt5.RES_E_INVALID_PARAMS)
                self.assertEqual(result.comment, mt5.last_error()[1])
                self.assertIsNone(result.idempotency_key)
        self.assertEqual(self.calls, [])

    @patch("fivesocket.mt5.time.sleep")
    def test_202_reconciles_using_command_get_only(self, sleep):
        self.responses["POST", EXECUTION + "/orders"] = (202, UNKNOWN)
        result = mt5.order_send(MARKET)
        self.assertEqual(result.retcode, mt5.TRADE_RETCODE_DONE)
        self.assertEqual(result.command_id, COMMAND_ID)
        self.assertEqual(self.calls[1:], [("GET", COMMAND_PATH, None, None)])
        self.assertEqual(sum(call[0] == "POST" for call in self.calls), 1)
        sleep.assert_called_once()

    @patch("fivesocket.mt5.time.sleep")
    def test_still_unknown_preserves_key_id_and_fill_evidence(self, sleep):
        self.responses["POST", EXECUTION + "/orders"] = (202, UNKNOWN)
        self.responses["GET", COMMAND_PATH] = (202, UNKNOWN)
        result = mt5.order_send(MARKET)
        self.assertEqual(result.retcode, mt5.TRADE_RETCODE_COMMIT_UNKNOWN)
        self.assertEqual(result.command_id, COMMAND_ID)
        self.assertEqual(result.idempotency_key, self.calls[0][3])
        self.assertEqual(result.deal, 123)
        self.assertEqual(len(self.calls), 5)
        self.assertEqual([call[0] for call in self.calls], ["POST", "GET", "GET", "GET", "GET"])
        self.assertEqual(mt5.last_error()[0], mt5.RES_E_INTERNAL_FAIL_TIMEOUT)

    @patch("fivesocket.mt5.time.sleep")
    def test_gateway_timeout_with_command_id_polls_and_stops_at_unresolved(self, sleep):
        self.responses["POST", EXECUTION + "/orders"] = (504, {"error": {
            "code": "commit_unknown", "message": "Timed out", "details": {"commandId": COMMAND_ID},
        }})
        self.responses["GET", COMMAND_PATH] = (200, UNKNOWN | {
            "outcome": "unresolved", "retcodeDescription": "Manual reconciliation required",
        })
        result = mt5.order_send(MARKET)
        self.assertEqual(result.retcode, mt5.TRADE_RETCODE_COMMIT_UNKNOWN)
        self.assertEqual(result.command_id, COMMAND_ID)
        self.assertIn("Manual reconciliation required", result.comment)
        self.assertEqual([call[0] for call in self.calls], ["POST", "GET"])

    def test_socket_timeout_without_command_id_preserves_key_without_retry(self):
        self.initialize(timeout=50)

        def delayed():
            time.sleep(0.2)
            return 202, UNKNOWN

        self.responses["POST", EXECUTION + "/orders"] = delayed
        result = mt5.order_send(MARKET)
        self.assertEqual(result.retcode, mt5.TRADE_RETCODE_COMMIT_UNKNOWN)
        self.assertIsNone(result.command_id)
        self.assertEqual(result.idempotency_key, self.calls[0][3])
        self.assertEqual([call[0] for call in self.calls], ["POST"])

    def test_api_refusals(self):
        for status, code, message, retcode in (
            (403, "insufficient_scope", "Missing trading:execute scope", mt5.TRADE_RETCODE_TRADE_DISABLED),
            (409, "execution_disabled", "Execution is not enabled for this account", mt5.TRADE_RETCODE_TRADE_DISABLED),
            (403, "read_only_credentials", "Investor password cannot trade", mt5.TRADE_RETCODE_TRADE_DISABLED),
            (403, "read_only_credentials", "Trading is not available on this account", mt5.TRADE_RETCODE_TRADE_DISABLED),
            (403, "execution_policy_violation", "Execution is not allowed for EURUSD", mt5.TRADE_RETCODE_TRADE_DISABLED),
            (403, "execution_policy_violation", "Volume exceeds the execution policy for EURUSD", mt5.TRADE_RETCODE_LIMIT_VOLUME),
            (403, "prop_rule_would_breach", "Order would exceed the daily loss rule", mt5.TRADE_RETCODE_REJECT),
        ):
            with self.subTest(code=code, message=message):
                self.calls.clear()
                self.responses["POST", EXECUTION + "/orders"] = (status, {"error": {"code": code, "message": message}})
                result = mt5.order_send(MARKET)
                self.assertEqual(result.retcode, retcode)
                self.assertEqual(result.comment, message)
                self.assertEqual(mt5.last_error()[1], message)
                self.assertEqual([call[0] for call in self.calls], ["POST"])

    def test_durable_policy_refusals_and_broker_retcode(self):
        for code, broker_retcode, message, retcode in (
            ("prop_rule_would_breach", None, "Add a stop loss", mt5.TRADE_RETCODE_REJECT),
            ("execution_policy_violation", None, "Volume exceeds the execution policy for EURUSD", mt5.TRADE_RETCODE_LIMIT_VOLUME),
            ("execution_policy_violation", None, "Close volume exceeds the open position volume", mt5.TRADE_RETCODE_INVALID_CLOSE_VOLUME),
            (None, 10016, "Broker rejected stops", mt5.TRADE_RETCODE_INVALID_STOPS),
            (None, 10009, "Order filled before the cancel took effect", mt5.TRADE_RETCODE_REJECT),
        ):
            with self.subTest(code=code, broker_retcode=broker_retcode, message=message):
                self.responses["POST", EXECUTION + "/orders"] = (200, RESULT | {
                    "outcome": "rejected", "retcode": broker_retcode,
                    "errorCode": code, "retcodeDescription": message,
                })
                result = mt5.order_send(MARKET)
                self.assertEqual((result.retcode, result.comment), (retcode, message))
                self.assertEqual(result.command_id, COMMAND_ID)
                self.assertEqual(mt5.last_error()[1], message)

    @patch("fivesocket.mt5.time.sleep")
    def test_injected_transport_for_reads_writes_and_polling(self, sleep):
        hook_calls = []
        host = urlsplit(self.url)

        def transport(method, path, body, idempotency_key):
            hook_calls.append((method, path, body, idempotency_key))
            headers = {}
            if idempotency_key is not None:
                headers["Idempotency-Key"] = idempotency_key
            connection = http.client.HTTPConnection(host.hostname, host.port, timeout=1)
            try:
                connection.request(method, path, None if body is None else json.dumps(body), headers)
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            finally:
                connection.close()

        self.assertTrue(mt5.initialize(account_id="linked", transport=transport))
        self.assertTrue(mt5.login(account_id="linked"))
        self.responses["POST", EXECUTION + "/orders"] = (202, UNKNOWN | {"retryAfterSeconds": 2})
        result = mt5.order_send(MARKET)
        self.assertEqual(result.retcode, mt5.TRADE_RETCODE_DONE)
        self.assertEqual(hook_calls, self.calls)
        self.assertEqual([call[0] for call in hook_calls], ["GET", "GET", "POST", "GET"])
        self.assertEqual(hook_calls[-1], ("GET", COMMAND_PATH, None, None))
        sleep.assert_called_once_with(2.0)

    def test_mutation_redirect_is_never_followed(self):
        self.responses["POST", EXECUTION + "/orders"] = (302, {})
        result = mt5.order_send(MARKET)
        self.assertEqual(result.retcode, mt5.TRADE_RETCODE_REJECT)
        self.assertEqual([call[0] for call in self.calls], ["POST"])


if __name__ == "__main__":
    unittest.main()
