# SPDX-License-Identifier: Apache-2.0
from pathlib import Path

import pytest

from keel.errors import KeelError
from keel.github import field_input
from keel.load import Field, load_board

ROOT = Path(__file__).resolve().parents[1]

VALID = """
version: 1
project:
  owner: RK905
  owner_type: user
  title: keel
repositories: []
fields:
  - name: Status
    type: single_select
    options:
      - {name: Backlog, color: GRAY}
      - {name: In progress, color: YELLOW}
      - {name: Done, color: GREEN}
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "board.yaml"
    path.write_text(text)
    return path


def test_shipped_board_is_valid() -> None:
    board = load_board(ROOT / "board.yaml")
    assert board.project.owner == "RK905"
    assert board.rules.opened == "Todo"
    assert board.rules.opened_pr == "In Progress"
    assert board.rules.require_linked_issue is True


def test_valid_board_uses_the_default_rules(tmp_path: Path) -> None:
    board = load_board(write(tmp_path, VALID))
    assert board.rules.closed == "Done"
    assert board.rules.area_field == ""
    assert board.project.number is None


def test_rejects_anchors_and_duplicate_keys(tmp_path: Path) -> None:
    with pytest.raises(KeelError, match="anchors"):
        load_board(write(tmp_path, "value: &name keel\nother: *name\n"))
    with pytest.raises(KeelError, match="duplicate key"):
        load_board(write(tmp_path, VALID.replace("owner: RK905", "owner: RK905\n  owner: other")))


def test_rejects_a_boolean_where_a_name_belongs(tmp_path: Path) -> None:
    text = VALID.replace("name: Backlog", "name: No")
    with pytest.raises(KeelError, match="quote this value"):
        load_board(write(tmp_path, text))


def test_rejects_unknown_keys_and_a_status_that_is_not_an_option(tmp_path: Path) -> None:
    with pytest.raises(KeelError, match="unknown key"):
        load_board(write(tmp_path, VALID + "extra: true\n"))
    with pytest.raises(KeelError, match="not an option"):
        load_board(write(tmp_path, VALID + "rules:\n  opened: Later\n"))


def test_rejects_a_file_over_the_size_limit(tmp_path: Path) -> None:
    path = write(tmp_path, VALID)
    path.write_bytes(path.read_bytes() + b"\n" + b"x" * (256 * 1024))
    with pytest.raises(KeelError, match="larger than"):
        load_board(path)


def test_iteration_field_dates_are_explicit() -> None:
    field = Field("Sprint", "iteration", (), "2026-01-05", 14, 2, "Sprint")
    body = field_input("P", field)
    iterations = body["iterationConfiguration"]["iterations"]
    assert [item["startDate"] for item in iterations] == ["2026-01-05", "2026-01-19"]
    assert iterations[0]["title"] == "Sprint 1"
