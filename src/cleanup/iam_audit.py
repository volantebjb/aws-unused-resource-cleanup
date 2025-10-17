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

Deletion is done in Terraform: remove the code, review the plan, apply.
"""

from __future__ import annotations

import fnmatch
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from botocore.exceptions import ClientError

from cleanup import common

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

BUCKET_TITLES = {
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


def run_audit(iam: Any, exclusions: list[str]) -> AuditResult:
    result = AuditResult()
    for entity in iter_entities(iam):
        result.total += 1
        if should_skip(entity, exclusions):
            result.skipped += 1
            continue
        status = entity.tags.get(STATUS_TAG)
        bucket = bucket_for(status)
        if bucket is None:
            result.healthy += 1
            continue
        result.findings[bucket].append(Finding(entity, status, status or ""))
    return result
