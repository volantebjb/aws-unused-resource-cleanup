from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import boto3
import pytest
from moto import mock_aws

from cleanup import iam_audit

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

    result = iam_audit.run_audit(iam, [])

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
    result = iam_audit.run_audit(iam, exclusions)

    assert result.skipped == 11
    assert names(result, iam_audit.NEEDS_TRIAGE) == ["role/real-one"]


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
