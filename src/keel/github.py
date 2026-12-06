# SPDX-License-Identifier: Apache-2.0
"""The GitHub Projects calls keel actually makes."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from keel.client import Client
from keel.errors import ApiError, KeelError
from keel.load import Board, Field, Repo, View

LAYOUT_ENUM = {"board": "BOARD_LAYOUT", "table": "TABLE_LAYOUT", "roadmap": "ROADMAP_LAYOUT"}
TYPE_ENUM = {
    "single_select": "SINGLE_SELECT",
    "date": "DATE",
    "text": "TEXT",
    "number": "NUMBER",
    "iteration": "ITERATION",
}

_OWNER = """query Owner($login: String!) {
  __ROOT__(login: $login) { id }
}"""

_DISCOVER = """query Discover($login: String!, $cursor: String) {
  __ROOT__(login: $login) {
    projectsV2(first: 20, after: $cursor) {
      pageInfo { hasNextPage endCursor }
      nodes { id number title }
    }
  }
}"""

_PROJECT = """query Project($login: String!, $number: Int!) {
  __ROOT__(login: $login) {
    projectV2(number: $number) {
      id
      title
      fields(first: 50) {
        pageInfo { hasNextPage }
        nodes {
          __typename
          ... on ProjectV2FieldCommon { id name }
          ... on ProjectV2Field { dataType }
          ... on ProjectV2SingleSelectField { options { id name } }
          ... on ProjectV2IterationField { configuration { duration iterations { startDate } } }
        }
      }
      views(first: 20) {
        pageInfo { hasNextPage }
        nodes { id name layout filter }
      }
    }
  }
}"""

_ITEMS = """query Items($id: ID!, $cursor: String) {
  node(id: $id) {
    ... on ProjectV2 {
      items(first: 50, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          content {
            __typename
            ... on Issue {
              id number title state closedAt
              repository { nameWithOwner }
              labels(first: 20) { nodes { name } }
            }
            ... on PullRequest {
              id number title state closedAt
              repository { nameWithOwner }
              labels(first: 20) { nodes { name } }
            }
          }
          fieldValues(first: 50) {
            pageInfo { hasNextPage }
            nodes {
              ... on ProjectV2ItemFieldSingleSelectValue {
                name
                field { ... on ProjectV2FieldCommon { name } }
              }
              ... on ProjectV2ItemFieldDateValue {
                date
                field { ... on ProjectV2FieldCommon { name } }
              }
            }
          }
        }
      }
    }
  }
}"""

_OPEN_ISSUES = """query OpenIssues($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    issues(states: [OPEN], first: 50, after: $cursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        id number title state
        author { login }
        labels(first: 20) { nodes { name } }
      }
    }
  }
}"""

_OPEN_PULLS = """query OpenPulls($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: [OPEN], first: 50, after: $cursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        id number title state body
        author { login }
        labels(first: 20) { nodes { name } }
      }
    }
  }
}"""

_ONE = """query One($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    issue(number: $number) {
      id number title state body closedAt
      author { login }
      labels(first: 20) { nodes { name } }
      projectItems(first: 20) {
        pageInfo { hasNextPage }
        nodes { __ITEM__ }
      }
    }
    pullRequest(number: $number) {
      id number title state body closedAt
      author { login }
      labels(first: 20) { nodes { name } }
      projectItems(first: 20) {
        pageInfo { hasNextPage }
        nodes { __ITEM__ }
      }
    }
  }
}"""

_ITEM = """
id
project { number }
fieldValues(first: 50) {
  pageInfo { hasNextPage }
  nodes {
    ... on ProjectV2ItemFieldSingleSelectValue {
      name
      field { ... on ProjectV2FieldCommon { name } }
    }
    ... on ProjectV2ItemFieldDateValue {
      date
      field { ... on ProjectV2FieldCommon { name } }
    }
  }
}
"""

_CREATE_PROJECT = """mutation CreateProject($input: CreateProjectV2Input!) {
  createProjectV2(input: $input) { projectV2 { id number } }
}"""

_CREATE_FIELD = """mutation CreateField($input: CreateProjectV2FieldInput!) {
  createProjectV2Field(input: $input) { projectV2Field { ... on ProjectV2FieldCommon { id name } } }
}"""

_CREATE_VIEW = """mutation CreateView($input: CreateProjectV2ViewInput!) {
  createProjectV2View(input: $input) { projectV2View { id name } }
}"""

_UPDATE_VIEW = """mutation UpdateView($input: UpdateProjectV2ViewInput!) {
  updateProjectV2View(input: $input) { projectV2View { id filter } }
}"""

_ADD_ITEM = """mutation AddItem($input: AddProjectV2ItemByIdInput!) {
  addProjectV2ItemById(input: $input) { item { id } }
}"""

_SET_FIELD = """mutation SetField($input: UpdateProjectV2ItemFieldValueInput!) {
  updateProjectV2ItemFieldValue(input: $input) { projectV2Item { id } }
}"""


@dataclass
class LiveField:
    id: str
    name: str
    type: str
    options: dict[str, str]
    duration: int | None = None
    iteration_starts: tuple[str, ...] = ()


@dataclass
class LiveView:
    id: str
    name: str
    layout: str
    filter: str


@dataclass
class LiveItem:
    id: str
    content_id: str
    repo: str
    number: int
    kind: str
    state: str
    title: str
    labels: tuple[str, ...]
    status: str | None
    area: str | None
    done: str | None
    closed_on: str | None


@dataclass
class Live:
    id: str
    number: int
    title: str
    fields: dict[str, LiveField]
    views: dict[str, LiveView]
    items: list[LiveItem]


@dataclass
class Work:
    node_id: str
    repo: str
    number: int
    kind: str
    state: str
    title: str
    body: str
    author: str
    labels: tuple[str, ...]
    closed_on: str | None


def owner_id(client: Client, board: Board) -> str:
    root = _root(board)
    data = client.call(_OWNER.replace("__ROOT__", root), {"login": board.project.owner})
    node = data.get(root)
    if not isinstance(node, dict) or not node.get("id"):
        raise KeelError(f"{board.project.owner_type} {board.project.owner} was not found")
    return str(node["id"])


def find_by_title(client: Client, board: Board) -> list[tuple[str, int, str]]:
    root = _root(board)
    document = _DISCOVER.replace("__ROOT__", root)
    matches: list[tuple[str, int, str]] = []
    cursor: str | None = None
    for _ in range(3):
        data = client.call(document, {"login": board.project.owner, "cursor": cursor})
        connection = _dig(data, (root, "projectsV2"))
        for node in connection.get("nodes") or []:
            if isinstance(node, dict) and node.get("title") == board.project.title:
                matches.append((str(node["id"]), int(node["number"]), str(node["title"])))
        info = connection.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            return matches
        cursor = info.get("endCursor")
        if not isinstance(cursor, str):
            raise KeelError("GitHub paged projects without a cursor")
    raise KeelError("too many projects to search by title. Set project.number")


def fetch_project(client: Client, board: Board, number: int) -> Live:
    root = _root(board)
    try:
        data = client.call(_PROJECT.replace("__ROOT__", root), {"login": board.project.owner, "number": number})
    except ApiError as exc:
        if exc.kind == "NOT_FOUND":
            raise _missing_project(board, number) from exc
        raise
    owner = data.get(root)
    project = owner.get("projectV2") if isinstance(owner, dict) else None
    if not isinstance(project, dict):
        raise _missing_project(board, number)
    fields_conn = project.get("fields") or {}
    views_conn = project.get("views") or {}
    if (fields_conn.get("pageInfo") or {}).get("hasNextPage"):
        raise KeelError("the project has more than 50 fields. keel stopped rather than guess.")
    if (views_conn.get("pageInfo") or {}).get("hasNextPage"):
        raise KeelError("the project has more than 20 views. keel stopped rather than guess.")
    fields: dict[str, LiveField] = {}
    for node in fields_conn.get("nodes") or []:
        parsed = _live_field(node)
        if parsed is not None:
            fields[parsed.name] = parsed
    views: dict[str, LiveView] = {}
    for node in views_conn.get("nodes") or []:
        if not isinstance(node, dict) or not node.get("id") or not node.get("name"):
            continue
        views[str(node["name"])] = LiveView(
            str(node["id"]), str(node["name"]), str(node.get("layout") or ""), str(node.get("filter") or "")
        )
    raw_items = _pages(client, _ITEMS, {"id": str(project["id"])}, ("node", "items"))
    items = [
        item
        for item in (_live_item(node, board) for node in raw_items)
        if item is not None
    ]
    return Live(str(project["id"]), number, str(project.get("title") or ""), fields, views, items)


def list_open(client: Client, repo: Repo) -> list[Work] | None:
    variables = {"owner": repo.owner, "name": repo.name}
    try:
        issues = _pages(client, _OPEN_ISSUES, variables, ("repository", "issues"))
        pulls = _pages(client, _OPEN_PULLS, variables, ("repository", "pullRequests"))
    except ApiError as exc:
        if exc.kind == "NOT_FOUND":
            return None
        raise
    works = [_work(node, repo.full_name, "issue") for node in issues]
    works.extend(_work(node, repo.full_name, "pull") for node in pulls)
    return works


def fetch_one(
    client: Client, board: Board, owner: str, name: str, number: int, project_number: int
) -> tuple[Work, LiveItem | None]:
    full_name = f"{owner}/{name}"
    try:
        data = client.call(_ONE.replace("__ITEM__", _ITEM), {"owner": owner, "name": name, "number": number})
    except ApiError as exc:
        if exc.kind == "NOT_FOUND":
            raise KeelError(f"{full_name}#{number} was not found") from exc
        raise
    repository = data.get("repository")
    if not isinstance(repository, dict):
        raise KeelError(f"{full_name} was not found")
    for key, kind in (("issue", "issue"), ("pullRequest", "pull")):
        node = repository.get(key)
        if isinstance(node, dict):
            return _work(node, full_name, kind), _item_on_project(node, board, full_name, kind, project_number)
    raise KeelError(f"{full_name}#{number} was not found")


def field_input(project_id: str, field: Field) -> dict[str, object]:
    body: dict[str, object] = {"projectId": project_id, "name": field.name, "dataType": TYPE_ENUM[field.type]}
    if field.type == "single_select":
        body["singleSelectOptions"] = [
            {"name": option.name, "color": option.color, "description": option.description} for option in field.options
        ]
    if field.type == "iteration" and field.start and field.duration_days and field.count:
        start = dt.date.fromisoformat(field.start)
        body["iterationConfiguration"] = {
            "startDate": field.start,
            "duration": field.duration_days,
            "iterations": [
                {
                    "title": f"{field.title_prefix} {index + 1}",
                    "startDate": (start + dt.timedelta(days=field.duration_days * index)).isoformat(),
                    "duration": field.duration_days,
                }
                for index in range(field.count)
            ],
        }
    return body


def create_project(client: Client, board: Board) -> tuple[str, int]:
    data = client.call(
        _CREATE_PROJECT, {"input": {"ownerId": owner_id(client, board), "title": board.project.title}}
    )
    project = _dig(data, ("createProjectV2", "projectV2"))
    return str(project["id"]), int(project["number"])


def create_field(client: Client, project_id: str, field: Field) -> None:
    client.call(_CREATE_FIELD, {"input": field_input(project_id, field)})


def create_view(client: Client, project_id: str, view: View) -> str:
    data = client.call(
        _CREATE_VIEW,
        {"input": {"projectId": project_id, "name": view.name, "layout": LAYOUT_ENUM[view.layout]}},
    )
    return str(_dig(data, ("createProjectV2View", "projectV2View"))["id"])


def set_filter(client: Client, view_id: str, text: str) -> None:
    client.call(_UPDATE_VIEW, {"input": {"viewId": view_id, "filter": text}})


def add_item(client: Client, project_id: str, content_id: str) -> str:
    data = client.call(_ADD_ITEM, {"input": {"projectId": project_id, "contentId": content_id}})
    return str(_dig(data, ("addProjectV2ItemById", "item"))["id"])


def set_option(client: Client, project_id: str, item_id: str, field_id: str, option_id: str) -> None:
    client.call(
        _SET_FIELD,
        {
            "input": {
                "projectId": project_id,
                "itemId": item_id,
                "fieldId": field_id,
                "value": {"singleSelectOptionId": option_id},
            }
        },
    )


def set_date(client: Client, project_id: str, item_id: str, field_id: str, day: str) -> None:
    client.call(
        _SET_FIELD,
        {"input": {"projectId": project_id, "itemId": item_id, "fieldId": field_id, "value": {"date": day}}},
    )


def _root(board: Board) -> str:
    return "organization" if board.project.owner_type == "organization" else "user"


def _missing_project(board: Board, number: int) -> KeelError:
    return KeelError(
        f"project {number} was not found for {board.project.owner}. "
        "Remove project.number to create the project named in the file."
    )


def _pages(client: Client, document: str, variables: dict[str, object], path: tuple[str, ...]) -> list[object]:
    found: list[object] = []
    cursor: str | None = None
    for _ in range(10):
        data = client.call(document, {**variables, "cursor": cursor})
        connection = _dig(data, path)
        info = connection.get("pageInfo") or {}
        found.extend(node for node in (connection.get("nodes") or []) if node)
        if not info.get("hasNextPage"):
            return found
        cursor = info.get("endCursor")
        if not isinstance(cursor, str):
            raise KeelError("GitHub paged a list without a cursor")
    raise KeelError("stopped after 500 records rather than guess")


def _dig(data: dict[str, object], path: tuple[str, ...]) -> dict[str, object]:
    current: object = data
    for key in path:
        if not isinstance(current, dict) or not isinstance(current.get(key), dict):
            raise KeelError(f"GitHub response was missing {'.'.join(path)}")
        current = current[key]
    if not isinstance(current, dict):
        raise KeelError(f"GitHub response was missing {'.'.join(path)}")
    return current


def _live_field(node: object) -> LiveField | None:
    if not isinstance(node, dict) or not node.get("id") or not node.get("name"):
        return None
    typename = str(node.get("__typename") or "")
    options: dict[str, str] = {}
    duration: int | None = None
    starts: tuple[str, ...] = ()
    if typename == "ProjectV2SingleSelectField":
        kind = "single_select"
        for option in node.get("options") or []:
            if isinstance(option, dict) and option.get("id") and option.get("name"):
                options[str(option["name"])] = str(option["id"])
    elif typename == "ProjectV2IterationField":
        kind = "iteration"
        config = node.get("configuration") or {}
        if isinstance(config, dict):
            if type(config.get("duration")) is int:
                duration = config["duration"]
            starts = tuple(
                str(item["startDate"])
                for item in (config.get("iterations") or [])
                if isinstance(item, dict) and item.get("startDate")
            )
    elif typename == "ProjectV2Field":
        kind = {"DATE": "date", "TEXT": "text", "NUMBER": "number"}.get(str(node.get("dataType")), "")
        if not kind:
            return None
    else:
        return None
    return LiveField(str(node["id"]), str(node["name"]), kind, options, duration, starts)


def _live_item(node: object, board: Board) -> LiveItem | None:
    if not isinstance(node, dict) or not node.get("id"):
        return None
    content = node.get("content")
    if not isinstance(content, dict):
        return None
    typename = content.get("__typename")
    if typename not in {"Issue", "PullRequest"}:
        return None
    repository = content.get("repository")
    full_name = repository.get("nameWithOwner") if isinstance(repository, dict) else None
    if not full_name or not content.get("id") or type(content.get("number")) is not int:
        raise KeelError("a project card was missing its issue or pull request")
    status, area, done = _selected(node.get("fieldValues"), board)
    return LiveItem(
        id=str(node["id"]),
        content_id=str(content["id"]),
        repo=str(full_name),
        number=content["number"],
        kind="pull" if typename == "PullRequest" else "issue",
        state=str(content.get("state") or ""),
        title=str(content.get("title") or ""),
        labels=_labels(content),
        status=status,
        area=area,
        done=done,
        closed_on=_day(content.get("closedAt")),
    )


def _item_on_project(
    node: dict[str, object], board: Board, full_name: str, kind: str, project_number: int
) -> LiveItem | None:
    connection = node.get("projectItems")
    if not isinstance(connection, dict):
        return None
    if (connection.get("pageInfo") or {}).get("hasNextPage"):
        raise KeelError(f"{full_name}#{node.get('number')} is on more than 20 projects. keel stopped rather than guess.")
    if type(node.get("number")) is not int or not node.get("id"):
        raise KeelError(f"{full_name} returned an item without an id")
    for item in connection.get("nodes") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        project = item.get("project")
        if not isinstance(project, dict) or project.get("number") != project_number:
            continue
        status, area, done = _selected(item.get("fieldValues"), board)
        return LiveItem(
            id=str(item["id"]),
            content_id=str(node["id"]),
            repo=full_name,
            number=node["number"],
            kind=kind,
            state=str(node.get("state") or ""),
            title=str(node.get("title") or ""),
            labels=_labels(node),
            status=status,
            area=area,
            done=done,
            closed_on=_day(node.get("closedAt")),
        )
    return None


def _work(node: object, repo: str, kind: str) -> Work:
    if not isinstance(node, dict) or not node.get("id") or type(node.get("number")) is not int:
        raise KeelError(f"{repo} returned an item without an id")
    return Work(
        node_id=str(node["id"]),
        repo=repo,
        number=node["number"],
        kind=kind,
        state=str(node.get("state") or "OPEN"),
        title=str(node.get("title") or ""),
        body=str(node.get("body") or ""),
        author=_login(node.get("author")),
        labels=_labels(node),
        closed_on=_day(node.get("closedAt")),
    )


def _selected(connection: object, board: Board) -> tuple[str | None, str | None, str | None]:
    if not isinstance(connection, dict):
        raise KeelError("a project card was missing its field values")
    if (connection.get("pageInfo") or {}).get("hasNextPage"):
        raise KeelError("a card has more than 50 field values. keel stopped rather than guess.")
    status = area = done = None
    rules = board.rules
    for node in connection.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        field = node.get("field")
        name = field.get("name") if isinstance(field, dict) else None
        if name == rules.status_field and isinstance(node.get("name"), str):
            status = node["name"]
        elif rules.area_field and name == rules.area_field and isinstance(node.get("name"), str):
            area = node["name"]
        elif rules.done_field and name == rules.done_field and isinstance(node.get("date"), str):
            done = node["date"]
    return status, area, done


def _labels(node: dict[str, object]) -> tuple[str, ...]:
    labels = node.get("labels")
    if not isinstance(labels, dict):
        return ()
    return tuple(
        str(item["name"]) for item in (labels.get("nodes") or []) if isinstance(item, dict) and item.get("name")
    )


def _login(author: object) -> str:
    if isinstance(author, dict) and isinstance(author.get("login"), str):
        return author["login"]
    return ""


def _day(value: object) -> str | None:
    if isinstance(value, str) and len(value) >= 10:
        return value[:10]
    return None
