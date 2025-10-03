"""Lambda: delete EBS volumes that are not attached to any instance.

Rules:
- Only volumes in state `available` (not attached).
- A volume with the keep tag (`cleanup:keep=true`) is kept.
- Grace period: the first run tags the volume with today's date (`cleanup:unused-since`).
  The volume is deleted only when that date is GRACE_DAYS (default 7) old.
- When SNAPSHOT_BEFORE_DELETE is true (the default), the Lambda first takes a snapshot and
  deletes the volume only when the snapshot is `completed` (the same run or a later one).
- When a marked volume is attached again, the mark is removed.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import date
from typing import Any

import boto3
from botocore.exceptions import ClientError

from cleanup import common, grace, slack

CHECK = "Unattached EBS volumes"
SNAPSHOT_TAG = "cleanup:snapshot-id"
SOURCE_VOLUME_TAG = "cleanup:source-volume"


def iter_volumes(ec2: Any, filters: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for page in ec2.get_paginator("describe_volumes").paginate(Filters=filters):
        yield from page["Volumes"]


def snapshot_state(ec2: Any, snapshot_id: str) -> str:
    """The state of a snapshot, or "missing" when it is gone."""
    try:
        snaps = ec2.describe_snapshots(SnapshotIds=[snapshot_id])["Snapshots"]
    except ClientError as err:
        if err.response.get("Error", {}).get("Code") == "InvalidSnapshot.NotFound":
            return "missing"
        raise
    return snaps[0]["State"] if snaps else "missing"


def take_snapshot(ec2: Any, volume_id: str) -> str:
    snap = ec2.create_snapshot(
        VolumeId=volume_id,
        Description=f"Taken by the EBS cleanup Lambda before it deletes {volume_id}",
        TagSpecifications=[
            {
                "ResourceType": "snapshot",
                "Tags": [{"Key": SOURCE_VOLUME_TAG, "Value": volume_id}],
            }
        ],
    )
    snapshot_id = snap["SnapshotId"]
    ec2.create_tags(Resources=[volume_id], Tags=[{"Key": SNAPSHOT_TAG, "Value": snapshot_id}])
    return snapshot_id


def delete_with_snapshot(ec2: Any, volume_id: str, tags: dict[str, str]) -> tuple[str, str]:
    """Snapshot, then delete. Returns the report action and detail."""
    snapshot_id = tags.get(SNAPSHOT_TAG, "")
    state = snapshot_state(ec2, snapshot_id) if snapshot_id else "missing"
    if state in ("missing", "error"):
        snapshot_id = take_snapshot(ec2, volume_id)
        state = snapshot_state(ec2, snapshot_id)
    if state != "completed":
        return common.WAITING, f"snapshot {snapshot_id} is {state}; delete on a later run"
    ec2.delete_volume(VolumeId=volume_id)
    return common.DELETED, f"snapshot {snapshot_id} kept"


def clear_marks(ec2: Any, settings: common.Settings, report: common.Report) -> None:
    """Remove the grace tags from volumes that are attached again."""
    filters = [
        {"Name": "status", "Values": ["in-use"]},
        {"Name": "tag-key", "Values": [grace.MARK_TAG]},
    ]
    for volume in iter_volumes(ec2, filters):
        volume_id = volume["VolumeId"]
        if settings.dry_run:
            report.add(volume_id, common.WOULD_UNMARK, "attached again")
            continue
        ec2.delete_tags(
            Resources=[volume_id], Tags=[{"Key": grace.MARK_TAG}, {"Key": SNAPSHOT_TAG}]
        )
        report.add(volume_id, common.UNMARKED, "attached again")


def run(
    ec2: Any,
    settings: common.Settings,
    today: date,
    grace_days: int = 7,
    snapshot_before_delete: bool = True,
) -> common.Report:
    report = common.Report(CHECK, settings.dry_run)
    for volume in iter_volumes(ec2, [{"Name": "status", "Values": ["available"]}]):
        volume_id = volume["VolumeId"]
        tags = common.tags_to_dict(volume.get("Tags"))
        info = f"{volume.get('Size', '?')} GiB {volume.get('VolumeType', '?')}"
        if common.is_kept(tags, settings):
            report.add(volume_id, common.KEPT, f"keep tag; {info}")
            continue
        decision = grace.decide(tags, today, grace_days)
        try:
            if decision.step == "wait":
                report.add(
                    volume_id,
                    common.WAITING,
                    f"unused since {decision.unused_since}, {decision.days_left} days left; {info}",
                )
            elif decision.step == "mark":
                if settings.dry_run:
                    report.add(volume_id, common.WOULD_MARK, info)
                else:
                    ec2.create_tags(
                        Resources=[volume_id],
                        Tags=[{"Key": grace.MARK_TAG, "Value": today.isoformat()}],
                    )
                    report.add(volume_id, common.MARKED, info)
            elif settings.dry_run:
                report.add(volume_id, common.WOULD_DELETE, f"unused since {decision.unused_since}")
            elif snapshot_before_delete:
                action, detail = delete_with_snapshot(ec2, volume_id, tags)
                report.add(volume_id, action, f"{detail}; {info}")
            else:
                ec2.delete_volume(VolumeId=volume_id)
                report.add(volume_id, common.DELETED, f"no snapshot; {info}")
        except ClientError as err:
            report.add(volume_id, common.ERROR, err.response.get("Error", {}).get("Code", str(err)))
    clear_marks(ec2, settings, report)
    return report


def handler(_event: dict[str, Any], _context: Any) -> dict[str, Any]:
    settings = common.Settings.from_env()
    report = run(
        boto3.client("ec2"),
        settings,
        common.utc_now().date(),
        grace_days=common.env_int(os.environ, "GRACE_DAYS", 7, minimum=1),
        snapshot_before_delete=common.env_bool(os.environ, "SNAPSHOT_BEFORE_DELETE", True),
    )
    slack.send(boto3.client("ssm"), settings.slack_webhook_parameter, report.to_slack_text())
    return report.summary()
