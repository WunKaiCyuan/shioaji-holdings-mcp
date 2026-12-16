"""Shioaji connection: logs in with keys from the secret store and reconnects when needed."""

from __future__ import annotations

import base64
import contextlib
import os
import sys
import tempfile
import threading
from typing import Any

import shioaji as sj

from .config import config
from .secret_store import SJ_API_KEY, SJ_CA_PASSWORD, SJ_CA_PFX, SJ_PERSON_ID, SJ_SEC_KEY, secrets


class NotConfigured(RuntimeError):
    pass


class Broker:
    def __init__(self) -> None:
        self._api: Any = None
        self._ca_file: str | None = None
        self._lock = threading.Lock()
        self.ca_activated = False

    def configured(self) -> bool:
        needed = [SJ_API_KEY, SJ_SEC_KEY] + ([] if config.simulation else [SJ_CA_PFX, SJ_CA_PASSWORD])
        return all(secrets.has(n) for n in needed)

    def reset(self) -> None:
        """Drop the current session, e.g. after keys change on /setup."""
        with self._lock:
            self._close()

    def _close(self) -> None:
        if self._api is not None:
            with contextlib.suppress(Exception):
                self._api.logout()
        self._api = None
        self.ca_activated = False
        if self._ca_file:
            with contextlib.suppress(OSError):
                os.remove(self._ca_file)
            self._ca_file = None

    def _connect(self) -> Any:
        if not self.configured():
            raise NotConfigured("尚未完成設定，請先到 /setup 頁面填入永豐金鑰與憑證。")
        api = sj.Shioaji(simulation=config.simulation)
        api.login(api_key=secrets.get(SJ_API_KEY), secret_key=secrets.get(SJ_SEC_KEY), subscribe_trade=False)

        if not config.simulation:
            fd, path = tempfile.mkstemp(suffix=".pfx")
            with os.fdopen(fd, "wb") as f:
                f.write(base64.b64decode(secrets.get(SJ_CA_PFX) or ""))
            os.chmod(path, 0o600)
            self._ca_file = path
            ok = api.activate_ca(ca_path=path, ca_passwd=secrets.get(SJ_CA_PASSWORD), person_id=secrets.get(SJ_PERSON_ID))
            if ok is False:
                raise RuntimeError("憑證啟用失敗，請到 /setup 確認憑證檔與憑證密碼，或檢查憑證是否已過期。")
            self.ca_activated = True

        if api.stock_account is None:
            raise RuntimeError("登入成功，但找不到證券帳戶。請確認 API Key 對應的帳戶已簽署證券 API。")
        return api

    def call(self, method: str, **kwargs: Any) -> Any:
        """Call a Shioaji method; on failure reconnect once and retry."""
        with self._lock, contextlib.redirect_stdout(sys.stderr):
            for attempt in (1, 2):
                if self._api is None:
                    self._api = self._connect()
                try:
                    if "account" in kwargs and kwargs["account"] is None:
                        kwargs["account"] = self._api.stock_account
                    return getattr(self._api, method)(**kwargs)
                except NotConfigured:
                    raise
                except Exception:
                    self._close()
                    if attempt == 2:
                        raise
        raise RuntimeError("unreachable")

    def stock_account(self) -> Any:
        with self._lock, contextlib.redirect_stdout(sys.stderr):
            if self._api is None:
                self._api = self._connect()
            return self._api.stock_account


broker = Broker()
