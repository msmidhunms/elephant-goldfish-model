# SPDX-License-Identifier: Apache-2.0

"""Keep the opt-in review instructions consistent with the external tools."""

from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[2]
RULES = (ROOT / "resources/execution_instructions.md").read_text(encoding="utf-8")
SECTION = RULES.split("## External Goldfish (Opt-In, Claude Code Only)", 1)[1]
SECTION = SECTION.split("\n## ", 1)[0]


@pytest.mark.parametrize("skill", ["egm-review", "egm-review-loop"])
def test_review_skills_use_external_reviewers_only_by_opt_in(skill: str) -> None:
  text = " ".join(
      (ROOT / "skills" / skill / "SKILL.md").read_text(encoding="utf-8").split())
  assert "External Goldfish (opt-in, Claude Code only)" in text
  assert "`.egm/roster.json`" in text and "native Goldfish only" in text


def test_section_names_only_real_scripts_and_options() -> None:
  scripts = set(re.findall(r"external_goldfish/(\w+\.py)", SECTION))
  assert scripts == {"dispatch.py", "review.py"}
  source = (ROOT / "external_goldfish/review.py").read_text(encoding="utf-8")
  options = set(re.findall(r"(--[a-z]+)", SECTION))
  assert options == {"--reviewer", "--lines", "--context"}
  assert all(f'"{option}"' in source for option in options)


def test_consent_defaults_to_native_reviewers() -> None:
  text = " ".join(SECTION.split())
  assert 'Option 0 `"Use native reviewers only"`' in text
  assert "so it is not consent" in text
  assert "If no one can answer, use native Goldfish" in text
