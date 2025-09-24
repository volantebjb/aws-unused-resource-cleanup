"""Post a message to a Slack incoming webhook.

The webhook URL is a secret, so it is kept in an SSM SecureString parameter, not in an env var.
Terraform passes only the parameter name.
"""

from __future__ import annotations

import json
import urllib.request
from typing import Any

from cleanup.common import LOG

TIMEOUT_SECONDS = 10
FIRST_ERROR_STATUS = 300


def read_webhook_url(ssm: Any, parameter_name: str) -> str:
    response = ssm.get_parameter(Name=parameter_name, WithDecryption=True)
    url = response["Parameter"]["Value"].strip()
    if not url.startswith("https://"):
        raise ValueError(f"SSM parameter {parameter_name} does not hold an https URL")
    return url


def post(webhook_url: str, text: str) -> None:
    """Send `text` to Slack. Raises when Slack does not answer with HTTP 2xx."""
    # Only https: urlopen would also open file:// and other schemes
    if not webhook_url.startswith("https://"):
        raise ValueError("The Slack webhook URL must start with https://")
    body = json.dumps({"text": text}).encode("utf-8")
    request = urllib.request.Request(  # noqa: S310 (https is checked above)
        webhook_url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
        if response.status >= FIRST_ERROR_STATUS:
            raise RuntimeError(f"Slack answered HTTP {response.status}")


def send(ssm: Any, parameter_name: str, text: str) -> bool:
    """Post the message when a webhook parameter is set. Returns True when it was posted."""
    if not parameter_name:
        LOG.info("SLACK_WEBHOOK_PARAMETER is empty, so the report goes only to the logs")
        return False
    post(read_webhook_url(ssm, parameter_name), text)
    return True
