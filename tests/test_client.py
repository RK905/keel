# SPDX-License-Identifier: Apache-2.0
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from keel.client import Client
from keel.errors import ApiError, KeelError, Transient, UnknownOutcome


def test_a_mutation_is_not_retried() -> None:
    calls = []

    def transport(document: str, variables: dict) -> dict:
        calls.append(document)
        raise Transient("dropped")

    client = Client("secret-token", transport=transport, sleep=lambda _seconds: None)
    with pytest.raises(UnknownOutcome):
        client.call("mutation Boom { ok }", {})
    assert len(calls) == 1


def test_a_query_is_retried_then_accepted() -> None:
    calls = []

    def transport(document: str, variables: dict) -> dict:
        calls.append(document)
        if len(calls) < 3:
            raise Transient("dropped")
        return {"data": {"ok": True}}

    client = Client("secret-token", transport=transport, sleep=lambda _seconds: None)
    assert client.call("query Ok { ok }", {}) == {"ok": True}
    assert len(calls) == 3


def test_the_token_never_appears_in_an_error() -> None:
    def transport(document: str, variables: dict) -> dict:
        return {"errors": [{"type": "FORBIDDEN", "message": "bad secret-token here"}]}

    client = Client("secret-token", transport=transport)
    with pytest.raises(ApiError, match=r"bad \*\*\* here") as caught:
        client.call("query Ok { ok }", {})
    assert "secret-token" not in str(caught.value)


def test_the_token_is_not_sent_to_another_host() -> None:
    with pytest.raises(KeelError, match="only talks to"):
        Client("secret-token", url="https://example.com/graphql")


def test_a_redirect_is_refused() -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.send_response(302)
            self.send_header("Location", "https://example.com/graphql")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        client = Client("secret-token", url=f"http://127.0.0.1:{port}/graphql")
        with pytest.raises(KeelError, match="redirect"):
            client.call("query Ok { ok }", {})
    finally:
        server.shutdown()
        server.server_close()
