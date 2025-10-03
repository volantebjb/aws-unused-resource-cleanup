from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import boto3
import pytest
from moto import mock_aws

from cleanup import common, rds_snapshots

LIVE = common.Settings(dry_run=False)
DRY = common.Settings(dry_run=True)


@pytest.fixture
def rds() -> Iterator[Any]:
    with mock_aws():
        client = boto3.client("rds")
        client.create_db_instance(
            DBInstanceIdentifier="orders-db",
            DBInstanceClass="db.t3.micro",
            Engine="postgres",
            AllocatedStorage=20,
            MasterUsername="admin_user",
            MasterUserPassword="not-a-real-password",
        )
        yield client


def snapshot(rds: Any, name: str, tags: dict[str, str] | None = None) -> None:
    rds.create_db_snapshot(
        DBInstanceIdentifier="orders-db",
        DBSnapshotIdentifier=name,
        Tags=[{"Key": k, "Value": v} for k, v in (tags or {}).items()],
    )
    # Different create times, so "newest" is clear
    time.sleep(0.01)


def snapshot_names(rds: Any) -> set[str]:
    return {
        s["DBSnapshotIdentifier"]
        for s in rds.describe_db_snapshots(SnapshotType="manual")["DBSnapshots"]
    }


def later(days: int) -> Any:
    """moto stamps snapshots with the real time, so the test moves "now" forward instead."""
    return common.utc_now() + timedelta(days=days)


def test_dry_run_deletes_nothing(rds: Any) -> None:
    for name in ("snap-1", "snap-2", "snap-3"):
        snapshot(rds, name)
    report = rds_snapshots.run(rds, DRY, later(60), min_age_days=30, keep_latest=1)
    assert report.counts() == {"would delete": 2, "kept": 1}
    assert snapshot_names(rds) == {"snap-1", "snap-2", "snap-3"}


def test_live_deletes_old_but_keeps_newest_and_tagged(rds: Any) -> None:
    snapshot(rds, "snap-old")
    snapshot(rds, "snap-tagged", {"cleanup:keep": "true"})
    snapshot(rds, "snap-newest")
    report = rds_snapshots.run(rds, LIVE, later(60), min_age_days=30, keep_latest=1)
    assert report.counts() == {"deleted": 1, "kept": 2}
    assert snapshot_names(rds) == {"snap-tagged", "snap-newest"}


def test_young_snapshots_are_not_touched(rds: Any) -> None:
    snapshot(rds, "snap-a")
    snapshot(rds, "snap-b")
    report = rds_snapshots.run(rds, LIVE, later(10), min_age_days=30, keep_latest=0)
    assert report.items == []
    assert snapshot_names(rds) == {"snap-a", "snap-b"}


def test_keep_latest_zero_deletes_all_old(rds: Any) -> None:
    snapshot(rds, "snap-a")
    snapshot(rds, "snap-b")
    rds_snapshots.run(rds, LIVE, later(60), min_age_days=30, keep_latest=0)
    assert snapshot_names(rds) == set()


def test_cluster_snapshots(rds: Any) -> None:
    rds.create_db_cluster(
        DBClusterIdentifier="billing",
        Engine="aurora-postgresql",
        MasterUsername="admin_user",
        MasterUserPassword="not-a-real-password",
    )
    for name in ("billing-1", "billing-2"):
        rds.create_db_cluster_snapshot(
            DBClusterIdentifier="billing", DBClusterSnapshotIdentifier=name
        )
        time.sleep(0.01)
    report = rds_snapshots.run(rds, LIVE, later(60), min_age_days=30, keep_latest=1)
    assert ("cluster/billing-1", common.DELETED) in [
        (i.resource_id, i.action) for i in report.items
    ]
    left = rds.describe_db_cluster_snapshots(SnapshotType="manual")["DBClusterSnapshots"]
    assert [s["DBClusterSnapshotIdentifier"] for s in left] == ["billing-2"]


def test_delete_error_is_reported_and_the_run_goes_on(rds: Any) -> None:
    snapshot(rds, "snap-1")
    snapshot(rds, "snap-2")
    snapshot(rds, "snap-3")

    calls: list[str] = []
    real_delete = rds.delete_db_snapshot

    def flaky_delete(DBSnapshotIdentifier: str) -> Any:  # noqa: N803 (the boto3 argument name)
        calls.append(DBSnapshotIdentifier)
        if DBSnapshotIdentifier == "snap-1":
            raise rds.exceptions.DBSnapshotNotFoundFault(
                {"Error": {"Code": "DBSnapshotNotFound", "Message": "gone"}}, "DeleteDBSnapshot"
            )
        return real_delete(DBSnapshotIdentifier=DBSnapshotIdentifier)

    rds.delete_db_snapshot = flaky_delete
    report = rds_snapshots.run(rds, LIVE, later(60), min_age_days=30, keep_latest=1)
    assert report.counts() == {"error": 1, "deleted": 1, "kept": 1}
    assert sorted(calls) == ["snap-1", "snap-2"]


def test_handler_reads_env_and_posts_to_slack(
    rds: Any, monkeypatch: pytest.MonkeyPatch, slack_posts: list[tuple[str, str]]
) -> None:
    snapshot(rds, "snap-1")
    boto3.client("ssm").put_parameter(
        Name="/cleanup/slack", Value="https://hooks.slack.test/a", Type="SecureString"
    )
    monkeypatch.setenv("SLACK_WEBHOOK_PARAMETER", "/cleanup/slack")
    monkeypatch.setenv("MIN_AGE_DAYS", "1")
    result = rds_snapshots.handler({}, None)
    # The snapshot is seconds old, so nothing is found. DRY_RUN is not set, so dry run is on
    assert result == {"check": rds_snapshots.CHECK, "dry_run": True, "counts": {}}
    assert len(slack_posts) == 1
    assert "DRY RUN" in slack_posts[0][1]
