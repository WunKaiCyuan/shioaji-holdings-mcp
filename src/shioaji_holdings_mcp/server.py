"""Read-only MCP server for SinoPac (永豐) Shioaji account data.

- Only query APIs are called; there is no code that places, changes or cancels orders.
- National ID is never returned; account numbers show only the last 3 digits.
- Served over Streamable HTTP, protected by single-user OAuth (password + TOTP).
"""

from __future__ import annotations

import enum
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

import shioaji as sj
import uvicorn
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from starlette.responses import JSONResponse

try:  # optional .env for local development
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from . import security, web  # noqa: E402  (after .env is loaded)
from .broker import broker  # noqa: E402
from .config import config  # noqa: E402
from .oauth import SCOPE, provider  # noqa: E402
from .secret_store import SJ_CA_PASSWORD, SJ_CA_PFX, secrets  # noqa: E402

mcp = MCPServer(
    "shioaji-holdings",
    instructions="唯讀查詢永豐金證券帳務：庫存、豐存股逐筆買進紀錄、已實現損益、交割款。沒有下單功能。",
    auth_server_provider=provider,
    auth=AuthSettings(
        issuer_url=config.public_url,
        resource_server_url=config.resource_url,
        validate_token_resource=True,
        required_scopes=[SCOPE],
        client_registration_options=ClientRegistrationOptions(
            enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
        ),
        revocation_options=RevocationOptions(enabled=True),
    ),
)
web.register(mcp)
_READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)


# ---------------------------------------------------------- serialization --


def _plain(value: Any) -> Any:
    """Turn Shioaji objects into JSON-friendly dicts, lists and primitives."""
    if isinstance(value, enum.Enum):
        # Shioaji enums (Action.Buy) look like str but json cannot serialize them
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
    broker_id = str(getattr(account, "broker_id", "") or "")
    return f"{broker_id}-****{acc_id[-3:]}" if acc_id else None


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


# ------------------------------------------------------------------ tools --


@mcp.tool(annotations=_READ_ONLY)
def get_status() -> dict:
    """檢查連線狀態：是否登入成功、憑證是否啟用與到期日、使用哪個證券帳戶（帳號遮罩）。"""
    account = broker.stock_account()
    result: dict[str, Any] = {
        "logged_in": True,
        "simulation": config.simulation,
        "ca_activated": broker.ca_activated,
        "stock_account": _mask_account(account),
        "shioaji_version": getattr(sj, "__version__", "unknown"),
        "note": "這個 server 只有查詢功能，沒有任何下單工具。",
    }
    expiry = security.certificate_expiry(secrets.get(SJ_CA_PFX), secrets.get(SJ_CA_PASSWORD))
    if expiry:
        result["ca_expires_at"] = expiry.date().isoformat()
        days_left = (expiry - datetime.now(timezone.utc)).days
        if days_left <= 30:
            result["warning"] = f"永豐憑證將在 {days_left} 天後到期，請到 /setup 上傳新憑證。"
    return result


@mcp.tool(annotations=_READ_ONLY)
def list_holdings(unit: Literal["share", "common"] = "share") -> dict:
    """列出目前證券庫存（未實現損益）。

    unit: "share" 以股為單位（豐存股、零股請用這個），"common" 以張為單位（整股）。
    回傳每檔股票的數量、成本均價、現價與未實現損益。
    """
    rows = _plain(broker.call("list_positions", account=None, unit=_unit(unit)) or [])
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
    start, end = _parse_date(start_date), _parse_date(end_date)
    positions = broker.call("list_positions", account=None, unit=_unit(unit)) or []
    records: list[dict] = []
    for pos in positions:
        pos_code = str(getattr(pos, "code", ""))
        if code and pos_code != code.strip():
            continue
        details = broker.call(
            "list_position_detail", account=None, detail_id=getattr(pos, "id", 0), unit=_unit(unit)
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
    rows = _plain(
        broker.call("list_profit_loss", account=None, begin_date=begin_date, end_date=end_date, unit=_unit(unit)) or []
    )
    total = sum(float(r.get("pnl") or 0) for r in rows)
    return {"count": len(rows), "total_pnl": round(total, 2), "records": rows}


@mcp.tool(annotations=_READ_ONLY)
def list_settlements() -> dict:
    """查詢近期交割款（T、T+1、T+2），可用來確認豐存股扣款前交割戶要準備多少錢。"""
    return {"settlements": _plain(broker.call("list_settlements", account=None) or [])}


@mcp.tool(annotations=_READ_ONLY)
def get_bank_balance() -> dict:
    """查詢交割銀行帳戶餘額（僅支援永豐銀行、分戶帳、LINE Bank）。"""
    return _plain(broker.call("account_balance", account=None))


# -------------------------------------------------------------------- app --

# Paths only Claude (Anthropic's servers) should call. /login and /setup are opened in
# the owner's browser, so they are protected by password + TOTP instead.
_RESTRICTED = ("/mcp", "/token", "/register", "/revoke")


class SourceIPLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith(_RESTRICTED):
            if not security.ip_allowed(security.client_ip(scope)):
                await JSONResponse({"error": "forbidden"}, status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app():
    # stateless: each request stands alone, so sleeping or restarting loses nothing
    app = mcp.streamable_http_app(stateless_http=True, host=config.host)
    return SourceIPLimit(app)


def main() -> None:
    uvicorn.run(create_app(), host=config.host, port=config.port, proxy_headers=False, log_level="info")


if __name__ == "__main__":
    main()
