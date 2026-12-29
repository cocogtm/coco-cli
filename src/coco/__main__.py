"""Command line entry point."""

from __future__ import annotations

import argparse
import os
import sys

from coco import (
    __version__,
    accountsettings,
    aiaccounts,
    ask,
    autonomy,
    commands,
    credits,
    filecmds,
    inbox,
    insights,
    integrations,
    login,
    marketcmds,
    openpage,
    resources,
    runs,
    shares,
    workspaces,
)
from coco.config import ConfigError, Exit, resolve_app
from coco.output import err
from coco.repl import Repl

_APP = "address of the Coco app, for another server than the default"
_STRATEGY = "id of the strategy from `coco strategies list`, or its first characters (at least 4)"
_TASK = "ref of the task from `coco tasks list`, or the first characters of its id (at least 4)"
_CHAT = "id of the chat, from `coco chats list`"
_FILE = "id of the file from `coco files list`, or its first characters (at least 4)"
_TOOL = "name or display name from `coco integrations list`, in any letter case, for example hubspot; crm is CRM / Database"
_PENDING = "id of the item from `coco pending list`, or its first characters (at least 4)"


class _Parser(argparse.ArgumentParser):
    """A wrong option or argument exits with Exit.USAGE: 2, the code of argparse, means `not signed in`."""

    def error(self, message: str):
        self.print_usage(sys.stderr)
        self.exit(int(Exit.USAGE), f"{self.prog}: error: {message}\n")


def _command(parent, name: str, text: str) -> argparse.ArgumentParser:
    """A command whose text is in the list of its parent and in its own --help."""
    parser = parent.add_parser(name, help=text, description=text, allow_abbrev=False)
    parser.add_argument("--app", default=argparse.SUPPRESS, help=_APP)
    return parser


def _group(parent, name: str, text: str, dest: str = "sub"):
    parser = parent.add_parser(name, help=text, description=text, allow_abbrev=False)
    return parser.add_subparsers(dest=dest, required=True, title="commands", metavar="<command>")


def _read_parser(parent, name: str, text: str) -> argparse.ArgumentParser:
    parser = _command(parent, name, text)
    parser.add_argument("--json", action="store_true", help="print the full answer as JSON")
    return parser


def _write_parser(
    parent, name: str, text: str, yes: str = "do not ask first; works only without a terminal, for scripts"
) -> argparse.ArgumentParser:
    parser = _read_parser(parent, name, text)
    parser.add_argument("--yes", action="store_true", help=yes)
    return parser


def _no_echo(parser: argparse.ArgumentParser):
    """An error that does not repeat the arguments: one of them can be an API key."""

    def error(_message: str):
        parser.print_usage(sys.stderr)
        parser.exit(
            int(Exit.USAGE),
            f"{parser.prog}: error: wrong arguments (not shown). The CLI asks for the key; "
            "it is never an argument.\n",
        )

    return error


