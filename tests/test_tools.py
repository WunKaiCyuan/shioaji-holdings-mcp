"""Test tool logic (filtering, sorting, summary) with a fake Shioaji client.

Run: python -I tests/test_tools.py
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
os.environ.update(DATA_DIR=tempfile.mkdtemp(), SJ_SIMULATION="true", MCP_PUBLIC_URL="http://localhost")

import shioaji as sj  # noqa: E402

from shioaji_holdings_mcp import server  # noqa: E402
from shioaji_holdings_mcp.secret_store import SJ_API_KEY, SJ_SEC_KEY, secrets  # noqa: E402


class Account:
    account_id, broker_id = "9876543", "9A95"


class Position:
    def __init__(self, id, code):
        self.id, self.code = id, code

    def dict(self):
        return {"id": self.id, "code": self.code, "quantity": 30, "price": 1050.0, "direction": sj.Action.Buy}


class Detail:
    def __init__(self, d, q, p):
        self.d, self.q, self.p = d, q, p

    def dict(self):
        return {"date": self.d, "code": "2330", "quantity": self.q, "price": self.p, "fee": 1, "direction": sj.Action.Buy}


class FakeApi:
    def __init__(self, simulation=False):
        self.stock_account = Account()

    def login(self, **kw):
        pass

    def logout(self):
        pass

    def list_positions(self, account=None, unit=None):
        return [Position(0, "2330"), Position(1, "0050")]

    def list_position_detail(self, account=None, detail_id=0, unit=None):
        if detail_id == 0:
            return [Detail("2026-12-08", 3, 1100.0), Detail("2026-10-06", 5, 1020.0), Detail("2026-11-06", 4, 1080.5)]
        return [Detail("2026-09-01", 10, 50.0)]


sj.Shioaji = FakeApi
secrets.set(SJ_API_KEY, "k")
secrets.set(SJ_SEC_KEY, "s")


def check(cond, label):
    print(("PASS " if cond else "FAIL ") + label)
    if not cond:
        sys.exit(1)


r = server.list_purchase_records(code="2330", start_date="2026-11-01")
check([x["date"] for x in r["records"]] == ["2026-11-06", "2026-12-08"], "filters by code and date, sorted oldest first")
check(r["summary"]["total_quantity"] == 7 and r["summary"]["total_cost_excl_fee"] == 7622.0, "totals")
check(r["summary"]["avg_price_excl_fee"] == 1088.8571 and r["summary"]["total_fee"] == 2, "average price and fees")
check(r["records"][0]["direction"] == "Buy", "enums become plain strings")
check(server.list_holdings()["count"] == 2, "list_holdings")
check(server.get_status()["stock_account"] == "9A95-****543", "account number masked")
print("ALL PASSED")
