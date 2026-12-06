# SPDX-License-Identifier: Apache-2.0
"""A GitHub stand-in. It speaks the queries keel sends and remembers writes."""

from __future__ import annotations

import re

QUERIES = {"Owner", "Discover", "Project", "Items", "OpenIssues", "OpenPulls", "One"}
_OPERATION = re.compile(r"(query|mutation)\s+(\w+)")

_TYPE_FROM_ENUM = {
    "SINGLE_SELECT": "single_select",
    "DATE": "date",
    "TEXT": "text",
    "NUMBER": "number",
    "ITERATION": "iteration",
}


class Missing(Exception):
    pass


class World:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.projects: list[dict] = []
        self.repos: dict[str, dict] = {}
        self._n = 0

    def ident(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}{self._n}"

    def __call__(self, document: str, variables: dict) -> dict:
        match = _OPERATION.search(document)
        if not match:
            raise AssertionError("document has no operation name")
        name = match.group(2)
        self.calls.append((name, variables))
        try:
            data = getattr(self, f"do_{name}")(document, variables)
        except Missing as exc:
            return {"errors": [{"type": "NOT_FOUND", "message": str(exc)}], "data": None}
        return {"data": data}

    @property
    def mutations(self) -> list[tuple[str, dict]]:
        return [call for call in self.calls if call[0] not in QUERIES]

    def do_Owner(self, document: str, variables: dict) -> dict:
        return {_root(document): {"id": "OWNER"}}

    def do_Discover(self, document: str, variables: dict) -> dict:
        nodes = [{"id": project["id"], "number": project["number"], "title": project["title"]} for project in self.projects]
        return {_root(document): {"projectsV2": _page(nodes)}}

    def do_Project(self, document: str, variables: dict) -> dict:
        project = next((item for item in self.projects if item["number"] == variables["number"]), None)
        if project is None:
            return {_root(document): {"projectV2": None}}
        return {
            _root(document): {
                "projectV2": {
                    "id": project["id"],
                    "title": project["title"],
                    "fields": _page([_field_node(field) for field in project["fields"]]),
                    "views": _page(
                        [
                            {"id": view["id"], "name": view["name"], "layout": view["layout"], "filter": view["filter"]}
                            for view in project["views"]
                        ]
                    ),
                }
            }
        }

    def do_Items(self, document: str, variables: dict) -> dict:
        project = next(item for item in self.projects if item["id"] == variables["id"])
        return {"node": {"items": _page([_item_node(item) for item in project["items"]])}}

    def do_OpenIssues(self, document: str, variables: dict) -> dict:
        repo = self._repo(variables)
        nodes = [_work_node(item) for item in repo["issues"] if item["state"] == "OPEN"]
        return {"repository": {"issues": _page(nodes)}}

    def do_OpenPulls(self, document: str, variables: dict) -> dict:
        repo = self._repo(variables)
        nodes = [_work_node(item) for item in repo["pulls"] if item["state"] == "OPEN"]
        return {"repository": {"pullRequests": _page(nodes)}}

    def do_One(self, document: str, variables: dict) -> dict:
        repo = self._repo(variables)
        issue = next((item for item in repo["issues"] if item["number"] == variables["number"]), None)
        pull = next((item for item in repo["pulls"] if item["number"] == variables["number"]), None)
        return {
            "repository": {
                "issue": None if issue is None else {**_work_node(issue), "projectItems": self._cards(issue["id"])},
                "pullRequest": None if pull is None else {**_work_node(pull), "projectItems": self._cards(pull["id"])},
            }
        }

    def do_CreateProject(self, document: str, variables: dict) -> dict:
        project = {
            "id": self.ident("P"),
            "number": len(self.projects) + 1,
            "title": variables["input"]["title"],
            "fields": [
                {
                    "id": self.ident("F"),
                    "name": "Status",
                    "type": "single_select",
                    "options": {"Todo": self.ident("O"), "In Progress": self.ident("O"), "Done": self.ident("O")},
                }
            ],
            "views": [],
            "items": [],
        }
        self.projects.append(project)
        return {"createProjectV2": {"projectV2": {"id": project["id"], "number": project["number"]}}}

    def do_CreateField(self, document: str, variables: dict) -> dict:
        project = self._project_id(variables["input"]["projectId"])
        incoming = variables["input"]
        field = {
            "id": self.ident("F"),
            "name": incoming["name"],
            "type": _TYPE_FROM_ENUM[incoming["dataType"]],
            "options": {},
            "duration": None,
            "starts": [],
        }
        for option in incoming.get("singleSelectOptions") or []:
            field["options"][option["name"]] = self.ident("O")
        config = incoming.get("iterationConfiguration")
        if isinstance(config, dict):
            field["duration"] = config.get("duration")
            field["starts"] = [item["startDate"] for item in config.get("iterations") or []]
        project["fields"].append(field)
        return {"createProjectV2Field": {"projectV2Field": {"id": field["id"], "name": field["name"]}}}

    def do_CreateView(self, document: str, variables: dict) -> dict:
        project = self._project_id(variables["input"]["projectId"])
        view = {
            "id": self.ident("V"),
            "name": variables["input"]["name"],
            "layout": variables["input"]["layout"],
            "filter": "",
        }
        project["views"].append(view)
        return {"createProjectV2View": {"projectV2View": {"id": view["id"], "name": view["name"]}}}

    def do_UpdateView(self, document: str, variables: dict) -> dict:
        for project in self.projects:
            for view in project["views"]:
                if view["id"] == variables["input"]["viewId"]:
                    view["filter"] = variables["input"].get("filter") or ""
                    return {"updateProjectV2View": {"projectV2View": {"id": view["id"], "filter": view["filter"]}}}
        raise AssertionError("view was not found")

    def do_AddItem(self, document: str, variables: dict) -> dict:
        project = self._project_id(variables["input"]["projectId"])
        content_id = variables["input"]["contentId"]
        work = self._content(content_id)
        item = {
            "id": self.ident("I"),
            "content_id": content_id,
            "kind": work["kind"],
            "repo": work["repo"],
            "number": work["number"],
            "state": work["state"],
            "title": work["title"],
            "labels": list(work["labels"]),
            "status": None,
            "area": None,
            "done": None,
            "closedAt": work["closedAt"],
        }
        project["items"].append(item)
        return {"addProjectV2ItemById": {"item": {"id": item["id"]}}}

    def do_SetField(self, document: str, variables: dict) -> dict:
        project = self._project_id(variables["input"]["projectId"])
        item = next(entry for entry in project["items"] if entry["id"] == variables["input"]["itemId"])
        field = next(entry for entry in project["fields"] if entry["id"] == variables["input"]["fieldId"])
        value = variables["input"]["value"]
        if "singleSelectOptionId" in value:
            name = next(option for option, option_id in field["options"].items() if option_id == value["singleSelectOptionId"])
            if field["name"] == "Status":
                item["status"] = name
            elif field["name"] == "Area":
                item["area"] = name
        if "date" in value:
            item["done"] = value["date"]
        return {"updateProjectV2ItemFieldValue": {"projectV2Item": {"id": item["id"]}}}

    def _repo(self, variables: dict) -> dict:
        full_name = f"{variables['owner']}/{variables['name']}"
        try:
            return self.repos[full_name]
        except KeyError as exc:
            raise Missing(full_name) from exc

    def _project_id(self, project_id: str) -> dict:
        return next(project for project in self.projects if project["id"] == project_id)

    def _content(self, content_id: str) -> dict:
        for full_name, repo in self.repos.items():
            for kind, key in (("issue", "issues"), ("pull", "pulls")):
                for item in repo[key]:
                    if item["id"] == content_id:
                        return {**item, "kind": kind, "repo": full_name}
        raise AssertionError(f"no content {content_id}")

    def _cards(self, content_id: str) -> dict:
        nodes = []
        for project in self.projects:
            for item in project["items"]:
                if item["content_id"] == content_id:
                    nodes.append(
                        {
                            "id": item["id"],
                            "project": {"number": project["number"]},
                            "fieldValues": _values(item),
                        }
                    )
        return {"pageInfo": {"hasNextPage": False}, "nodes": nodes}


