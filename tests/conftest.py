"""Test setup: fake AWS credentials and a fake Slack, so no test can reach real AWS or Slack."""

from __future__ import annotations

import pytest

REGION = "us-east-1"


@pytest.fixture(autouse=True)
def fake_aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_SECURITY_TOKEN": "testing",
        "AWS_SESSION_TOKEN": "testing",
        "AWS_DEFAULT_REGION": REGION,
    }.items():
        monkeypatch.setenv(name, value)
    for name in ("AWS_PROFILE", "DRY_RUN", "SLACK_WEBHOOK_PARAMETER"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def slack_posts(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Every Slack post lands in this list instead of the network."""
    posts: list[tuple[str, str]] = []

    def fake_post(webhook_url: str, text: str) -> None:
        posts.append((webhook_url, text))

    monkeypatch.setattr("cleanup.slack.post", fake_post)
    return posts
