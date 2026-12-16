"""唯讀的 Shioaji MCP server：查詢永豐金證券帳上的庫存、逐筆買進紀錄（含豐存股）、已實現損益與交割資訊。

設計原則
- 只呼叫查詢類 API，程式裡沒有任何下單、改單、刪單的程式碼。
- 不回傳身分證字號，帳號只顯示後 3 碼。
- 以 Streamable HTTP 提供服務（v0.1 不提供 stdio）。
"""

from __future__ import annotations

import contextlib
import enum
import os
import sys
import threading
from datetime import date, datetime
from typing import Any, Literal


import shioaji as sj
from mcp.types import ToolAnnotations  # noqa: E402

from mcp.server.mcpserver import MCPServer as _Server  # noqa: E402

try:  # 選用：在工作目錄放 .env
    from dotenv import load_dotenv  # noqa: E402

    load_dotenv()
except ImportError:
    pass


mcp = _Server(
    "shioaji-holdings",
    instructions="唯讀查詢永豐金證券帳務：庫存、豐存股逐筆買進紀錄、已實現損益、交割款。沒有下單功能。",
)
_READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)

_api: Any = None
_lock = threading.Lock()
_ca_activated = False


# ---------------------------------------------------------------- 連線 ----


def _env(name: str, required: bool = True) -> str | None:
    value = os.environ.get(name, "").strip()
    if required and not value:
        raise RuntimeError(f"缺少環境變數 {name}，請參考 README 設定。")
    return value or None


def _get_api() -> Any:
    """延遲登入：第一次呼叫工具時才登入，之後重複使用同一個連線。"""
    global _api, _ca_activated
    if _api is not None:
        return _api

    simulation = os.environ.get("SJ_SIMULATION", "false").lower() in ("1", "true", "yes")
    api = sj.Shioaji(simulation=simulation)
    # subscribe_trade=False：唯讀用途，不需要接收委託回報
    api.login(
        api_key=_env("SJ_API_KEY"),
        secret_key=_env("SJ_SEC_KEY"),
        subscribe_trade=False,
    )

    # 帳務查詢需要啟用憑證；模擬模式不用
    ca_path = _env("SJ_CA_PATH", required=not simulation)
    if ca_path:
        ok = api.activate_ca(
            ca_path=ca_path,
            ca_passwd=_env("SJ_CA_PASSWORD"),
            person_id=_env("SJ_PERSON_ID", required=False),
        )
        if ok is False:
            raise RuntimeError("憑證啟用失敗，請檢查 SJ_CA_PATH 路徑與 SJ_CA_PASSWORD。")
        _ca_activated = True

    if api.stock_account is None:
        raise RuntimeError("登入成功，但找不到證券帳戶。請確認 API Key 對應的帳戶已簽署證券 API。")

    _api = api
    return _api


def _call(fn_name: str, **kwargs: Any) -> Any:
    with _lock, contextlib.redirect_stdout(sys.stderr):
        api = _get_api()
        return getattr(api, fn_name)(**kwargs)


# ------------------------------------------------------------ 序列化 ----


