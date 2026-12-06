# SPDX-License-Identifier: Apache-2.0
"""GraphQL over urllib. Mutations are never retried, and redirects are refused."""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

from keel import __version__
from keel.errors import ApiError, KeelError, Transient, UnknownOutcome

API = "https://api.github.com/graphql"
MAX_BODY = 8 * 1024 * 1024
_OPERATION = re.compile(r"^\s*(query|mutation)\b")


def is_mutation(document: str) -> bool:
    match = _OPERATION.match(document)
    if not match:
        raise KeelError("a GraphQL document must start with query or mutation")
    return match.group(1) == "mutation"


def _check_url(url: str) -> str:
    if url == API:
        return url
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme == "http" and host in {"127.0.0.1", "localhost"} and parts.username is None:
        return url
    raise KeelError("keel only talks to https://api.github.com/graphql")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: object, fp: object, code: int, msg: str, headers: object, newurl: str) -> None:
        raise KeelError(f"refused a redirect ({code})")


class Client:
    """One token, one endpoint. The token is never part of a message this object raises."""

    def __init__(
        self,
        token: str,
        *,
        transport: Callable[[str, dict[str, object]], object] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        url: str = API,
    ) -> None:
        if not token or any(character.isspace() for character in token):
            raise KeelError("the token is empty or contains whitespace")
        self._token = token
        self._transport = transport
        self._sleep = sleep
        self._url = _check_url(url)

    def __repr__(self) -> str:
        return "Client()"

    def redact(self, text: str) -> str:
        if self._token and self._token in text:
            return text.replace(self._token, "***")
        return text

    def call(self, document: str, variables: dict[str, object]) -> dict[str, object]:
        mutation = is_mutation(document)
        attempts = 1 if mutation else 3
        payload: object = None
        for attempt in range(attempts):
            try:
                payload = self._once(document, variables)
                break
            except Transient as exc:
                if attempt == attempts - 1:
                    if mutation:
                        raise UnknownOutcome(
                            "a write got no usable response. Check the project before running apply again."
                        ) from exc
                    raise KeelError("GitHub did not answer") from exc
                self._sleep(min(2**attempt, 8))
        return _unwrap(payload, self._token)

    def _once(self, document: str, variables: dict[str, object]) -> object:
        if self._transport is not None:
            return self._transport(document, variables)
        return self._http(document, variables)

    def _http(self, document: str, variables: dict[str, object]) -> object:
        mutation = is_mutation(document)
        body = json.dumps({"query": document, "variables": variables}).encode()
        request = urllib.request.Request(
            self._url,
            data=body,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": f"keel/{__version__}",
            },
            method="POST",
        )
        opener = urllib.request.build_opener(_NoRedirect())
        try:
            with opener.open(request, timeout=30) as response:
                raw = response.read(MAX_BODY + 1)
        except urllib.error.HTTPError as exc:
            if 300 <= exc.code < 400:
                raise KeelError(f"refused a redirect ({exc.code})") from exc
            if exc.code in {429, 502, 503, 504}:
                raise Transient(str(exc.code)) from exc
            if exc.code in {401, 403}:
                raise KeelError("GitHub refused the token") from exc
            raise KeelError(f"GitHub returned HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, http.client.IncompleteRead, ConnectionError) as exc:
            raise Transient(exc.__class__.__name__) from exc
        if len(raw) > MAX_BODY:
            if mutation:
                raise UnknownOutcome(
                    "a write returned a response that was too large to read. "
                    "Check the project before running apply again."
                )
            raise KeelError("GitHub returned a response that was too large")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            if mutation:
                raise UnknownOutcome(
                    "a write returned a response that was not JSON. Check the project before running apply again."
                ) from exc
            raise KeelError("GitHub returned a response that was not JSON") from exc
        return payload


def _unwrap(payload: object, token: str) -> dict[str, object]:
    if not isinstance(payload, dict):
        raise KeelError("GitHub returned a response that was not an object")
    errors = payload.get("errors") or []
    if errors:
        first = errors[0] if isinstance(errors[0], dict) else {}
        message = str(first.get("message") or "GitHub returned an error")
        kind = str(first.get("type") or "")
        redacted = message.replace(token, "***") if token and token in message else message
        raise ApiError(redacted[:400], kind=kind)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise KeelError("GitHub returned no data")
    return data
