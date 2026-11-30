import json
import os
from fivesocket import FiveSocket

client = FiveSocket()
account_id = os.environ["FIVESOCKET_ACCOUNT_ID"]

print("Balance:")
print(json.dumps(client.get_balance(account_id), indent=2))

print("\nOpen positions:")
print(json.dumps(client.list_positions(account_id), indent=2))

print("\nProp-firm drawdown status:")
print(json.dumps(client.get_prop_status(account_id), indent=2))