def _plain(value: Any) -> Any:
    """把 Shioaji 物件轉成可 JSON 化的 dict / list / 基本型別。"""
    if isinstance(value, enum.Enum):
        # Shioaji 的 enum（Action.Buy）看起來像 str，但 json 無法直接序列化
        return _plain(value.value)
    if value is None or type(value) in (str, int, float, bool):
        return value
    if isinstance(value, bool):
        return bool(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    if isinstance(value, str):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if callable(getattr(value, "dict", None)):
        return _plain(value.dict())
    if hasattr(value, "__dict__"):
        return _plain({k: v for k, v in vars(value).items() if not k.startswith("_")})
    return str(value)


def _mask_account(account: Any) -> str | None:
    if account is None:
        return None
    acc_id = str(getattr(account, "account_id", "") or "")
    broker = str(getattr(account, "broker_id", "") or "")
    return f"{broker}-****{acc_id[-3:]}" if acc_id else None


def _parse_date(text: str | None) -> date | None:
    if not text:
        return None
    s = str(text).strip()
    for fmt, length in (("%Y-%m-%d", 10), ("%Y/%m/%d", 10), ("%Y%m%d", 8)):
        try:
            return datetime.strptime(s[:length], fmt).date()
        except ValueError:
            continue
    return None


def _unit(unit: str) -> Any:
    return sj.Unit.Share if unit == "share" else sj.Unit.Common


# ------------------------------------------------------------- 工具 ----


@mcp.tool(annotations=_READ_ONLY)
def get_status() -> dict:
    """檢查連線狀態：是否登入成功、憑證是否啟用、使用哪個證券帳戶（帳號遮罩）。"""
    _get_api_locked()
    api = _api
    return {
        "logged_in": True,
        "simulation": os.environ.get("SJ_SIMULATION", "false").lower() in ("1", "true", "yes"),
        "ca_activated": _ca_activated,
        "stock_account": _mask_account(api.stock_account),
        "shioaji_version": getattr(sj, "__version__", "unknown"),
        "note": "這個 server 只有查詢功能，沒有任何下單工具。",
    }


@mcp.tool(annotations=_READ_ONLY)
def list_holdings(unit: Literal["share", "common"] = "share") -> dict:
    """列出目前證券庫存（未實現損益）。

    unit: "share" 以股為單位（豐存股、零股請用這個），"common" 以張為單位（整股）。
    回傳每檔股票的數量、成本均價、現價與未實現損益。
    """
    _get_api_locked()
    positions = _call("list_positions", account=_api.stock_account, unit=_unit(unit))
    rows = _plain(positions or [])
    return {"unit": unit, "count": len(rows), "positions": rows}


@mcp.tool(annotations=_READ_ONLY)
def list_purchase_records(
    code: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    unit: Literal["share", "common"] = "share",
) -> dict:
    """查詢「目前還持有」的股票的逐筆買進紀錄（豐存股每次扣款成交都是一筆）。

    code: 股票代號，例如 "2330"；不填則列出全部。
    start_date / end_date: 篩選日期，格式 YYYY-MM-DD，可省略。
    unit: "share"（股，豐存股用這個）或 "common"（張）。

    注意：這是庫存明細，已經賣掉的部位不會出現；已實現的賣出紀錄請用 list_realized_profit_loss。
    """
    _get_api_locked()
    account = _api.stock_account
    start, end = _parse_date(start_date), _parse_date(end_date)

    positions = _call("list_positions", account=account, unit=_unit(unit)) or []
    records: list[dict] = []
    for pos in positions:
        pos_code = str(getattr(pos, "code", ""))
        if code and pos_code != code.strip():
            continue
        details = _call(
            "list_position_detail",
            account=account,
            detail_id=getattr(pos, "id", 0),
            unit=_unit(unit),
        ) or []
        for d in details:
            row = _plain(d)
            row.setdefault("code", pos_code)
            d_date = _parse_date(row.get("date"))
            if start and d_date and d_date < start:
                continue
            if end and d_date and d_date > end:
                continue
            records.append(row)

    records.sort(key=lambda r: str(r.get("date", "")))

    total_qty = sum(float(r.get("quantity") or 0) for r in records)
    total_cost = sum(float(r.get("quantity") or 0) * float(r.get("price") or 0) for r in records)
    total_fee = sum(float(r.get("fee") or 0) for r in records)
    summary = {
        "records": len(records),
        "total_quantity": total_qty,
        "total_cost_excl_fee": round(total_cost, 2),
        "total_fee": round(total_fee, 2),
        "avg_price_excl_fee": round(total_cost / total_qty, 4) if total_qty else None,
        "quantity_unit": "股" if unit == "share" else "張",
    }
    return {"filters": {"code": code, "start_date": start_date, "end_date": end_date}, "summary": summary, "records": records}


@mcp.tool(annotations=_READ_ONLY)
def list_realized_profit_loss(begin_date: str, end_date: str, unit: Literal["share", "common"] = "share") -> dict:
    """查詢已實現損益（賣出紀錄）。日期格式 YYYY-MM-DD。"""
    _get_api_locked()
    rows = _plain(
        _call(
            "list_profit_loss",
            account=_api.stock_account,
            begin_date=begin_date,
            end_date=end_date,
            unit=_unit(unit),
        )
        or []
    )
    total = sum(float(r.get("pnl") or 0) for r in rows)
    return {"count": len(rows), "total_pnl": round(total, 2), "records": rows}


@mcp.tool(annotations=_READ_ONLY)
def list_settlements() -> dict:
    """查詢近期交割款（T、T+1、T+2），可用來確認豐存股扣款前交割戶要準備多少錢。"""
    _get_api_locked()
    rows = _plain(_call("list_settlements", account=_api.stock_account) or [])
    return {"settlements": rows}


@mcp.tool(annotations=_READ_ONLY)
def get_bank_balance() -> dict:
    """查詢交割銀行帳戶餘額（僅支援永豐銀行、分戶帳、LINE Bank）。"""
    _get_api_locked()
    return _plain(_call("account_balance", account=_api.stock_account))


def _get_api_locked() -> None:
    with _lock, contextlib.redirect_stdout(sys.stderr):
        _get_api()


def main() -> None:
    # stateless：每個請求獨立處理，App 休眠或重啟後不需要恢復 session
    mcp.run(
        transport="streamable-http",
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "8000")),
        stateless_http=True,
    )


if __name__ == "__main__":
    main()
