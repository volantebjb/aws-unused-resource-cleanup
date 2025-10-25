"""Lambda: weekly IAM audit. It reports; it never deletes.

It walks IAM roles, users and customer managed policies. It skips what AWS or another tool owns
(service-linked roles, IAM Identity Center, Control Tower, CloudFormation, EKS, Karpenter) and
what is on the exclusion list in SSM. It sorts the rest by the `terraform_status` tag that the
Terraform import scripts write:

  tag value                                     bucket
  (no tag)                                      Needs triage
  NotUsed, NotAttached, AttachedNotUsed         Never used
  OldUsed, Attached90NotUsed                    90+ days unused
  Used, Attached                                healthy (not in the message)

It also reads the real last use from AWS (role last used, password and
access key last used, policy attachment count). When the tag and AWS disagree, the entity goes
to "Tag does not match AWS". Example: the tag says NotUsed, but the role was used last week.
Deleting that role would break something, so the message says so.

Deletion is done in Terraform: remove the code, review the plan, apply.
"""

from __future__ import annotations

import fnmatch
import json
import os
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from cleanup import common, slack

STATUS_TAG = "terraform_status"

AWS_PATH_PREFIXES = (
    "/aws-service-role/",  # service-linked roles
    "/aws-reserved/",  # IAM Identity Center (SSO) roles are under /aws-reserved/sso/
    "/service-role/",  # roles the AWS console made for a service
)
AWS_NAME_PREFIXES = ("AWSReservedSSO_", "AWSControlTower", "aws-controltower-")
AWS_EXACT_NAMES = frozenset({"OrganizationAccountAccessRole"})
# A tag with one of these keys means another tool made the entity and owns its life
OWNED_BY_OTHER_TOOL_TAG_KEYS = frozenset(
    {
        "aws:cloudformation:stack-name",
        "eks:cluster-name",
        "eks:nodegroup-name",
        "karpenter.sh/discovery",
        "karpenter.k8s.aws",
    }
)

NEVER_USED_VALUES = frozenset({"NotUsed", "NotAttached", "AttachedNotUsed"})
OLD_USED_VALUES = frozenset({"OldUsed", "Attached90NotUsed"})
HEALTHY_VALUES = frozenset({"Used", "Attached"})

NEEDS_TRIAGE = "needs_triage"
NEVER_USED = "never_used"
OLD_USED = "old_used"
TAG_DRIFT = "tag_drift"

BUCKET_TITLES = {
    TAG_DRIFT: ":warning: *Tag does not match AWS* (fix the tag before you delete anything)",
    NEEDS_TRIAGE: f":red_circle: *Needs triage* (no `{STATUS_TAG}` tag)",
    NEVER_USED: ":zzz: *Never used*",
    OLD_USED: ":clock1: *90+ days unused*",
}


@dataclass
class Entity:
    kind: str  # role, user or policy
    name: str
    arn: str
    path: str
    tags: dict[str, str]
    created: datetime | None = None
    attachment_count: int | None = None


@dataclass
class Finding:
    entity: Entity
    status: str | None
    detail: str = ""


@dataclass
class AuditResult:
    findings: dict[str, list[Finding]] = field(
        default_factory=lambda: {key: [] for key in BUCKET_TITLES}
    )
    total: int = 0
    skipped: int = 0
    healthy: int = 0

    def counts(self) -> dict[str, int]:
        counts = {key: len(items) for key, items in self.findings.items()}
        counts.update(total=self.total, skipped=self.skipped, healthy=self.healthy)
        return counts


def load_exclusions(ssm: Any, parameter_name: str) -> list[str]:
    """Read the exclusion list: a JSON list of {"arn": ..., "reason": ...}.

    An ARN may have `*` in it, for example `arn:aws:iam::*:role/break-glass-*`.
    A missing parameter is an empty list. A broken one is an error: a silent empty list would
    put every excluded role back in the report.
    """
    if not parameter_name:
        return []
    try:
        raw = ssm.get_parameter(Name=parameter_name)["Parameter"]["Value"]
    except ClientError as err:
        if err.response.get("Error", {}).get("Code") == "ParameterNotFound":
            common.LOG.info("Exclusion parameter %s not found; no exclusions", parameter_name)
            return []
        raise
    entries = json.loads(raw or "[]")
    if not isinstance(entries, list):
        raise ValueError(f"{parameter_name} must hold a JSON list")
    arns = [e["arn"] for e in entries if isinstance(e, dict) and isinstance(e.get("arn"), str)]
    common.LOG.info("Loaded %d exclusions from %s", len(arns), parameter_name)
    return arns


