"""Use linked MetaTrader 5 accounts over HTTPS using familiar Python call shapes."""

from __future__ import annotations

import math
import os
import re
import time
from collections import namedtuple
from contextvars import ContextVar
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import wraps
from http.client import HTTPException
from numbers import Real
from operator import index
from urllib.error import URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener
from uuid import uuid4

from . import __version__
from ._mt5_constants import *
from .client import FiveSocket, FiveSocketError


class UnsupportedFunctionError(NotImplementedError):
    """The REST API or this release cannot provide the requested MT5 operation."""


class _Failure(Exception):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _MT5Client(FiveSocket):
    def __init__(self, api_key, base_url, timeout, transport):
        self.transport = transport
        if transport is None:
            super().__init__(api_key, base_url, timeout)
        else:
            self.api_key = api_key
            self.base_url = base_url.rstrip("/")
            self.timeout = timeout

    def _open(self, request):
        return _opener.open(request, timeout=self.timeout)

    def exchange(self, method, path, body=None, idempotency_key=None):
        if self.transport is not None:
            status, payload = self.transport(method, path, body, idempotency_key)
            retry_after = _object(payload).get("retryAfterSeconds")
            return status, payload, retry_after
        return self._request(method, path, body=body, idempotency_key=idempotency_key, with_status=True)


_opener = build_opener(_NoRedirect())
_connection: tuple[_MT5Client, str] | None = None
_error = ContextVar("mt5_last_error", default=(RES_S_OK, "Success"))
__author__ = "FiveSocket"


def last_error():
    return _error.get()


def _unsupported(function, reason):
    message = f"{function}: {reason}"
    _error.set((RES_E_UNSUPPORTED, message))
    raise UnsupportedFunctionError(message)


_http_errors = {
    "account_not_found": RES_E_NOT_FOUND,
    "order_not_found": RES_E_NOT_FOUND,
    "symbol_not_found": RES_E_NOT_FOUND,
    "invalid_request": RES_E_INVALID_PARAMS,
    "invalid_api_key": RES_E_AUTH_FAILED,
    "insufficient_scope": RES_E_AUTH_FAILED,
    "execution_disabled": RES_E_AUTO_TRADING_DISABLED,
    "read_only_credentials": RES_E_AUTO_TRADING_DISABLED,
    "request_timeout": RES_E_INTERNAL_FAIL_TIMEOUT,
    "insufficient_history": RES_E_NOT_FOUND,
    "account_warming": RES_E_INTERNAL_FAIL_CONNECT,
    "rate_limit_exceeded": RES_E_FAIL,
    "cursor_expired": RES_E_FAIL,
    "history_unsettled": RES_E_FAIL,
    "history_offset_unavailable": RES_E_FAIL,
    "candle_history_unavailable": RES_E_FAIL,
}


def _api_call(failure=None):
    def decorate(function):
        @wraps(function)
        def call(*args, **kwargs):
            try:
                result = function(*args, **kwargs)
            except _Failure as exc:
                _error.set(exc.args)
            except FiveSocketError as exc:
                error_code = exc.code if isinstance(exc.code, str) else None
                code = _http_errors.get(error_code, RES_E_FAIL)
                detail = error_code if error_code in _http_errors else f"HTTP {exc.status}"
                _error.set((code, f"{function.__name__}: {detail}"))
            except (TimeoutError, URLError) as exc:
                reason = exc.reason if isinstance(exc, URLError) else exc
                if isinstance(reason, TimeoutError):
                    _error.set((RES_E_INTERNAL_FAIL_TIMEOUT, f"{function.__name__}: request timed out"))
                else:
                    _error.set((RES_E_INTERNAL_FAIL_CONNECT, f"{function.__name__}: connection failed"))
            except (HTTPException, OSError):
                _error.set((RES_E_INTERNAL_FAIL_RECEIVE, f"{function.__name__}: response interrupted"))
            except (ValueError, KeyError, TypeError, OverflowError, AttributeError):
                _error.set((RES_E_FAIL, f"{function.__name__}: invalid arguments or unexpected response"))
            else:
                _error.set((RES_S_OK, "Success"))
                return result
            return failure
        return call
    return decorate


def _invalid(message):
    raise _Failure(RES_E_INVALID_PARAMS, message)


def _require_connection():
    if _connection is None:
        raise _Failure(RES_E_INTERNAL_FAIL_INIT, "Call initialize() first.")
    return _connection


def _object(value):
    return value if isinstance(value, dict) else {}


def _get(client, account, endpoint, params=None):
    path = "/v1/accounts"
    if account is not None:
        path += f"/{quote(account, safe='')}/{endpoint}"
    if params:
        query = urlencode({key: value for key, value in params.items() if value is not None})
        if query:
            path += f"?{query}"
    status, response, _ = client.exchange("GET", path)
    error = _object(_object(response).get("error"))
    if not 200 <= status < 300 or error:
        raise FiveSocketError(status, error.get("code"), error.get("message", ""), response)
    return response


def _read(endpoint, params=None):
    return _get(*_require_connection(), endpoint, params)


def _timeout_seconds(timeout):
    seconds = float(timeout) / 1000
    if not math.isfinite(seconds) or seconds <= 0:
        _invalid("timeout must be a positive number of milliseconds.")
    return seconds


def _new_client(api_key, base_url, timeout, transport=None):
    if transport is not None and not callable(transport):
        _invalid("transport must be callable.")
    if transport is None and not api_key and not os.getenv("FIVESOCKET_KEY"):
        _invalid("Pass api_key or set FIVESOCKET_KEY.")
    url = urlsplit(base_url)
    local_http = url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")
    if (url.scheme != "https" and not local_http) or not url.hostname or url.username is not None or url.query or url.fragment:
        _invalid("base_url must use HTTPS or loopback HTTP, without credentials, query, or fragment.")
    return _MT5Client(api_key, base_url, _timeout_seconds(timeout), transport)


def _identifier(value):
    if isinstance(value, bool):
        _invalid("A positive MT5 integer is required.")
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,19}", value):
        value = int(value)
    try:
        value = index(value)
    except TypeError:
        _invalid("A positive MT5 integer is required.")
    if not 0 < value < 2**64:
        _invalid("A positive MT5 integer is required.")
    return value


