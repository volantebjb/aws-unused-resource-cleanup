"""Lambda: release Elastic IPs that are not associated with anything.

AWS bills every public IPv4 address, also one that is not in use.

Rules:
- Only addresses with no association and no network interface.
- Addresses that AWS manages for a service (for example a load balancer) are skipped.
- An address with the keep tag (`cleanup:keep=true`) is kept.
- Grace period: the first run tags the address with today's date (`cleanup:unused-since`).
  The address is released only when that date is GRACE_DAYS (default 7) old.
- When a marked address is associated again, the mark is removed.
"""

from __future__ import annotations

import os
from datetime import date
from typing import Any

import boto3
from botocore.exceptions import ClientError

from cleanup import common, grace, slack

CHECK = "Unassociated Elastic IPs"


def is_in_use(address: dict[str, Any]) -> bool:
    return bool(address.get("AssociationId") or address.get("NetworkInterfaceId"))


def unmark(
    ec2: Any, settings: common.Settings, report: common.Report, allocation_id: str, label: str
) -> None:
    if settings.dry_run:
        report.add(label, common.WOULD_UNMARK, "associated again")
        return
    ec2.delete_tags(Resources=[allocation_id], Tags=[{"Key": grace.MARK_TAG}])
    report.add(label, common.UNMARKED, "associated again")


def clean_up(  # noqa: PLR0913
    ec2: Any,
    settings: common.Settings,
    report: common.Report,
    address: dict[str, Any],
    today: date,
    grace_days: int,
) -> None:
    allocation_id = address["AllocationId"]
    label = f"{allocation_id} ({address.get('PublicIp', '?')})"
    tags = common.tags_to_dict(address.get("Tags"))
    if is_in_use(address):
        if grace.MARK_TAG in tags:
            unmark(ec2, settings, report, allocation_id, label)
        return
    if common.is_kept(tags, settings):
        report.add(label, common.KEPT, "keep tag")
        return
    decision = grace.decide(tags, today, grace_days)
    if decision.step == "wait":
        report.add(
            label,
            common.WAITING,
            f"unused since {decision.unused_since}, {decision.days_left} days left",
        )
    elif decision.step == "mark":
        if settings.dry_run:
            report.add(label, common.WOULD_MARK)
        else:
            ec2.create_tags(
                Resources=[allocation_id],
                Tags=[{"Key": grace.MARK_TAG, "Value": today.isoformat()}],
            )
            report.add(label, common.MARKED)
    elif settings.dry_run:
        report.add(label, common.WOULD_DELETE, f"unused since {decision.unused_since}")
    else:
        ec2.release_address(AllocationId=allocation_id)
        report.add(label, common.DELETED, f"released, unused since {decision.unused_since}")


def run(ec2: Any, settings: common.Settings, today: date, grace_days: int = 7) -> common.Report:
    report = common.Report(CHECK, settings.dry_run)
    # DescribeAddresses has no pages: it returns every address of the region at once
    for address in ec2.describe_addresses()["Addresses"]:
        allocation_id = address.get("AllocationId")
        if not allocation_id or address.get("ServiceManaged"):
            continue
        try:
            clean_up(ec2, settings, report, address, today, grace_days)
        except ClientError as err:
            label = f"{allocation_id} ({address.get('PublicIp', '?')})"
            report.add(label, common.ERROR, err.response.get("Error", {}).get("Code", str(err)))
    return report


def handler(_event: dict[str, Any], _context: Any) -> dict[str, Any]:
    settings = common.Settings.from_env()
    report = run(
        boto3.client("ec2"),
        settings,
        common.utc_now().date(),
        grace_days=common.env_int(os.environ, "GRACE_DAYS", 7, minimum=1),
    )
    slack.send(boto3.client("ssm"), settings.slack_webhook_parameter, report.to_slack_text())
    return report.summary()
