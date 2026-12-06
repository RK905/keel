# SPDX-License-Identifier: Apache-2.0
"""plan, apply, and sync. plan never sends a mutation."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

from keel.client import Client
from keel.errors import KeelError, UnknownOutcome
from keel.github import (
    LAYOUT_ENUM,
    Live,
    LiveField,
    LiveItem,
    Work,
    add_item,
    create_field,
    create_project,
    create_view,
    fetch_one,
    fetch_project,
    find_by_title,
    list_open,
    set_date,
    set_filter,
    set_option,
)
from keel.load import Board, Field, Repo

CLOSED = frozenset({"CLOSED", "MERGED"})
_LINK = re.compile(
    r"(?i)(?<![A-Za-z0-9_])"
    r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|refs?|references?)"
    r"\s*:?\s*"
    r"(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?"
    r"#\d+"
)


@dataclass
class Report:
    lines: list[str]
    code: int


@dataclass
class Budget:
    limit: int | None
    used: int = 0
    stopped: bool = False

    def can(self, count: int) -> bool:
        if self.stopped:
            return False
        if self.limit is not None and self.used + count > self.limit:
            self.stopped = True
            return False
        return True

    def did(self) -> None:
        self.used += 1


@dataclass
class Log:
    lines: list[str] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)

    def add(self, line: str) -> None:
        if line.startswith("!") and line in self.seen:
            return
        self.seen.add(line)
        self.lines.append(line)


def plan(board: Board, client: Client) -> Report:
    log = Log()
    live = _existing(board, client, log)
    if live is None:
        log.add(f"+ project {board.project.title!r}")
        log.add("! fields and cards are checked after the project exists")
        return _finish(log, strict=True)
    _structure(board, live, client, log, Budget(None), perform=False)
    _cards(board, live, client, log, Budget(None), perform=False, single=None, add_closed=False)
    return _finish(log, strict=True)


def apply(board: Board, client: Client, *, max_writes: int) -> Report:
    log = Log()
    budget = Budget(max_writes)
    live = _existing(board, client, log)
    if live is None:
        if not _room(budget, 1, log):
            return _finish(log, strict=False)
        _, number = _mutate(lambda: create_project(client, board), budget)
        log.add(f"+ project {board.project.title!r} (#{number})")
        log.add(f"! add project.number: {number} to the file")
        live = fetch_project(client, board, number)
    live = _structure(board, live, client, log, budget, perform=True)
    if not budget.stopped:
        _cards(board, live, client, log, budget, perform=True, single=None, add_closed=False)
    return _finish(log, strict=False)


def sync(board: Board, client: Client, owner: str, name: str, number: int, *, max_writes: int) -> Report:
    log = Log()
    budget = Budget(max_writes)
    live = _existing(board, client, log)
    if live is None:
        raise KeelError("the project does not exist yet. Run apply first.")
    work, item = fetch_one(client, board, owner, name, number, live.number)
    _cards(board, live, client, log, budget, perform=True, single=(work, item), add_closed=True)
    return _finish(log, strict=False)


def _existing(board: Board, client: Client, log: Log) -> Live | None:
    if board.project.number is not None:
        live = fetch_project(client, board, board.project.number)
        if live.title != board.project.title:
            log.add(
                f"! project title is {live.title!r}. The file says {board.project.title!r}. keel uses the number."
            )
        return live
    matches = find_by_title(client, board)
    if len(matches) > 1:
        raise KeelError(f"{len(matches)} projects are titled {board.project.title!r}. Set project.number.")
    if not matches:
        return None
    _, number, _ = matches[0]
    log.add(f"! add project.number: {number} to the file")
    return fetch_project(client, board, number)


def _structure(board: Board, live: Live, client: Client, log: Log, budget: Budget, *, perform: bool) -> Live:
    created_field = False
    for field in board.fields:
        found = live.fields.get(field.name)
        if found is None:
            if perform and not _room(budget, 1, log):
                return live
            if perform:
                _mutate(lambda field=field: create_field(client, live.id, field), budget)
                created_field = True
            log.add(f"+ field {field.name!r}")
            continue
        for text in _field_notes(field, found):
            log.add(f"! {text}")
    for view in board.views:
        current = live.views.get(view.name)
        if current is None:
            writes = 2 if view.filter else 1
            if perform and not _room(budget, writes, log):
                return live
            if perform:
                view_id = _mutate(lambda view=view: create_view(client, live.id, view), budget)
                if view.filter:
                    _mutate(lambda view_id=view_id, view=view: set_filter(client, view_id, view.filter), budget)
            suffix = f" filter {view.filter!r}" if view.filter else ""
            log.add(f"+ view {view.name!r} ({view.layout}{suffix})")
            continue
        if current.layout != LAYOUT_ENUM[view.layout]:
            log.add(f"! view {view.name!r} has a different layout on the project. keel will not change it.")
            continue
        if view.filter and view.filter != current.filter:
            if current.filter:
                log.add(f"! view {view.name!r} has a different filter on the project. keel will not replace it.")
            else:
                if perform and not _room(budget, 1, log):
                    return live
                if perform:
                    _mutate(lambda current=current, view=view: set_filter(client, current.id, view.filter), budget)
                log.add(f"~ view {view.name!r} filter")
    if perform and created_field and not budget.stopped:
        return fetch_project(client, board, live.number)
    return live


def _cards(
    board: Board,
    live: Live,
    client: Client,
    log: Log,
    budget: Budget,
    *,
    perform: bool,
    single: tuple[Work, LiveItem | None] | None,
    add_closed: bool,
) -> None:
    if single is not None:
        works = [single[0]]
        by_content = {single[1].content_id: single[1]} if single[1] is not None else {}
    else:
        works = []
        for repo in board.repositories:
            listed = list_open(client, repo)
            if listed is None:
                log.add(f"! {repo.full_name} could not be read")
                continue
            works.extend(listed)
        by_content = {item.content_id: item for item in live.items}
    seen: set[str] = set()
    for work in works:
        seen.add(work.node_id)
        if board.repo_for(work.repo) is None:
            continue
        _link(board, work, log)
        if work.state in CLOSED and not add_closed and by_content.get(work.node_id) is None:
            continue
        _place(board, live, client, log, budget, perform, work, by_content.get(work.node_id))
        if budget.stopped:
            return
    if single is not None:
        return
    for item in live.items:
        if item.content_id in seen or board.repo_for(item.repo) is None:
            continue
        if item.state not in CLOSED:
            _fill_blanks(board, live, client, log, budget, perform, _work_from_item(item), item)
        else:
            _close(board, live, client, log, budget, perform, item)
        if budget.stopped:
            return


def _place(
    board: Board,
    live: Live,
    client: Client,
    log: Log,
    budget: Budget,
    perform: bool,
    work: Work,
    item: LiveItem | None,
) -> None:
    if item is None:
        _add(board, live, client, log, budget, perform, work)
        return
    if work.state in CLOSED:
        _close(board, live, client, log, budget, perform, item)
        return
    _fill_blanks(board, live, client, log, budget, perform, work, item)


def _add(
    board: Board, live: Live, client: Client, log: Log, budget: Budget, perform: bool, work: Work
) -> None:
    status_name = _status_for(board, work)
    area_name = _area(board.repo_for(work.repo), work.title, work.labels)
    status_id = _concrete(live, board.rules.status_field, status_name, _option(board, live, board.rules.status_field, status_name))
    area_id = (
        _concrete(live, board.rules.area_field, area_name, _option(board, live, board.rules.area_field, area_name))
        if area_name
        else None
    )
    # A field that does not exist yet is created earlier in this run, then the project is read again.
    # "pending" means this is a plan and the write will be possible after that create.
    will_status = status_id is not None
    will_area = area_id is not None
    if perform and not _room(budget, 1 + will_status + will_area, log):
        return
    label = _label(work)
    if perform:
        item_id = _mutate(lambda: add_item(client, live.id, work.node_id), budget)
        if status_id not in (None, "pending"):
            field_id = live.fields[board.rules.status_field].id
            _mutate(
                lambda item_id=item_id, status_id=status_id: set_option(
                    client, live.id, item_id, field_id, status_id
                ),
                budget,
            )
        if area_id not in (None, "pending") and board.rules.area_field:
            field_id = live.fields[board.rules.area_field].id
            _mutate(
                lambda item_id=item_id, area_id=area_id: set_option(client, live.id, item_id, field_id, area_id),
                budget,
            )
    log.add(f"+ {label}")
    if will_status:
        log.add(f"~ {label} status -> {status_name}")
    if will_area and area_name:
        log.add(f"~ {label} area -> {area_name}")


def _fill_blanks(
    board: Board,
    live: Live,
    client: Client,
    log: Log,
    budget: Budget,
    perform: bool,
    work: Work,
    item: LiveItem,
) -> None:
    label = _label(work)
    writes: list[tuple[str, str]] = []
    if not item.status:
        status_name = _status_for(board, work)
        if _option(board, live, board.rules.status_field, status_name):
            writes.append(("status", status_name))
    area_name = _area(board.repo_for(work.repo), work.title, work.labels)
    if not item.area and area_name and _option(board, live, board.rules.area_field, area_name):
        writes.append(("area", area_name))
    if not writes:
        return
    if perform and not _room(budget, len(writes), log):
        return
    if perform:
        for kind, value in writes:
            field_name = board.rules.status_field if kind == "status" else board.rules.area_field
            option_id = _concrete(live, field_name, value, "pending")
            if option_id in (None, "pending"):
                continue
            _mutate(
                lambda item_id=item.id, field_name=field_name, option_id=option_id: set_option(
                    client, live.id, item_id, live.fields[field_name].id, option_id
                ),
                budget,
            )
    for kind, value in writes:
        log.add(f"~ {label} {kind} -> {value}")


def _close(
    board: Board, live: Live, client: Client, log: Log, budget: Budget, perform: bool, item: LiveItem
) -> None:
    label = f"{'pull' if item.kind == 'pull' else 'issue'} {item.repo}#{item.number}"
    writes: list[str] = []
    if item.status != board.rules.closed and _option(board, live, board.rules.status_field, board.rules.closed):
        writes.append("status")
    day = item.closed_on
    if (
        board.rules.done_field
        and not item.done
        and day
        and _have(board, live, board.rules.done_field, "date")
    ):
        writes.append("date")
    if not writes:
        return
    if perform and not _room(budget, len(writes), log):
        return
    if perform:
        if "status" in writes:
            field = live.fields[board.rules.status_field]
            option_id = field.options.get(board.rules.closed)
            if option_id:
                _mutate(
                    lambda option_id=option_id, field_id=field.id: set_option(
                        client, live.id, item.id, field_id, option_id
                    ),
                    budget,
                )
        if "date" in writes and day:
            field = live.fields[board.rules.done_field]
            _mutate(lambda: set_date(client, live.id, item.id, field.id, day), budget)
    if "status" in writes:
        log.add(f"~ {label} status -> {board.rules.closed}")
    if "date" in writes:
        log.add(f"~ {label} {board.rules.done_field} -> {day}")


def _link(board: Board, work: Work, log: Log) -> None:
    if not board.rules.require_linked_issue or work.kind != "pull" or work.state in CLOSED:
        return
    if _exempt(board, work.author) or _LINK.search(f"{work.title}\n{work.body}"):
        return
    log.add(f"! pull {work.repo}#{work.number} has no linked issue. Put Refs #n or Closes #n in the title or the body.")


def _option(board: Board, live: Live, field_name: str, option_name: str | None) -> str | None:
    """An option id, the marker ``pending`` when apply will create the field first, or None."""
    if not field_name or not option_name:
        return None
    found = live.fields.get(field_name)
    if found is not None and found.type == "single_select":
        return found.options.get(option_name)
    declared = board.field(field_name)
    if found is None and declared is not None and any(option.name == option_name for option in declared.options):
        return "pending"
    return None


def _concrete(live: Live, field_name: str, option_name: str, marker: str | None) -> str | None:
    """The id to send. ``pending`` stays ``pending`` until the field exists, and is never sent."""
    field = live.fields.get(field_name)
    if field is not None and field.type == "single_select":
        return field.options.get(option_name)
    return marker


def _have(board: Board, live: Live, name: str, kind: str) -> bool:
    found = live.fields.get(name)
    if found is not None:
        return found.type == kind
    declared = board.field(name)
    return declared is not None and declared.type == kind


def _field_notes(field: Field, found: LiveField) -> list[str]:
    if found.type != field.type:
        return [
            f"field {field.name!r} is {found.type} on the project and {field.type} in the file. "
            "Rename or delete it in the project settings, then run apply again."
        ]
    if field.type == "single_select":
        missing = [option.name for option in field.options if option.name not in found.options]
        if missing:
            listed = ", ".join(repr(name) for name in missing)
            return [
                f"field {field.name!r} is missing {listed}. Add them in the project settings. "
                "keel will not write them: replacing options through the API gives every option a new id "
                "and clears it on every card."
            ]
    if field.type == "iteration" and field.start and field.duration_days and field.count:
        notes: list[str] = []
        if found.duration is not None and found.duration != field.duration_days:
            notes.append(
                f"field {field.name!r} runs for {found.duration} days on the project and "
                f"{field.duration_days} in the file. keel will not rewrite it."
            )
        start = dt.date.fromisoformat(field.start)
        expected = [
            (start + dt.timedelta(days=field.duration_days * index)).isoformat() for index in range(field.count)
        ]
        missing_dates = [day for day in expected if day not in found.iteration_starts]
        if missing_dates:
            notes.append(
                f"field {field.name!r} is missing the iteration starting {missing_dates[0]}. "
                "Add it in the project settings."
            )
        return notes
    return []


def _status_for(board: Board, work: Work) -> str:
    if work.state in CLOSED:
        return board.rules.closed
    if work.kind == "pull":
        return board.rules.opened_pr
    return board.rules.opened


def _area(repo: Repo | None, title: str, labels: tuple[str, ...]) -> str | None:
    if repo is None:
        return None
    haystack = " ".join((title, *labels)).casefold()
    for match, area in repo.area_rules:
        if match.casefold() in haystack:
            return area
    return repo.area


def _exempt(board: Board, author: str) -> bool:
    login = author.strip()
    if login.casefold().endswith("[bot]"):
        login = login[:-5]
    return login.casefold() in {item.casefold() for item in board.rules.exempt_authors}


def _label(work: Work) -> str:
    kind = "pull" if work.kind == "pull" else "issue"
    return f"{kind} {work.repo}#{work.number}"


def _work_from_item(item: LiveItem) -> Work:
    return Work(
        node_id=item.content_id,
        repo=item.repo,
        number=item.number,
        kind=item.kind,
        state=item.state,
        title=item.title,
        body="",
        author="",
        labels=item.labels,
        closed_on=item.closed_on,
    )


def _room(budget: Budget, count: int, log: Log) -> bool:
    if budget.can(count):
        return True
    log.add(f"! stopped after {budget.used} writes. Run apply again for the rest.")
    return False


def _mutate(action, budget: Budget):
    try:
        result = action()
    except UnknownOutcome as exc:
        raise UnknownOutcome(f"{exc} Writes completed before it: {budget.used}.") from exc
    budget.did()
    return result


def _finish(log: Log, *, strict: bool) -> Report:
    if not log.lines:
        return Report(["board matches the file"], 0)
    needs_a_person = any(line.startswith("!") for line in log.lines)
    would_write = any(line.startswith(("+", "~")) for line in log.lines)
    code = 1 if needs_a_person or (strict and would_write) else 0
    return Report(log.lines, code)
