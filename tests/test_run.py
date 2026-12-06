# SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path

from keel.client import Client
from keel.cli import main
from tests.world import World

BOARD = """
version: 1
project:
  owner: RK905
  owner_type: user
  number: 1
  title: keel
repositories:
  - owner: RK905
    name: keel
    area: Core
fields:
  - name: Status
    type: single_select
    options:
      - {name: Backlog, color: GRAY}
      - {name: In progress, color: YELLOW}
      - {name: Done, color: GREEN}
  - name: Area
    type: single_select
    options:
      - {name: Core, color: BLUE}
      - {name: Docs, color: GRAY}
  - name: Done
    type: date
views:
  - {name: Board, layout: board}
rules:
  area_field: Area
  done_field: Done
  require_linked_issue: true
  exempt_authors: [dependabot]
"""


def write_board(tmp_path: Path, text: str = BOARD) -> Path:
    path = tmp_path / "board.yaml"
    path.write_text(text)
    return path


def status_field() -> dict:
    return {
        "id": "FS",
        "name": "Status",
        "type": "single_select",
        "options": {"Backlog": "OB", "In progress": "OI", "Done": "OD"},
    }


def seed(world: World) -> None:
    world.projects.append(
        {
            "id": "P1",
            "number": 1,
            "title": "keel",
            "fields": [status_field(), {"id": "FD", "name": "Done", "type": "date", "options": {}}],
            "views": [],
            "items": [],
        }
    )
    world.repos["RK905/keel"] = {
        "issues": [
            {
                "id": "ISSUE4",
                "number": 4,
                "title": "Tighten the client",
                "state": "OPEN",
                "body": "",
                "author": "rayen",
                "labels": [],
                "closedAt": None,
            }
        ],
        "pulls": [],
    }


def test_apply_is_idempotent_and_never_rewrites_select_options(tmp_path: Path, capsys) -> None:
    world = World()
    seed(world)
    path = write_board(tmp_path)
    client = Client("test-token", transport=world)
    assert main(["apply", "--board", str(path)], client=client) == 0
    names = [name for name, _ in world.mutations]
    assert names == ["CreateField", "CreateView", "AddItem", "SetField", "SetField"]
    for name, variables in world.mutations:
        if name != "CreateField":
            assert "singleSelectOptions" not in json.dumps(variables)
    created = next(field for field in world.projects[0]["fields"] if field["name"] == "Area")
    assert set(created["options"]) == {"Core", "Docs"}
    item = world.projects[0]["items"][0]
    assert item["status"] == "Backlog"
    assert item["area"] == "Core"
    out = capsys.readouterr().out
    assert "+ field 'Area'" in out
    assert "+ issue RK905/keel#4" in out

    world.calls.clear()
    assert main(["apply", "--board", str(path)], client=client) == 0
    assert world.mutations == []
    assert "board matches the file" in capsys.readouterr().out


def test_plan_does_not_write_and_reports_a_missing_option(tmp_path: Path, capsys) -> None:
    world = World()
    seed(world)
    world.projects[0]["fields"][0]["options"] = {"Done": "OD"}
    path = write_board(tmp_path)
    client = Client("test-token", transport=world)
    assert main(["plan", "--board", str(path)], client=client) == 1
    assert world.mutations == []
    out = capsys.readouterr().out
    assert "missing 'Backlog'" in out
    assert "will not write" in out


def test_apply_does_not_replace_options_on_a_field_that_exists(tmp_path: Path) -> None:
    world = World()
    seed(world)
    world.projects[0]["fields"][0]["options"] = {"Done": "OD"}
    # The card work is irrelevant here: stop before any card write.
    path = write_board(tmp_path)
    client = Client("test-token", transport=world)
    main(["apply", "--board", str(path), "--max-writes", "1"], client=client)
    assert [name for name, _ in world.mutations] == ["CreateField"]
    assert world.mutations[0][1]["input"]["name"] == "Area"
    assert world.projects[0]["fields"][0]["options"] == {"Done": "OD"}


def test_max_writes_stops_before_a_partial_card(tmp_path: Path, capsys) -> None:
    world = World()
    seed(world)
    path = write_board(tmp_path)
    client = Client("test-token", transport=world)
    assert main(["apply", "--board", str(path), "--max-writes", "1"], client=client) == 1
    assert [name for name, _ in world.mutations] == ["CreateField"]
    assert world.projects[0]["items"] == []
    assert "stopped after 1 write" in capsys.readouterr().out


