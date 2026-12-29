# MetaTrader 5 Python on Linux and macOS

```bash
pip install fivesocket
```

With the official Windows package:

```python
import MetaTrader5 as mt5
```

With FiveSocket on Linux or macOS:

```python
import fivesocket.mt5 as mt5

if not mt5.initialize(account_id="demo"):
    raise RuntimeError(mt5.last_error())

try:
    account = mt5.account_info()
    if account is None:
        raise RuntimeError(mt5.last_error())
    print(account.balance, account.currency)
finally:
    mt5.shutdown()
```

Supported calls keep their MT5 function and field names. The terminal runs on FiveSocket's side, so there is no Windows PC, VPS or Wine to set up.

## Get a key and read an account

1. Open the [built-in demo](https://app.fivesocket.com/demo?flow=signUp), sign up and confirm your email. The demo has sample data and needs no MT5 login or card.
2. With the demo on, workspace owners and admins can select **Issue read-only key**, then **Issue key**. Copy it now. If the button is missing, use an existing key with `data:read` or ask your workspace admin for read access.
3. Install the package and run the code above:

```bash
pip install 'fivesocket[numpy]'
export FIVESOCKET_KEY="mt5_live_..."
```

For live data, [link your MT5 account](https://app.fivesocket.com/accounts/link) and replace `"demo"` with its ID in `initialize()`.

FiveSocket makes this package. It is not affiliated with or endorsed by MetaQuotes.

## Account selection

- `initialize(api_key=..., account_id=...)` accepts the same settings as the environment. With no ID or login, it selects the sole active account visible to the key, including the built-in demo when it is the only one available. It asks for an explicit ID when several are available. Discovery needs `accounts:read` and balance verification needs `data:read`. You can skip discovery with an explicit ID.
- `initialize(login=123456, server="Broker-Demo")` and `login(123456, server="Broker-Demo")` select linked accounts. Login numbers in the account list can be masked. The module compares full numbers from live balance reads and reports ambiguous selections. `login` with a number searches visible accounts unless you also pass `account_id`.
- Passwords, terminal paths and portable mode raise `UnsupportedFunctionError`. Link or update credentials separately, then select the linked account by ID or number. This library never submits a broker password or creates an account.
- Timeouts use milliseconds. The module holds one selected account per Python process. `shutdown()` clears that selection locally. Ordinary HTTP and transport errors return `None`, or `False` from connection functions. `last_error()` returns an MT5-style code and a short local message. REST status and timeout mappings differ from terminal IPC errors. An empty successful query returns an empty tuple or array.

## Compatibility

“Partial” means the module returns API data in the MT5 shape with the limits below.

| Status | Functions | Behavior |
| --- | --- | --- |
| Supported | `shutdown`, `last_error` | Local selection and error state. |
| Partial | `initialize`, `login` | Select and verify linked accounts over HTTPS. |
| Partial | `account_info` | Balance and account metadata. A key with `trading:execute` can also read the broker's account trade/margin modes, permissions, FIFO flag and order limit. |
| Partial | `symbol_info`, `symbols_get`, `symbols_total` | `symbols_total()` and `symbols_get()` (with or without wildcard/exclusion masks) read the account symbol list (`name`, `description`, `path`, `trade_mode`). Passing exact comma-separated names to `symbols_get(group="EURUSD,XAUUSD")` or `symbol_info("EURUSD")` returns full specifications (plus quotes with `trading:execute`). |
| Partial | `symbol_info_commissions` | The broker's commission rules for one symbol as a dictionary (`status`, `roundTripPerLot`, `currencyDigits`, `rules`), also as `commission` on `symbol_info`. A missing value means unknown, never free. See [Symbol commissions](https://docs.fivesocket.com/#commissions). |
| Partial | `symbol_info_tick` | Latest bid, ask and their timestamp via the execution-symbol read. Requires `trading:execute`. Last trade price, volume and tick flags are unavailable. |
| Supported | `positions_total`, `orders_total` | Counts live positions and working orders. Working-order reads require `trading:execute`. |
| Partial | `positions_get`, `orders_get` | Filter by `symbol=`, `group=` or `ticket=`. Working-order reads require `trading:execute`. |
| Partial | `history_deals_get`, `history_deals_total`, `history_orders_get`, `history_orders_total` | Read a date range with optional `group=` on get calls. Totals count the rows returned by the REST observations. Get calls also accept order `ticket=`, or `position=` with a date range. |
| Partial | `copy_rates_from`, `copy_rates_from_pos`, `copy_rates_range` | Completed bars, with NumPy. Only M1, M5, M15, H1, H4 and D1 are available. |
| Unsupported | `symbol_select` | The API has no Market Watch controls. |
| Unsupported | `terminal_info`, `version` | The API provides no terminal configuration, local paths or terminal version tuple. |
| Unsupported | `copy_ticks_from`, `copy_ticks_range`, `market_book_add`, `market_book_get`, `market_book_release` | The API has no tick history or market depth. |
| Unsupported | `order_calc_margin`, `order_calc_profit` | The API does not expose MT5's broker calculators. |
| Partial | `order_send` | Market buys and sells, ticket-based closes, limit/stop/stop-limit orders, position protection changes, pending-order modifications and pending-order cancellation. Requires `trading:execute` and enabled execution on the linked account. |
| Unsupported | `order_check` | The API has no standalone broker pre-check. |
| Unsupported | `history_deals_get(position=...)`, `history_orders_get(position=...)` without dates | No position-only lookup. Supply the date range that covers the position. |

Position, working-order and history group filters support comma-separated `*` masks and `!` exclusions in order. Filtering happens locally. For position and working-order reads, `symbol` takes precedence over `ticket`. History `ticket=` refers to an order ticket for both orders and deals. A ticket read without dates uses the broker order-status endpoint and needs `trading:execute`. Such reads can time out while evidence is incomplete. `position=` matches the MT5 position identifier carried in historical deals or orders. Date-window history follows API pagination and splits requests into windows of at most 90 days. It uses the API's default live observation mode, whose rows may be unsettled.

### Missing fields

Records are namedtuples with MT5 field names and `_asdict()`. Unavailable fields are `None`. This includes the following groups:

- **AccountInfo** omits stop-out mode and levels, account currency digits, aggregate margin levels and requirements, assets, liabilities and blocked commissions. The execution capability fields require the `trading:execute` scope.
- **SymbolInfo** includes contract size, digits, point, tick size/value, currencies and description where supplied. The execution-symbol read can add bid/ask, quote time, spread, volume constraints, trade/fill/order modes, swap and margin facts, calculation mode and loss tick value. Other settings, Market Watch flags, session statistics, last trade prices and similar fields are unavailable.
- **TradePosition** omits update timestamps, reason and external ID. **TradeOrder** omits expiration, filling and timing modes, close-by identifier, current price and external ID. **TradeDeal** omits external ID. Other optional values, such as comments or stop prices, can also be absent.

### Time and candles

- **Positions, working orders and history** preserve the timestamps the REST API supplies. When `serverClockOffsetSeconds` is available the API returns corrected UTC. When the offset is null it returns raw broker wall time as epoch seconds. History date bounds are sent as UTC ISO timestamps and the API applies its clock rules. The module does not apply the current offset to historical rows, because a historic offset can differ across DST changes and these responses have no per-row offset. This can differ from a local MT5 terminal's broker-clock timestamps. The namedtuples do not add a clock-basis field.
- **Latest quote** adds the reported session offset back to the API timestamp to recover the broker-clock epoch. A null offset means the API timestamp is already on that basis.
- **Candles** use the broker-clock epoch for both date arguments and their `time` column. Each REST candle includes its own historically applied offset. The module adds that offset back, querying a wider UTC range and filtering on the original broker-clock bounds. Broker history coverage and clock detection still apply. The expanded UTC query can hit the terminal's history limit even when part of the requested range is available. Use a timezone-aware `datetime`; its POSIX timestamp is used as the numeric argument, so encode broker wall time with `timezone.utc` when constructing a broker-clock bound. Naive datetimes use the host's local zone.
- `copy_rates_from` returns the most recent completed bars at or before the supplied time. It can return fewer at the available history boundary. `copy_rates_range` includes both supplied open-time bounds. `copy_rates_from_pos` keeps MT5 indexing: index 1 is the latest completed bar. A request including index 0 has that row omitted, so a request for index 0 alone returns an empty array. Index reads can reach the most recent 1,000 completed bars.
- Install with `pip install 'fivesocket[numpy]'` for the MT5 structured array fields `time`, `open`, `high`, `low`, `close`, `tick_volume`, `spread` and `real_volume`. Candle calls raise a clear exception if NumPy is missing. Other reads use the standard library only.

## Order safety

Test on a linked **broker demo account** before enabling a strategy on a live account. FiveSocket's built-in `demo` is read-only. Link the broker demo with its trading password, enable execution for the required symbols and obtain a key with `trading:execute` and the read scopes needed for account selection.

`order_send(request)` returns an MT5-shaped `OrderSendResult`, with the original MT5 fields echoed in `result.request`. Local validation and API or broker refusals return failure retcodes, put the reason in `result.comment` and set `last_error()`. FiveSocket provides a separate `result.command_id` for REST reconciliation. The terminal-local numeric `result.request_id` is always zero.

Each mutation uses a fresh `Idempotency-Key`. On an uncertain response with a command ID the module polls the original command, up to four reads, and honors the server's retry delay within a 15-second polling wait budget. It never submits the mutation again. If the result remains uncertain, `result.retcode == mt5.TRADE_RETCODE_COMMIT_UNKNOWN` (20001). Keep `result.command_id` and `result.idempotency_key` for reconciliation. Use `FiveSocket.get_command(account_id, result.command_id)` to check later when an ID is available. If the connection drops before FiveSocket returns its server-generated ID, the key is still available but the API has no lookup by key. Inspect orders, positions, history or the account's trade command log before making another trade decision. Set `initialize(timeout=210000)` if you want to allow the gateway's full synchronous response window.

### Request fields

- Market entry accepts `symbol`, buy/sell `type`, `volume`, `sl`, `tp`, `magic`, `deviation` and `type_filling`. Market timing is GTC. A nonzero market `price` is rejected because the REST API cannot honor a caller-supplied quote.
- A market deal with a `position` ticket closes the requested `volume`. If supplied, `type` must be opposite the position side and `symbol` must match the ticket. The module checks those fields against an open-position read before submission. The route chooses the close side from the ticket and accepts `deviation` and `type_filling`.
- Pending submissions use `price` and, for stop-limit orders, `stoplimit` along with the entry fields above. `type_time` supports GTC, DAY, SPECIFIED and SPECIFIED_DAY. Use UTC epoch seconds or a timezone-aware `datetime` for `expiration` with either specified mode.
- Position protection changes use `position`, optional matching `symbol`, and `sl` and/or `tp`. Pending modifications use `order` and one or more of `price`, `stoplimit`, `sl`, `tp` or `type_time` with matching `expiration` when required. Omitted patch fields keep their existing values. A zero stop or take profit clears it when patching. Cancellation uses `order`.
- Custom order comments, close-by (`TRADE_ACTION_CLOSE_BY` and `position_by`), and a nonzero `magic` on a close or edit are unsupported. For submit and close, FiveSocket uses a generated client order ID as the broker comment. Other unsupported fields with non-default values fail locally. Use strings or `Decimal` for values that require exact decimal precision. Floats are serialized using their shortest decimal representation.

### HTTP transport

Pass `initialize(transport=callable, account_id=...)` to supply a transport for reads, writes and reconciliation. The callable receives `(method: str, path: str, body: dict | None, idempotency_key: str | None)` and returns `(status: int, parsed_json)`, including for HTTP errors. The path is relative to the API origin and includes any query string. The callable handles authentication and timeouts and should issue each requested mutation once. It may add `retryAfterSeconds` to a parsed command response to pass through a retry delay. With no hook, the module uses its built-in HTTPS client. The transport stays active through `login()` until `shutdown()` or another `initialize()`.


The `from fivesocket import FiveSocket` REST client also adds `search_symbols`, `get_symbols`, and pagination (`limit`, `cursor`) on `list_symbols`, while keeping existing `list_symbols` calls with symbol names working as before. See [examples](examples/) and the [FiveSocket REST API documentation](https://docs.fivesocket.com) for direct REST usage.

## Links

- [MT5 REST API overview](https://fivesocket.com/mt5-rest-api)
- [MT5 Python guide](https://fivesocket.com/mt5-api-python)
- [MT5 Python on a Mac](https://fivesocket.com/metatrader5-python-mac)
- [API documentation](https://docs.fivesocket.com)

## Tests

```bash
python -m unittest discover -s tests
PYTHONPATH=. python tests/live_read_check.py --symbol EURUSD
```

Unit tests use a local fake HTTP server. The second command explicitly runs the live read check with the configured environment key and account. It prints shapes and error codes. Install the NumPy extra to exercise candle reads.

MIT license. See [LICENSE](LICENSE). Constant and function names follow the interface of the MetaTrader5 package by MetaQuotes Ltd.; its MIT notice is in [THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt). MetaTrader is a trademark of MetaQuotes Ltd.
