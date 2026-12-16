"""End-to-end test of setup, OAuth and tool calls, without a real SinoPac account.

Run: python -I tests/test_e2e.py
Uses a fake Shioaji client and a self-signed test certificate.
"""

import base64
import hashlib
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

os.environ.update(
    DATA_DIR=tempfile.mkdtemp(),
    MCP_PUBLIC_URL="http://localhost",
    MCP_INITIAL_PASSWORD="initial-password-123",
    MCP_ALLOWED_REDIRECTS="https://claude.ai/api/mcp/auth_callback",
    MCP_ALLOWED_CIDRS="160.79.104.0/21",
    OUTBOUND_IPS="20.1.1.1,20.1.1.2",
    HOST="0.0.0.0",
)

import shioaji as sj  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from shioaji_holdings_mcp import security, server, state  # noqa: E402

# ---------------------------------------------------------------- fakes --
CLAUDE = {"X-Forwarded-For": "160.79.104.10"}  # an Anthropic address
STRANGER = {"X-Forwarded-For": "1.2.3.4"}


class Account:
    account_id, broker_id = "9876543", "9A95"


class FakeApi:
    def __init__(self, simulation=False):
        self.stock_account = Account()

    def login(self, **kw):
        assert kw["api_key"] == "fake-key"

    def activate_ca(self, ca_path, ca_passwd, person_id=None):
        assert os.path.exists(ca_path) and ca_passwd == "pfx-pass"
        return True

    def logout(self):
        pass

    def list_positions(self, account=None, unit=None):
        return []


sj.Shioaji = FakeApi

# fake clock so each TOTP code comes from a fresh 30-second step
_offset = [0]
_real_time = time.time
security._now = lambda: _real_time() + _offset[0]


def next_code(secret=None):
    _offset[0] += 30
    secret = secret or security.secrets.get(security.TOTP_SECRET)
    return security._totp_at(secret, int(security._now() // 30))


def make_pfx(password: str) -> bytes:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import pkcs12
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + timedelta(days=20)).sign(key, hashes.SHA256()))
    return pkcs12.serialize_key_and_certificates(
        b"t", key, cert, None, serialization.BestAvailableEncryption(password.encode()))


def check(cond, label):
    print(("PASS " if cond else "FAIL ") + label)
    if not cond:
        sys.exit(1)


def mcp_call(client, token, method, params=None, rid=1):
    r = client.post("/mcp", headers={**CLAUDE, "Authorization": f"Bearer {token}", "Content-Type": "application/json",
                                     "Accept": "application/json, text/event-stream"},
                    json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
    return r


def sse_json(r):
    for line in r.text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:])
    return r.json()