def _login_number(value):
    return int(value) if re.fullmatch(r"[0-9]+", str(value)) else None


def _select_account(client, account_id, number, server):
    if number is not None:
        number = _identifier(number)
    if account_id is not None:
        if not isinstance(account_id, str) or not account_id.strip() or account_id in (".", ".."):
            _invalid("account_id must be a FiveSocket account ID.")
        candidates = [{"id": account_id}]
    else:
        candidates = [
            row for row in _get(client, None, "")["data"]
            if row["status"] == "active" and (server is None or row["server"].casefold() == server.casefold())
        ]
        if number is None and len(candidates) != 1:
            _invalid("Set FIVESOCKET_ACCOUNT_ID or pass account_id to select a linked account.")
    matches = []
    for candidate in candidates:
        listed_login = _login_number(candidate.get("login"))
        if number is not None and listed_login is not None and listed_login != number:
            continue
        masked = candidate.get("login")
        if number is not None and isinstance(masked, str) and re.fullmatch(r"•+[0-9]*", masked):
            if not re.fullmatch(masked.replace("•", "[0-9]"), str(number)):
                continue
        account = candidate["id"]
        balance = _get(client, account, "balance")
        if number is not None and _login_number(balance.get("login")) != number:
            continue
        if server is not None and balance["server"].casefold() != server.casefold():
            continue
        matches.append(account)
        if len(matches) > 1:
            _invalid("Multiple accounts match this login; pass account_id or specify the broker server.")
    if not matches:
        raise _Failure(RES_E_NOT_FOUND, "No linked account could be verified for this selection. Check the login, server and account ID.")
    return matches[0]


@_api_call(False)
def initialize(path=None, login=None, password=None, server=None, timeout=60000, portable=False,
               *, api_key=None, account_id=None, base_url="https://api.fivesocket.com", transport=None):
    """Select an account. An optional transport(method, path, body, key) returns (status, JSON)."""
    global _connection
    _connection = None
    if path is not None or portable:
        _unsupported("initialize", "local terminal paths and portable mode are unavailable over HTTPS.")
    if password is not None:
        _unsupported("initialize", "password login cannot link accounts here. Link the account separately, then call initialize without a password.")
    client = _new_client(api_key, base_url, timeout, transport)
    account = _select_account(client, account_id or os.getenv("FIVESOCKET_ACCOUNT_ID"), login, server)
    _connection = client, account
    return True


@_api_call(False)
def login(login=None, password=None, server=None, timeout=None, *, api_key=None, account_id=None):
    """Select an already linked account by login number or FiveSocket account ID."""
    global _connection
    if password is not None:
        _unsupported("login", "password login cannot link accounts here. Link the account separately, then call login without a password.")
    if login is None and account_id is None and not os.getenv("FIVESOCKET_ACCOUNT_ID"):
        _invalid("Pass a login number or a FiveSocket account ID.")
    if _connection is None:
        client = _new_client(api_key, "https://api.fivesocket.com", 60000 if timeout is None else timeout)
    else:
        previous, _ = _connection
        client = _new_client(
            api_key or previous.api_key,
            previous.base_url,
            previous.timeout * 1000 if timeout is None else timeout,
            previous.transport,
        )
    selected_id = account_id
    if selected_id is None and login is None:
        selected_id = os.getenv("FIVESOCKET_ACCOUNT_ID")
    account = _select_account(client, selected_id, login, server)
    _connection = client, account
    return True


@_api_call()
def shutdown():
    """Clear the selected account."""
    global _connection
    _connection = None


AccountInfo = namedtuple("AccountInfo", """
    login trade_mode leverage limit_orders margin_so_mode trade_allowed trade_expert
    margin_mode currency_digits fifo_close balance credit profit equity margin margin_free
    margin_level margin_so_call margin_so_so margin_initial margin_maintenance assets
    liabilities commission_blocked name server currency company
""")

SymbolInfo = namedtuple("SymbolInfo", """
    custom chart_mode select visible session_deals session_buy_orders session_sell_orders
    volume volumehigh volumelow time digits spread spread_float ticks_bookdepth
    trade_calc_mode trade_mode start_time expiration_time trade_stops_level trade_freeze_level
    trade_exemode swap_mode swap_rollover3days margin_hedged_use_leg expiration_mode filling_mode
    order_mode order_gtc_mode option_mode option_right bid bidhigh bidlow ask askhigh asklow
    last lasthigh lastlow volume_real volumehigh_real volumelow_real option_strike point
    trade_tick_value trade_tick_value_profit trade_tick_value_loss trade_tick_size trade_contract_size
    trade_accrued_interest trade_face_value trade_liquidity_rate volume_min volume_max volume_step
    volume_limit swap_long swap_short margin_initial margin_maintenance session_volume session_turnover
    session_interest session_buy_orders_volume session_sell_orders_volume session_open session_close
    session_aw session_price_settlement session_price_limit_min session_price_limit_max margin_hedged
    price_change price_volatility price_theoretical price_greeks_delta price_greeks_theta
    price_greeks_gamma price_greeks_vega price_greeks_rho price_greeks_omega price_sensitivity
    basis category currency_base currency_profit currency_margin bank description exchange formula
    isin name page path commission
""")

Tick = namedtuple("Tick", "time bid ask last volume time_msc flags volume_real")
TradePosition = namedtuple("TradePosition", """
    ticket time time_msc time_update time_update_msc type magic identifier reason volume
    price_open sl tp price_current swap profit symbol comment external_id commission
""")
TradeOrder = namedtuple("TradeOrder", """
    ticket time_setup time_setup_msc time_done time_done_msc time_expiration type type_time
    type_filling state magic position_id position_by_id reason volume_initial volume_current
    price_open sl tp price_current price_stoplimit symbol comment external_id
""")
TradeDeal = namedtuple("TradeDeal", """
    ticket order time time_msc type entry magic position_id reason volume price commission
    swap profit fee symbol comment external_id
""")


def _source(row, key, convert=float):
    value = row.get(key)
    return None if value is None or isinstance(value, dict) else convert(value)


def _record(kind, values):
    return kind(*(values.get(field) for field in kind._fields))


def _optional_execution(endpoint, params=None):
    try:
        return _read(f"execution/{endpoint}", params)
    except FiveSocketError as exc:
        if exc.status == 403 and exc.code == "insufficient_scope":
            return None
        raise


