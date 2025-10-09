from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Any

import boto3
import pytest
from moto import mock_aws

from cleanup import common, elastic_ips, grace

LIVE = common.Settings(dry_run=False)
DRY = common.Settings(dry_run=True)
TODAY = date(2025, 7, 31)


@pytest.fixture
def ec2() -> Iterator[Any]:
    with mock_aws():
        yield boto3.client("ec2")


def address(ec2: Any, tags: dict[str, str] | None = None) -> str:
    allocation_id = ec2.allocate_address(Domain="vpc")["AllocationId"]
    if tags:
        ec2.create_tags(
            Resources=[allocation_id], Tags=[{"Key": k, "Value": v} for k, v in tags.items()]
        )
    return allocation_id


def allocation_ids(ec2: Any) -> set[str]:
    return {a["AllocationId"] for a in ec2.describe_addresses()["Addresses"]}


def tags_of(ec2: Any, allocation_id: str) -> dict[str, str]:
    found = ec2.describe_addresses(AllocationIds=[allocation_id])["Addresses"][0]
    return common.tags_to_dict(found.get("Tags"))


def associate(ec2: Any, allocation_id: str) -> None:
    image_id = ec2.describe_images()["Images"][0]["ImageId"]
    instance = ec2.run_instances(ImageId=image_id, MinCount=1, MaxCount=1)["Instances"][0]
    ec2.associate_address(AllocationId=allocation_id, InstanceId=instance["InstanceId"])


def test_dry_run_changes_nothing(ec2: Any) -> None:
    new = address(ec2)
    old = address(ec2, {grace.MARK_TAG: "2025-07-14"})
    report = elastic_ips.run(ec2, DRY, TODAY, grace_days=7)
    assert report.counts() == {"would mark": 1, "would delete": 1}
    assert allocation_ids(ec2) == {new, old}
    assert grace.MARK_TAG not in tags_of(ec2, new)


def test_mark_wait_release(ec2: Any) -> None:
    new = address(ec2)
    waiting = address(ec2, {grace.MARK_TAG: "2025-07-28"})
    old = address(ec2, {grace.MARK_TAG: "2025-07-14"})
    report = elastic_ips.run(ec2, LIVE, TODAY, grace_days=7)
    assert report.counts() == {"marked": 1, "waiting": 1, "deleted": 1}
    assert allocation_ids(ec2) == {new, waiting}
    assert old not in allocation_ids(ec2)
    assert tags_of(ec2, new)[grace.MARK_TAG] == "2025-07-31"


def test_keep_tag(ec2: Any) -> None:
    kept = address(ec2, {"cleanup:keep": "true", grace.MARK_TAG: "2024-08-14"})
    report = elastic_ips.run(ec2, LIVE, TODAY, grace_days=7)
    assert report.counts() == {"kept": 1}
    assert kept in allocation_ids(ec2)


def test_associated_address_is_kept_and_unmarked(ec2: Any) -> None:
    used = address(ec2, {grace.MARK_TAG: "2024-08-14"})
    associate(ec2, used)
    assert elastic_ips.run(ec2, DRY, TODAY).counts() == {"would unmark": 1}
    assert elastic_ips.run(ec2, LIVE, TODAY).counts() == {"unmarked": 1}
    assert used in allocation_ids(ec2)
    assert grace.MARK_TAG not in tags_of(ec2, used)


def test_service_managed_addresses_are_skipped() -> None:
    class FakeEc2:
        def describe_addresses(self) -> dict[str, Any]:
            return {"Addresses": [{"AllocationId": "eipalloc-1", "ServiceManaged": "alb"}]}

    assert elastic_ips.run(FakeEc2(), LIVE, TODAY).items == []


def test_handler(ec2: Any) -> None:
    address(ec2)
    result = elastic_ips.handler({}, None)
    assert result == {"check": elastic_ips.CHECK, "dry_run": True, "counts": {"would mark": 1}}
