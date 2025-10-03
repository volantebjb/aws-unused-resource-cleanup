"""Lambda: delete old manual RDS snapshots.

AWS deletes automated RDS backups by the retention period, but it never deletes a manual
snapshot. Manual snapshots stay after the database is gone, and their storage is billed.

Rules:
- Only manual DB snapshots and manual DB cluster (Aurora) snapshots of this account.
- Only snapshots older than MIN_AGE_DAYS (default 30) and in state `available`.
- The newest KEEP_LATEST (default 1) manual snapshots of each database are always kept.
- A snapshot with the keep tag (`cleanup:keep=true`) is kept.
- Snapshots made by AWS Backup are skipped: AWS Backup deletes them by its own retention.
"""

from __future__ import annotations

import os
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import boto3
from botocore.exceptions import ClientError

from cleanup import common, slack

CHECK = "Old manual RDS snapshots"


@dataclass(frozen=True)
class Snapshot:
    kind: str  # "instance" or "cluster"
    identifier: str
    source: str  # the DB instance or cluster it was taken from
    created: datetime
    status: str
    tags: dict[str, str]
    size_gb: int


def iter_snapshots(rds: Any) -> Iterator[Snapshot]:
    for page in rds.get_paginator("describe_db_snapshots").paginate(SnapshotType="manual"):
        for snap in page["DBSnapshots"]:
            yield Snapshot(
                kind="instance",
                identifier=snap["DBSnapshotIdentifier"],
                source=snap.get("DBInstanceIdentifier", "?"),
                created=snap["SnapshotCreateTime"],
                status=snap.get("Status", ""),
                tags=common.tags_to_dict(snap.get("TagList")),
                size_gb=snap.get("AllocatedStorage", 0),
            )
    for page in rds.get_paginator("describe_db_cluster_snapshots").paginate(SnapshotType="manual"):
        for snap in page["DBClusterSnapshots"]:
            yield Snapshot(
                kind="cluster",
                identifier=snap["DBClusterSnapshotIdentifier"],
                source=snap.get("DBClusterIdentifier", "?"),
                created=snap["SnapshotCreateTime"],
                status=snap.get("Status", ""),
                tags=common.tags_to_dict(snap.get("TagList")),
                size_gb=snap.get("AllocatedStorage", 0),
            )


def delete(rds: Any, snap: Snapshot) -> None:
    if snap.kind == "cluster":
        rds.delete_db_cluster_snapshot(DBClusterSnapshotIdentifier=snap.identifier)
    else:
        rds.delete_db_snapshot(DBSnapshotIdentifier=snap.identifier)


def keep_reason(
    snap: Snapshot, index: int, keep_latest: int, settings: common.Settings
) -> str | None:
    if index < keep_latest:
        return f"newest of {snap.source}"
    if common.is_kept(snap.tags, settings):
        return "keep tag"
    if snap.status != "available":
        return f"status {snap.status}"
    return None


def run(
    rds: Any,
    settings: common.Settings,
    now: datetime,
    min_age_days: int = 30,
    keep_latest: int = 1,
) -> common.Report:
    report = common.Report(CHECK, settings.dry_run)
    cutoff = now - timedelta(days=min_age_days)

    by_source: dict[tuple[str, str], list[Snapshot]] = defaultdict(list)
    for snap in iter_snapshots(rds):
        # AWS Backup snapshots are not "manual", but check the name too, to be safe
        if snap.identifier.startswith("awsbackup:"):
            continue
        by_source[(snap.kind, snap.source)].append(snap)

    for snaps in by_source.values():
        snaps.sort(key=lambda s: s.created, reverse=True)
        for index, snap in enumerate(snaps):
            label = f"{snap.kind}/{snap.identifier}"
            age_days = (now - snap.created).days
            detail = f"from {snap.source}, {age_days} days old, {snap.size_gb} GB"
            if snap.created > cutoff:
                continue
            reason = keep_reason(snap, index, keep_latest, settings)
            if reason:
                report.add(label, common.KEPT, f"{reason}; {detail}")
                continue
            if settings.dry_run:
                report.add(label, common.WOULD_DELETE, detail)
                continue
            try:
                delete(rds, snap)
            except ClientError as err:
                report.add(label, common.ERROR, err.response.get("Error", {}).get("Code", str(err)))
            else:
                report.add(label, common.DELETED, detail)
    return report


def handler(_event: dict[str, Any], _context: Any) -> dict[str, Any]:
    settings = common.Settings.from_env()
    report = run(
        boto3.client("rds"),
        settings,
        common.utc_now(),
        min_age_days=common.env_int(os.environ, "MIN_AGE_DAYS", 30, minimum=1),
        keep_latest=common.env_int(os.environ, "KEEP_LATEST", 1, minimum=0),
    )
    slack.send(boto3.client("ssm"), settings.slack_webhook_parameter, report.to_slack_text())
    return report.summary()