@_api_call()
def account_info():
    row = _read("balance")
    values = {key: _source(row, key) for key in ("balance", "credit", "profit", "equity", "margin")}
    values.update(
        login=_login_number(row.get("login")), leverage=_source(row, "leverage", int),
        margin_free=_source(row, "marginFree"),
        **{key: row.get(key) for key in ("name", "server", "currency", "company")},
    )
    capability = _optional_execution("capabilities")
    if capability is not None:
        values.update(
            trade_mode=capability["tradeMode"], limit_orders=capability["limitOrders"],
            trade_allowed=capability["tradeAllowed"], trade_expert=capability["tradeExpert"],
            margin_mode=capability["marginMode"], fifo_close=capability["fifoClose"],
        )
    return _record(AccountInfo, values)


def _symbol_list_rows():
    cursor = None
    while True:
        page = _read("symbols/list", {"limit": 1000, "cursor": cursor})
        for row in page["data"]:
            yield row
        cursor = page.get("nextCursor")
        if cursor is None:
            break


def _symbol_list_entry(row):
    return _record(SymbolInfo, {
        "name": row["symbol"],
        "description": row.get("description"),
        "path": row.get("path"),
        "trade_mode": _source(row, "tradeMode", int),
    })


def _symbol_names(group):
    if not isinstance(group, str):
        _invalid("group must contain comma-separated exact symbol names.")
    names = tuple(dict.fromkeys(part.strip() for part in group.split(",")))
    if any(not name or len(name) > 64 for name in names):
        _invalid("Each symbol name must contain 1 to 64 characters.")
    return names


def _symbol(row, offset=None):
    values = {
        "name": row["symbol"], "digits": row["digits"], "description": row.get("description"),
        "currency_base": row.get("currencyBase"), "currency_profit": row.get("currencyProfit"),
        "currency_margin": row.get("currencyMargin"), "commission": row.get("commission"),
    }
    for field, key in (
        ("point", "point"), ("trade_tick_value", "tickValue"), ("trade_tick_size", "tickSize"),
        ("trade_contract_size", "contractSize"), ("trade_tick_value_loss", "tickValueLoss"),
        ("volume_min", "volumeMin"), ("volume_max", "volumeMax"), ("volume_step", "volumeStep"),
        ("bid", "bid"), ("ask", "ask"), ("swap_long", "swapLong"), ("swap_short", "swapShort"),
        ("margin_initial", "marginInitial"), ("margin_maintenance", "marginMaintenance"),
        ("margin_hedged", "marginHedged"),
    ):
        values[field] = _source(row, key)
    for field, key in (
        ("spread", "spreadPoints"), ("filling_mode", "fillingMode"), ("order_mode", "orderMode"),
        ("trade_mode", "tradeMode"), ("swap_mode", "swapMode"),
        ("trade_calc_mode", "tradeCalcMode"), ("swap_rollover3days", "tripleRolloverDay"),
    ):
        values[field] = _source(row, key, int)
    values["time"], _ = _time_fields(row.get("tickObservedAt"), offset)
    values["trade_tick_value_profit"] = values["trade_tick_value"]
    return _record(SymbolInfo, values)


def _symbols(names):
    for start in range(0, len(names), 50):
        params = {"symbols": ",".join(names[start:start + 50])}
        base = _read("symbols", params)
        if not base["data"]:
            continue
        execution = _optional_execution("symbols", params)
        extra = {} if execution is None else {row["symbol"]: row for row in execution["data"]}
        offset = None if execution is None else execution["serverClockOffsetSeconds"]
        for row in base["data"]:
            yield _symbol(row | extra.get(row["symbol"], {}), offset)


@_api_call()
def symbols_get(group=None):
    if group is None:
        return tuple(_symbol_list_entry(row) for row in _symbol_list_rows())
    if not isinstance(group, str):
        _invalid("group must be a comma-separated string.")
    if any("*" in part or part.strip().startswith("!") for part in group.split(",")):
        patterns = _group_patterns(group)
        return tuple(_symbol_list_entry(row) for row in _symbol_list_rows() if _matches(row["symbol"], patterns))
    return tuple(_symbols(_symbol_names(group)))


@_api_call()
def symbol_info(symbol):
    if not isinstance(symbol, str) or not symbol.strip() or len(symbol) > 64 or "," in symbol:
        _invalid("Pass one exact symbol name.")
    result = next(_symbols((symbol,)), None)
    if result is None:
        raise _Failure(RES_E_NOT_FOUND, "symbol_info: symbol not found")
    return result


@_api_call()
def symbol_info_commissions(symbol):
    if not isinstance(symbol, str) or not symbol.strip() or len(symbol) > 64 or "," in symbol:
        _invalid("Pass one exact symbol name.")
    observation = _read("symbols", {"symbols": symbol})
    if not observation["data"]:
        raise _Failure(RES_E_NOT_FOUND, "symbol_info_commissions: symbol not found")
    return observation["data"][0].get("commission")


@_api_call()
def symbol_info_tick(symbol):
    if not isinstance(symbol, str) or not symbol.strip() or len(symbol) > 64 or "," in symbol:
        _invalid("Pass one exact symbol name.")
    observation = _read("execution/symbols", {"symbols": symbol})
    if not observation["data"]:
        raise _Failure(RES_E_NOT_FOUND, "symbol_info_tick: symbol not found")
    row = observation["data"][0]
    seconds, millis = _time_fields(row["tickObservedAt"], observation["serverClockOffsetSeconds"])
    return Tick(seconds, float(row["bid"]), float(row["ask"]), None, None, millis, None, None)


