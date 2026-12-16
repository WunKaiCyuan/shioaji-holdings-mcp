"""Browser pages: /login (OAuth sign-in for Claude), /setup (keys, certificate, TOTP), /healthz."""

from __future__ import annotations

import base64
import html
import time
from datetime import datetime, timedelta, timezone

import segno
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

from . import security, state
from .broker import broker
from .config import config
from .oauth import provider
from .secret_store import (
    PASSWORD_HASH,
    SJ_API_KEY,
    SJ_CA_PASSWORD,
    SJ_CA_PFX,
    SJ_PERSON_ID,
    SJ_SEC_KEY,
    TOTP_SECRET,
    secrets,
)

TAIPEI = timezone(timedelta(hours=8))
COOKIE = "setup_session"
MIN_PASSWORD = 12
MAX_PFX_BYTES = 100_000

# ----------------------------------------------------------------- layout --

_CSS = """
body{font-family:system-ui,-apple-system,"Noto Sans TC",sans-serif;max-width:720px;margin:32px auto;padding:0 16px;color:#1f2328;line-height:1.6}
h1{font-size:22px}h2{font-size:17px;margin-top:32px;border-bottom:1px solid #d0d7de;padding-bottom:4px}
label{display:block;margin:10px 0 4px;font-weight:600}input[type=text],input[type=password]{width:100%;padding:8px;box-sizing:border-box;border:1px solid #d0d7de;border-radius:6px}
button{margin-top:12px;padding:8px 16px;border:0;border-radius:6px;background:#1f6feb;color:#fff;font-size:15px;cursor:pointer}
button.danger{background:#cf222e}.msg{padding:10px 12px;border-radius:6px;margin:12px 0}.ok{background:#dafbe1}.err{background:#ffebe9}
table{border-collapse:collapse;width:100%;font-size:14px}td,th{border-bottom:1px solid #d0d7de;padding:6px;text-align:left}
code{background:#f6f8fa;padding:2px 4px;border-radius:4px}.muted{color:#656d76;font-size:14px}
"""


def page(title: str, body: str, status: int = 200) -> HTMLResponse:
    doc = (
        f"<!doctype html><html lang='zh-Hant'><head><meta charset='utf-8'>"
        f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<meta name='referrer' content='no-referrer'><title>{html.escape(title)}</title>"
        f"<style>{_CSS}</style></head><body><h1>{html.escape(title)}</h1>{body}</body></html>"
    )
    resp = HTMLResponse(doc, status_code=status)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Frame-Options"] = "DENY"
    return resp


def msg(text: str, ok: bool) -> str:
    return f"<div class='msg {'ok' if ok else 'err'}'>{html.escape(text)}</div>" if text else ""


def fmt_time(ts: float) -> str:
    return datetime.fromtimestamp(ts, TAIPEI).strftime("%Y-%m-%d %H:%M")


# ------------------------------------------------------------ credentials --


def check_credentials(request: Request, password: str, code: str, kind: str) -> str | None:
    """Return an error message, or None when the password (and TOTP, once bound) is correct."""
    ip = security.client_ip(request)
    until = state.locked_until()
    if until > time.time():
        return f"登入失敗次數過多，請在 {fmt_time(until)} 之後再試。"
    ok = security.verify_password(password)
    if ok and security.totp_bound():
        ok = security.verify_totp(code)
    state.record_login(ip, kind, ok)
    if not ok:
        return "密碼或驗證碼錯誤。"
    if not secrets.has(PASSWORD_HASH):  # first login with the initial password: keep only its hash
        secrets.set(PASSWORD_HASH, security.hash_password(password))
    return None


def credential_fields() -> str:
    fields = "<label>登入密碼</label><input type='password' name='password' autocomplete='current-password' required>"
    if security.totp_bound():
        fields += "<label>手機驗證碼</label><input type='text' name='code' inputmode='numeric' autocomplete='one-time-code' maxlength='6' required>"
    return fields


# ------------------------------------------------------------------ /login --


