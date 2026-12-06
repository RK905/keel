# SPDX-License-Identifier: Apache-2.0
"""The keel command."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence

from keel import __version__
from keel.client import Client
from keel.errors import KeelError, UnknownOutcome
from keel.load import LOGIN, REPO_NAME, load_board
from keel.run import apply, plan, sync


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    client: Client | None = None,
) -> int:
    environ = os.environ if env is None else env
    parser = _parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    token = ""
    try:
        board = load_board(args.board or environ.get("KEEL_BOARD") or "board.yaml")
        if args.mode == "validate":
            print(f"{board.path}: ok")
            return 0
        if client is None:
            token = token_from(environ)
            client = Client(token)
        if args.mode == "plan":
            report = plan(board, client)
        elif args.mode == "apply":
            _check_max(args.max_writes)
            report = apply(board, client, max_writes=args.max_writes)
        else:
            owner, name = _repo(args.repo)
            if args.number < 1:
                raise KeelError("--number must be a positive integer")
            if board.repo_for(f"{owner}/{name}") is None:
                raise KeelError(f"{owner}/{name} is not in the board file")
            _check_max(args.max_writes)
            report = sync(board, client, owner, name, args.number, max_writes=args.max_writes)
        for line in report.lines:
            print(line)
        return report.code
    except UnknownOutcome as exc:
        print(f"error: {_redact(exc, token, client)}", file=sys.stderr)
        return 2
    except KeelError as exc:
        print(f"error: {_redact(exc, token, client)}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


def token_from(env: Mapping[str, str]) -> str:
    """KEEL_TOKEN, then the gh CLI. Never GITHUB_TOKEN: in Actions that token cannot edit Projects."""
    found = env.get("KEEL_TOKEN", "").strip()
    if found:
        return found
    try:
        completed = subprocess.run(["gh", "auth", "token"], check=False, capture_output=True, text=True)
    except FileNotFoundError:
        completed = None
    if completed is not None and completed.returncode == 0 and completed.stdout.strip():
        return completed.stdout.strip()
    raise KeelError("no token. Set KEEL_TOKEN, or run gh auth login.")


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--board", help="path to the board file (default: $KEEL_BOARD, then ./board.yaml)")
    parser = argparse.ArgumentParser(prog="keel", description="GitHub Projects, defined as one YAML file.")
    parser.add_argument("--version", action="version", version=f"keel {__version__}")
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("validate", parents=[common], help="check the file, without talking to GitHub")
    sub.add_parser("plan", parents=[common], help="show what apply would change, without writing")
    apply_parser = sub.add_parser("apply", parents=[common], help="create what is missing and update cards")
    apply_parser.add_argument("--max-writes", type=int, default=100)
    sync_parser = sub.add_parser("sync", parents=[common], help="update the card for one issue or pull request")
    sync_parser.add_argument("--repo", required=True)
    sync_parser.add_argument("--number", required=True, type=int)
    sync_parser.add_argument("--max-writes", type=int, default=10)
    return parser


def _check_max(value: int) -> None:
    if not 1 <= value <= 500:
        raise KeelError("--max-writes must be an integer from 1 to 500")


def _repo(value: str) -> tuple[str, str]:
    owner, separator, name = value.partition("/")
    if not separator or "/" in name or not LOGIN.fullmatch(owner) or not REPO_NAME.fullmatch(name):
        raise KeelError("--repo must be OWNER/NAME")
    return owner, name


def _redact(error: Exception, token: str, client: Client | None) -> str:
    text = str(error)
    if token:
        text = text.replace(token, "***")
    if client is not None:
        text = client.redact(text)
    return text