def _parse_utc(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _time_fields(value, offset=None):
    if value is None:
        return None, None
    millis = round(_parse_utc(value) * 1000) + (offset or 0) * 1000
    return millis // 1000, millis


def _group_patterns(group):
    if group is None:
        return ()
    if not isinstance(group, str):
        _invalid("group must be a comma-separated string.")
    patterns = []
    for part in group.split(","):
        term = part.strip()
        exclude = term.startswith("!")
        term = term[1:].strip() if exclude else term
        if not term:
            _invalid("group contains an empty mask.")
        pattern = re.compile(re.escape(term).replace(r"\*", ".*"))
        patterns.append((exclude, pattern))
    return patterns


def _matches(symbol, patterns):
    selected = not patterns or patterns[0][0]
    for exclude, pattern in patterns:
        if pattern.fullmatch(symbol):
            selected = not exclude
    return selected


def _filtered(rows, symbol, group, ticket):
    patterns = _group_patterns(group)
    wanted = None if ticket is None or symbol is not None else _identifier(ticket)
    return (
        row for row in rows
        if (symbol is None or row["symbol"] == symbol)
        and (wanted is None or int(row["id"]) == wanted)
        and _matches(row["symbol"], patterns)
    )


def _position(row):
    seconds, millis = _time_fields(row["openedAt"])
    return _record(TradePosition, {
        "ticket": int(row["id"]), "time": seconds, "time_msc": millis,
        "type": {"buy": POSITION_TYPE_BUY, "sell": POSITION_TYPE_SELL}[row["side"]],
        "identifier": _source(row, "identifier", int), "magic": _source(row, "magic", int),
        "price_open": _source(row, "openPrice"), "price_current": _source(row, "currentPrice"),
        "sl": _source(row, "stopLoss"), "tp": _source(row, "takeProfit"),
        "symbol": row["symbol"], "comment": row.get("comment"),
        "commission": _source(row, "commission"),
        **{key: _source(row, key) for key in ("volume", "swap", "profit")},
    })


def _order(row):
    setup, setup_ms = _time_fields(row["setupAt"])
    done, done_ms = _time_fields(row.get("doneAt"))
    return _record(TradeOrder, {
        "ticket": int(row["id"]), "time_setup": setup, "time_setup_msc": setup_ms,
        "time_done": done, "time_done_msc": done_ms, "type": row["rawType"],
        "state": row["rawState"], "reason": row["rawReason"],
        "magic": _source(row, "magic", int), "position_id": _source(row, "positionId", int),
        "volume_initial": _source(row, "volumeInitial"), "volume_current": _source(row, "volumeCurrent"),
        "price_open": _source(row, "priceOpen"), "price_stoplimit": _source(row, "stopLimitPrice"),
        "sl": _source(row, "stopLoss"), "tp": _source(row, "takeProfit"),
        "symbol": row["symbol"], "comment": row.get("comment"),
    })


def _deal(row):
    seconds, millis = _time_fields(row["time"])
    return _record(TradeDeal, {
        "ticket": int(row["id"]), "order": int(row["orderId"]),
        "time": seconds, "time_msc": millis, "type": row["rawType"], "entry": row["rawEntry"],
        "reason": row["rawReason"], "magic": _source(row, "magic", int),
        "position_id": _source(row, "positionId", int), "symbol": row["symbol"],
        "comment": row.get("comment"),
        **{key: _source(row, key) for key in ("volume", "price", "commission", "swap", "profit", "fee")},
    })


@_api_call()
def positions_get(symbol=None, *, group=None, ticket=None):
    rows = _read("positions")["positions"]
    return tuple(map(_position, _filtered(rows, symbol, group, ticket)))


@_api_call()
def positions_total():
    return len(_read("positions")["positions"])


@_api_call()
def orders_get(symbol=None, *, group=None, ticket=None):
    rows = _read("execution/orders")["data"]
    return tuple(map(_order, _filtered(rows, symbol, group, ticket)))


@_api_call()
def orders_total():
    return len(_read("execution/orders")["data"])


def _epoch(value):
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, bool) or not isinstance(value, Real):
        _invalid("Supply a datetime or numeric epoch seconds.")
    if not math.isfinite(value):
        _invalid("Supply finite epoch seconds.")
    return value


def _iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _history_pages(dataset, start, end):
    while start < end:
        stop = min(end, start + 90 * 86400)
        page = _read(dataset, {"from": _iso(start), "to": _iso(stop), "limit": 1000})
        seen = set()
        while True:
            yield from page["data"]
            cursor = page["nextCursor"]
            if cursor is None:
                break
            if cursor in seen:
                raise _Failure(RES_E_FAIL, "History returned a repeated cursor.")
            seen.add(cursor)
            page = _read(dataset, {"cursor": cursor, "limit": 1000})
        start = stop


def _history(dataset, date_from, date_to, group=None, ticket=None, position=None):
    patterns = _group_patterns(group)
    wanted_ticket = None if ticket is None else _identifier(ticket)
    wanted_position = None if position is None else _identifier(position)
    is_deals = dataset == "deals"
    ticket_field = "orderId" if is_deals else "id"
    if date_from is None and date_to is None:
        if wanted_ticket is None and wanted_position is None:
            _invalid("Supply date_from and date_to or an order ticket.")
        if wanted_ticket is None:
            _unsupported(
                f"history_{dataset}_get",
                "the API has no position-only lookup. Supply date_from and date_to with position=.",
            )
        try:
            observation = _read(f"execution/orders/{wanted_ticket}")
        except FiveSocketError as exc:
            if exc.code != "order_not_found":
                raise
            return ()
        if is_deals:
            rows = observation["deals"]
        else:
            rows = (observation["order"],) if observation["source"] == "history" else ()
    else:
        start, end = _epoch(date_from), _epoch(date_to)
        if start > end:
            _invalid("date_from must be at or before date_to.")
        rows = _history_pages(dataset, math.floor(start * 1000) / 1000, (math.floor(end * 1000) + 1) / 1000)
    convert = _deal if is_deals else _order
    results = {}
    for row in rows:
        if not _matches(row["symbol"], patterns):
            continue
        if wanted_ticket is not None and int(row[ticket_field]) != wanted_ticket:
            continue
        if wanted_position is not None and int(row["positionId"]) != wanted_position:
            continue
        if date_from is not None:
            value = row["time"] if is_deals else row.get("doneAt") or row["setupAt"]
            if not start <= _parse_utc(value) <= end:
                continue
        record = convert(row)
        results[record.ticket] = record
    return tuple(results.values())


@_api_call()
def history_deals_get(date_from=None, date_to=None, group=None, *, ticket=None, position=None):
    return _history("deals", date_from, date_to, group, ticket, position)


@_api_call()
def history_deals_total(date_from, date_to):
    return len(_history("deals", date_from, date_to))


@_api_call()
def history_orders_get(date_from=None, date_to=None, group=None, *, ticket=None, position=None):
    return _history("orders", date_from, date_to, group, ticket, position)


