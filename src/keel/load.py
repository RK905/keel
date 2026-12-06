# SPDX-License-Identifier: Apache-2.0
"""Read board.yaml. Nothing in this module talks to GitHub."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from keel.errors import KeelError

MAX_BYTES = 256 * 1024
COLORS = frozenset({"GRAY", "BLUE", "GREEN", "YELLOW", "ORANGE", "RED", "PINK", "PURPLE"})
FIELD_TYPES = frozenset({"single_select", "date", "text", "number", "iteration"})
LAYOUTS = frozenset({"board", "table", "roadmap"})
LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
REPO_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ConfigError(KeelError):
    """The board file is missing or invalid."""


@dataclass(frozen=True)
class Option:
    name: str
    color: str
    description: str


@dataclass(frozen=True)
class Field:
    name: str
    type: str
    options: tuple[Option, ...] = ()
    start: str | None = None
    duration_days: int | None = None
    count: int | None = None
    title_prefix: str = ""


@dataclass(frozen=True)
class Repo:
    owner: str
    name: str
    area: str | None
    area_rules: tuple[tuple[str, str], ...]

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"


@dataclass(frozen=True)
class View:
    name: str
    layout: str
    filter: str


@dataclass(frozen=True)
class Rules:
    status_field: str
    opened: str
    opened_pr: str
    closed: str
    area_field: str
    done_field: str
    require_linked_issue: bool
    exempt_authors: tuple[str, ...]


@dataclass(frozen=True)
class Project:
    owner: str
    owner_type: str
    title: str
    number: int | None


@dataclass(frozen=True)
class Board:
    path: str
    project: Project
    repositories: tuple[Repo, ...]
    fields: tuple[Field, ...]
    views: tuple[View, ...]
    rules: Rules

    def field(self, name: str) -> Field | None:
        for item in self.fields:
            if item.name == name:
                return item
        return None

    def repo_for(self, full_name: str) -> Repo | None:
        owner, _, name = full_name.partition("/")
        for repo in self.repositories:
            if repo.owner.casefold() == owner.casefold() and repo.name.casefold() == name.casefold():
                return repo
        return None


class _Loader(yaml.SafeLoader):
    """Refuse the YAML features that hide what a value is."""

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self.depth = 0

    def compose_node(self, parent: object, index: object) -> yaml.Node:
        if self.check_event(yaml.events.AliasEvent):
            raise ConfigError("YAML aliases are not allowed")
        if self.depth > 16:
            raise ConfigError("YAML is nested too deeply")
        self.depth += 1
        try:
            node = super().compose_node(parent, index)
        finally:
            self.depth -= 1
        if getattr(node, "anchor", None):
            raise ConfigError("YAML anchors are not allowed")
        return node

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[object, object]:
        mapping: dict[object, object] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise ConfigError("mapping keys must be strings")
            if key in mapping:
                raise ConfigError(f"duplicate key {key!r}")
            if key == "<<":
                raise ConfigError("YAML merge keys are not allowed")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def load_board(path: str | Path) -> Board:
    file = Path(path)
    try:
        raw = file.read_bytes()
    except OSError as exc:
        raise ConfigError(f"cannot read {file}: {exc.strerror}") from exc
    if len(raw) > MAX_BYTES:
        raise ConfigError(f"{file}: file is larger than {MAX_BYTES} bytes")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{file}: file is not UTF-8") from exc
    try:
        data = yaml.load(text, Loader=_Loader)  # noqa: S506 - the loader rejects aliases, anchors, and merges
    except ConfigError as exc:
        raise ConfigError(f"{file}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"{file}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{file}: the file must be a mapping")
    return _board(str(file), data)


def _board(filename: str, data: dict[object, object]) -> Board:
    def fail(path: str, message: str) -> None:
        where = f"{filename}: {path}" if path else filename
        raise ConfigError(f"{where}: {message}")

    _unknown(data, "", {"version", "project", "repositories", "fields", "views", "rules"}, fail)
    if type(data.get("version")) is not int or data.get("version") != 1:
        fail("version", "must be 1")
    project = _project(data.get("project"), fail)
    repos = tuple(
        _repo(entry, f"repositories[{index}]", fail)
        for index, entry in enumerate(_as_list(data.get("repositories"), "repositories", 40, fail))
    )
    fields = tuple(
        _field(entry, f"fields[{index}]", fail)
        for index, entry in enumerate(_as_list(data.get("fields"), "fields", 30, fail))
    )
    views = tuple(
        _view(entry, f"views[{index}]", fail)
        for index, entry in enumerate(_as_list(data.get("views", []), "views", 15, fail))
    )
    rules = _rules(data.get("rules", {}), fail)
    _cross_check(fields, views, repos, rules, fail)
    return Board(filename, project, repos, fields, views, rules)


def _cross_check(
    fields: tuple[Field, ...],
    views: tuple[View, ...],
    repos: tuple[Repo, ...],
    rules: Rules,
    fail: object,
) -> None:
    names = [field.name for field in fields]
    if len(names) != len(set(names)):
        fail("fields", "two fields share a name")
    view_names = [view.name for view in views]
    if len(view_names) != len(set(view_names)):
        fail("views", "two views share a name")
    repo_names = [repo.full_name.casefold() for repo in repos]
    if len(repo_names) != len(set(repo_names)):
        fail("repositories", "the same repository is listed twice")
    status = _must_field(fields, rules.status_field, "rules.status_field", "single_select", fail)
    for label, value in (
        ("rules.opened", rules.opened),
        ("rules.opened_pr", rules.opened_pr),
        ("rules.closed", rules.closed),
    ):
        if value not in {option.name for option in status.options}:
            fail(label, f"{value!r} is not an option of {status.name!r}")
    if rules.area_field:
        area = _must_field(fields, rules.area_field, "rules.area_field", "single_select", fail)
        allowed = {option.name for option in area.options}
        for index, repo in enumerate(repos):
            for name in [repo.area, *(area_name for _, area_name in repo.area_rules)]:
                if name is not None and name not in allowed:
                    fail(f"repositories[{index}]", f"area {name!r} is not an option of {area.name!r}")
    elif any(repo.area or repo.area_rules for repo in repos):
        fail("rules.area_field", "set it to the single-select field that holds Area")
    if rules.done_field:
        _must_field(fields, rules.done_field, "rules.done_field", "date", fail)


def _must_field(fields: tuple[Field, ...], name: str, path: str, kind: str, fail: object) -> Field:
    found = next((field for field in fields if field.name == name), None)
    if found is None:
        fail(path, f"{name!r} is not a field in this file")
    assert found is not None
    if found.type != kind:
        fail(path, f"{name!r} must be a {kind} field")
    return found


def _project(value: object, fail: object) -> Project:
    data = _as_map(value, "project", fail)
    _unknown(data, "project", {"owner", "owner_type", "title", "number"}, fail)
    owner = _plain(data.get("owner"), "project.owner", 39, fail)
    if not LOGIN.fullmatch(owner):
        fail("project.owner", "is not a GitHub login")
    owner_type = data.get("owner_type")
    if owner_type not in {"user", "organization"}:
        fail("project.owner_type", "must be user or organization")
    title = _plain(data.get("title"), "project.title", 140, fail)
    number = data.get("number")
    if number is not None:
        number = _int(number, "project.number", 1, 2_000_000_000, fail)
    return Project(owner, str(owner_type), title, number)


def _repo(value: object, path: str, fail: object) -> Repo:
    data = _as_map(value, path, fail)
    _unknown(data, path, {"owner", "name", "area", "area_rules"}, fail)
    owner = _plain(data.get("owner"), f"{path}.owner", 39, fail)
    name = _plain(data.get("name"), f"{path}.name", 100, fail)
    if not LOGIN.fullmatch(owner):
        fail(f"{path}.owner", "is not a GitHub login")
    if not REPO_NAME.fullmatch(name):
        fail(f"{path}.name", "is not a repository name")
    area = data.get("area")
    if area is not None:
        area = _plain(area, f"{path}.area", 80, fail)
    rules = tuple(
        _area_rule(entry, f"{path}.area_rules[{index}]", fail)
        for index, entry in enumerate(_as_list(data.get("area_rules", []), f"{path}.area_rules", 30, fail))
    )
    return Repo(owner, name, area, rules)


def _area_rule(value: object, path: str, fail: object) -> tuple[str, str]:
    data = _as_map(value, path, fail)
    _unknown(data, path, {"match", "area"}, fail)
    match = _plain(data.get("match"), f"{path}.match", 80, fail)
    area = _plain(data.get("area"), f"{path}.area", 80, fail)
    return match, area


def _field(value: object, path: str, fail: object) -> Field:
    data = _as_map(value, path, fail)
    _unknown(data, path, {"name", "type", "options", "start", "duration_days", "count", "title_prefix"}, fail)
    name = _plain(data.get("name"), f"{path}.name", 80, fail)
    kind = data.get("type")
    if kind not in FIELD_TYPES:
        fail(f"{path}.type", "must be single_select, date, text, number, or iteration")
    options: tuple[Option, ...] = ()
    start: str | None = None
    duration: int | None = None
    count: int | None = None
    prefix = name
    if kind == "single_select":
        raw_options = _as_list(data.get("options"), f"{path}.options", 40, fail)
        if not raw_options:
            fail(f"{path}.options", "needs at least one option")
        options = tuple(_option(entry, f"{path}.options[{index}]", fail) for index, entry in enumerate(raw_options))
        if len({option.name for option in options}) != len(options):
            fail(f"{path}.options", "two options share a name")
        if any(key in data for key in ("start", "duration_days", "count", "title_prefix")):
            fail(path, "iteration keys belong on an iteration field")
    elif kind == "iteration":
        if "options" in data:
            fail(path, "options belong on a single_select field")
        start = _date(data.get("start"), f"{path}.start", fail)
        duration = _int(data.get("duration_days"), f"{path}.duration_days", 1, 365, fail)
        count = _int(data.get("count"), f"{path}.count", 1, 26, fail)
        if "title_prefix" in data:
            prefix = _plain(data.get("title_prefix"), f"{path}.title_prefix", 40, fail)
    elif any(key in data for key in ("options", "start", "duration_days", "count", "title_prefix")):
        fail(path, "this field type only uses name and type")
    return Field(name, str(kind), options, start, duration, count, prefix)


def _option(value: object, path: str, fail: object) -> Option:
    data = _as_map(value, path, fail)
    _unknown(data, path, {"name", "color", "description"}, fail)
    name = _plain(data.get("name"), f"{path}.name", 80, fail)
    color = data.get("color", "GRAY")
    if color not in COLORS:
        fail(f"{path}.color", "must be GRAY, BLUE, GREEN, YELLOW, ORANGE, RED, PINK, or PURPLE")
    description = ""
    if "description" in data:
        description = _text(data.get("description"), f"{path}.description", 200, fail)
    return Option(name, str(color), description)


def _view(value: object, path: str, fail: object) -> View:
    data = _as_map(value, path, fail)
    _unknown(data, path, {"name", "layout", "filter"}, fail)
    name = _plain(data.get("name"), f"{path}.name", 80, fail)
    layout = data.get("layout")
    if layout not in LAYOUTS:
        fail(f"{path}.layout", "must be board, table, or roadmap")
    filter_text = ""
    if "filter" in data:
        filter_text = _text(data.get("filter"), f"{path}.filter", 2000, fail)
    return View(name, str(layout), filter_text)


def _rules(value: object, fail: object) -> Rules:
    data = _as_map(value, "rules", fail)
    allowed = {
        "status_field",
        "opened",
        "opened_pr",
        "closed",
        "area_field",
        "done_field",
        "require_linked_issue",
        "exempt_authors",
    }
    _unknown(data, "rules", allowed, fail)
    status_field = _plain(data.get("status_field", "Status"), "rules.status_field", 80, fail)
    opened = _plain(data.get("opened", "Backlog"), "rules.opened", 80, fail)
    opened_pr = _plain(data.get("opened_pr", "In progress"), "rules.opened_pr", 80, fail)
    closed = _plain(data.get("closed", "Done"), "rules.closed", 80, fail)
    area_field = _optional_name(data, "area_field", "rules.area_field", fail)
    done_field = _optional_name(data, "done_field", "rules.done_field", fail)
    require = data.get("require_linked_issue", True)
    if type(require) is not bool:
        fail("rules.require_linked_issue", "must be true or false")
    authors = tuple(
        _author(entry, f"rules.exempt_authors[{index}]", fail)
        for index, entry in enumerate(_as_list(data.get("exempt_authors", []), "rules.exempt_authors", 30, fail))
    )
    return Rules(status_field, opened, opened_pr, closed, area_field, done_field, require, authors)


def _optional_name(data: dict[object, object], key: str, path: str, fail: object) -> str:
    if key not in data or data.get(key) == "":
        return ""
    return _plain(data.get(key), path, 80, fail)


def _author(value: object, path: str, fail: object) -> str:
    login = _plain(value, path, 80, fail)
    if login.casefold().endswith("[bot]"):
        login = login[:-5]
    if not LOGIN.fullmatch(login):
        fail(path, "is not a GitHub login")
    return login


def _unknown(data: dict[object, object], path: str, allowed: set[str], fail: object) -> None:
    for key in data:
        if key not in allowed:
            where = f"{path}.{key}" if path else str(key)
            fail(where, "unknown key")


def _as_map(value: object, path: str, fail: object) -> dict[object, object]:
    if not isinstance(value, dict):
        fail(path, "expected a mapping")
    assert isinstance(value, dict)
    return value


def _as_list(value: object, path: str, limit: int, fail: object) -> list[object]:
    if not isinstance(value, list):
        fail(path, "expected a list")
    if len(value) > limit:
        fail(path, f"at most {limit} entries")
    return value


def _plain(value: object, path: str, limit: int, fail: object) -> str:
    return _text(value, path, limit, fail, empty=False)


def _text(value: object, path: str, limit: int, fail: object, empty: bool = True) -> str:
    if isinstance(value, str):
        text = value.strip()
        if (not text and not empty) or len(text) > limit or any(char in text for char in "\n\r\t"):
            fail(path, f"must be a single line of at most {limit} characters")
        return text
    if isinstance(value, bool) or isinstance(value, (int, float)):
        fail(path, "quote this value. YAML read it as a boolean or a number")
    fail(path, "expected a string")
    return ""


def _int(value: object, path: str, lo: int, hi: int, fail: object) -> int:
    if type(value) is not int or not lo <= value <= hi:
        fail(path, f"expected an integer from {lo} to {hi}")
    assert type(value) is int
    return value


def _date(value: object, path: str, fail: object) -> str:
    if isinstance(value, dt.datetime):
        fail(path, "use a date, YYYY-MM-DD, with no time")
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, str) and DATE.fullmatch(value):
        try:
            dt.date.fromisoformat(value)
        except ValueError:
            fail(path, "is not a real date")
        else:
            return value
    fail(path, "must be YYYY-MM-DD")
    return ""