async def login(request: Request) -> Response:
    req = request.query_params.get("req", "")
    if not provider.pending_exists(req):
        return page("連線已逾時", "<p>這個登入連結已失效，請回到 Claude 重新連接。</p>", 400)
    if not security.totp_bound():
        return page("尚未完成設定", "<p>請先到 <code>/setup</code> 完成初始設定並綁定手機驗證碼，再回到 Claude 連接。</p>", 403)

    error = ""
    if request.method == "POST":
        form = await request.form()
        error = check_credentials(request, str(form.get("password", "")), str(form.get("code", "")), "claude") or ""
        if not error:
            target = provider.complete_authorization(req)
            if target:
                return RedirectResponse(target, status_code=302)
            error = "這個登入連結已失效，請回到 Claude 重新連接。"

    body = (
        "<p>Claude 要求連接你的永豐帳務查詢服務（唯讀）。</p>"
        f"{msg(error, False)}<form method='post'>{credential_fields()}<button>允許連接</button></form>"
    )
    return page("登入 shioaji-holdings-mcp", body)


# ------------------------------------------------------------------ /setup --


def _session(request: Request) -> dict | None:
    token = request.cookies.get(COOKIE)
    return security.verify(token, typ="setup") if token else None


def _with_session(resp: Response, csrf: str) -> Response:
    token = security.sign({"typ": "setup", "csrf": csrf}, ttl=config.setup_session_ttl)
    resp.set_cookie(COOKIE, token, max_age=config.setup_session_ttl, httponly=True,
                    secure=config.secure_cookies, samesite="strict", path="/setup")
    return resp


def _setup_login_page(error: str = "") -> Response:
    hint = (
        "<p class='muted'>第一次設定請輸入部署時設定的登入密碼。</p>" if not security.totp_bound() else ""
    )
    body = f"{hint}{msg(error, False)}<form method='post' action='/setup/login'>{credential_fields()}<button>登入</button></form>"
    return page("初始設定", body)


async def setup_login(request: Request) -> Response:
    form = await request.form()
    error = check_credentials(request, str(form.get("password", "")), str(form.get("code", "")), "setup")
    if error:
        return _setup_login_page(error)
    return _with_session(RedirectResponse("/setup", status_code=303), security.random_token(16))


async def setup_logout(request: Request) -> Response:
    resp = RedirectResponse("/setup", status_code=303)
    resp.delete_cookie(COOKIE, path="/setup")
    return resp


async def setup(request: Request) -> Response:
    session = _session(request)
    if not session:
        return _setup_login_page()
    notice = request.query_params.get("m", "")
    ok = request.query_params.get("ok") == "1"
    return _with_session(page("初始設定", _dashboard(session["csrf"], notice, ok)), session["csrf"])


