# SPDX-License-Identifier: Apache-2.0
"""Failures the command line turns into an exit code."""

from __future__ import annotations


class KeelError(Exception):
    """A known failure. The command exits 1."""


class ApiError(KeelError):
    """GitHub answered with an error. `kind` is the GraphQL error type, when it sent one."""

    def __init__(self, message: str, *, kind: str = "") -> None:
        super().__init__(message)
        self.kind = kind


class UnknownOutcome(KeelError):
    """A mutation was sent and no usable reply came back. The command exits 2.

    The write may have landed. Check the project before running apply again.
    """


class Transient(Exception):
    """The request did not finish. Queries are retried. Mutations are not."""
