import unittest

import fivesocket.mt5 as mt5


class Transport:
    def __init__(self, write):
        self.write = write
        self.writes = []
        self.orders = [{"id": "31", "symbol": "EURUSD"}]

    def __call__(self, method, path, body, key):
        if method == "GET":
            if path.endswith("/execution/orders"):
                return 200, {"data": self.orders}
            if path.endswith("/balance"):
                return 200, {"accountId": "acc", "login": "1", "server": "S", "balance": "1", "equity": "1", "currency": "USD"}
            return 404, {"error": {"code": "invalid_request", "message": "missing"}}
        self.writes.append((method, path, body, key))
        return self.write(method, path, body, key)


def connect(write):
    transport = Transport(write)
    assert mt5.initialize(account_id="acc", transport=transport), mt5.last_error()
    return transport


class OrderSafetyTests(unittest.TestCase):
    def tearDown(self):
        mt5.shutdown()

    def buy(self, **extra):
        return mt5.order_send({"action": mt5.TRADE_ACTION_DEAL, "type": mt5.ORDER_TYPE_BUY, "symbol": "EURUSD", "volume": 0.1, **extra})

    def test_proxy_timeout_is_unknown_and_sent_once(self):
        transport = connect(lambda *a: (524, None))
        result = self.buy()
        self.assertEqual(result.retcode, mt5.TRADE_RETCODE_COMMIT_UNKNOWN)
        self.assertEqual(len(transport.writes), 1)
        self.assertEqual(result.idempotency_key, transport.writes[0][3])

    def test_transport_exception_is_unknown(self):
        def boom(*a):
            raise RuntimeError("lost")
        transport = connect(boom)
        result = self.buy()
        self.assertEqual(result.retcode, mt5.TRADE_RETCODE_COMMIT_UNKNOWN)
        self.assertEqual(len(transport.writes), 1)

    def test_remove_with_wrong_symbol_sends_nothing(self):
        transport = connect(lambda *a: (200, {"outcome": "accepted"}))
        result = mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": 31, "symbol": "GBPUSD"})
        self.assertEqual(result.retcode, mt5.TRADE_RETCODE_INVALID)
        self.assertEqual(transport.writes, [])
        result = mt5.order_send({"action": mt5.TRADE_ACTION_MODIFY, "order": 31, "symbol": "GBPUSD", "price": 1.1})
        self.assertEqual(transport.writes, [])
        mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": 31, "symbol": "EURUSD"})
        self.assertEqual(len(transport.writes), 1)

    def test_expired_pending_order_is_not_reported_filled(self):
        connect(lambda *a: (200, {"outcome": "accepted", "status": "expired", "orderId": "31", "volume": "0.1"}))
        result = mt5.order_send({"action": mt5.TRADE_ACTION_PENDING, "type": mt5.ORDER_TYPE_BUY_LIMIT, "symbol": "EURUSD", "volume": 0.1, "price": 1.05})
        self.assertEqual(result.retcode, mt5.TRADE_RETCODE_CANCEL)
        self.assertEqual(result.volume, 0)

    def test_float_volume_is_rounded_and_exact_values_kept(self):
        transport = connect(lambda *a: (200, {"outcome": "accepted"}))
        self.buy(volume=0.1 + 0.2)
        self.buy(volume=1e-05)
        self.buy(volume="0.30000000000000004")
        self.assertEqual([w[2]["volume"] for w in transport.writes], ["0.3", "0.00001", "0.30000000000000004"])


if __name__ == "__main__":
    unittest.main()
