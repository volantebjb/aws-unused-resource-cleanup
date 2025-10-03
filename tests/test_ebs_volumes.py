from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Any

import boto3
import pytest
from moto import mock_aws

from cleanup import common, ebs_volumes, grace

LIVE = common.Settings(dry_run=False)
DRY = common.Settings(dry_run=True)
TODAY = date(2025, 7, 31)


@pytest.fixture
def ec2() -> Iterator[Any]:
    with mock_aws():
        yield boto3.client("ec2")


def volume(ec2: Any, tags: dict[str, str] | None = None) -> str:
    kwargs: dict[str, Any] = {"AvailabilityZone": "us-east-1a", "Size": 8}
    if tags:
        kwargs["TagSpecifications"] = [
            {"ResourceType": "volume", "Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}
        ]
    return ec2.create_volume(**kwargs)["VolumeId"]


def tags_of(ec2: Any, volume_id: str) -> dict[str, str]:
    vol = ec2.describe_volumes(VolumeIds=[volume_id])["Volumes"][0]
    return common.tags_to_dict(vol.get("Tags"))


def volume_ids(ec2: Any) -> set[str]:
    return {v["VolumeId"] for v in ec2.describe_volumes()["Volumes"]}


def our_snapshots(ec2: Any) -> list[dict[str, Any]]:
    """Snapshots the Lambda took. moto also has snapshots of its built-in AMIs."""
    filters = [{"Name": "tag-key", "Values": [ebs_volumes.SOURCE_VOLUME_TAG]}]
    return ec2.describe_snapshots(OwnerIds=["self"], Filters=filters)["Snapshots"]


def attached_volume(ec2: Any, tags: dict[str, str] | None = None) -> str:
    image_id = ec2.describe_images()["Images"][0]["ImageId"]
    instance = ec2.run_instances(ImageId=image_id, MinCount=1, MaxCount=1)["Instances"][0]
    volume_id = volume(ec2, tags)
    ec2.attach_volume(VolumeId=volume_id, InstanceId=instance["InstanceId"], Device="/dev/sdf")
    return volume_id


def test_dry_run_changes_nothing(ec2: Any) -> None:
    new = volume(ec2)
    old = volume(ec2, {grace.MARK_TAG: "2025-07-14"})
    report = ebs_volumes.run(ec2, DRY, TODAY, grace_days=7)
    assert report.counts() == {"would mark": 1, "would delete": 1}
    assert {new, old} <= volume_ids(ec2)
    assert grace.MARK_TAG not in tags_of(ec2, new)


def test_first_live_run_only_marks(ec2: Any) -> None:
    vol = volume(ec2)
    report = ebs_volumes.run(ec2, LIVE, TODAY, grace_days=7)
    assert report.counts() == {"marked": 1}
    assert tags_of(ec2, vol)[grace.MARK_TAG] == "2025-07-31"


def test_waits_inside_grace_period(ec2: Any) -> None:
    vol = volume(ec2, {grace.MARK_TAG: "2025-07-28"})
    report = ebs_volumes.run(ec2, LIVE, TODAY, grace_days=7)
    assert report.counts() == {"waiting": 1}
    assert vol in volume_ids(ec2)


def test_after_grace_takes_snapshot_then_deletes(ec2: Any) -> None:
    vol = volume(ec2, {grace.MARK_TAG: "2025-07-14"})
    report = ebs_volumes.run(ec2, LIVE, TODAY, grace_days=7)
    assert report.counts() == {"deleted": 1}
    assert vol not in volume_ids(ec2)
    snaps = our_snapshots(ec2)
    assert [common.tags_to_dict(s.get("Tags")) for s in snaps] == [
        {ebs_volumes.SOURCE_VOLUME_TAG: vol}
    ]


def test_pending_snapshot_waits_for_a_later_run(ec2: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    vol = volume(ec2, {grace.MARK_TAG: "2025-07-14"})
    monkeypatch.setattr(ebs_volumes, "snapshot_state", lambda *_: "pending")
    report = ebs_volumes.run(ec2, LIVE, TODAY, grace_days=7)
    assert report.counts() == {"waiting": 1}
    assert vol in volume_ids(ec2)
    # The snapshot id is saved on the volume, so the next run does not take a second one
    snapshot_id = tags_of(ec2, vol)[ebs_volumes.SNAPSHOT_TAG]

    monkeypatch.undo()
    ebs_volumes.run(ec2, LIVE, TODAY, grace_days=7)
    assert vol not in volume_ids(ec2)
    assert [s["SnapshotId"] for s in our_snapshots(ec2)] == [snapshot_id]


def test_delete_without_snapshot(ec2: Any) -> None:
    volume(ec2, {grace.MARK_TAG: "2025-07-14"})
    report = ebs_volumes.run(ec2, LIVE, TODAY, grace_days=7, snapshot_before_delete=False)
    assert report.counts() == {"deleted": 1}
    assert our_snapshots(ec2) == []


def test_keep_tag_wins(ec2: Any) -> None:
    vol = volume(ec2, {grace.MARK_TAG: "2025-07-14", "cleanup:keep": "true"})
    report = ebs_volumes.run(ec2, LIVE, TODAY, grace_days=7)
    assert report.counts() == {"kept": 1}
    assert vol in volume_ids(ec2)


def test_attached_volumes_are_never_touched_and_lose_old_marks(ec2: Any) -> None:
    vol = attached_volume(ec2, {grace.MARK_TAG: "2025-06-14"})
    dry = ebs_volumes.run(ec2, DRY, TODAY, grace_days=7)
    assert [(i.resource_id, i.action) for i in dry.items] == [(vol, common.WOULD_UNMARK)]
    report = ebs_volumes.run(ec2, LIVE, TODAY, grace_days=7)
    assert [(i.resource_id, i.action) for i in report.items] == [(vol, common.UNMARKED)]
    assert grace.MARK_TAG not in tags_of(ec2, vol)
    assert vol in volume_ids(ec2)


def test_handler(ec2: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    volume(ec2)
    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setenv("GRACE_DAYS", "3")
    result = ebs_volumes.handler({}, None)
    assert result == {"check": ebs_volumes.CHECK, "dry_run": False, "counts": {"marked": 1}}