# ---------------------------------------------------------------- flow --
with TestClient(server.create_app(), base_url="http://localhost", follow_redirects=False) as c:
    # discovery
    r = c.post("/mcp", headers=CLAUDE, json={})
    check(r.status_code == 401 and "resource_metadata" in r.headers.get("www-authenticate", ""), "unauthenticated /mcp returns 401 with resource_metadata")
    check(c.post("/mcp", headers=STRANGER, json={}).status_code == 403, "non-Anthropic IP gets 403 on /mcp")
    check(c.post("/mcp", headers={"X-Forwarded-For": "160.79.104.10, 1.2.3.4"}, json={}).status_code == 403,
          "forged X-Forwarded-For (allowed IP first) is still 403")
    meta = c.get("/.well-known/oauth-authorization-server").json()
    check(meta["authorization_endpoint"].endswith("/authorize"), "authorization server metadata served")
    check(c.get("/healthz").text == "ok", "/healthz")

    # /login refuses before setup
    # setup: first login with initial password
    check("初始設定" in c.get("/setup").text, "/setup shows login form")
    r = c.post("/setup/login", data={"password": "wrong"})
    check("錯誤" in r.text, "wrong setup password rejected")
    r = c.post("/setup/login", data={"password": "initial-password-123"})
    check(r.status_code == 303 and "setup_session" in r.cookies, "initial password opens setup")
    page = c.get("/setup").text
    csrf = page.split("name='csrf' value='")[1].split("'")[0]
    check("20.1.1.1" in page and "未設定" in page, "dashboard shows outbound IPs and unconfigured state")

    # missing CSRF is ignored
    r = c.post("/setup/broker", data={"api_key": "x"})
    check(r.headers["location"] == "/setup", "POST without CSRF token is ignored")

    # broker keys + certificate
    pfx = make_pfx("pfx-pass")
    r = c.post("/setup/broker", data={"csrf": csrf, "api_key": "fake-key", "sec_key": "fake-secret", "ca_password": "bad"},
               files={"pfx": ("Sinopac.pfx", pfx)})
    check("ok=0" in r.headers["location"], "wrong certificate password rejected")
    r = c.post("/setup/broker", data={"csrf": csrf, "api_key": "fake-key", "sec_key": "fake-secret", "ca_password": "pfx-pass"},
               files={"pfx": ("Sinopac.pfx", pfx)})
    check("ok=1" in r.headers["location"], "keys and certificate saved")

    # TOTP binding
    c.post("/setup/totp/start", data={"csrf": csrf})
    pending = state.kv_get("totp_pending")
    r = c.post("/setup/totp/confirm", data={"csrf": csrf, "code": "000000"})
    check("ok=0" in r.headers["location"], "wrong TOTP rejected at binding")
    r = c.post("/setup/totp/confirm", data={"csrf": csrf, "code": next_code(pending)})
    check("ok=1" in r.headers["location"] and security.totp_bound(), "TOTP bound")

    # OAuth: registration
    r = c.post("/register", headers=CLAUDE, json={"redirect_uris": ["https://evil.example/cb"], "token_endpoint_auth_method": "none"})
    check(r.status_code == 400, "registration with foreign redirect URI refused")
    r = c.post("/register", headers=CLAUDE, json={"redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
                                                  "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"]})
    check(r.status_code == 201, "claude.ai client registered")
    client_id = r.json()["client_id"]

    # OAuth: authorize -> login -> code
    verifier = "v" * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    r = c.get("/authorize", params={"response_type": "code", "client_id": client_id, "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
                                    "code_challenge": challenge, "code_challenge_method": "S256", "state": "xyz",
                                    "resource": "http://localhost/mcp"})
    check(r.status_code == 302 and "/login?req=" in r.headers["location"], "authorize redirects to login page")
    login_url = r.headers["location"].replace("http://localhost", "")
    r = c.post(login_url, data={"password": "initial-password-123", "code": "000000"})
    check("錯誤" in r.text, "login with wrong TOTP rejected")
    r = c.post(login_url, data={"password": "initial-password-123", "code": next_code()})
    check(r.status_code == 302 and r.headers["location"].startswith("https://claude.ai/api/mcp/auth_callback"), "login redirects back to claude.ai")
    q = parse_qs(urlparse(r.headers["location"]).query)
    check(q["state"] == ["xyz"], "state preserved")

    # token exchange
    r = c.post("/token", headers=CLAUDE, data={"grant_type": "authorization_code", "code": q["code"][0], "client_id": client_id,
                                               "redirect_uri": "https://claude.ai/api/mcp/auth_callback", "code_verifier": verifier,
                                               "resource": "http://localhost/mcp"})
    check(r.status_code == 200, f"token exchange ({r.status_code} {r.text[:120]})")
    tokens = r.json()
    check(c.post("/token", headers=STRANGER, data={"grant_type": "authorization_code"}).status_code == 403, "/token blocked for non-Anthropic IP")

    # MCP calls with the token
    r = mcp_call(c, tokens["access_token"], "initialize",
                 {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    check(r.status_code == 200, f"initialize with bearer token ({r.status_code} {r.text[:200]})")
    r = mcp_call(c, tokens["access_token"], "tools/call", {"name": "get_status", "arguments": {}}, rid=2)
    body = json.dumps(sse_json(r), ensure_ascii=False)
    check("9A95-****543" in body and "ca_expires_at" in body and "到期" in body, "get_status works and warns about certificate expiry")

    # refresh rotation
    r = c.post("/token", headers=CLAUDE, data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id})
    check(r.status_code == 200, "refresh token exchange")
    new_tokens = r.json()
    r = c.post("/token", headers=CLAUDE, data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id})
    check(r.status_code == 400, "old refresh token cannot be reused")

    # sign out everywhere
    r = c.post("/setup/revoke", data={"csrf": csrf, "code": next_code()})
    check(r.status_code == 303, "revoke all")
    check(mcp_call(c, new_tokens["access_token"], "tools/list").status_code == 401, "access token rejected after revoke all")
    check(c.get("/setup").text.count("name='csrf'") == 0, "setup session ended by revoke all")

    # lockout after repeated failures
    for _ in range(5):
        c.post("/setup/login", data={"password": "nope", "code": "000000"})
    r = c.post("/setup/login", data={"password": "initial-password-123", "code": next_code()})
    check("次數過多" in r.text, "locked out after 5 failures, even with correct credentials")

print("ALL PASSED")
