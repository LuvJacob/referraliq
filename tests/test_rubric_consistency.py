"""RUBRIC.md and the code must define the same red-flag categories."""

import re
import typing
from pathlib import Path

from pipeline.models import RedFlagId
from pipeline.rules import RED_FLAG_RULES

RUBRIC = (Path(__file__).resolve().parent.parent / "RUBRIC.md").read_text(encoding="utf-8")


def test_red_flag_ids_match_between_rubric_rules_and_schema():
    rubric_ids = set(re.findall(r"^\| (RF\d) \|", RUBRIC, flags=re.MULTILINE))
    assert rubric_ids == set(RED_FLAG_RULES) == set(typing.get_args(RedFlagId))


def test_red_flag_windows_match_rubric():
    # RUBRIC rows look like: | RF1 | name | examples | 7 days |   ("Current" = 2 days in code)
    for rf_id, window in re.findall(r"^\| (RF\d) \|.*\| ([^|]+) \|$", RUBRIC, flags=re.MULTILINE):
        days = int(m.group(1)) if (m := re.match(r"(\d+) days", window.strip())) else 2
        assert RED_FLAG_RULES[rf_id].window_days == days, rf_id