@_api_call()
def history_orders_total(date_from, date_to):
    return len(_history("orders", date_from, date_to))


_timeframes = {
    TIMEFRAME_M1: ("M1", 60), TIMEFRAME_M5: ("M5", 300), TIMEFRAME_M15: ("M15", 900),
    TIMEFRAME_H1: ("H1", 3600), TIMEFRAME_H4: ("H4", 14400), TIMEFRAME_D1: ("D1", 86400),
}
_rate_dtype = [
    ("time", "<i8"), ("open", "<f8"), ("high", "<f8"), ("low", "<f8"), ("close", "<f8"),
    ("tick_volume", "<u8"), ("spread", "<i4"), ("real_volume", "<u8"),
]
_candle_page_size = 1000
_max_clock_offset = 14 * 3600


def _rate_parameters(function, timeframe, count=None):
    if timeframe not in _timeframes:
        _unsupported(function, "the API provides only M1, M5, M15, H1, H4 and D1 bars.")
    if count is not None and (isinstance(count, bool) or index(count) <= 0):
        _invalid("count must be a positive integer.")
    try:
        import numpy
    except ImportError:
        _unsupported(function, "NumPy is required for structured bars. Install fivesocket[numpy].")
    name, period = _timeframes[timeframe]
    return numpy, name, period


def _rate_row(row):
    seconds, _ = _time_fields(row["openTime"], row["serverClockOffsetSeconds"])
    return (
        seconds, float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"]),
        int(row["tickVolume"]), int(row["spread"]), int(row["realVolume"]),
    )


def _candle_pages(symbol, timeframe, start, end):
    while True:
        page = _read("candles", {
            "symbol": symbol, "timeframe": timeframe,
            "from": _iso(start), "to": _iso(end), "limit": _candle_page_size,
        })
        yield from page["data"]
        cursor = page["nextTo"]
        if cursor is None:
            return
        next_end = _parse_utc(cursor)
        if not start < next_end < end:
            raise _Failure(RES_E_FAIL, "Candles returned an invalid page boundary.")
        end = next_end


@_api_call()
def copy_rates_from_pos(symbol, timeframe, start_pos, count):
    numpy, frame, _ = _rate_parameters("copy_rates_from_pos", timeframe, count)
    if isinstance(start_pos, bool) or index(start_pos) < 0:
        _invalid("start_pos must be a nonnegative integer.")
    skip = max(0, index(start_pos) - 1)
    completed = index(count) - int(start_pos == 0)
    if completed == 0:
        return numpy.empty(0, dtype=_rate_dtype)
    if skip + completed > _candle_page_size:
        _unsupported("copy_rates_from_pos", "the API exposes at most 1,000 recent completed bars by index. Use a date range.")
    page = _read("candles", {"symbol": symbol, "timeframe": frame, "count": skip + completed})
    rows = list(map(_rate_row, page["data"]))
    if skip:
        rows = rows[:-skip]
    return numpy.array(rows[-completed:], dtype=_rate_dtype)


@_api_call()
def copy_rates_range(symbol, timeframe, date_from, date_to):
    numpy, frame, _ = _rate_parameters("copy_rates_range", timeframe)
    start, end = _epoch(date_from), _epoch(date_to)
    if start > end:
        _invalid("date_from must be at or before date_to.")
    rows = _candle_pages(symbol, frame, math.floor(start) - _max_clock_offset, math.floor(end) + _max_clock_offset + 1)
    result = [row for row in map(_rate_row, rows) if start <= row[0] <= end]
    return numpy.array(sorted(result, key=lambda row: row[0]), dtype=_rate_dtype)


def _earliest_candle(exc):
    if exc.code != "insufficient_history" or not isinstance(exc.body, dict):
        return None
    earliest = exc.body.get("error", {}).get("details", {}).get("earliestAvailable")
    return None if earliest is None else _parse_utc(earliest)


@_api_call()
def copy_rates_from(symbol, timeframe, date_from, count):
    numpy, frame, period = _rate_parameters("copy_rates_from", timeframe, count)
    count = index(count)
    end_time = _epoch(date_from)
    end = min(math.floor(end_time) + _max_clock_offset + 1, math.floor(time.time()) + 1)
    span = max(period * min(count + 1, _candle_page_size), 2 * _max_clock_offset)
    rows = []
    while end > 0:
        start = max(0, end - span)
        try:
            page = list(_candle_pages(symbol, frame, start, end))
        except FiveSocketError as exc:
            earliest = _earliest_candle(exc)
            if earliest is None or not start < earliest < end:
                raise
            page = list(_candle_pages(symbol, frame, earliest, end))
            rows.extend(map(_rate_row, page))
            break
        rows.extend(map(_rate_row, page))
        matching = [row for row in rows if row[0] <= end_time]
        if len(matching) >= count:
            cutoff = sorted((row[0] for row in matching), reverse=True)[count - 1]
            if start + _max_clock_offset < cutoff:
                break
        end = start
        span = max(span, min(span * 2, period * _candle_page_size))
    result = sorted((row for row in rows if row[0] <= end_time), key=lambda row: row[0])
    return numpy.array(result[-count:], dtype=_rate_dtype)


def terminal_info():
    _unsupported("terminal_info", "the API does not expose terminal settings or local paths.")


def version():
    _unsupported("version", "the API does not expose the selected terminal's version and release date.")


@_api_call()
def symbols_total():
    return int(_read("symbols/list", {"limit": 1})["total"])


def symbol_select(symbol, enable=True):
    _unsupported("symbol_select", "the API does not expose Market Watch selection.")


def market_book_add(symbol):
    _unsupported("market_book_add", "the API does not expose market depth.")


def market_book_get(symbol):
    _unsupported("market_book_get", "the API does not expose market depth.")


def market_book_release(symbol):
    _unsupported("market_book_release", "the API does not expose market depth.")


def copy_ticks_from(symbol, date_from, count, flags):
    _unsupported("copy_ticks_from", "the API does not expose tick history.")


def copy_ticks_range(symbol, date_from, date_to, flags):
    _unsupported("copy_ticks_range", "the API does not expose tick history.")


def order_calc_margin(action, symbol, volume, price):
    _unsupported("order_calc_margin", "the API does not expose the broker's margin calculator.")


