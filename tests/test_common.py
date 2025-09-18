from __future__ import annotations

import pytest

from cleanup import common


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
