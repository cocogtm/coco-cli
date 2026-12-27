"""The chat commands: one table for the rule at the prompt, the hint for a typing error, and `/help`."""

from __future__ import annotations

import difflib
import textwrap

COMMANDS = {  # name: (what can follow it, text)
    "/help": ("", "Show this list."),
    "/new": ("", "Start a new chat."),
    "/chats": ("", "List the 10 most recent chats and open one."),
    "/open": ("[<id>]", "Open a chat by its id. Without an id: the same as /chats."),
    "/mode": ("[safe|ask|autonomous]", "Show or change what Coco may do without a question."),
    "/model": ("[<name or id>|default]",
               "List the models, or choose one for your next messages (default: no choice)."),
    "/attach": ("[<file.csv>|--library|--clear]",
                "Add a CSV file to your next message (--library: one that is in Coco), or --clear them."),
    "/download": ("[<number or name>]",
                  "Save the last file that Coco made in this chat, or another one, in the current folder."),
    "/review": ("", "Answer the beliefs and the meta proposals that wait for you."),
    "/strategies": ("", "Show the choices for a first strategy again, and pick one or skip them."),
    "/credits": ("", "Show your credit balance and the billing link."),
    "/retry": ("", "Run the failed or paused turn again, when Coco says that it is possible."),
    "/stop-run": ("", "Stop the active run of this chat."),
    "/quit": ("", "End the session."),
}
COCO_WORDS = {  # SLASH_COMMANDS in ChatInput.tsx of the web app
    "/strategy": "Turn the current flow into a saved strategy.",
    "/research": "Deep-dive an account or person.",
    "/clear": "Start the conversation fresh. (/new starts a new chat without a message.)",
}
_KEYS = {
    "Enter": "Send the message.",
    "\\ then Enter, or Alt+Enter": "Start a new line in the message.",
    "Up, Down": "Go through your earlier messages and commands.",
    "Ctrl-C": "Stop the turn while Coco works. At the prompt: end the session.",
    "Ctrl-D": "End the session, on an empty line.",
}
_FIRST = (  # the onboarding (COC-2420)
    "After `coco login`, `coco` first asks the setup questions (the onboarding). Then the chat opens.",
    "Answer with the numbers of the list, for several choices for example 1,3.",
    "Ctrl-C pauses the setup. To go on, type: continue onboarding",
    "Without a terminal (`coco ask`, a pipe) the CLI answers no setup question and gives the web link.",
)
_RULE = """\
A line that starts with / is a command and is never sent to Coco, also when it has a typing error.
Two exceptions are sent: the words for Coco above, and a first word with a second / in it, such as
/Users/me/file.csv or /api/v1. To send other text that starts with /, put a word before it."""

_MIN_TEXT = 30  # columns that a text needs beside the names


def parse(text: str) -> tuple[str, str]:
    """(command, what follows it), or ("", text) for a message to Coco. The rule is `_RULE`."""
    word, *rest = text.split(None, 1)
    if not word.startswith("/") or "/" in word[1:] or word in COCO_WORDS:
        return "", text
    return word, rest[0].strip() if rest else ""


def refusal(name: str, rest: str) -> str | None:
    """Why this command cannot run; None when it can."""
    if name not in COMMANDS:
        words = [word[1:] for word in (*COMMANDS, *COCO_WORDS)]
        near = difflib.get_close_matches(name[1:].lower(), words, 1)
        hint = f"Did you mean /{near[0]}?" if near else "Type /help to see the commands."
        shown = name if len(name) <= 40 else name[:40] + "..."
        return f"unknown command {shown}. {hint} Nothing was sent."
    if rest and not COMMANDS[name][0]:
        return f"{name} takes no text after it. Nothing was sent."
    return None


def help_text(columns: int = 0) -> str:
    """The text for `/help`; lines break between words for a terminal with this many columns (0: no terminal)."""
    columns = columns or 1000
    commands = {f"{name} {takes}".strip(): text for name, (takes, text) in COMMANDS.items()}
    width = max(map(len, (*commands, *COCO_WORDS, *_KEYS)))
    beside = columns - width - 4  # the space for the texts; a narrow terminal has them below the names
    lines = []

    def wrap(text: str, indent: str, hang: str) -> list[str]:
        return textwrap.wrap(
            text, columns, initial_indent=indent, subsequent_indent=hang,
            break_long_words=False, break_on_hyphens=False,
        )

    for title, rows in (
        ("Chat commands (they run here and are not sent to Coco):", commands),
        ("Words for Coco (sent as a message, which uses credits):", COCO_WORDS),
        ("Keys on a terminal:", _KEYS),
    ):
        lines += wrap(title, "", "")
        for left, text in rows.items():
            if beside < _MIN_TEXT:
                lines += wrap(left, "  ", "    ") + wrap(text, "      ", "      ")
            else:
                lines += wrap(text, f"  {left:<{width}}  ", " " * (width + 4))
        lines.append("")
    lines += wrap("First start:", "", "")
    for sentence in _FIRST:
        lines += wrap(sentence, "  ", "    ")
    lines.append("")
    fits = max(map(len, _RULE.splitlines())) <= columns
    return "\n".join([*lines, _RULE if fits else "\n".join(wrap(_RULE, "", ""))])
