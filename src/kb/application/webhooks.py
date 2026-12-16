"""Webhook authentication: the sending system signs the body with a shared secret. Supported: GitHub and
Atlassian (`X-Hub-Signature-256: sha256=<hmac>`), GitLab (`X-Gitlab-Token: <secret>`). Comparisons are
constant-time."""

import hashlib
import hmac
from collections.abc import Mapping


def verify_webhook(secret: str, body: bytes, headers: Mapping[str, str]) -> bool:
    if not secret:
        return False
    signature = headers.get("x-hub-signature-256", "")
    if signature.startswith("sha256="):
        expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(signature.removeprefix("sha256="), expected)
    token = headers.get("x-gitlab-token", "")
    return bool(token) and hmac.compare_digest(token, secret)