def _dashboard(csrf: str, notice: str, ok: bool) -> str:
    hidden = f"<input type='hidden' name='csrf' value='{csrf}'>"
    configured = broker.configured()
    expiry = security.certificate_expiry(secrets.get(SJ_CA_PFX), secrets.get(SJ_CA_PASSWORD))
    expiry_text = expiry.astimezone(TAIPEI).strftime("%Y-%m-%d") if expiry else "—"
    if expiry and expiry - datetime.now(timezone.utc) < timedelta(days=30):
        expiry_text += "（即將到期，請更新憑證）"
    totp = security.totp_bound()

    parts = [msg(notice, ok)]
    parts.append(
        "<h2>狀態</h2><table>"
        f"<tr><td>永豐金鑰與憑證</td><td>{'已設定' if configured else '未設定'}</td></tr>"
        f"<tr><td>憑證到期日</td><td>{html.escape(expiry_text)}</td></tr>"
        f"<tr><td>手機驗證碼</td><td>{'已綁定' if totp else '未綁定'}</td></tr>"
        f"<tr><td>Claude 連接器網址</td><td><code>{html.escape(config.resource_url)}</code></td></tr>"
        "</table>"
    )

    required = "" if configured else " required"
    parts.append(
        "<h2>1. 永豐金鑰與憑證</h2>"
        + ("<p class='muted'>已設定。只要填入想更新的欄位，空白的欄位會保留原本的值。</p>" if configured else "")
        + f"<form method='post' action='/setup/broker' enctype='multipart/form-data'>{hidden}"
        f"<label>API Key</label><input type='password' name='api_key' autocomplete='off'{required}>"
        f"<label>Secret Key</label><input type='password' name='sec_key' autocomplete='off'{required}>"
        f"<label>憑證檔（.pfx）</label><input type='file' name='pfx' accept='.pfx,.p12'{required}>"
        f"<label>憑證密碼</label><input type='password' name='ca_password' autocomplete='off'{required}>"
        "<label>身分證字號（選填）</label><input type='text' name='person_id' autocomplete='off'>"
        "<button>儲存</button></form>"
    )

    pending = state.kv_get("totp_pending")
    if pending:
        qr = segno.make(security.totp_uri(pending), error="m").svg_inline(scale=5)
        current = (
            "<label>目前的驗證碼（舊手機）</label><input type='text' name='current_code' inputmode='numeric' maxlength='6' required>"
            if totp else ""
        )
        parts.append(
            f"<h2>2. 綁定手機驗證碼</h2><p>用驗證器 App（例如 Google Authenticator）掃描：</p>{qr}"
            f"<p class='muted'>無法掃描時手動輸入：<code>{pending}</code></p>"
            f"<form method='post' action='/setup/totp/confirm'>{hidden}{current}"
            "<label>App 顯示的 6 位數驗證碼</label><input type='text' name='code' inputmode='numeric' maxlength='6' required>"
            "<button>確認綁定</button></form>"
        )
    else:
        parts.append(
            "<h2>2. 手機驗證碼</h2>"
            + ("<p>已綁定。換手機時可以重新綁定。</p>" if totp else "<p>尚未綁定。綁定後 Claude 才能連接。</p>")
            + f"<form method='post' action='/setup/totp/start'>{hidden}<button>{'重新綁定' if totp else '開始綁定'}</button></form>"
        )

    ips = "".join(f"<li><code>{html.escape(ip)}</code></li>" for ip in config.outbound_ips)
    parts.append(
        "<h2>3. 永豐 IP 白名單</h2>"
        + (f"<p>把以下 IP 全部加進永豐 API Key 的 IP 白名單：</p><ul>{ips}</ul>" if ips
           else "<p class='muted'>找不到出口 IP 資訊（本機開發時不需要）。</p>")
    )

    parts.append(
        "<h2>變更登入密碼</h2>"
        f"<form method='post' action='/setup/password'>{hidden}"
        f"<label>新密碼（至少 {MIN_PASSWORD} 個字元）</label><input type='password' name='new_password' autocomplete='new-password' required>"
        + ("<label>手機驗證碼</label><input type='text' name='code' inputmode='numeric' maxlength='6' required>" if totp else "")
        + "<p class='muted'>變更後，Claude 需要重新登入連接器。</p><button>變更密碼</button></form>"
    )

    parts.append(
        "<h2>登出所有連線</h2><p>懷疑被他人使用時，讓所有已登入的 Claude 連線立即失效。</p>"
        f"<form method='post' action='/setup/revoke'>{hidden}"
        + ("<label>手機驗證碼</label><input type='text' name='code' inputmode='numeric' maxlength='6' required>" if totp else "")
        + "<button class='danger'>登出所有連線</button></form>"
    )

    rows = "".join(
        f"<tr><td>{fmt_time(r['ts'])}</td><td>{html.escape(r['ip'] or '—')}</td>"
        f"<td>{'Claude 連接' if r['kind'] == 'claude' else '設定頁'}</td><td>{'成功' if r['ok'] else '失敗'}</td></tr>"
        for r in state.recent_logins()
    )
    parts.append(
        "<h2>最近登入紀錄</h2><table><tr><th>時間</th><th>IP</th><th>來源</th><th>結果</th></tr>"
        f"{rows}</table><form method='post' action='/setup/logout'><button>登出設定頁</button></form>"
    )
    return "".join(parts)


async def _authorized_form(request: Request):
    """Parse a POSTed /setup form; None when the session or CSRF token is missing."""
    session = _session(request)
    if not session:
        return None, None
    form = await request.form()
    if form.get("csrf") != session["csrf"]:
        return None, None
    return session, form


def _back(text: str, ok: bool, csrf: str) -> Response:
    from urllib.parse import urlencode

    return _with_session(RedirectResponse(f"/setup?{urlencode({'m': text, 'ok': '1' if ok else '0'})}", 303), csrf)


