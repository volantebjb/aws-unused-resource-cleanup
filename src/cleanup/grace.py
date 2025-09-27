"""The grace period for EBS volumes and Elastic IPs.

A resource is not deleted the first time it is seen unused. The Lambda first tags it with the
date (`cleanup:unused-since`). It deletes it only when the tag is at least `grace_days` old.
When the resource is in use again, the Lambda removes the tag, so the count starts over.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

MARK_TAG = "cleanup:unused-since"

Step = Literal["mark", "wait", "delete"]


@dataclass(frozen=True)
class Decision:
    step: Step
    unused_since: date | None
    days_left: int = 0


def decide(tags: dict[str, str], today: date, grace_days: int) -> Decision:
    """Pick the next step for an unused resource from its mark tag."""
    raw = tags.get(MARK_TAG, "").strip()
    try:
        since = date.fromisoformat(raw)
    except ValueError:
        # No tag, or a value we cannot read: start the grace period again
        return Decision("mark", None)
    if since > today:
        # A date in the future is wrong. Do not trust it: mark again with today
        return Decision("mark", None)
    waited = (today - since).days
    if waited >= grace_days:
        return Decision("delete", since)
    return Decision("wait", since, grace_days - waited)
