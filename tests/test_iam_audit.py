from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import boto3
import pytest
from moto import mock_aws

from cleanup import common, iam_audit

TRUST = json.dumps(
    {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": "lambda.amazonaws.com"},
                "Action": "sts:AssumeRole",
            }
        ],
    }
)
POLICY = json.dumps(
    {
        "Version": "2012-10-17",
        "Statement": [{"Effect": "Allow", "Action": "s3:ListAllMyBuckets", "Resource": "*"}],
    }
)


@pytest.fixture
def iam() -> Iterator[Any]:
    with mock_aws():
        yield boto3.client("iam")


def tag_list(tags: dict[str, str] | None) -> list[dict[str, str]]:
    return [{"Key": k, "Value": v} for k, v in (tags or {}).items()]


def role(iam: Any, name: str, tags: dict[str, str] | None = None, path: str = "/") -> str:
    created = iam.create_role(
        RoleName=name, Path=path, AssumeRolePolicyDocument=TRUST, Tags=tag_list(tags)
    )
    return created["Role"]["Arn"]


def user(iam: Any, name: str, tags: dict[str, str] | None = None) -> str:
    return iam.create_user(UserName=name, Tags=tag_list(tags))["User"]["Arn"]


def policy(iam: Any, name: str, tags: dict[str, str] | None = None) -> str:
    created = iam.create_policy(PolicyName=name, PolicyDocument=POLICY, Tags=tag_list(tags))
    return created["Policy"]["Arn"]


def names(result: iam_audit.AuditResult, bucket: str) -> list[str]:
    return sorted(f"{f.entity.kind}/{f.entity.name}" for f in result.findings[bucket])


def test_buckets_from_the_status_tag(iam: Any) -> None:
    role(iam, "app-untagged")
    role(iam, "app-healthy", {"terraform_status": "Used"})
    role(iam, "app-never", {"terraform_status": "NotUsed"})
    role(iam, "app-old", {"terraform_status": "OldUsed"})
    user(iam, "jane", {"terraform_status": "NotUsed"})
    policy(iam, "orphan-policy", {"terraform_status": "NotAttached"})
    policy(iam, "attached-unused", {"terraform_status": "Attached90NotUsed"})
    policy(iam, "odd-value", {"terraform_status": "Something"})

    result = iam_audit.run_audit(iam, [], common.utc_now(), check_last_used=False)

    assert names(result, iam_audit.NEEDS_TRIAGE) == ["role/app-untagged"]
    assert names(result, iam_audit.NEVER_USED) == [
        "policy/orphan-policy",
        "role/app-never",
        "user/jane",
    ]
    assert names(result, iam_audit.OLD_USED) == ["policy/attached-unused", "role/app-old"]
    assert result.healthy == 2
    assert result.total == 8


def test_skip_rules(iam: Any) -> None:
    role(iam, "AWSServiceRoleForSupport", path="/aws-service-role/support.amazonaws.com/")
    role(iam, "AWSReservedSSO_Admin_abc", path="/aws-reserved/sso.amazonaws.com/")
    role(iam, "console-made", path="/service-role/")
    role(iam, "AWSControlTowerExecution")
    role(iam, "aws-controltower-ReadOnly")
    role(iam, "OrganizationAccountAccessRole")
    role(iam, "stack-role", {"aws:cloudformation:stack-name": "x"})
    role(iam, "karpenter-node", {"karpenter.sh/discovery": "cluster"})
    role(iam, "eks-node", {"eks:cluster-name": "cluster"})
    excluded = role(iam, "break-glass-admin")
    role(iam, "break-glass-reader")
    role(iam, "real-one")

    exclusions = [excluded, "arn:aws:iam::*:role/break-glass-r*"]
    result = iam_audit.run_audit(iam, exclusions, common.utc_now(), check_last_used=False)

    assert result.skipped == 11
    assert names(result, iam_audit.NEEDS_TRIAGE) == ["role/real-one"]


class TestTagDrift:
    now = datetime(2025, 7, 31, tzinfo=common.UTC)
    cutoff = now - timedelta(days=90)
    old = iam_audit.Entity("role", "r", "arn", "/", {}, created=now - timedelta(days=400))
    new = iam_audit.Entity("role", "r", "arn", "/", {}, created=now - timedelta(days=5))

    def test_tag_says_unused_but_aws_saw_recent_use(self) -> None:
        reason = iam_audit.drift(self.old, "NotUsed", self.now - timedelta(days=3), self.cutoff)
        assert reason == "tag says NotUsed, but AWS saw it used on 2025-07-28"

    def test_tag_says_used_but_aws_never_saw_it(self) -> None:
        reason = iam_audit.drift(self.old, "Used", None, self.cutoff)
        assert reason == "tag says Used, but AWS last use: never"

    def test_new_role_is_not_drift_yet(self) -> None:
        assert iam_audit.drift(self.new, "Used", None, self.cutoff) is None

    def test_matching_tags(self) -> None:
        assert iam_audit.drift(self.old, "Used", self.now, self.cutoff) is None
        assert (
            iam_audit.drift(self.old, "OldUsed", self.now - timedelta(days=200), self.cutoff)
            is None
        )
        assert iam_audit.drift(self.old, None, None, self.cutoff) is None

    def test_policy_attachment_count(self) -> None:
        attached = iam_audit.Entity("policy", "p", "arn", "/", {}, attachment_count=2)
        loose = iam_audit.Entity("policy", "p", "arn", "/", {}, attachment_count=0)
        assert "attached 2 time(s)" in str(
            iam_audit.drift(attached, "NotAttached", None, self.cutoff)
        )
        assert iam_audit.drift(loose, "Attached", None, self.cutoff) is not None
        assert iam_audit.drift(loose, "NotAttached", None, self.cutoff) is None


