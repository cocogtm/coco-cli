"""Command line entry point."""

from __future__ import annotations

import argparse
import os
import sys

from coco import __version__, commands, login, openpage, resources
from coco.config import ConfigError, Exit, resolve_app
from coco.output import err
from coco.repl import Repl


def _read_parser(parent, name: str):
    parser = parent.add_parser(name, allow_abbrev=False)
    parser.add_argument("--app", default=argparse.SUPPRESS)
    parser.add_argument("--json", action="store_true")
    return parser


def _write_parser(parent, name: str):
    parser = _read_parser(parent, name)
    parser.add_argument("--yes", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="coco", allow_abbrev=False)
    parser.add_argument("--version", action="version", version=f"coco {__version__}")
    parser.add_argument("--app", default=None)
    parser.add_argument("--conversation", default=None)
    sub = parser.add_subparsers(dest="cmd")

    login_parser = sub.add_parser("login", allow_abbrev=False)
    login_parser.add_argument("--no-browser", action="store_true")
    login_parser.add_argument("--app", default=argparse.SUPPRESS)

    logout_parser = sub.add_parser("logout", allow_abbrev=False)
    logout_parser.add_argument("--app", default=argparse.SUPPRESS)

    whoami_parser = sub.add_parser("whoami", allow_abbrev=False)
    whoami_parser.add_argument("--app", default=argparse.SUPPRESS)

    open_parser = sub.add_parser("open", allow_abbrev=False)
    open_parser.add_argument("page")
    open_parser.add_argument("--app", default=argparse.SUPPRESS)

    strategies = sub.add_parser("strategies", allow_abbrev=False)
    strategies_sub = strategies.add_subparsers(dest="sub", required=True)
    strategies_list = _read_parser(strategies_sub, "list")
    strategies_list.add_argument("--status")
    strategies_list.add_argument("--include-archived", action="store_true")
    strategies_show = _read_parser(strategies_sub, "show")
    strategies_show.add_argument("id")
    strategies_pause = _write_parser(strategies_sub, "pause")
    strategies_pause.add_argument("id")
    strategies_pause.add_argument("--reason")
    strategies_pause.add_argument("--note")
    strategies_resume = _write_parser(strategies_sub, "resume")
    strategies_resume.add_argument("id")
    strategies_resume.add_argument("--note")
    strategies_run = _write_parser(strategies_sub, "run")
    strategies_run.add_argument("id")

    tasks = sub.add_parser("tasks", allow_abbrev=False)
    tasks_sub = tasks.add_subparsers(dest="sub", required=True)
    tasks_list = _read_parser(tasks_sub, "list")
    tasks_list.add_argument("--board-status", action="append", dest="board_status")
    tasks_list.add_argument("--source", action="append")
    tasks_list.add_argument("--owner")
    tasks_list.add_argument("--urgency")
    tasks_list.add_argument("--query", dest="q")
    tasks_list.add_argument("--scheduled", action="store_true")
    tasks_show = _read_parser(tasks_sub, "show")
    tasks_show.add_argument("ref")
    tasks_create = _write_parser(tasks_sub, "create")
    tasks_create.add_argument("title")
    tasks_create.add_argument("--description")
    tasks_create.add_argument("--urgency")
    tasks_create.add_argument("--due")
    tasks_create.add_argument("--impact", type=int, help="0 to 100; without it Coco decides")
    tasks_create.add_argument(
        "--effort", type=str.upper, help="S, M, L or XL; without it Coco decides"
    )
    tasks_create.add_argument(
        "--repeat",
        help="daily, weekdays, 'weekly on Tue' or 'monthly on 15'; add 'at 14:30' (default 09:00)",
    )
    tasks_create.add_argument(
        "--timezone", help="of --repeat, for example Europe/Berlin (default UTC)"
    )
    for name in ("execute", "done", "decline", "owner", "pause", "resume", "delete"):
        task_parser = _write_parser(tasks_sub, name)
        task_parser.add_argument("ref")
        if name == "owner":
            task_parser.add_argument("owner", choices=("coco", "user"))

    chats = sub.add_parser("chats", allow_abbrev=False)
    chats_sub = chats.add_subparsers(dest="sub", required=True)
    chats_list = _read_parser(chats_sub, "list")
    chats_list.add_argument("--limit", type=int)
    chats_list.add_argument("--offset", type=int)
    chats_show = _read_parser(chats_sub, "show")
    chats_show.add_argument("id")
    chats_delete = _write_parser(chats_sub, "delete")
    chats_delete.add_argument("id")

    args = parser.parse_args(argv)
    if (args.cmd, getattr(args, "sub", None)) == ("tasks", "create"):
        if args.timezone is not None and args.repeat is None:
            tasks_create.error("--timezone needs --repeat")
        args.timezone = args.timezone or "UTC"  # the web app repeats in UTC
    try:
        app = resolve_app(getattr(args, "app", None))
        if args.cmd == "login":
            return login.login(app, no_browser=args.no_browser)
        if args.cmd == "logout":
            return commands.logout(app)
        if args.cmd == "whoami":
            return commands.whoami(app)
        if args.cmd == "open":
            return openpage.open_page(app, args.page)
        if args.cmd in ("strategies", "tasks", "chats"):
            return resources.run(app, args)
        repl = Repl(app, conversation=args.conversation)
        code = repl.run()
        if repl.prompt_blocked():
            # A daemon thread still holds the stdin lock; a normal interpreter shutdown would
            # wait on it forever (measured on Linux after Ctrl-C at the prompt).
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(int(code))
        return code
    except ConfigError as exc:
        err(str(exc))
        return Exit.CONFIG


if __name__ == "__main__":
    sys.exit(main())
