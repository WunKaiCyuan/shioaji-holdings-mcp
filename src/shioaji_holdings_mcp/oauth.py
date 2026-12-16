"""Single-user OAuth authorization server.

- Clients register themselves (Dynamic Client Registration), but only with an allowed redirect URI.
- /authorize sends the browser to our own /login page (password + TOTP).
- Access tokens are signed JWTs (1 hour). Refresh tokens are random, stored hashed,
  rotated on every use and valid for 90 days from their last use.
- Bumping the token version (password change, "sign out everywhere") invalidates all of them.
"""

from __future__ import annotations

import time

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from . import security, state
from .config import config

SCOPE = "holdings.read"
SUBJECT = "owner"


class SingleUserOAuthProvider:
    # ------------------------------------------------------------ clients --
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        data = state.get("clients", client_id)
        return OAuthClientInformationFull.model_validate(data) if data else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = [str(u) for u in (client_info.redirect_uris or [])]
        if not uris or any(u not in config.allowed_redirects for u in uris):
            raise RegistrationError("invalid_redirect_uri", "This server only accepts claude.ai as a client.")
        state.put("clients", client_info.client_id, client_info.model_dump(mode="json"))

    # ---------------------------------------------------------- authorize --
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        request_id = security.random_token(24)
        state.put(
            "pending",
            request_id,
            {"client_id": client.client_id, "params": params.model_dump(mode="json")},
            ttl=600,
        )
        return f"{config.public_url}/login?req={request_id}"

    def complete_authorization(self, request_id: str) -> str | None:
        """Called by /login after a correct password + TOTP. Returns the redirect back to the client."""
        pending = state.get("pending", request_id)
        if not pending:
            return None
        state.delete("pending", request_id)
        params = AuthorizationParams.model_validate(pending["params"])
        code = AuthorizationCode(
            code=security.random_token(32),
            scopes=params.scopes or [SCOPE],
            expires_at=time.time() + config.auth_code_ttl,
            client_id=pending["client_id"],
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
            subject=SUBJECT,
        )
        state.put("codes", code.code, code.model_dump(mode="json"), ttl=config.auth_code_ttl)
        return construct_redirect_uri(str(params.redirect_uri), code=code.code, state=params.state)

    def pending_exists(self, request_id: str) -> bool:
        return state.get("pending", request_id) is not None

    # -------------------------------------------------------------- codes --
    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        data = state.get("codes", authorization_code)
        if not data or data["client_id"] != client.client_id:
            return None
        return AuthorizationCode.model_validate(data)

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        state.delete("codes", authorization_code.code)  # single use
        return self._issue(client.client_id, authorization_code.scopes, authorization_code.resource)

    # ------------------------------------------------------------ refresh --
    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        data = state.get("refresh", security.token_hash(refresh_token))
        if not data or data["client_id"] != client.client_id:
            return None
        return RefreshToken(token=refresh_token, **{k: v for k, v in data.items() if k != "token"})

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        state.delete("refresh", security.token_hash(refresh_token.token))  # rotate
        granted = [s for s in (scopes or refresh_token.scopes) if s in refresh_token.scopes]
        if not granted:
            raise TokenError("invalid_scope", "Requested scope was not granted.")
        return self._issue(client.client_id, granted, refresh_token.resource)

    # ------------------------------------------------------------- access --
    async def load_access_token(self, token: str) -> AccessToken | None:
        claims = security.verify(token, typ="access")
        if not claims:
            return None
        return AccessToken(
            token=token,
            client_id=claims["client_id"],
            scopes=claims.get("scope", "").split(),
            expires_at=claims["exp"],
            resource=claims.get("aud"),
            subject=claims.get("sub"),
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        if isinstance(token, RefreshToken):
            state.delete("refresh", security.token_hash(token.token))

    # ------------------------------------------------------------ helpers --
    def _issue(self, client_id: str, scopes: list[str], resource: str | None) -> OAuthToken:
        resource = resource or config.resource_url
        access = security.sign(
            {"typ": "access", "sub": SUBJECT, "client_id": client_id, "scope": " ".join(scopes), "aud": resource},
            ttl=config.access_token_ttl,
        )
        refresh = security.random_token(32)
        expires_at = int(time.time()) + config.refresh_token_ttl
        state.put(
            "refresh",
            security.token_hash(refresh),
            {"client_id": client_id, "scopes": scopes, "expires_at": expires_at, "resource": resource, "subject": SUBJECT},
            ttl=config.refresh_token_ttl,
        )
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=config.access_token_ttl,
            refresh_token=refresh,
            scope=" ".join(scopes),
        )


provider = SingleUserOAuthProvider()