def order_calc_profit(action, symbol, volume, price_open, price_close):
    _unsupported("order_calc_profit", "the API does not expose the broker's profit calculator.")


TradeRequest = namedtuple("TradeRequest", """
    action magic order symbol volume price stoplimit sl tp deviation type type_filling type_time
    expiration comment position position_by
""", defaults=(0, 0, 0, "", 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0, 0, 0, 0, "", 0, 0))


class OrderSendResult(namedtuple("OrderSendResult", """
    retcode deal order volume price bid ask comment request_id retcode_external request
""")):
    """MT5 result fields with command_id and idempotency_key reconciliation metadata."""

    command_id = None
    idempotency_key = None


class _TradeFailure(Exception):
    pass


_trade_types = {
    ORDER_TYPE_BUY: ("buy", "market"),
    ORDER_TYPE_SELL: ("sell", "market"),
    ORDER_TYPE_BUY_LIMIT: ("buy", "limit"),
    ORDER_TYPE_SELL_LIMIT: ("sell", "limit"),
    ORDER_TYPE_BUY_STOP: ("buy", "stop"),
    ORDER_TYPE_SELL_STOP: ("sell", "stop"),
    ORDER_TYPE_BUY_STOP_LIMIT: ("buy", "stop_limit"),
    ORDER_TYPE_SELL_STOP_LIMIT: ("sell", "stop_limit"),
}
_trade_fill = {
    ORDER_FILLING_FOK: "fok",
    ORDER_FILLING_IOC: "ioc",
    ORDER_FILLING_RETURN: "return",
    ORDER_FILLING_BOC: "boc",
}
_trade_timing = {
    ORDER_TIME_GTC: "gtc",
    ORDER_TIME_DAY: "day",
    ORDER_TIME_SPECIFIED: "specified",
    ORDER_TIME_SPECIFIED_DAY: "specified_day",
}
_trade_success = {
    TRADE_RETCODE_PLACED, TRADE_RETCODE_DONE, TRADE_RETCODE_DONE_PARTIAL, TRADE_RETCODE_NO_CHANGES,
}
_trade_network_errors = (OSError, URLError, HTTPException, ValueError, TypeError)


def _trade_integer(value, field, maximum):
    try:
        if not isinstance(value, bool):
            number = index(value)
            if 0 <= number <= maximum:
                return number
    except TypeError:
        pass
    raise _TradeFailure(TRADE_RETCODE_INVALID, f"{field} must be an integer from 0 to {maximum}.")


def _trade_decimal(value, field, retcode, *, allow_zero=False):
    try:
        if isinstance(value, (str, Decimal, int)) and not isinstance(value, bool):
            number = Decimal(str(value))
        else:
            number = Decimal(repr(round(float(value), 8)))
        wire_number = float(number)
        if number.is_finite() and math.isfinite(wire_number):
            if wire_number > 0:
                return format(number, "f")
            if allow_zero and number == 0:
                return "0"
    except (InvalidOperation, ValueError, OverflowError):
        pass
    qualifier = "nonnegative" if allow_zero else "positive"
    raise _TradeFailure(retcode, f"{field} must be a finite {qualifier} decimal.")


def _trade_fields(request, allowed):
    for field in request.keys() - allowed - {"action"}:
        if field in TradeRequest._fields and request[field] == getattr(TradeRequest(), field):
            continue
        raise _TradeFailure(TRADE_RETCODE_INVALID, f"{field} is unsupported for this action.")


def _trade_timing_fields(request, body):
    if "type_time" in request:
        timing = _trade_integer(request["type_time"], "type_time", max(_trade_timing))
        body["timeInForce"] = _trade_timing[timing]
    specified = body.get("timeInForce") in ("specified", "specified_day")
    expiration = request.get("expiration", 0)
    if specified:
        try:
            if isinstance(expiration, datetime):
                if expiration.utcoffset() is None:
                    raise ValueError
                expires_at = expiration.astimezone(timezone.utc)
            else:
                seconds = _trade_integer(expiration, "expiration", 253402300799)
                if not seconds:
                    raise ValueError
                expires_at = datetime.fromtimestamp(seconds, timezone.utc)
        except (OverflowError, OSError, ValueError, _TradeFailure):
            raise _TradeFailure(TRADE_RETCODE_INVALID_EXPIRATION, "Provide expiration as UTC epoch seconds or an aware datetime.") from None
        body["expiresAt"] = expires_at.isoformat().replace("+00:00", "Z")
    elif expiration != 0:
        raise _TradeFailure(TRADE_RETCODE_INVALID_EXPIRATION, "expiration requires a specified type_time.")


def _trade_protection(request, body, *, patch=False):
    for field, argument in (("sl", "stopLoss"), ("tp", "takeProfit")):
        if field not in request:
            continue
        price = _trade_decimal(request[field], field, TRADE_RETCODE_INVALID_STOPS, allow_zero=True)
        if price != "0":
            body[argument] = price
        elif patch:
            body[argument] = None


def _trade_fill_fields(request, body, order_type):
    if "type_filling" in request:
        fill = _trade_integer(request["type_filling"], "type_filling", max(_trade_fill))
        if fill == ORDER_FILLING_BOC and order_type not in ("limit", "stop_limit"):
            raise _TradeFailure(TRADE_RETCODE_INVALID_FILL, "BOC requires a limit or stop-limit order.")
        body["fillPolicy"] = _trade_fill[fill]
    if "deviation" in request:
        body["deviationPoints"] = _trade_integer(request["deviation"], "deviation", 10_000)


def _trade_symbol(request):
    symbol = request.get("symbol")
    if not isinstance(symbol, str) or not symbol or symbol != symbol.strip() or len(symbol) > 64:
        raise _TradeFailure(TRADE_RETCODE_INVALID, "Provide one exact symbol name of up to 64 characters.")
    return symbol