def is_excluded(arn: str, exclusions: list[str]) -> bool:
    return any(arn == pattern or fnmatch.fnmatchcase(arn, pattern) for pattern in exclusions)


def is_aws_owned(entity: Entity) -> bool:
    if entity.path.startswith(AWS_PATH_PREFIXES) or "aws-service-role/" in entity.arn:
        return True
    return entity.name in AWS_EXACT_NAMES or entity.name.startswith(AWS_NAME_PREFIXES)


def should_skip(entity: Entity, exclusions: list[str]) -> bool:
    return (
        is_excluded(entity.arn, exclusions)
        or is_aws_owned(entity)
        or bool(OWNED_BY_OTHER_TOOL_TAG_KEYS & entity.tags.keys())
    )


def bucket_for(status: str | None) -> str | None:
    """The bucket of a `terraform_status` value. None means healthy."""
    if status is None:
        return NEEDS_TRIAGE
    if status in NEVER_USED_VALUES:
        return NEVER_USED
    if status in OLD_USED_VALUES:
        return OLD_USED
    if status not in HEALTHY_VALUES:
        common.LOG.info("Unknown %s value %r; treated as healthy", STATUS_TAG, status)
    return None


def _tags(iam: Any, operation: str, **kwargs: Any) -> dict[str, str]:
    tags: list[dict[str, str]] = []
    for page in iam.get_paginator(operation).paginate(**kwargs):
        tags.extend(page.get("Tags", []))
    return common.tags_to_dict(tags)


def iter_entities(iam: Any) -> Iterator[Entity]:
    for page in iam.get_paginator("list_roles").paginate():
        for role in page["Roles"]:
            yield Entity(
                "role",
                role["RoleName"],
                role["Arn"],
                role.get("Path", "/"),
                _tags(iam, "list_role_tags", RoleName=role["RoleName"]),
                created=role.get("CreateDate"),
            )
    for page in iam.get_paginator("list_users").paginate():
        for user in page["Users"]:
            yield Entity(
                "user",
                user["UserName"],
                user["Arn"],
                user.get("Path", "/"),
                _tags(iam, "list_user_tags", UserName=user["UserName"]),
                created=user.get("CreateDate"),
            )
    # Scope "Local" = customer managed policies only
    for page in iam.get_paginator("list_policies").paginate(Scope="Local"):
        for policy in page["Policies"]:
            yield Entity(
                "policy",
                policy["PolicyName"],
                policy["Arn"],
                policy.get("Path", "/"),
                _tags(iam, "list_policy_tags", PolicyArn=policy["Arn"]),
                created=policy.get("CreateDate"),
                attachment_count=policy.get("AttachmentCount"),
            )


def last_used(iam: Any, entity: Entity) -> datetime | None:
    """When AWS last saw the role or user used. None = never (in the time AWS keeps)."""
    if entity.kind == "role":
        role = iam.get_role(RoleName=entity.name)["Role"]
        return role.get("RoleLastUsed", {}).get("LastUsedDate")
    if entity.kind == "user":
        dates: list[datetime] = []
        user = iam.get_user(UserName=entity.name)["User"]
        if user.get("PasswordLastUsed"):
            dates.append(user["PasswordLastUsed"])
        for page in iam.get_paginator("list_access_keys").paginate(UserName=entity.name):
            for key in page["AccessKeyMetadata"]:
                info = iam.get_access_key_last_used(AccessKeyId=key["AccessKeyId"])
                used = info.get("AccessKeyLastUsed", {}).get("LastUsedDate")
                if used:
                    dates.append(used)
        return max(dates) if dates else None
    return None


def policy_drift(status: str, count: int | None) -> str | None:
    if count is None:
        return None
    if status == "NotAttached" and count > 0:
        return f"tag says NotAttached, but it is attached {count} time(s)"
    if status == "Attached" and count == 0:
        return "tag says Attached, but it is not attached"
    return None


