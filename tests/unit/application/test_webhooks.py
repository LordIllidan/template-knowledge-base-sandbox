import hashlib
import hmac

from kb.application.webhooks import verify_webhook

BODY = b'{"ref": "refs/heads/main"}'


def signed(secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), BODY, hashlib.sha256).hexdigest()


def test_github_and_atlassian_signatures_are_checked_against_the_body() -> None:
    assert verify_webhook("s3cret", BODY, {"x-hub-signature-256": signed("s3cret")})
    assert not verify_webhook("s3cret", BODY, {"x-hub-signature-256": signed("other")})
    assert not verify_webhook("s3cret", BODY + b" ", {"x-hub-signature-256": signed("s3cret")})


def test_gitlab_token_and_missing_configuration() -> None:
    assert verify_webhook("s3cret", BODY, {"x-gitlab-token": "s3cret"})
    assert not verify_webhook("s3cret", BODY, {"x-gitlab-token": "wrong"})
    assert not verify_webhook("s3cret", BODY, {})
    assert not verify_webhook("", BODY, {"x-gitlab-token": ""})
