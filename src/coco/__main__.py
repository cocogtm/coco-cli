"""Command line entry point."""

from __future__ import annotations

import argparse
import os
import sys

from coco import commands, login, openpage
from coco.config import ConfigError, Exit, resolve_app
from coco.output import err
from coco.repl import Repl


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="coco")
    parser.add_argument("--app", default=None)
    parser.add_argument("--conversation", default=None)
    sub = parser.add_subparsers(dest="cmd")

    login_parser = sub.add_parser("login")
    login_parser.add_argument("--no-browser", action="store_true")
    login_parser.add_argument("--app", default=argparse.SUPPRESS)

    logout_parser = sub.add_parser("logout")
    logout_parser.add_argument("--app", default=argparse.SUPPRESS)

    whoami_parser = sub.add_parser("whoami")
    whoami_parser.add_argument("--app", default=argparse.SUPPRESS)

    open_parser = sub.add_parser("open")
    open_parser.add_argument("page")
    open_parser.add_argument("--app", default=argparse.SUPPRESS)

    args = parser.parse_args(argv)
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