def _version(text: str) -> int:
    digits = text.strip().lower().removeprefix("v")
    if not digits.isdecimal():
        raise argparse.ArgumentTypeError("type the number of a version, for example 3")
    return int(digits)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="coco",
        allow_abbrev=False,
        description="Coco in the terminal. Without a command it starts a chat; type /help in the chat.",
        epilog="`coco <command> --help` explains one command.",
    )
    parser.add_argument(
        "--version", action="version", version=f"coco {__version__}", help="print the version"
    )
    parser.add_argument("--app", default=None, help=_APP)
    parser.add_argument("--conversation", default=None, metavar="ID", help=f"open this chat: {_CHAT}")
    parser.add_argument(
        "--model", default=None, metavar="NAME", help="name or id of the model for the chat; /model lists them"
    )
    parser.add_argument(
        "--strategy", default=None, metavar="ID", help=f"start a chat about this strategy: {_STRATEGY}"
    )
    sub = parser.add_subparsers(dest="cmd", title="commands", metavar="<command>")

    ask_parser = _command(sub, "ask", "Send one message to Coco and print only the answer, for scripts.")
    ask_parser.epilog = (
        "Mode lines, links and tool lines go to stderr. Without a terminal of its own, a script never answers "
        "a card: a write approval is refused, and a question for a person stops the answer. "
        "Exit codes: 0 the answer is complete, 1 Coco or the server gave an error, 2 not signed in, "
        "6 the answer stopped before its end, 7 a card was refused or needs a person, 64 a wrong option, "
        "130 Ctrl-C. The README lists all exit codes."
    )
    ask_parser.add_argument(
        "question", nargs="?", help="the message; without it, the CLI reads stdin to its end as one message"
    )
    ask_parser.add_argument(
        "--conversation", default=argparse.SUPPRESS, metavar="ID", help=f"continue this chat: {_CHAT}"
    )
    ask_parser.add_argument(
        "--mode", choices=autonomy.MODES,
        help="the mode of this message; with --conversation it is saved for the chat, as /mode does",
    )
    ask_parser.add_argument(
        "--attach", action="append", metavar="FILE", help="a CSV file (10 MiB max) for the message; can be repeated"
    )
    ask_parser.add_argument(
        "--json", action="store_true", help="print the answer, the chat id, the files and the status as JSON"
    )

    login_parser = _command(sub, "login", "Sign in with the browser.")
    login_parser.add_argument(
        "--no-browser", action="store_true",
        help="print the link and ask for the code, for a computer without a browser",
    )
    _command(sub, "logout", "Sign out and revoke the login of this computer.")
    _read_parser(sub, "whoami", "Show who is signed in: name, email, company and workspace.")
    workspaces.add_parser(_group(sub, "workspace", "List your workspaces and switch to another one."), _read_parser)
    _read_parser(sub, "credits", "Show your credit balance and the billing link.")
    open_parser = _command(sub, "open", "Open a page of the web app in the browser.")
    open_parser.add_argument(
        "page", help=f"one of: {openpage.PAGES}; or a path such as /strategies/<id>"
    )

    strategies = _group(sub, "strategies", "List, show, run and change strategies.")
    strategies_list = _read_parser(strategies, "list", "List your strategies.")
    strategies_list.add_argument("--status", help="only this status, for example monitored or pending_approval")
    strategies_list.add_argument(
        "--include-archived", action="store_true", help="also the archived strategies"
    )
    strategies_show = _read_parser(strategies, "show", "Show the plan of one strategy.")
    strategies_show.add_argument("id", help=_STRATEGY)
    strategies_show.add_argument(
        "--full", action="store_true", help="each field of the plan, and no cut"
    )
    strategies_pause = _write_parser(strategies, "pause", "Pause a strategy.")
    strategies_pause.add_argument("id", help=_STRATEGY)
    strategies_pause.add_argument("--reason", help="why, saved with the pause")
    strategies_pause.add_argument("--note", help="a note, used when there is no --reason")
    strategies_resume = _write_parser(strategies, "resume", "Resume a paused strategy.")
    strategies_resume.add_argument("id", help=_STRATEGY)
    strategies_resume.add_argument("--note", help="a note, saved with the change")
    for name, text in (
        ("run", "Run a strategy now. On a draft this also approves the draft; only in a terminal."),
        ("stop", "Stop a strategy. This cannot be undone."),
        ("rename", "Give a strategy a new name."),
        ("duplicate", "Copy a strategy as a draft."),
        ("archive", "Archive a strategy. Its scheduled runs stop until you unarchive it."),
        ("unarchive", "Bring an archived strategy back, with its schedule."),
    ):
        strategy_parser = _write_parser(strategies, name, text)
        strategy_parser.add_argument("id", help=_STRATEGY)
        if name == "rename":
            strategy_parser.add_argument("name", help="the new name, at most 200 characters")
    strategies_schedule = _write_parser(
        strategies, "schedule", "Show the schedule of a strategy, or change it with an option."
    )
    strategies_schedule.add_argument("id", help=_STRATEGY)
    strategies_schedule.add_argument(
        "--cron", metavar="EXPRESSION",
        help="the new schedule: '0 9 * * 1-5' is weekdays at 09:00, '0 9 * * *' is every day, "
        "'0 9 * * 1' is Mondays",
    )
    strategies_schedule.add_argument(
        "--scheduled-actions", dest="actions", choices=("on", "off"),
        help="on: a scheduled run may take the steps that the policy permits; off: it only monitors",
    )
    strategies_runs = _read_parser(strategies, "runs", "List the runs of a strategy, newest first.")
    strategies_runs.add_argument("id", help=_STRATEGY)
    strategies_runs.add_argument("--limit", type=int, help="how many, at most 100 (default 50)")
    strategies_runs.add_argument("--offset", type=int, help="how many of the newest runs to leave out")
    strategies_versions = _read_parser(
        strategies, "versions", "List the saved versions of a strategy, newest first."
    )
    strategies_versions.add_argument("id", help=_STRATEGY)
    strategies_restore = _write_parser(
        strategies, "restore", "Put a saved version back, while the strategy is pending approval."
    )
    strategies_restore.add_argument("id", help=_STRATEGY)
    strategies_restore.add_argument(
        "version", type=_version, help="number of the version, from `coco strategies versions`"
    )

    shares.add_parsers(sub, _group, _read_parser, _write_parser, _STRATEGY)

    tasks = _group(sub, "tasks", "List, show, create and change tasks.")
    tasks_list = _read_parser(tasks, "list", "List your tasks.")
    tasks_list.add_argument(
        "--board-status", action="append", dest="board_status",
        help="open, pending_decision, in_progress, paused, failed, completed or cancelled; "
        "can be repeated",
    )
    tasks_list.add_argument(
        "--source", action="append", help="todo, strategy or cron; can be repeated"
    )
    tasks_list.add_argument("--owner", help="coco or user")
    tasks_list.add_argument("--urgency", help="high, medium or low")
    tasks_list.add_argument("--query", dest="q", help="only tasks with this text")
    tasks_list.add_argument("--scheduled", action="store_true", help="only repeating tasks")
    tasks_show = _read_parser(tasks, "show", "Show one task and its last runs.")
    tasks_show.add_argument("ref", help=_TASK)
    tasks_runs = _read_parser(tasks, "runs", "List the runs of a task, or show the steps of one run.")
    tasks_runs.add_argument("ref", help=_TASK)
    tasks_runs.add_argument(
        "run", nargs="?", help="id of the run, or its first characters (at least 4); shows its steps"
    )
    tasks_runs.add_argument(
        "--follow", action="store_true",
        help="print each new step until the run ends, without <run> of the newest run; "
        "Ctrl-C stops only the wait",
    )
    tasks_create = _write_parser(tasks, "create", "Create a task.")
    tasks_create.set_defaults(fail=tasks_create.error)
    tasks_create.add_argument("title", help="title of the task")
    tasks_create.add_argument("--description", help="what to do")
    tasks_create.add_argument("--urgency", help="high, medium or low")
    tasks_create.add_argument("--due", help="due date, for example 2027-01-31")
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
    for name, text in (
        ("execute", "Let Coco do a task now."),
        ("done", "Mark a task as done."),
        ("decline", "Decline a task."),
        ("owner", "Hand a task over to Coco or to the user."),
        ("pause", "Pause the schedule of your repeating task."),
        ("resume", "Resume the schedule of your repeating task."),
        ("delete", "Delete your repeating task, its schedule and its run history."),
    ):
        task_parser = _write_parser(tasks, name, text)
        task_parser.add_argument("ref", help=_TASK)
        if name == "owner":
            task_parser.add_argument("owner", choices=("coco", "user"), help="the new owner")

    runs_list = _read_parser(
        _group(sub, "runs", "Show what ran: strategies, plays and scheduled jobs."),
        "list", "List all runs, newest first.",
    )
    runs_list.add_argument("--kind", type=str.lower, help="only this kind: strategy, play or cron")
    runs_list.add_argument("--limit", type=int, help="how many, at most 200 (default 50)")
    runs_list.add_argument("--offset", type=int, help="how many of the newest runs to leave out")

    pending = _group(sub, "pending", "List, show, approve and reject what waits for your decision.")
    _read_parser(pending, "list", "List what waits for you: drafts, approvals, proposals and captured writes.")
    _read_parser(pending, "show", "Show the full content of one item.").add_argument("id", help=_PENDING)
    for name, text in (
        ("approve", "Show an item and approve it after a question. A strategy draft then starts."),
        ("reject", "Show an item and reject it after a question."),
    ):
        pending_parser = _command(pending, name, text + " Only in a terminal.")
        pending_parser.add_argument("id", help=_PENDING)
        pending_parser.add_argument("--yes", action="store_true", help="has no effect here: the CLI always asks")

    inbox.add_parser(_command, sub)

    chats = _group(sub, "chats", "List, show and delete chats.")
    chats_list = _read_parser(chats, "list", "List your chats, newest first.")
    chats_list.add_argument("--limit", type=int, help="how many, at most 200 (default 50)")
    chats_list.add_argument("--offset", type=int, help="how many of the newest chats to leave out")
    chats_show = _read_parser(chats, "show", "Print all messages of a chat.")
    chats_show.add_argument("id", help=_CHAT)
    chats_delete = _write_parser(chats, "delete", "Delete a chat.", yes="do not ask first")
    chats_delete.add_argument("id", help=_CHAT)

    insights.add_parsers(sub, _group, _command, _read_parser, _write_parser)

    files = _group(sub, "files", "List, download, rename and delete the files that are in Coco.")
    _read_parser(files, "list", "List your files, newest first.")
    files_download = _command(files, "download", "Save a file on this computer.")
    files_rename = _write_parser(files, "rename", "Give a file a new name.")
    files_delete = _write_parser(files, "delete", "Delete a file from your workspace. This cannot be undone.")
    for file_parser in (files_download, files_rename, files_delete):
        file_parser.add_argument("id", help=_FILE)
    files_download.add_argument(
        "-o", "--output", metavar="PATH",
        help="the new file, or the folder for it (default: the current folder and the name in Coco)",
    )
    files_rename.add_argument("name", help="the new name, at most 255 characters")

    marketcmds.add_parsers(sub, _group, _read_parser, _write_parser, _version)

    tools = _group(sub, "integrations", "List, connect and disconnect the tools that Coco can use.")
    _read_parser(tools, "list", "List the tools, if they work, and why not.")
    for tool_parser in (
        _command(
            tools, "connect",
            "Connect a tool and wait until it works. A self-serve CRM / Database (crm) is set up by the server "
            "without a token; the other tools open the connect page in the browser.",
        ),
        _write_parser(tools, "disconnect", "Disconnect a tool. Coco stops using it until you reconnect."),
    ):
        tool_parser.add_argument("name", help=_TOOL)

    ai = _group(
        sub, "ai-accounts",
        "List, connect and remove your own AI accounts: ChatGPT, an OpenAI key, an Anthropic key. "
        "Workspace AI accounts, for all members, stay in the web app (admins only): coco open account.",
    )
    _read_parser(ai, "list", "List your own AI accounts and their state, as on the web page.")
    ai_connect = _command(
        ai, "connect",
        "Sign in with your ChatGPT account: the CLI prints a code and opens ChatGPT sign-in; "
        "it waits until you approve, at most 15 minutes. Ctrl-C stops only the wait.",
    )
    ai_connect.add_argument("provider", choices=("chatgpt",), help="chatgpt")
    ai_key = _command(
        ai, "set-key",
        "Save your own API key. The CLI asks for it on the terminal and does not show it; "
        "it is never an argument.",
    )
    ai_key.add_argument("provider", choices=aiaccounts.KEY_NAMES, help="openai or anthropic")
    ai_key.error = _no_echo(ai_key)  # a pasted key in a wrong place must not be printed back
    ai_key.set_defaults(fail=ai_key.error)
    ai_key.add_argument(
        "--stdin", action="store_true", help="read the key from stdin (one line), for a script without a terminal"
    )
    ai_remove = _write_parser(ai, "remove", "Disconnect your own AI account. Coco stops using it.")
    ai_remove.add_argument("provider", choices=aiaccounts.NAMES, help="chatgpt, openai or anthropic")

    accountsettings.add_parser(
        _group(sub, "settings", "Show and change the defaults of your account: mode, model, notifications."),
        _group, _read_parser, _write_parser,
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args, extra = parser.parse_known_args(argv)
    if extra:  # as parse_args, but set-key does not print them
        getattr(args, "fail", parser.error)("unrecognized arguments: " + " ".join(extra))
    if (args.cmd, getattr(args, "sub", None)) == ("tasks", "create"):
        if args.timezone is not None and args.repeat is None:
            args.fail("--timezone needs --repeat")
        args.timezone = args.timezone or "UTC"  # the web app repeats in UTC
    try:
        app = resolve_app(getattr(args, "app", None))
        if args.cmd == "ask":
            return ask.run(app, args)
        if args.cmd == "login":
            return login.login(app, no_browser=args.no_browser)
        if args.cmd == "logout":
            return commands.logout(app)
        if args.cmd == "whoami":
            return commands.whoami(app, as_json=args.json)
        if args.cmd == "workspace":
            return workspaces.run(app, args)
        if args.cmd == "credits":
            return credits.run(app, args.json)
        if args.cmd == "open":
            return openpage.open_page(app, args.page)
        if args.cmd == "runs" or (args.cmd, getattr(args, "sub", None)) == ("tasks", "runs"):
            return runs.run(app, args)
        if args.cmd in ("strategies", "tasks", "pending", "chats"):
            return resources.run(app, args)
        if args.cmd == "inbox":
            return inbox.run(app, args)
        if args.cmd == "files":
            return filecmds.run(app, args)
        if args.cmd in ("actions", "beliefs"):
            return insights.run(app, args)
        if args.cmd == "shares":
            return shares.run(app, args)
        if args.cmd == "integrations":
            return integrations.run(app, args)
        if args.cmd in ("skills", "marketplace"):
            return marketcmds.run(app, args)
        if args.cmd == "ai-accounts":
            return aiaccounts.run(app, args)
        if args.cmd == "settings":
            return accountsettings.run(app, args)
        repl = Repl(app, conversation=args.conversation, model=args.model, strategy=args.strategy)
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