def _verify_trade_position(client, account, ticket, request, side=None):
    symbol = _trade_symbol(request) if request.get("symbol", "") != "" else None
    if symbol is None and side is None:
        return
    positions = _get(client, account, "positions")["positions"]
    position = next((row for row in positions if row["id"] == str(ticket)), None)
    if position is None:
        raise _TradeFailure(TRADE_RETCODE_POSITION_CLOSED, "The position ticket is no longer open.")
    if symbol is not None and position["symbol"] != symbol:
        raise _TradeFailure(TRADE_RETCODE_INVALID, "symbol does not match the position ticket.")
    if side is not None and position["side"] != {"buy": "sell", "sell": "buy"}[side]:
        raise _TradeFailure(TRADE_RETCODE_INVALID_ORDER, "The close type must be opposite the position side.")


def _verify_trade_order(client, account, ticket, request):
    if request.get("symbol", "") == "":
        return
    symbol = _trade_symbol(request)
    orders = _get(client, account, "execution/orders")["data"]
    order = next((row for row in orders if str(row.get("id")) == str(ticket)), None)
    if order is None:
        raise _TradeFailure(TRADE_RETCODE_INVALID_ORDER, "The order ticket is not a working order.")
    if order.get("symbol") != symbol:
        raise _TradeFailure(TRADE_RETCODE_INVALID, "symbol does not match the order ticket.")


def _trade_submission(client, account, request, client_order_id, pending):
    allowed = {"type", "symbol", "volume", "deviation", "type_filling"}
    closing = not pending and request.get("position", 0) != 0
    if not pending and request.get("price", 0) != 0:
        raise _TradeFailure(TRADE_RETCODE_INVALID_PRICE, "The API cannot honor a caller-supplied market price.")
    if closing:
        _trade_fields(request, allowed | {"position"})
        ticket = _identifier(request["position"])
        body = {"clientOrderId": client_order_id}
        body["volume"] = _trade_decimal(request.get("volume"), "volume", TRADE_RETCODE_INVALID_VOLUME)
        _trade_fill_fields(request, body, "market")
        side = None
        if "type" in request:
            order_type = _trade_integer(request["type"], "type", ORDER_TYPE_SELL)
            side = _trade_types[order_type][0]
        _verify_trade_position(client, account, ticket, request, side)
        return "POST", f"positions/{ticket}/close", body

    allowed |= {"sl", "tp", "magic", "type_time", "expiration"}
    if pending:
        allowed |= {"price", "stoplimit"}
    _trade_fields(request, allowed)
    order_type = _trade_integer(request.get("type"), "type", max(_trade_types))
    side, kind = _trade_types[order_type]
    if pending == (kind == "market"):
        raise _TradeFailure(TRADE_RETCODE_INVALID_ORDER, "The order type does not match the trade action.")
    body = {
        "clientOrderId": client_order_id, "symbol": _trade_symbol(request), "side": side, "type": kind,
        "volume": _trade_decimal(request.get("volume"), "volume", TRADE_RETCODE_INVALID_VOLUME),
    }
    if "magic" in request:
        body["magic"] = str(_trade_integer(request["magic"], "magic", 2**64 - 1))
    _trade_fill_fields(request, body, kind)
    _trade_protection(request, body)
    _trade_timing_fields(request, body)
    if pending:
        body["price"] = _trade_decimal(request.get("price"), "price", TRADE_RETCODE_INVALID_PRICE)
        if kind == "stop_limit":
            body["stopLimitPrice"] = _trade_decimal(request.get("stoplimit"), "stoplimit", TRADE_RETCODE_INVALID_PRICE)
        elif request.get("stoplimit", 0) != 0:
            raise _TradeFailure(TRADE_RETCODE_INVALID_PRICE, "stoplimit requires a stop-limit order.")
    elif body.get("timeInForce", "gtc") != "gtc":
        raise _TradeFailure(TRADE_RETCODE_INVALID_EXPIRATION, "Market orders require GTC timing.")
    return "POST", "orders", body


def _trade_mutation(client, account, request, client_order_id):
    action = _trade_integer(request.get("action"), "action", 2**31 - 1)
    if action in (TRADE_ACTION_DEAL, TRADE_ACTION_PENDING):
        return _trade_submission(client, account, request, client_order_id, action == TRADE_ACTION_PENDING)
    body = {}
    if action == TRADE_ACTION_SLTP:
        _trade_fields(request, {"position", "symbol", "sl", "tp"})
        ticket = _identifier(request.get("position"))
        _trade_protection(request, body, patch=True)
        if body:
            _verify_trade_position(client, account, ticket, request)
            return "PATCH", f"positions/{ticket}", body
    elif action == TRADE_ACTION_MODIFY:
        _trade_fields(request, {"order", "symbol", "price", "stoplimit", "sl", "tp", "type_time", "expiration"})
        ticket = _identifier(request.get("order"))
        _trade_protection(request, body, patch=True)
        _trade_timing_fields(request, body)
        for field, argument in (("price", "price"), ("stoplimit", "stopLimitPrice")):
            if field in request:
                body[argument] = _trade_decimal(request[field], field, TRADE_RETCODE_INVALID_PRICE)
        if body:
            _verify_trade_order(client, account, ticket, request)
            return "PATCH", f"orders/{ticket}", body
    elif action == TRADE_ACTION_REMOVE:
        _trade_fields(request, {"order", "symbol"})
        ticket = _identifier(request.get("order"))
        _verify_trade_order(client, account, ticket, request)
        return "DELETE", f"orders/{ticket}", None
    else:
        raise _TradeFailure(TRADE_RETCODE_INVALID_ORDER, f"Trade action {action} is unsupported.")
    raise _TradeFailure(TRADE_RETCODE_INVALID, "Provide at least one change.")


def _trade_refusal(code, message):
    if code == "execution_policy_violation":
        if message.lower().startswith("close volume exceeds"):
            return TRADE_RETCODE_INVALID_CLOSE_VOLUME
        if message.lower().startswith("volume exceeds"):
            return TRADE_RETCODE_LIMIT_VOLUME
        return TRADE_RETCODE_TRADE_DISABLED
    return {
        "invalid_request": TRADE_RETCODE_INVALID,
        "invalid_api_key": TRADE_RETCODE_TRADE_DISABLED,
        "insufficient_scope": TRADE_RETCODE_TRADE_DISABLED,
        "execution_disabled": TRADE_RETCODE_TRADE_DISABLED,
        "read_only_credentials": TRADE_RETCODE_TRADE_DISABLED,
        "account_disabled": TRADE_RETCODE_TRADE_DISABLED,
        "prop_rule_would_breach": TRADE_RETCODE_REJECT,
        "order_not_found": TRADE_RETCODE_INVALID_ORDER,
        "position_not_found": TRADE_RETCODE_POSITION_CLOSED,
        "rate_limit_exceeded": TRADE_RETCODE_TOO_MANY_REQUESTS,
    }.get(code, TRADE_RETCODE_REJECT)


