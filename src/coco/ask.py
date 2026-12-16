"""`coco ask`: one message from a script. Only the answer goes to stdout; the exit code says how it ended."""

from __future__ import annotations

import contextlib
import json
import sys

from coco import output
from coco.config import Exit
from coco.output import Lines, clean, err, redact_obj
from coco.repl import Repl, Script

_NO_QUESTION = 'no question: type it after `coco ask` in quotes, or pipe it in: echo "..." | coco ask'
_STATUS = {Exit.OK: "complete", Exit.STOPPED: "stopped", Exit.REFUSED: "refused", 130: "stopped"}  # else: error


def question(argument: str | None) -> str:
    """The argument; without one, all of stdin, which is then one message. Empty: there is no question."""
    if argument is not None:
        return argument.strip()
    if sys.stdin is None or sys.stdin.isatty():
        return ""
    return sys.stdin.read().strip()


def _no_input(_prompt: str) -> str:
    raise EOFError  # `coco ask` never reads an answer: cards are refused or stop the turn


def run(app: str, args) -> int:
    text = question(args.question)
    if not text:
        err(_NO_QUESTION)
        return Exit.USAGE
    stdout = sys.stdout
    open_line = [False]
    lines = Lines()  # redacted per line: a secret split over two chunks is still found

    def write(part: str, end: str) -> None:
        shown = lines.feed(part, end)
        if shown and not args.json:
            stdout.write(shown)
            stdout.flush()
            open_line[0] = not shown.endswith("\n")

    def show_open_line() -> None:  # before a notice or an error, and at the end
        rest = lines.flush()
        if rest and not args.json:
            stdout.write(rest)
            stdout.flush()
            open_line[0] = True

    repl = Repl(
        app, conversation=args.conversation, model=args.model, strategy=args.strategy, read_line=_no_input,
        interactive=False, script=Script(text, args.mode, args.attach or [], write),
    )
    output.before_output = show_open_line
    try:
        with contextlib.redirect_stdout(sys.stderr):  # mode, links, notices: everything but the answer
            code = repl.run()
    finally:
        output.before_output = None
    show_open_line()  # an answer that stopped mid-line
    if open_line[0]:
        stdout.write("\n")
    if args.json and repl.sent:
        payload = {
            "answer": clean("".join(repl.answer)),
            "conversationId": repl.conversation_id,
            "files": repl._files,
            "status": _STATUS.get(code, "error"),
        }
        stdout.write(json.dumps(redact_obj(payload), sort_keys=True, indent=2) + "\n")
    stdout.flush()
    return code
