import sys, os
sys.path.insert(0, "/home/claude/shioaji-holdings-mcp/src")
os.environ.update(SJ_API_KEY="k", SJ_SEC_KEY="s", SJ_CA_PATH="/x.pfx", SJ_CA_PASSWORD="p")
from shioaji_holdings_mcp import server as srv
import shioaji as sj

class Acc: account_id="9876543"; broker_id="9A95"
class Pos:
    def __init__(s, id, code): s.id=id; s.code=code
    def dict(s): return {"id": s.id, "code": s.code, "quantity": 30, "price": 1050.0, "last_price": 1100.0, "direction": sj.Action.Buy, "pnl": 1500}
class Det:
    def __init__(s, d, q, p): s.d=d; s.q=q; s.p=p
    def dict(s): return {"date": s.d, "code": "2330", "quantity": s.q, "price": s.p, "fee": 1, "dseq": "X1", "direction": sj.Action.Buy}
class FakeApi:
    def __init__(s, simulation=False): s.stock_account=Acc()
    def login(s, **k): print("NATIVE NOISE on stdout")
    def activate_ca(s, **k): return True
    def list_positions(s, account=None, unit=None): return [Pos(0, "2330"), Pos(1, "0050")]
    def list_position_detail(s, account=None, detail_id=0, unit=None):
        return [Det("2026-10-06", 5, 1020.0), Det("2026-11-06", 4, 1080.5), Det("2026-12-08", 3, 1100.0)] if detail_id == 0 else [Det("2026-09-01", 10, 50.0)]
    def list_profit_loss(s, **k): return []
    def list_settlements(s, **k): return []
    def account_balance(s, **k): return None
srv.sj.Shioaji = FakeApi
import json
print(json.dumps(srv.get_status(), ensure_ascii=False))
r = srv.list_purchase_records(code="2330", start_date="2026-11-01")
print(json.dumps(r, ensure_ascii=False, indent=1))
print(srv.list_holdings()["count"])