def _trade_result_number(command, name, convert):
    try:
        return convert(command.get(name) or 0)
    except (ValueError, TypeError, OverflowError):
        return convert(0)


def _trade_result(request, retcode, comment, command=None, *, command_id=None, key=None, error=None):
    command = command or {}
    result = OrderSendResult(
        retcode, _trade_result_number(command, "dealId", int), _trade_result_number(command, "orderId", int),
        _trade_result_number(command, "volume", float), _trade_result_number(command, "price", float),
        _trade_result_number(command, "bid", float), _trade_result_number(command, "ask", float),
        comment, 0, _trade_result_number(command, "retcodeExternal", int), request,
    )
    result.command_id = command_id
    result.idempotency_key = key
    _error.set((error, comment) if error is not None else (RES_S_OK, "Success"))
    return result


def _command_id(payload, error):
    command_id = payload.get("commandId") or error.get("commandId") or _object(error.get("details")).get("commandId")
    if isinstance(command_id, str) and re.fullmatch(r"[A-Za-z0-9_-]+", command_id):
        return command_id
    return None


def _trade_response(status, response):
    payload = _object(response)
    error = _object(payload.get("error"))
    outcome = payload.get("outcome")
    if status == 202 or outcome == "commit_unknown" or error.get("code") in ("commit_unknown", "request_timeout"):
        return "commit_unknown", payload, error
    if outcome == "unresolved":
        return outcome, payload, error
    if 200 <= status < 300 and outcome in ("accepted", "rejected"):
        return outcome, payload, error
    if status == 408 or status >= 500 or 200 <= status < 300:
        return "commit_unknown", payload, error
    return "refused", payload, error


def _poll_trade(client, path, command_id, retry_after, command):
    deadline = time.monotonic() + 15
    for _ in range(4):
        try:
            delay = float(retry_after)
        except (ValueError, TypeError, OverflowError):
            delay = 1.5
        if not math.isfinite(delay) or time.monotonic() + delay > deadline:
            break
        time.sleep(max(0, delay))
        try:
            status, response, retry_after = client.exchange("GET", f"{path}/commands/{command_id}")
        except _trade_network_errors:
            retry_after = None
            continue
        outcome, latest, _ = _trade_response(status, response)
        if latest.get("commandId") == command_id and outcome != "refused":
            command = latest
            if outcome != "commit_unknown":
                return outcome, command
    return "commit_unknown", command


def order_send(request):
    """Send one mutation and reconcile uncertain results using command reads."""
    fields = request.copy() if isinstance(request, dict) else {}
    original = TradeRequest(**{field: fields[field] for field in TradeRequest._fields if field in fields})
    key = uuid4().hex
    try:
        if not isinstance(request, dict):
            _invalid("request must be a dictionary.")
        client, account = _require_connection()
        method, endpoint, body = _trade_mutation(client, account, fields, key[:24])
    except _TradeFailure as exc:
        retcode, message = exc.args
        return _trade_result(original, retcode, message, error=RES_E_INVALID_PARAMS)
    except _Failure as exc:
        code, message = exc.args
        return _trade_result(original, TRADE_RETCODE_INVALID, message, error=code)
    except FiveSocketError as exc:
        message = exc.message or f"HTTP {exc.status} during position verification."
        retcode = _trade_refusal(exc.code, message)
        return _trade_result(original, retcode, message, error=_http_errors.get(exc.code, RES_E_FAIL))
    except (*_trade_network_errors, KeyError):
        return _trade_result(
            original, TRADE_RETCODE_CONNECTION, "Position verification was unavailable.",
            error=RES_E_INTERNAL_FAIL_RECEIVE,
        )

    path = f"/v1/accounts/{quote(account, safe='')}/execution"
    try:
        status, response, retry_after = client.exchange(method, f"{path}/{endpoint}", body, key)
    except Exception:
        status, response, retry_after = 504, None, None
    outcome, command, error = _trade_response(status, response)
    command_id = _command_id(command, error)
    if outcome == "commit_unknown" and command_id:
        outcome, command = _poll_trade(client, path, command_id, retry_after, command)

    if outcome in ("commit_unknown", "unresolved"):
        comment = command.get("retcodeDescription") or error.get("message") or "No final execution response was received."
        return _trade_result(
            original, TRADE_RETCODE_COMMIT_UNKNOWN, f"Execution outcome unknown. {comment}", command,
            command_id=command_id, key=key, error=RES_E_INTERNAL_FAIL_TIMEOUT,
        )
    if outcome == "refused":
        message = error.get("message") or f"HTTP {status}"
        code = error.get("code")
        return _trade_result(
            original, _trade_refusal(code, message), message, command_id=command_id, key=key,
            error=_http_errors.get(code, RES_E_FAIL),
        )
    message = command.get("retcodeDescription") or f"Execution {outcome}."
    retcode = command.get("retcode")
    if type(retcode) is not int:
        retcode = None
    code = command.get("errorCode")
    if outcome == "rejected" and (retcode is None or retcode in _trade_success):
        retcode = _trade_refusal(code, message)
    if (outcome == "accepted" and endpoint == "orders" and command.get("status") in ("expired", "canceled")
            and not command.get("dealId")):
        command = {**command, "volume": 0}
        return _trade_result(
            original, TRADE_RETCODE_CANCEL, f"The order ended as {command['status']} without a confirmed fill.", command,
            command_id=command_id, key=key, error=RES_E_FAIL,
        )
    if outcome == "accepted" and retcode is None:
        retcode = {
            "placed": TRADE_RETCODE_PLACED, "partially_filled": TRADE_RETCODE_DONE_PARTIAL,
        }.get(command.get("status"), TRADE_RETCODE_DONE)
    return _trade_result(
        original, retcode, message, command, command_id=command_id, key=key,
        error=None if outcome == "accepted" else _http_errors.get(code, RES_E_FAIL),
    )


def order_check(request):
    _unsupported("order_check", "the API does not expose a standalone broker pre-check.")
