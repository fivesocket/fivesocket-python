import json
import os
from fivesocket import FiveSocket

client = FiveSocket()
account_id = os.environ["FIVESOCKET_ACCOUNT_ID"]

result = client.submit_order(
    account_id,
    symbol=os.environ.get("FIVESOCKET_SYMBOL", "EURUSD"),
    side="buy",
    volume="0.01",
    order_type="market",
)
print(json.dumps(result, indent=2))
