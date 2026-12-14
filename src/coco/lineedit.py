"""The line editor of the REPL on a terminal: keys, history, and a paste that is one text.

It runs on the prompt thread of the REPL. The loop ends an open prompt with `close_prompt`, so the
terminal is back in its normal mode before anything else is printed.
"""

from __future__ import annotations

import fcntl
import os
import select
import signal
import struct
import sys
import termios
import time
from contextlib import suppress

from prompt_toolkit import PromptSession
from prompt_toolkit.application import create_app_session
from prompt_toolkit.data_structures import Point
from prompt_toolkit.enums import DEFAULT_BUFFER
from prompt_toolkit.filters import has_focus
from prompt_toolkit.history import DummyHistory, InMemoryHistory
from prompt_toolkit.input.typeahead import clear_typeahead
from prompt_toolkit.input.vt100 import Vt100Input
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout.processors import TabsProcessor
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.renderer import Renderer
from prompt_toolkit.utils import is_dumb_terminal

from coco.output import clean

_PASTE_START, _PASTE_END = b"\x1b[200~", b"\x1b[201~"
_MARKS_ON, _MARKS_OFF = b"\x1b[?2004h", b"\x1b[?2004l"  # the terminal marks a paste, or not
_RESET = b"\x1b[0m\x1b[?7h\x1b[?25h\r\n"  # colours off, line wrap on, cursor on
_QUIET = 0.05  # seconds without input after which a paste has fully arrived
_CUT_PASTE = 1.0  # ... when its end mark is still missing
_CLOSE = 2.0  # seconds the prompt thread gets to leave the prompt


