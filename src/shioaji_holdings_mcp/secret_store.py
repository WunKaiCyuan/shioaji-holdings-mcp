"""Where keys and the certificate live.

- Azure Key Vault when KEY_VAULT_URL is set (read and write with the app's managed identity).
- Otherwise a local JSON file in DATA_DIR, for development only.

Secret names use hyphens, because Key Vault does not allow underscores.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from .config import config

# Names of every secret the app uses
SJ_API_KEY = "sj-api-key"
SJ_SEC_KEY = "sj-sec-key"
SJ_CA_PFX = "sj-ca-pfx"  # base64 of the .pfx file
SJ_CA_PASSWORD = "sj-ca-password"
SJ_PERSON_ID = "sj-person-id"
PASSWORD_HASH = "mcp-password-hash"
INITIAL_PASSWORD = "mcp-initial-password"  # written by the deployment template
TOTP_SECRET = "mcp-totp-secret"
SIGNING_KEY = "mcp-signing-key"


class SecretStore:
    def __init__(self) -> None:
        self._cache: dict[str, str | None] = {}
        self._lock = threading.Lock()
        self._kv = None
        if config.key_vault_url:
            from azure.identity import DefaultAzureCredential
            from azure.keyvault.secrets import SecretClient

            self._kv = SecretClient(vault_url=config.key_vault_url, credential=DefaultAzureCredential())
        else:
            self._file = Path(config.data_dir) / "secrets.json"

    # ---- local file backend ----
    def _read_file(self) -> dict[str, str]:
        if not self._file.exists():
            return {}
        return json.loads(self._file.read_text(encoding="utf-8"))

    def _write_file(self, data: dict[str, str]) -> None:
        self._file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(self._file)

    # ---- public API ----
    def get(self, name: str) -> str | None:
        with self._lock:
            if name in self._cache:
                return self._cache[name]
            if self._kv is not None:
                from azure.core.exceptions import ResourceNotFoundError

                try:
                    value = self._kv.get_secret(name).value
                except ResourceNotFoundError:
                    value = None
            else:
                value = self._read_file().get(name)
            self._cache[name] = value or None
            return self._cache[name]

    def set(self, name: str, value: str) -> None:
        with self._lock:
            if self._kv is not None:
                self._kv.set_secret(name, value)
            else:
                data = self._read_file()
                data[name] = value
                self._write_file(data)
            self._cache[name] = value

    def has(self, name: str) -> bool:
        return bool(self.get(name))


secrets = SecretStore()