def drift(
    entity: Entity, status: str | None, used: datetime | None, cutoff: datetime
) -> str | None:
    """Explain why the tag does not match AWS, or None when it matches."""
    if status is None:
        return None
    if entity.kind == "policy":
        return policy_drift(status, entity.attachment_count)
    used_text = used.date().isoformat() if used else "never"
    if status in NEVER_USED_VALUES | OLD_USED_VALUES and used and used >= cutoff:
        return f"tag says {status}, but AWS saw it used on {used_text}"
    old_enough = entity.created is None or entity.created < cutoff
    if status in HEALTHY_VALUES and old_enough and (used is None or used < cutoff):
        return f"tag says {status}, but AWS last use: {used_text}"
    return None


def run_audit(
    iam: Any,
    exclusions: list[str],
    now: datetime,
    unused_days: int = 90,
    check_last_used: bool = True,
) -> AuditResult:
    result = AuditResult()
    cutoff = now - timedelta(days=unused_days)
    for entity in iter_entities(iam):
        result.total += 1
        if should_skip(entity, exclusions):
            result.skipped += 1
            continue
        status = entity.tags.get(STATUS_TAG)
        used = last_used(iam, entity) if check_last_used else None
        reason = drift(entity, status, used, cutoff) if check_last_used else None
        if reason:
            result.findings[TAG_DRIFT].append(Finding(entity, status, reason))
            continue
        bucket = bucket_for(status)
        if bucket is None:
            result.healthy += 1
            continue
        detail = status or ""
        if bucket == NEEDS_TRIAGE and check_last_used and entity.kind != "policy":
            detail = f"AWS last use: {used.date().isoformat() if used else 'never'}"
        result.findings[bucket].append(Finding(entity, status, detail))
    return result


def format_message(
    result: AuditResult,
    account: str,
    environment: str,
    now: datetime,
    max_lines_per_bucket: int = 30,
) -> str:
    lines = [
        f":mag: *IAM weekly audit* {now.date().isoformat()}",
        f"Account `{account}`, environment `{environment}`. Report only: nothing is deleted.",
        "",
    ]
    for key, title in BUCKET_TITLES.items():
        items = sorted(result.findings[key], key=lambda f: (f.entity.kind, f.entity.name))
        if key == TAG_DRIFT and not items:
            continue
        lines.append(f"{title}: {len(items)}")
        if not items:
            lines.append("  _(none)_")
        for finding in items[:max_lines_per_bucket]:
            detail = f" _[{finding.detail}]_" if finding.detail else ""
            lines.append(f"  • `{finding.entity.kind}/{finding.entity.name}`{detail}")
        if len(items) > max_lines_per_bucket:
            lines.append(f"  … and {len(items) - max_lines_per_bucket} more (see the logs)")
        lines.append("")
    lines.append(
        f":white_check_mark: Healthy: {result.healthy}. "
        f"Skipped (AWS-owned, other tools, exclusion list): {result.skipped}."
    )
    return "\n".join(lines)


ARN_ACCOUNT_FIELD = 4


def account_from_context(context: Any) -> str:
    arn = getattr(context, "invoked_function_arn", "") or ""
    parts = arn.split(":")
    return parts[ARN_ACCOUNT_FIELD] if len(parts) > ARN_ACCOUNT_FIELD else "unknown"


def handler(_event: dict[str, Any], context: Any, env: Mapping[str, str] | None = None) -> dict:
    env = os.environ if env is None else env
    retry = Config(retries={"max_attempts": 10, "mode": "standard"})
    iam = boto3.client("iam", config=retry)
    ssm = boto3.client("ssm")
    now = common.utc_now()
    result = run_audit(
        iam,
        load_exclusions(ssm, env.get("EXCLUSION_PARAMETER", "")),
        now,
        unused_days=common.env_int(env, "UNUSED_DAYS", 90, minimum=1),
        check_last_used=common.env_bool(env, "CHECK_LAST_USED", True),
    )
    for key, findings in result.findings.items():
        for finding in findings:
            common.LOG.info(
                json.dumps({"bucket": key, "arn": finding.entity.arn, "detail": finding.detail})
            )
    message = format_message(
        result, account_from_context(context), env.get("ENVIRONMENT", "unknown"), now
    )
    slack.send(ssm, env.get("SLACK_WEBHOOK_PARAMETER", ""), message)
    return {"check": "IAM weekly audit", "counts": result.counts()}