def _harmless(text: str) -> str:
    """Typed or pasted text without control characters and broken bytes; every line break is LF."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return clean(text).encode("utf-8", "ignore").decode("utf-8")


def _tell_terminal(data: bytes) -> None:
    try:
        os.write(sys.__stdout__.fileno(), data)
    except OSError:  # the terminal is gone: the session must still end in the normal way
        pass


class _Input(Vt100Input):
    """Keys work again after a paste without its end mark.

    While a turn runs, the system cuts a pasted line at 4 KB, and the end mark with it. The prompt would
    wait for the mark for ever. A slow paste looks the same, so silence alone must not end it: one Enter
    after the silence does. It only shows the text; the next Enter sends it.
    """

    _silent = False

    def _unfinished(self) -> str | None:
        parser = self.vt100_parser
        return parser._paste_buffer if parser._in_bracketed_paste else None

    def read_keys(self):
        before, silent, self._silent = self._unfinished(), self._silent, False
        keys = super().read_keys()
        after = self._unfinished()
        if silent and before is not None and after in (before + "\r", before + "\n", before + "\x03"):
            self.vt100_parser._paste_buffer = before  # this key is not a part of the text
            self.vt100_parser.feed(_PASTE_END.decode())
            if after.endswith("\x03"):
                self.vt100_parser.feed("\x03")
            keys, self._buffer = keys + self._buffer, []
        return keys

    def flush_keys(self):  # called when no input came for half a second
        self._silent = True
        return super().flush_keys()


def _wraps_again() -> bool:
    """Whether the terminal wraps the old rows again in a narrower window. Most do; xterm and screen cut them."""
    return "TMUX" in os.environ or not {"XTERM_VERSION", "STY"} & os.environ.keys()


class _Renderer(Renderer):
    """Finds the first row of the prompt again after the window became narrower.

    The terminal wraps each row that was drawn for the wider window, so the cursor is then more rows below
    the start of the prompt than the last drawing says. Without this, the rows above stay as old copies.
    """

    def render(self, *args, **kwargs) -> None:
        self._follow_the_terminal()
        super().render(*args, **kwargs)

    def erase(self, *args, **kwargs) -> None:
        self._follow_the_terminal()
        super().erase(*args, **kwargs)

    def _follow_the_terminal(self) -> None:
        screen, old, width = self._last_screen, self._last_size, self.output.get_size().columns
        if screen is None or old is None or width >= old.columns or not _wraps_again():
            return
        cursor, rows = self._cursor_pos, 0
        for y in range(cursor.y + 1):
            column = 0
            row = screen.data_buffer[y]
            drawn = [x for x, cell in row.items() if cell.char != " " or self._style_string_has_style[cell.style]]
            end = cursor.x if y == cursor.y else max(drawn, default=-1) + 1
            x = 0
            while x < end:
                cells = row[x].width or 1
                if column + cells > width:  # a wide character does not fit in the last cell
                    rows, column = rows + 1, 0
                column += cells
                x += cells
            rows += y < cursor.y
        self._cursor_pos = Point(x=min(column, width - 1), y=rows)
        self._last_screen = None  # draw everything again


class LineEditor:
    """`read_line` for the REPL. Only lines typed at `chat_prompt` go into the history."""

    def __init__(self, chat_prompt: str, closed: object) -> None:
        self._chat_prompt = chat_prompt
        self._closed = closed  # what a read returns when `close_prompt` ended it
        self._fd = sys.stdin.fileno()
        # `coco | tee log` and TERM=dumb cannot show an edit: plain input(), as before
        self._draws = sys.stdout.isatty() and not is_dumb_terminal()
        self._history = InMemoryHistory()  # this session only, never on disk
        self._app = None
        self._open = False  # plain flags, no locks: the SIGTERM handler uses them too
        self._stop = False
        self._finished = False
        self._normal = termios.tcgetattr(self._fd)
        self._keys = self._bindings()

    @property
    def draws(self) -> bool:
        """True when text printed while a prompt is open goes above the prompt."""
        return self._draws

    def start(self) -> None:
        if not self._draws:
            return
        _tell_terminal(_MARKS_ON)  # also while a turn runs: that paste is one text too
        if signal.getsignal(signal.SIGTERM) is signal.SIG_DFL:
            try:
                signal.signal(signal.SIGTERM, self._terminated)
            except ValueError:  # not the main thread
                pass

    def finish(self) -> None:
        """Restore the terminal; no prompt opens after this."""
        self._finished = True
        self.close_prompt()
        if not self._draws:
            return
        if self._open:  # the prompt thread hangs: restore without it
            with suppress(termios.error):
                termios.tcsetattr(self._fd, termios.TCSANOW, self._normal)
            _tell_terminal(_RESET)
        _tell_terminal(_MARKS_OFF)
        if signal.getsignal(signal.SIGTERM) == self._terminated:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)

    def _terminated(self, _signum, _frame) -> None:
        self.finish()
        os.kill(os.getpid(), signal.SIGTERM)

    def close_prompt(self) -> None:
        """End an open prompt from another thread and wait until the terminal is restored."""
        self._stop = True
        app = self._app
        loop = app.loop if app is not None else None
        if loop is not None:
            try:
                loop.call_soon_threadsafe(self._exit)
            except RuntimeError:  # it has just ended by itself
                pass
        deadline = time.monotonic() + _CLOSE
        while self._open and time.monotonic() < deadline:
            time.sleep(0.005)

    def _exit(self) -> None:
        app = self._app
        if self._stop and app is not None and app.future is not None and not app.future.done():
            app.exit(result=self._closed)

    def __call__(self, prompt: str):
        self._stop = False
        self._open = True
        try:
            if self._finished:
                return self._closed
            chat = prompt == self._chat_prompt
            if not chat:
                self._drop_waiting_input()
            if not self._draws:
                return input(prompt)
            if chat and self._end_is_waiting():
                raise EOFError
            return self._read(prompt, chat)
        except (OSError, termios.error):  # the terminal is gone
            raise EOFError from None
        finally:
            self._open = False

    def _read(self, prompt: str, chat: bool):
        source, screen = _Input(sys.stdin), Vt100_Output.from_pty(sys.stdout)
        screen.enable_cpr = False  # no cursor position reports: a late one would look like typed text
        if not chat:
            clear_typeahead(source)
        session: PromptSession = PromptSession(
            history=self._history if chat else DummyHistory(),
            key_bindings=self._keys,
            input_processors=[TabsProcessor(char1=" ", char2=" ")],
            enable_suspend=True,
            input=source,
            output=screen,
        )
        session.app.renderer = _Renderer(session.app.renderer.style, screen)
        self._app = session.app
        _tell_terminal(b"\r\x1b[K")  # keys typed before the prompt left their echo on this line
        try:
            # the loop can print while the prompt is open (a reconnect): that text goes above the prompt
            with create_app_session(input=source, output=screen), patch_stdout(raw=True):
                line = session.prompt(
                    [("bg:ansidefault", prompt)],  # with a style, the space at its end is written too
                    pre_run=self._exit,
                    set_exception_handler=False,
                    handle_sigint=False,
                )
        finally:
            self._app = None
            if not self._finished:
                _tell_terminal(_MARKS_ON)  # the prompt has switched it off
        return _harmless(line) if isinstance(line, str) else line

    def _bindings(self) -> KeyBindings:
        keys = KeyBindings()
        editing = has_focus(DEFAULT_BUFFER)

        @keys.add("enter", filter=editing)
        def _enter(event) -> None:
            buffer = event.current_buffer
            if event.key_processor.input_queue or self._waiting():
                # More text came with this Enter: a paste in a terminal that does not mark it.
                buffer.insert_text("\n")
            elif buffer.document.is_cursor_at_the_end and buffer.text.endswith("\\"):
                buffer.delete_before_cursor()
                buffer.insert_text("\n")
            else:
                buffer.validate_and_handle()

        @keys.add("escape", "enter", filter=editing)
        def _new_line(event) -> None:
            event.current_buffer.insert_text("\n")

        @keys.add(Keys.BracketedPaste, filter=editing)
        def _paste(event) -> None:
            event.current_buffer.insert_text(_harmless(event.data))

        return keys

    def _waiting(self, seconds: float = 0) -> bool:
        return bool(select.select([self._fd], [], [], seconds)[0])

    def _end_is_waiting(self) -> bool:
        """Ctrl-D typed while a turn ran: the terminal holds it as a read of zero bytes."""
        if not self._waiting():
            return False
        count = struct.unpack("i", fcntl.ioctl(self._fd, termios.FIONREAD, bytes(4)))[0]
        return count == 0 and os.read(self._fd, 1) == b""

    def _drop_waiting_input(self) -> None:
        """What was typed or pasted before this question must not answer it."""
        before = termios.tcgetattr(self._fd)
        mode = termios.tcgetattr(self._fd)
        mode[3] &= ~(termios.ICANON | termios.ECHO)  # also a line without its Enter; Ctrl-C still works
        mode[6][termios.VMIN], mode[6][termios.VTIME] = 1, 0
        termios.tcsetattr(self._fd, termios.TCSANOW, mode)
        try:
            seen, wait = b"", 0.0
            while not self._stop and self._waiting(wait):
                chunk = os.read(self._fd, 4096)
                if not chunk:
                    break
                seen += chunk
                cut = seen.rfind(_PASTE_START) > seen.rfind(_PASTE_END)
                wait = _CUT_PASTE if cut else _QUIET
        finally:
            termios.tcsetattr(self._fd, termios.TCSANOW, before)