def test_drift_with_real_last_use_from_aws(iam: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    role(iam, "tag-says-unused", {"terraform_status": "NotUsed"})
    role(iam, "really-unused", {"terraform_status": "NotUsed"})
    arn = policy(iam, "tag-says-loose", {"terraform_status": "NotAttached"})
    role(iam, "holder")
    iam.attach_role_policy(RoleName="holder", PolicyArn=arn)

    now = common.utc_now()
    recent = {"tag-says-unused": now - timedelta(days=2)}
    monkeypatch.setattr(iam_audit, "last_used", lambda _iam, entity: recent.get(entity.name))

    result = iam_audit.run_audit(iam, [], now, check_last_used=True)

    assert names(result, iam_audit.TAG_DRIFT) == ["policy/tag-says-loose", "role/tag-says-unused"]
    assert names(result, iam_audit.NEVER_USED) == ["role/really-unused"]
    triage = result.findings[iam_audit.NEEDS_TRIAGE]
    assert [(f.entity.name, f.detail) for f in triage] == [("holder", "AWS last use: never")]


def test_last_used_reads_roles_users_and_keys(iam: Any) -> None:
    role(iam, "r")
    user(iam, "u")
    iam.create_access_key(UserName="u")
    entity_role = iam_audit.Entity("role", "r", "arn", "/", {})
    entity_user = iam_audit.Entity("user", "u", "arn", "/", {})
    entity_policy = iam_audit.Entity("policy", "p", "arn", "/", {})
    # moto never records a use, so all of them are "never"
    assert iam_audit.last_used(iam, entity_role) is None
    assert iam_audit.last_used(iam, entity_user) is None
    assert iam_audit.last_used(iam, entity_policy) is None


class TestExclusions:
    @mock_aws
    def test_missing_parameter_is_empty(self) -> None:
        assert iam_audit.load_exclusions(boto3.client("ssm"), "/nope") == []

    def test_no_parameter_name(self) -> None:
        assert iam_audit.load_exclusions(None, "") == []

    @mock_aws
    def test_reads_arns(self) -> None:
        ssm = boto3.client("ssm")
        value = json.dumps([{"arn": "arn:a", "reason": "x"}, {"reason": "no arn"}, "junk"])
        ssm.put_parameter(Name="/ex", Value=value, Type="String")
        assert iam_audit.load_exclusions(ssm, "/ex") == ["arn:a"]

    @mock_aws
    def test_broken_list_is_an_error(self) -> None:
        ssm = boto3.client("ssm")
        ssm.put_parameter(Name="/ex", Value='{"arn": "x"}', Type="String")
        with pytest.raises(ValueError, match="JSON list"):
            iam_audit.load_exclusions(ssm, "/ex")


def test_message_format() -> None:
    result = iam_audit.AuditResult(healthy=3, skipped=2)
    for i in range(35):
        entity = iam_audit.Entity("role", f"r{i:02d}", "arn", "/", {})
        result.findings[iam_audit.NEVER_USED].append(
            iam_audit.Finding(entity, "NotUsed", "NotUsed")
        )
    now = datetime(2025, 7, 28, tzinfo=common.UTC)
    text = iam_audit.format_message(result, "123456789012", "dev", now, max_lines_per_bucket=30)
    assert ":mag: *IAM weekly audit* 2025-07-28" in text
    assert "Never used*: 35" in text
    assert "and 5 more" in text
    assert "Tag does not match AWS" not in text  # the drift section shows only when it has items
    assert "Needs triage* (no `terraform_status` tag): 0\n  _(none)_" in text
    assert "Healthy: 3. Skipped (AWS-owned, other tools, exclusion list): 2." in text


def test_handler_end_to_end(iam: Any, slack_posts: list[tuple[str, str]]) -> None:
    role(iam, "app-never", {"terraform_status": "NotUsed"})
    ssm = boto3.client("ssm")
    ssm.put_parameter(Name="/hook", Value="https://hooks.slack.test/i", Type="SecureString")
    env = {"SLACK_WEBHOOK_PARAMETER": "/hook", "ENVIRONMENT": "stg"}
    context = SimpleNamespace(
        invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:iam-audit"
    )

    result = iam_audit.handler({}, context, env=env)

    assert result["counts"]["never_used"] == 1
    url, text = slack_posts[0]
    assert url == "https://hooks.slack.test/i"
    assert "Account `123456789012`, environment `stg`" in text
    assert "`role/app-never`" in text


def test_account_from_context_without_arn() -> None:
    assert iam_audit.account_from_context(None) == "unknown"
