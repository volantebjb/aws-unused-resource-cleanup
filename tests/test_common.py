from __future__ import annotations

import io
from datetime import date
from typing import Any

import boto3
import pytest
from moto import mock_aws

from cleanup import common, grace, slack

# The real function, saved before the autouse fixture replaces it with a fake
REAL_POST = slack.post


class TestSettings:
    def test_dry_run_is_on_by_default(self) -> None:
        assert common.Settings.from_env({}).dry_run is True

    @pytest.mark.parametrize("word", ["false", "FALSE", "0", "no", " false "])
    def test_dry_run_off_only_with_a_false_word(self, word: str) -> None:
        assert common.Settings.from_env({"DRY_RUN": word}).dry_run is False

    def test_typo_in_dry_run_is_an_error_not_a_delete(self) -> None:
        with pytest.raises(ValueError, match="DRY_RUN"):
            common.Settings.from_env({"DRY_RUN": "flase"})

    def test_keep_tag_can_be_changed(self) -> None:
        settings = common.Settings.from_env(
            {"KEEP_TAG_KEY": "do-not-delete", "KEEP_TAG_VALUE": "1"}
        )
        assert common.is_kept({"do-not-delete": "1"}, settings)
        assert not common.is_kept({"cleanup:keep": "true"}, settings)


class TestEnvInt:
    def test_default_and_value(self) -> None:
        assert common.env_int({}, "N", 5) == 5
        assert common.env_int({"N": "12"}, "N", 5) == 12

    @pytest.mark.parametrize("raw", ["abc", "-1"])
    def test_bad_values_are_errors(self, raw: str) -> None:
        with pytest.raises(ValueError, match="N"):
            common.env_int({"N": raw}, "N", 5, minimum=0)


def test_keep_tag_value_is_not_case_sensitive() -> None:
    settings = common.Settings()
    assert common.is_kept({"cleanup:keep": "TRUE"}, settings)
    assert not common.is_kept({"cleanup:keep": "false"}, settings)
    assert not common.is_kept({}, settings)


class TestReport:
    def test_empty_report(self) -> None:
        text = common.Report("Check", dry_run=True).to_slack_text()
        assert "DRY RUN" in text
        assert "Nothing unused found." in text

    def test_long_groups_are_cut(self) -> None:
        report = common.Report("Check", dry_run=False)
        for i in range(30):
            report.add(f"vol-{i}", common.DELETED)
        text = report.to_slack_text(max_lines_per_action=10)
        assert "LIVE" in text
        assert "*deleted*: 30" in text
        assert "and 20 more" in text
        assert report.summary() == {"check": "Check", "dry_run": False, "counts": {"deleted": 30}}


class TestGrace:
    today = date(2025, 7, 31)

    def test_no_tag_means_mark(self) -> None:
        assert grace.decide({}, self.today, 7).step == "mark"

    def test_bad_or_future_tag_means_mark_again(self) -> None:
        assert grace.decide({grace.MARK_TAG: "soon"}, self.today, 7).step == "mark"
        assert grace.decide({grace.MARK_TAG: "2025-08-14"}, self.today, 7).step == "mark"

    def test_wait_then_delete(self) -> None:
        waiting = grace.decide({grace.MARK_TAG: "2025-07-28"}, self.today, 7)
        assert (waiting.step, waiting.days_left) == ("wait", 4)
        assert grace.decide({grace.MARK_TAG: "2025-07-24"}, self.today, 7).step == "delete"


class TestSlack:
    def test_no_parameter_means_no_post(self, slack_posts: list[tuple[str, str]]) -> None:
        assert slack.send(None, "", "hello") is False
        assert slack_posts == []

    @mock_aws
    def test_url_is_read_from_secure_parameter(self, slack_posts: list[tuple[str, str]]) -> None:
        ssm = boto3.client("ssm")
        ssm.put_parameter(Name="/hook", Value="https://hooks.slack.test/x", Type="SecureString")
        assert slack.send(ssm, "/hook", "hello") is True
        assert slack_posts == [("https://hooks.slack.test/x", "hello")]

    @mock_aws
    def test_non_https_url_is_refused(self) -> None:
        ssm = boto3.client("ssm")
        ssm.put_parameter(Name="/hook", Value="file:///etc/passwd", Type="SecureString")
        with pytest.raises(ValueError, match="https"):
            slack.send(ssm, "/hook", "hello")


class FakeResponse(io.BytesIO):
    def __init__(self, status: int) -> None:
        super().__init__(b"ok")
        self.status = status


def test_real_post_sends_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """Calls the real post function with urlopen replaced, so nothing leaves the machine."""
    sent: list[Any] = []

    def fake_urlopen(request: Any, timeout: int) -> FakeResponse:
        sent.append((request.full_url, request.data, timeout))
        return FakeResponse(200)

    monkeypatch.setattr(slack.urllib.request, "urlopen", fake_urlopen)
    REAL_POST("https://hooks.slack.test/x", "hi")
    assert sent == [("https://hooks.slack.test/x", b'{"text": "hi"}', 10)]

    monkeypatch.setattr(slack.urllib.request, "urlopen", lambda *_, **__: FakeResponse(500))
    with pytest.raises(RuntimeError, match="500"):
        REAL_POST("https://hooks.slack.test/x", "hi")
    with pytest.raises(ValueError, match="https"):
        REAL_POST("http://hooks.slack.test/x", "hi")