def _root(document: str) -> str:
    if "organization(login:" in document:
        return "organization"
    return "user"


def _page(nodes: list) -> dict:
    return {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}


def _field_node(field: dict) -> dict:
    if field["type"] == "single_select":
        return {
            "__typename": "ProjectV2SingleSelectField",
            "id": field["id"],
            "name": field["name"],
            "options": [{"id": option_id, "name": name} for name, option_id in field["options"].items()],
        }
    if field["type"] == "iteration":
        return {
            "__typename": "ProjectV2IterationField",
            "id": field["id"],
            "name": field["name"],
            "configuration": {
                "duration": field.get("duration"),
                "iterations": [{"startDate": day} for day in field.get("starts") or []],
            },
        }
    data_type = {"date": "DATE", "text": "TEXT", "number": "NUMBER"}[field["type"]]
    return {"__typename": "ProjectV2Field", "id": field["id"], "name": field["name"], "dataType": data_type}


def _item_node(item: dict) -> dict:
    return {
        "id": item["id"],
        "content": {
            "__typename": "PullRequest" if item["kind"] == "pull" else "Issue",
            "id": item["content_id"],
            "number": item["number"],
            "title": item["title"],
            "state": item["state"],
            "closedAt": item.get("closedAt"),
            "repository": {"nameWithOwner": item["repo"]},
            "labels": {"nodes": [{"name": label} for label in item.get("labels") or []]},
        },
        "fieldValues": _values(item),
    }


def _values(item: dict) -> dict:
    nodes = []
    if item.get("status"):
        nodes.append({"name": item["status"], "field": {"name": "Status"}})
    if item.get("area"):
        nodes.append({"name": item["area"], "field": {"name": "Area"}})
    if item.get("done"):
        nodes.append({"date": item["done"], "field": {"name": "Done"}})
    return {"pageInfo": {"hasNextPage": False}, "nodes": nodes}


def _work_node(item: dict) -> dict:
    return {
        "id": item["id"],
        "number": item["number"],
        "title": item["title"],
        "state": item["state"],
        "body": item.get("body") or "",
        "closedAt": item.get("closedAt"),
        "author": {"login": item.get("author") or ""},
        "labels": {"nodes": [{"name": label} for label in item.get("labels") or []]},
    }