def test_closed_card_is_marked_done_with_its_close_date(tmp_path: Path) -> None:
    world = World()
    seed(world)
    world.repos["RK905/keel"]["issues"] = []
    world.projects[0]["items"].append(
        {
            "id": "CARD",
            "content_id": "ISSUE2",
            "kind": "issue",
            "repo": "RK905/keel",
            "number": 2,
            "state": "CLOSED",
            "title": "Shipped",
            "labels": [],
            "status": "Backlog",
            "area": "Core",
            "done": None,
            "closedAt": "2026-12-01T00:00:00Z",
        }
    )
    path = write_board(tmp_path)
    client = Client("test-token", transport=world)
    assert main(["apply", "--board", str(path)], client=client) == 0
    item = world.projects[0]["items"][0]
    assert item["status"] == "Done"
    assert item["done"] == "2026-12-01"
    sent = [variables["input"]["value"] for name, variables in world.mutations if name == "SetField"]
    assert {"singleSelectOptionId": "OD"} in sent
    assert {"date": "2026-12-01"} in sent


def test_plan_flags_an_unlinked_pull_and_accepts_a_real_link(tmp_path: Path, capsys) -> None:
    world = World()
    seed(world)
    world.repos["RK905/keel"]["issues"] = []
    pulls = [
        _pull("P9", 9, "someone", "please review"),
        _pull("P10", 10, "someone", "Closes #10"),
        _pull("P11", 11, "dependabot[bot]", "bump pyyaml"),
        _pull("P12", 12, "someone", "Refs acme/keel#12"),
    ]
    world.repos["RK905/keel"]["pulls"] = pulls
    world.projects[0]["fields"].append(
        {"id": "FA", "name": "Area", "type": "single_select", "options": {"Core": "OC", "Docs": "OO"}}
    )
    world.projects[0]["views"].append({"id": "VB", "name": "Board", "layout": "BOARD_LAYOUT", "filter": ""})
    for pull in pulls:
        world.projects[0]["items"].append(
            {
                "id": "C" + pull["id"],
                "content_id": pull["id"],
                "kind": "pull",
                "repo": "RK905/keel",
                "number": pull["number"],
                "state": "OPEN",
                "title": pull["title"],
                "labels": [],
                "status": "In progress",
                "area": "Core",
                "done": None,
                "closedAt": None,
            }
        )
    path = write_board(tmp_path)
    client = Client("test-token", transport=world)
    assert main(["plan", "--board", str(path)], client=client) == 1
    assert world.mutations == []
    out = capsys.readouterr().out
    assert "pull RK905/keel#9 has no linked issue" in out
    assert "pull RK905/keel#10" not in out
    assert "pull RK905/keel#11" not in out
    assert "pull RK905/keel#12" not in out


def test_sync_adds_one_issue(tmp_path: Path, capsys) -> None:
    world = World()
    seed(world)
    world.projects[0]["fields"].append(
        {"id": "FA", "name": "Area", "type": "single_select", "options": {"Core": "OC", "Docs": "OO"}}
    )
    world.projects[0]["views"].append({"id": "VB", "name": "Board", "layout": "BOARD_LAYOUT", "filter": ""})
    path = write_board(tmp_path)
    client = Client("test-token", transport=world)
    code = main(["sync", "--board", str(path), "--repo", "RK905/keel", "--number", "4"], client=client)
    assert code == 0
    assert [name for name, _ in world.mutations] == ["AddItem", "SetField", "SetField"]
    assert world.projects[0]["items"][0]["status"] == "Backlog"
    assert "+ issue RK905/keel#4" in capsys.readouterr().out


def test_creating_a_project_does_not_rewrite_the_default_status_field(tmp_path: Path, capsys) -> None:
    world = World()
    world.repos["RK905/keel"] = {"issues": [], "pulls": []}
    text = BOARD.replace("  number: 1\n", "")
    path = write_board(tmp_path, text)
    client = Client("test-token", transport=world)
    assert main(["apply", "--board", str(path)], client=client) == 1
    names = [name for name, _ in world.mutations]
    assert names[0] == "CreateProject"
    assert "Status" not in {variables["input"]["name"] for name, variables in world.mutations if name == "CreateField"}
    out = capsys.readouterr().out
    assert "add project.number: 1" in out
    assert "missing 'Backlog'" in out
    assert world.projects[0]["fields"][0]["options"].keys() == {"Todo", "In Progress", "Done"}


def test_area_rule_matches_a_label(tmp_path: Path) -> None:
    world = World()
    seed(world)
    world.repos["RK905/keel"]["issues"][0]["labels"] = ["docs"]
    text = BOARD.replace(
        "    area: Core\n",
        "    area: Core\n    area_rules:\n      - {match: docs, area: Docs}\n",
    )
    path = write_board(tmp_path, text)
    client = Client("test-token", transport=world)
    assert main(["apply", "--board", str(path)], client=client) == 0
    assert world.projects[0]["items"][0]["area"] == "Docs"


def _pull(node_id: str, number: int, author: str, body: str) -> dict:
    return {
        "id": node_id,
        "number": number,
        "title": f"change {number}",
        "state": "OPEN",
        "body": body,
        "author": author,
        "labels": [],
        "closedAt": None,
    }
