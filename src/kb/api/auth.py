"""Bearer-token authentication (OIDC issuer, JWKS) -> Principal with scopes and ACL groups."""

from typing import Annotated, Any

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from kb.domain.model import Principal
from kb.infrastructure.settings import Settings

READ = "kb.read"
ADMIN = "kb.admin"
CURATE = "kb.curate"

_bearer = HTTPBearer(auto_error=False)


class Authenticator:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        if settings.auth_issuer and settings.auth_dev_subject:
            raise ValueError("AUTH_DEV_SUBJECT is for local development only: unset it when AUTH_ISSUER is configured")
        jwks_url = settings.auth_jwks_url or (
            f"{settings.auth_issuer.rstrip('/')}/.well-known/jwks.json" if settings.auth_issuer else ""
        )
        self._jwks = jwt.PyJWKClient(jwks_url) if jwks_url else None

    def authenticate(self, token: str | None) -> Principal:
        if self._jwks is None:
            if self._settings.auth_dev_subject:
                return Principal(self._settings.auth_dev_subject, frozenset(), frozenset({READ, ADMIN, CURATE}))
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "authentication is not configured (AUTH_ISSUER)")
        if not token:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token", {"WWW-Authenticate": "Bearer"})
        try:
            key = self._jwks.get_signing_key_from_jwt(token)
            claims: dict[str, Any] = jwt.decode(
                token,
                key.key,
                algorithms=["RS256", "ES256", "PS256"],
                audience=self._settings.auth_audience or None,
                issuer=self._settings.auth_issuer,
                options={"require": ["exp", "iss", "sub"]},
            )
        except jwt.PyJWTError as error:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED, "invalid token", {"WWW-Authenticate": "Bearer"}
            ) from error
        scopes = claims.get("scope", claims.get("scp", ""))
        scope_set = frozenset(scopes.split() if isinstance(scopes, str) else scopes)
        groups = claims.get(self._settings.auth_groups_claim, [])
        tenant = "default"
        if self._settings.multi_tenant:
            tenant = str(claims.get(self._settings.auth_tenant_claim, "")).strip()
            if not tenant:
                raise HTTPException(
                    status.HTTP_401_UNAUTHORIZED, "token has no tenant claim", {"WWW-Authenticate": "Bearer"}
                )
        return Principal(str(claims["sub"]), frozenset(str(g) for g in groups), scope_set, tenant)


def current_principal(
    request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> Principal:
    authenticator: Authenticator = request.app.state.authenticator
    return authenticator.authenticate(credentials.credentials if credentials else None)


def require(scope: str) -> Any:
    def check(principal: Annotated[Principal, Depends(current_principal)]) -> Principal:
        if scope not in principal.scopes:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"requires scope {scope}")
        return principal

    return Depends(check)