async def setup_broker(request: Request) -> Response:
    session, form = await _authorized_form(request)
    if not session:
        return RedirectResponse("/setup", status_code=303)

    updates: dict[str, str] = {}
    for field, name in (("api_key", SJ_API_KEY), ("sec_key", SJ_SEC_KEY), ("ca_password", SJ_CA_PASSWORD),
                        ("person_id", SJ_PERSON_ID)):
        value = str(form.get(field) or "").strip()
        if value:
            updates[name] = value
    upload = form.get("pfx")
    if upload is not None and getattr(upload, "filename", ""):
        data = await upload.read()
        if not data or len(data) > MAX_PFX_BYTES:
            return _back("憑證檔大小不正確，請確認上傳的是 .pfx 檔。", False, session["csrf"])
        updates[SJ_CA_PFX] = base64.b64encode(data).decode()

    pfx = updates.get(SJ_CA_PFX, secrets.get(SJ_CA_PFX))
    password = updates.get(SJ_CA_PASSWORD, secrets.get(SJ_CA_PASSWORD))
    if (SJ_CA_PFX in updates or SJ_CA_PASSWORD in updates) and pfx and password:
        if security.certificate_expiry(pfx, password) is None:
            return _back("無法開啟憑證，請確認憑證檔與憑證密碼是否正確。", False, session["csrf"])

    if not updates:
        return _back("沒有填入任何資料。", False, session["csrf"])
    for name, value in updates.items():
        secrets.set(name, value)
    broker.reset()
    return _back("已儲存永豐金鑰與憑證。", True, session["csrf"])


async def setup_totp_start(request: Request) -> Response:
    session, _ = await _authorized_form(request)
    if not session:
        return RedirectResponse("/setup", status_code=303)
    state.kv_set("totp_pending", security.new_totp_secret())
    return _back("請用手機掃描 QR code 並輸入驗證碼。", True, session["csrf"])


async def setup_totp_confirm(request: Request) -> Response:
    session, form = await _authorized_form(request)
    if not session:
        return RedirectResponse("/setup", status_code=303)
    pending = state.kv_get("totp_pending")
    if not pending:
        return _back("請重新開始綁定。", False, session["csrf"])
    if security.totp_bound() and not security.verify_totp(str(form.get("current_code", ""))):
        return _back("目前的驗證碼錯誤。", False, session["csrf"])
    if not security.verify_totp(str(form.get("code", "")), pending, remember=False):
        return _back("新的驗證碼錯誤，請確認手機時間正確後再試一次。", False, session["csrf"])
    secrets.set(TOTP_SECRET, pending)
    state.kv_delete("totp_pending")
    state.kv_set("totp_last_step", str(int(security._now() // 30)))  # the confirm code cannot be reused
    return _back("已綁定手機驗證碼。", True, session["csrf"])


async def setup_password(request: Request) -> Response:
    session, form = await _authorized_form(request)
    if not session:
        return RedirectResponse("/setup", status_code=303)
    new_password = str(form.get("new_password", ""))
    if len(new_password) < MIN_PASSWORD:
        return _back(f"新密碼至少需要 {MIN_PASSWORD} 個字元。", False, session["csrf"])
    if security.totp_bound() and not security.verify_totp(str(form.get("code", ""))):
        return _back("驗證碼錯誤。", False, session["csrf"])
    secrets.set(PASSWORD_HASH, security.hash_password(new_password))
    state.revoke_all_tokens()  # also ends this setup session
    resp = RedirectResponse("/setup", status_code=303)
    resp.delete_cookie(COOKIE, path="/setup")
    return resp


async def setup_revoke(request: Request) -> Response:
    session, form = await _authorized_form(request)
    if not session:
        return RedirectResponse("/setup", status_code=303)
    if security.totp_bound() and not security.verify_totp(str(form.get("code", ""))):
        return _back("驗證碼錯誤。", False, session["csrf"])
    state.revoke_all_tokens()
    resp = RedirectResponse("/setup", status_code=303)
    resp.delete_cookie(COOKIE, path="/setup")
    return resp


async def healthz(request: Request) -> Response:
    return PlainTextResponse("ok")


def register(mcp) -> None:
    mcp.custom_route("/healthz", ["GET"])(healthz)
    mcp.custom_route("/login", ["GET", "POST"])(login)
    mcp.custom_route("/setup", ["GET"])(setup)
    mcp.custom_route("/setup/login", ["POST"])(setup_login)
    mcp.custom_route("/setup/logout", ["POST"])(setup_logout)
    mcp.custom_route("/setup/broker", ["POST"])(setup_broker)
    mcp.custom_route("/setup/totp/start", ["POST"])(setup_totp_start)
    mcp.custom_route("/setup/totp/confirm", ["POST"])(setup_totp_confirm)
    mcp.custom_route("/setup/password", ["POST"])(setup_password)
    mcp.custom_route("/setup/revoke", ["POST"])(setup_revoke)
