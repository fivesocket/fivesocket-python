import os
import pandas as pd
from fivesocket import FiveSocket

client = FiveSocket()
account_id = os.environ["FIVESOCKET_ACCOUNT_ID"]
symbol = os.environ.get("FIVESOCKET_SYMBOL", "EURUSD")

res = client.get_candles(account_id, symbol=symbol, timeframe="H1", count=100)
rows = res.get("candles", res) if isinstance(res, dict) else res
df = pd.DataFrame(rows)
print(df.tail(10))
