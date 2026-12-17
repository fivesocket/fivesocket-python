"""Run explicitly with an existing FiveSocket read key. Prints record shapes only."""

import argparse
import time
from datetime import datetime, timedelta, timezone

from fivesocket import mt5


def shape(value):
    if hasattr(value, "_fields"):
        return f"{type(value).__name__} fields={','.join(value._fields)}"
    if hasattr(value, "dtype"):
        return f"array rows={len(value)} fields={','.join(value.dtype.names)}"
    if isinstance(value, tuple):
        return f"tuple rows={len(value)}" + (f" {shape(value[0])}" if value else "")
    return type(value).__name__


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", default="EURUSD", help="Exact symbol enabled by the broker")
    parser.add_argument("--history-days", type=int, default=30)
    options = parser.parse_args()
    if not 1 <= options.history_days <= 90:
        parser.error("--history-days must be in 1..90")
    failed = False

    def check(function, *args, **kwargs):
        nonlocal failed
        try:
            result = function(*args, **kwargs)
            if result is None and mt5.last_error()[0] != mt5.RES_S_OK:
                if mt5.last_error()[1].endswith("rate_limit_exceeded"):
                    time.sleep(61)
                    result = function(*args, **kwargs)
        except mt5.UnsupportedFunctionError:
            print(f"{function.__name__} unsupported ({mt5.last_error()[0]})")
            return None
        code, message = mt5.last_error()
        if result is False or code != mt5.RES_S_OK:
            print(f"{function.__name__} failed ({code}, {message})")
            if not (code == mt5.RES_E_AUTH_FAILED and function in {
                mt5.symbol_info_tick, mt5.orders_get, mt5.orders_total, mt5.history_orders_get,
            }):
                failed = True
            return None
        print(f"{function.__name__} {shape(result)}")
        return result

    if not check(mt5.initialize):
        return 1
    try:
        account = check(mt5.account_info)
        if account and account.login is not None:
            check(mt5.login, account.login, server=account.server)
        check(mt5.symbols_get, options.symbol)
        check(mt5.symbol_info, options.symbol)
        check(mt5.symbol_info_tick, options.symbol)
        check(mt5.positions_total)
        positions = check(mt5.positions_get)
        check(mt5.orders_total)
        check(mt5.orders_get)
        now = datetime.now(timezone.utc)
        start = now - timedelta(days=options.history_days)
        deals = check(mt5.history_deals_get, start, now)
        check(mt5.history_deals_total, start, now)
        orders = check(mt5.history_orders_get, start, now)
        check(mt5.history_orders_total, start, now)
        if positions:
            check(mt5.positions_get, ticket=positions[0].ticket)
        if orders:
            check(mt5.history_orders_get, ticket=orders[0].ticket)
        if deals and deals[0].position_id:
            check(mt5.history_deals_get, start, now, position=deals[0].position_id)
        rates = check(mt5.copy_rates_from_pos, options.symbol, mt5.TIMEFRAME_H1, 1, 4)
        if rates is not None and len(rates):
            first, last = int(rates["time"][0]), int(rates["time"][-1])
        else:
            last = int(now.timestamp())
            first = last - 7 * 86400
        check(mt5.copy_rates_from, options.symbol, mt5.TIMEFRAME_H1, last, 4)
        check(mt5.copy_rates_range, options.symbol, mt5.TIMEFRAME_H1, first, last)
        print(f"last_error {shape(mt5.last_error())}")
    finally:
        check(mt5.shutdown)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
