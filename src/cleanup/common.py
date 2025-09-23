"""Code shared by all cleanup Lambdas: settings from env vars, tags, the report."""

from __future__ import annotations

import json
import logging
import os
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

LOG = logging.getLogger("cleanup")
LOG.setLevel(logging.INFO)

TRUE_WORDS = frozenset({"true", "1", "yes"})
FALSE_WORDS = frozenset({"false", "0", "no"})


def env_bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    """Read a true/false env var. An unknown word is an error, so a typo never turns deletes on."""
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    word = raw.strip().lower()
    if word in TRUE_WORDS:
        return True
    if word in FALSE_WORDS:
        return False
    raise ValueError(f"{name} must be true or false, got {raw!r}")


def env_int(env: Mapping[str, str], name: str, default: int, minimum: int = 0) -> int:
    """Read a whole-number env var that must be at least `minimum`."""
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as err:
        raise ValueError(f"{name} must be a whole number, got {raw!r}") from err
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}, got {value}")
    return value


@dataclass(frozen=True)
class Settings:
    """Settings every cleanup Lambda shares."""

    dry_run: bool = True
    keep_tag_key: str = "cleanup:keep"
    keep_tag_value: str = "true"
    slack_webhook_parameter: str = ""

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env
        return cls(
            # Dry run is on unless DRY_RUN is set to a false word
            dry_run=env_bool(env, "DRY_RUN", default=True),
            keep_tag_key=env.get("KEEP_TAG_KEY", "cleanup:keep") or "cleanup:keep",
            keep_tag_value=env.get("KEEP_TAG_VALUE", "true") or "true",
            slack_webhook_parameter=env.get("SLACK_WEBHOOK_PARAMETER", ""),
        )


def tags_to_dict(tags: list[dict[str, str]] | None) -> dict[str, str]:
    """Turn the AWS list form `[{"Key": k, "Value": v}]` into a dict."""
    return {t["Key"]: t.get("Value", "") for t in tags or []}


def is_kept(tags: Mapping[str, str], settings: Settings) -> bool:
    """True when the resource has the keep tag (the value is not case sensitive)."""
    value = tags.get(settings.keep_tag_key)
    return value is not None and value.strip().lower() == settings.keep_tag_value.lower()


def utc_now() -> datetime:
    return datetime.now(UTC)


DELETED = "deleted"
WOULD_DELETE = "would delete"
MARKED = "marked"
WOULD_MARK = "would mark"
UNMARKED = "unmarked"
WOULD_UNMARK = "would unmark"
WAITING = "waiting"
KEPT = "kept"
ERROR = "error"

ACTION_ORDER = (
    ERROR,
    DELETED,
    WOULD_DELETE,
    MARKED,
    WOULD_MARK,
    WAITING,
    UNMARKED,
    WOULD_UNMARK,
    KEPT,
)


@dataclass(frozen=True)
class Item:
    """One resource in the report."""

    resource_id: str
    action: str
    detail: str = ""


@dataclass
class Report:
    """The result of one Lambda run. It becomes the Slack message and the return value."""

    check: str
    dry_run: bool
    items: list[Item] = field(default_factory=list)

    def add(self, resource_id: str, action: str, detail: str = "") -> None:
        self.items.append(Item(resource_id, action, detail))
        LOG.info(
            json.dumps(
                {"check": self.check, "resource": resource_id, "action": action, "detail": detail}
            )
        )

    def counts(self) -> dict[str, int]:
        return dict(Counter(item.action for item in self.items))

    def summary(self) -> dict[str, Any]:
        return {"check": self.check, "dry_run": self.dry_run, "counts": self.counts()}

    def to_slack_text(self, max_lines_per_action: int = 25) -> str:
        mode = "DRY RUN, nothing changed" if self.dry_run else "LIVE"
        lines = [f"*{self.check}* ({mode})"]
        if not self.items:
            lines.append("Nothing unused found.")
            return "\n".join(lines)
        for action in ACTION_ORDER:
            group = [item for item in self.items if item.action == action]
            if not group:
                continue
            lines.append(f"*{action}*: {len(group)}")
            for item in group[:max_lines_per_action]:
                detail = f" ({item.detail})" if item.detail else ""
                lines.append(f"  • `{item.resource_id}`{detail}")
            if len(group) > max_lines_per_action:
                lines.append(f"  … and {len(group) - max_lines_per_action} more (see the logs)")
        return "\n".join(lines)
