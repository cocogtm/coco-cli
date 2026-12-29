"""Interactive chat session over one asyncio runner."""

from __future__ import annotations

import asyncio
import hashlib
import signal
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass

from coco import (
    autonomy,
    cards,
    credits,
    creds,
    crmcard,
    filecmds,
    files,
    herdr,
    integrations,
    models,
    onboarding,
    pending,
    resources,
    reviews,
    slash,
    toolresult,
    workspaces,
)
from coco.authapi import AccessToken, ApiError, ApiTimeout, AuthError, InvalidGrant, WorkspaceLost
from coco.config import Exit
from coco.output import _safe, answer, columns, describe, end_answer, err, notice, out
from coco.ws_client import (
    BOOTSTRAP_CARDS,
    AuthRejected,
    AuthUnavailable,
    LoginRevoked,
    TokenExpired,
    WsClient,
    WsClosed,
    WsError,
    WsProtocolError,
    WsTimeout,
    cancel_frame,
    chat_frame,
    classify_close,
    strategy_options_request_frame,
)

_SIGNED_OUT = "not signed in; run `coco login`"
_EXPIRED = "Your CLI login expired or was revoked. Run `coco login`."
_REJECTED = "authentication rejected; run `coco login`"
_REVOKED = "Your CLI login was revoked. Run `coco login`."
_UNAVAILABLE = "login check unavailable; try again shortly"
_IDLE_REFRESH = 600  # seconds of JWT left below which an idle session refreshes
_SEND_REFRESH = 300  # ... and below which a chat is not sent on the old socket
_BACKOFF = (1, 2, 4)  # seconds before each retry after a 1011 `auth check unavailable`
_SIGINT = 130
_DRAIN = 2  # seconds to wait for a cancel to be answered
_RECENT = 10  # messages shown when a chat is opened, and chats in the picker
_LOAD_TIMEOUT = 15  # seconds for the history or the chat list
_NAME_WAIT = 0.5  # seconds that the start line waits for the name of the workspace, after the mode
_MODE_WAIT = 3  # seconds the prompt waits for the mode, a token refresh included
_SETUP_WAIT = 10  # seconds to wait for the first onboarding card after the connect
# the onboarding status and the connect before the first `> ` share it; then the first chat connects
_STARTUP_BUDGET = 5.0  # seconds (COC-2283)

# the server pushes these at connect, with no conversationId: never the answer to a chat
_INTERRUPTED = "request interrupted; resend"
_PARTLY_RAN = "request interrupted; it may have partly run - check before resending"
_NO_RETRY = "There is no failed turn to retry. Nothing was sent."
_RETRY_GONE = (
    "This failed turn can no longer be retried safely: the connection to Coco is a new one. Nothing was "
    "sent. You can send the message again as a new one."
)
_RETRY_FLOOR = 60  # seconds of JWT left below which even an open retry gives its socket up
_UNNAMED = (
    "The server did not give the id of this chat, so your next message starts a new chat. "
    "/chats lists this one if Coco saved it."
)
_LOST_CHAT = "session_not_found"  # the chat server does not know the id; it never started the turn
_SIDE_EFFECT_KINDS = frozenset({"autonomous_action", "artifact_ready"})


def _is_side_effect(kind: object) -> bool:
    return isinstance(kind, str) and (kind.startswith("tool_") or kind in _SIDE_EFFECT_KINDS)


def _exit_for(exc: BaseException) -> int:
    if isinstance(exc, (WsTimeout, ApiTimeout)):
        return Exit.TIMEOUT
    if isinstance(exc, WsProtocolError):
        return Exit.PROTOCOL
    return Exit.BACKEND


def _rejected_resume(message: str) -> bool:
    text = message.lower()
    return (
        "session expired" in text
        or "session token mismatch" in text
        or "session token user mismatch" in text
        or "scope mismatch" in text
    )


class _Stop(Exception):
    """The run ends with this exit status (a close seen while idle at the prompt)."""

    def __init__(self, code: int) -> None:
        self.code = code


@dataclass(frozen=True)
class _FailedTurn:
    """A turn that the server lets run again: once, and only on the socket that it failed on."""

    frame: dict
    turn_id: str
    client: WsClient
    mode: str | None
    resume_at: int | None  # the balance that a paused turn waits for


_RETRY = object()  # a stale card reader released stdin without reading: the prompt reads itself
_PROMPT = "> "


@dataclass(frozen=True)
class Script:
    """`coco ask`: one message with no prompt. `write` gets the answer text and nothing else."""

    text: str
    mode: str | None
    attach: list[str]
    write: Callable[[str, str], None]


def _piped_line(prompt: str) -> str:
    """`input` for piped stdin. The `> ` is not written, so stdout has only Coco's text."""
    if prompt != _PROMPT:
        sys.stderr.write(prompt)  # a card question: the person who watches a pipe still sees it
        sys.stderr.flush()
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    return line.removesuffix("\n")


def _line_editor():
    """The line editor on a terminal; None for piped input, where one line stays one message."""
    if not sys.stdin.isatty() or sys.platform == "win32":
        return None
    from coco.lineedit import LineEditor  # only a terminal pays for the import

    return LineEditor(_PROMPT, _RETRY)


class Repl:
    def __init__(
        self, app: str, *, conversation=None, read_line=None, access=None, interactive=None,
        model: str | None = None, strategy: str | None = None, script: Script | None = None,
    ) -> None:
        self.app = app
        self.conversation_id = conversation
        self._asked = (strategy, model)  # --strategy and --model, as typed
        self._model: models.Model | None = None  # the choice; None: the server decides, as in the web app
        self._old_model: models.Model | None = None  # back to it when the server refuses the choice
        self._strategy: dict | None = None  # the server keeps none for a chat: it goes with each message
        self._editor = _line_editor() if read_line is None else None
        self.read_line = read_line or self._editor or (input if sys.stdin.isatty() else _piped_line)
        self.interactive = sys.stdin.isatty() if interactive is None else interactive
        self.access = access
        self._started = False
        self._client: WsClient | None = None
        self._announced: str | None = None
        self._resume: tuple[str, int] | None = None
        self._resume_sent = False
        self._new_chat = False
        self._first_chat = False
        self._reported: str | None = None
        self._streamed = False
        self._side_effect = False
        self._expiries = 0
        self._startup_deadline: float | None = None  # time.monotonic() at the end of the startup budget
        self._unavailable = 0
        self._after_expiry = False
        self._revoked_seen = False  # sticky across client replacement
        self._revoked_message = _REVOKED
        self._hinted = False
        self._prompt_thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._reading = False  # a card reader is blocked on stdin
        self._orphan_wait: asyncio.Future | None = None
        self._carry: tuple[bool, object] | None = None  # a line read for a cancelled card
        self._turn_state = cards.Turn()
        self._cancelling = False
        self._owed: str | None = None
        self._owed_first = False  # cancelled turn whose conversation id was not known yet
        self.mode: str | None = None  # the mode on the screen; None: unknown
        self._mode_note = "not connected"  # where the mode comes from, or why it is unknown
        self._company = ""  # comes with the account default, so only a new chat has it
        self._workspace = ""  # the name, for the start line
        self._lost_seen = False  # the user knew before the first prompt that the chosen workspace is gone
        self._chosen: str | None = None  # the last /mode of this session: new chats start in it
        self.attachments: list[dict] = []
        self._uploads: dict[tuple[str, str], dict] = {}  # (name, sha256): the upload of this session
        self._unsent: set[str] = set()  # the uploads that no message has: `/attach --clear` deletes them
        self._sent_now: set[str] = set()  # the ones that went with the message of this turn
        self._crm_names: dict[str, str] = {}  # of the CRM write cards, for the result lines
        self._files: list[dict] = []  # what Coco made in this chat, for /download
        self._known_reviews: set[str] = set()  # counted at the start of a chat, or queued below
        self._sent_reviews: list[reviews.Review] = []  # sent by the server, asked after the turn
        self._closed_reviews: set[str] = set()  # answered: never asked or sent again
        self._counted_reviews: list[reviews.Review] = []  # told at a moment when it breaks no text
        self._other_items = 0  # what else waits; told in the same line
        self._expired: list[tuple[str, str]] = []  # tools that need a new sign-in, told at the prompt
        self._at_prompt = False
        self._sent_files: list[dict] = []  # the files of the running turn
        self._left_chat = False  # this turn's chat was lost; the mode of a new chat is not shown yet
        self._approved_run: tuple[str, str] | None = None  # (grant id, its chat): starts after the turn
        self._started_runs: set[str] = set()  # at most one start message for each grant
        self._frame: dict = {}  # the chat frame of the running turn
        self._failed: _FailedTurn | None = None  # what /retry sends
        self._retry_told = False
        self._balance: float | None = None
        self._balances = 0  # how many were seen: a lookup that was overtaken by a turn is old
        self._level = 0  # of the last balance (credits.level)
        self._warn = False  # the balance crossed a limit and the user is not told yet
        self.script = script
        self.answer: list[str] = []  # the answer text of the last turn
        self.outcome: str | None = None  # how the last turn ended: complete, error or cancelled
        self.refused = False  # a card was refused, or it needs a person (`coco ask` only)
        self.sent = False  # the chat frame of a turn went out
        self._ctrl_c = False  # Ctrl-C ended a wait before the first turn; `coco ask` then sends nothing
        self._setup = False  # the onboarding is not finished: its cards come before the first `> `

    async def _prompt(self) -> str:
        """read_line on a daemon thread, so the loop keeps parsing the socket while the prompt waits."""
        if self._carry is not None:  # typed at an abandoned card prompt: a card answer, never chat
            failed, value = self._carry
            self._carry = None
            if failed:
                raise value  # type: ignore[misc]
            self._not_sent(value)
        elif self._reading:  # that stale reader still owns stdin; its next line is not chat either
            self._orphan_wait = asyncio.get_running_loop().create_future()
            err("(card closed; type a line to continue)")  # the dead card prompt is still on screen
            line = await self._orphan_wait
            if line is not _RETRY:
                self._not_sent(line)
        await self._say_expired()
        self._say_retry()
        self._say_credits()
        self._say_reviews()
        self._at_prompt = True
        try:
            return await self._on_thread(lambda: self.read_line(_PROMPT), idle=True)
        finally:
            self._at_prompt = False

    @staticmethod
    def _not_sent(line: object) -> None:
        shown = str(line)
        if not shown.strip():  # a bare Enter at the dead prompt is not worth a notice
            return
        shown = shown[:40] + "\u2026" if len(shown) > 40 else shown
        err(f'(card closed \u2014 "{shown}" was not sent; type it again at > to send it as chat)')

    def _orphaned(self, failed: bool, value: object) -> None:
        """Runs on the stale card thread: hand what it read to the prompt, which reports it (never chat)."""
        loop = self._loop

        def put() -> None:
            self._reading = False
            wait, self._orphan_wait = self._orphan_wait, None
            if wait is not None and not wait.done():
                (wait.set_exception if failed else wait.set_result)(value)
            elif value is not _RETRY:
                self._carry = (failed, value)

        try:
            loop.call_soon_threadsafe(put)  # type: ignore[union-attr]
        except RuntimeError:  # the loop is gone: nobody is waiting
            pass

    async def _on_thread(self, fn, idle: bool = False):
        """Run a blocking call on the daemon thread prompt_blocked() watches (card answers use it too).

        The wait also watches the socket: a v1.2 auth close reaches the one `_handle_close` while the
        prompt is still blocked. Only a revoke ends the run: at `> ` (idle) at once, at a card prompt
        through the caller's `LoginRevoked` path, so no answer is sent after it. Every other close
        (token expired, auth check unavailable, the server's idle timeout) is silent: the next chat
        reconnects through `_open` (COC-2282), so an idle REPL never refreshes its login by itself.
        """
        loop = self._loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()

        def deliver(setter, value) -> None:
            if not fut.done():
                setter(value)

        def work() -> None:
            try:
                value = fn()
            except BaseException as exc:  # noqa: BLE001 - EOFError and friends go back to the loop
                setter, value = fut.set_exception, exc
            else:
                setter = fut.set_result
            try:
                loop.call_soon_threadsafe(deliver, setter, value)
            except RuntimeError:  # the loop is gone (Ctrl-C): nobody is waiting
                pass

        self._prompt_thread = threading.Thread(target=work, daemon=True)
        self._prompt_thread.start()
        try:
            while not fut.done() and self._client is not None:
                client = self._client
                gone = loop.create_task(client.gone.wait())
                try:
                    await asyncio.wait({fut, gone}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    gone.cancel()
                if fut.done():
                    break
                self._absorb(client)
                found = client.close_error()
                if not isinstance(found, LoginRevoked):
                    break  # the next chat's _open reconnects, refreshes and resumes
                if not idle:
                    raise found
                raise _Stop(await self._revoked())
            return await fut
        finally:
            if not fut.done():
                fut.cancel()  # the thread may still hold stdin; its late line goes nowhere
                if self._editor is not None:
                    self._editor.close_prompt()

    def prompt_blocked(self) -> bool:
        """True while a prompt thread still sits in read_line (after Ctrl-C at the prompt)."""
        thread = self._prompt_thread
        return thread is not None and thread.is_alive()

    def run(self) -> int:
        """Run the session; on every exit path a revoked login is deleted and ends in Exit.AUTH."""
        code = _SIGINT  # only a Ctrl-C that escaped everything leaves this value
        try:
            if self._editor is not None:
                self._editor.start()
            code = self._run()
        except KeyboardInterrupt:
            pass
        finally:
            try:
                code = self._shielded_finish(code)
            except KeyboardInterrupt:  # off the main thread nothing can be shielded
                code = Exit.AUTH if self._revoked_seen else code
        return code

    def _shielded_finish(self, code: int) -> int:
        """Teardown ignores Ctrl-C: the hint, the credentials delete and herdr.release all run."""
        try:
            old = signal.signal(signal.SIGINT, signal.SIG_IGN)
        except ValueError:  # not the main thread
            return self._finish(code)
        try:
            return self._finish(code)
        finally:
            signal.signal(signal.SIGINT, old)

    def _finish(self, code: int) -> int:
        if self._editor is not None:
            self._editor.finish()  # first: the hint below needs a normal terminal
        end_answer()  # an answer stopped by a second Ctrl-C still shows what came
        try:
            return self._finish_session(code)
        finally:
            herdr.release()  # last: a slow herdr must not delay the hint or the delete

    def _finish_session(self, code: int) -> int:
        self._run_not_started()
        self._absorb(self._client)
        if not self._revoked_seen:
            return code
        if not self._hinted:
            self._hinted = True
            err(self._revoked_message)  # first: a store that cannot be rewritten must not hide the way out
        try:
            creds.delete(self.app, only_if_refresh=self.access.refresh_token)  # never a newer login
        except Exception:  # noqa: BLE001, S110
            pass
        return Exit.AUTH

    def _run(self) -> int:
        entry = creds.load(self.app)
        refresh = None if not isinstance(entry, dict) else entry.get("refreshToken")
        if not isinstance(refresh, str) or refresh.strip() == "":
            err(_SIGNED_OUT)
            return Exit.AUTH
        if self.access is None:
            self.access = AccessToken(self.app, refresh, workspace=creds.workspace(entry))
        self.access.login_is_fine = self.interactive  # nothing is typed yet; a script is written already
        code = Exit.OK
        with asyncio.Runner() as runner:
            try:
                status = runner.run(self._startup_chat())
                if status is not None:
                    return status
                status = runner.run(self._startup_choices())
                if status is not None:
                    return status
                self._startup_deadline = time.monotonic() + _STARTUP_BUDGET
                status = runner.run(self._startup_setup())
                if status is not None:
                    return status
                status = runner.run(self._startup_connect())
                if status is not None:
                    return status
                self._count_reviews(runner.get_loop())
                self._look_up_credits(runner.get_loop())
                try:
                    if self._client is None:  # the connect error is on the screen; do not wait again
                        self._print_mode(start=True)
                    else:
                        runner.run(self._show_mode(start=True))
                except _Stop as stop:
                    return stop.code
                self._lost_seen = self.interactive and self.access.lost
                self.access.login_is_fine = self._lost_seen
                if self.script is not None:
                    return self._answer_once(runner)
                if self._setup and self._client is not None:
                    try:
                        status = runner.run(self._onboard())
                    except _Stop as stop:
                        return stop.code
                    except KeyboardInterrupt:
                        err(onboarding.PAUSED)
                    if status is not None:
                        return status
                while True:
                    try:
                        if self._reported != "blocked":
                            self._report("idle")
                        status = runner.run(
                            self._refresh_if_low(_RETRY_FLOOR if self._retry_open() else _IDLE_REFRESH)
                        )
                        if status is not None:
                            code = status
                            break
                        if self._moved():
                            code = Exit.BACKEND
                            break
                        line = runner.run(self._prompt())
                        if self._moved():  # found by a lookup while the user typed
                            code = Exit.BACKEND
                            break
                    except _Stop as stop:
                        code = stop.code
                        break
                    except (KeyboardInterrupt, EOFError):
                        out("")
                        break
                    if not isinstance(line, str) or line.strip() == "":
                        continue
                    text = line.strip()
                    name, rest = slash.parse(text)
                    refused = slash.refusal(name, rest) if name else None
                    if refused is not None:
                        err(refused)
                        continue
                    if name == "/quit":
                        break
                    if name == "/help":
                        out(slash.help_text(columns()))
                        continue
                    if name == "/attach" and rest != "--library":
                        self._attach(rest)
                        continue
                    if name == "/stop-run":
                        cards.stop_run(self.access.request, self.conversation_id)
                        continue
                    failed = request = None
                    if name:
                        try:
                            if name == "/retry":
                                failed = runner.run(self._retry_command())
                            elif name == "/credits":
                                runner.run(self._credits_command())
                            elif name == "/new":
                                runner.run(self._new_command())
                                self._count_reviews(runner.get_loop())
                                self._look_up_credits(runner.get_loop())
                            elif name == "/review":
                                runner.run(self._review_command())
                            elif name == "/mode":
                                runner.run(self._mode_command(rest))
                            elif name == "/model":
                                if runner.run(self._model_command(rest or None)) and rest:
                                    (out if self.interactive else err)(
                                        models.NONE if self._model is None
                                        else f"model: {self._model.label} (from your next message on)"
                                    )
                            elif name == "/attach":
                                runner.run(self._attach_from_library())
                            elif name == "/strategies":
                                if self.interactive:
                                    request = strategy_options_request_frame()
                                else:
                                    out(f"the strategy choices need an interactive terminal. "
                                        f"open in web: {self._card_url({})}")
                            elif name == "/download":
                                self._download(runner, rest)
                            else:  # /open and /chats
                                runner.run(self._open_command(rest))
                        except _Stop as stop:
                            code = stop.code
                            break
                        except KeyboardInterrupt:  # at the picker, as at `> `
                            out("")
                            break
                        if failed is None and request is None:
                            continue
                    try:
                        self._report("working")
                        status = runner.run(self._turn(text, failed, request=request))
                        while status is None and runner.run(self._run_may_start()):
                            status = runner.run(self._turn(cards.START_RUN))
                        if status is None and self._left_chat:
                            runner.run(self._show_mode())
                    except _Stop as stop:
                        code = stop.code
                        break
                    except KeyboardInterrupt:
                        code = _SIGINT  # Ctrl-C escaped the turn's own cancel handling
                        break
                    if status is not None:
                        code = status
                        break
            finally:
                client = self._client
                self._absorb(client)  # before the teardown can be interrupted
                self._client = None
                if client is not None:
                    try:
                        runner.run(client.close())
                    except Exception:  # noqa: BLE001, S110
                        pass
                    finally:
                        self._absorb(client)
        return code

    def _answer_once(self, runner: asyncio.Runner) -> int:
        """`coco ask`: the mode, the files and one message. The status says how the answer ended."""
        script = self.script
        try:
            if not self._ctrl_c and script.mode is not None:
                failed = runner.run(self._mode_command(script.mode))
                if not self._ctrl_c and self.mode != script.mode:
                    err("No message was sent.")
                    if isinstance(failed, AuthError):
                        return Exit.AUTH
                    return Exit.BACKEND if failed is None else _exit_for(failed)
            if self._ctrl_c:
                err("No message was sent.")
                return _SIGINT
            if self.access.lost:  # a file must not go to another workspace either
                err("No message was sent.")
                return Exit.BACKEND
            for path in script.attach:  # every file is checked before the first upload
                files.read_csv(path)
            for path in script.attach:
                failed = self._upload(path)
                if failed is not None:
                    err("No message was sent.")
                    cause = failed.__cause__ if isinstance(failed, files.AttachError) else failed
                    if isinstance(cause, AuthError):
                        return Exit.AUTH
                    return Exit.BACKEND if cause is None else _exit_for(cause)
            status, by_user = runner.run(self._script_turn(script.text))
        except files.AttachError as exc:
            err(f"cannot attach: {exc}")
            err("No message was sent.")
            return Exit.CONFIG
        except _Stop as stop:
            return stop.code
        except KeyboardInterrupt:
            return _SIGINT
        if status is not None:
            return status
        if by_user:  # Ctrl-C wins: also after a refused card, also when the end frame came anyway
            return _SIGINT
        if self.refused:
            return Exit.REFUSED
        if self.outcome == "complete":
            return Exit.OK
        return Exit.BACKEND if self.outcome == "error" else Exit.STOPPED

    async def _script_turn(self, text: str) -> tuple[int | None, bool]:
        """The turn, and whether Ctrl-C cancelled it (a card that stops the turn is not Ctrl-C)."""
        status = await self._turn(text)
        return status, asyncio.current_task().cancelling() > 0

    async def _load(self, fn, limit: float | None = None):
        """A blocking API call off the loop; Ctrl-C or `limit` ends the wait, not the session."""
        try:
            async with asyncio.timeout(limit):
                return await self._on_thread(fn, idle=True)
        except InvalidGrant:
            raise _Stop(await self._revoked(_EXPIRED)) from None
        except (asyncio.CancelledError, TimeoutError) as exc:
            if isinstance(exc, asyncio.CancelledError):
                self._ctrl_c = True
            if self._client is not None and self._client.session_token is None:
                await self._drop()  # a reconnect cut short leaves no half-open session behind
            if isinstance(exc, TimeoutError):
                raise ApiTimeout("request timed out") from None
            raise ApiError("cancelled") from None

    async def _new_command(self) -> None:
        self.conversation_id = None
        self._files = []
        self._started = False
        self._failed = None
        notes = [f"the model stays: {self._model.label}"] if self._model is not None else []
        if self._strategy is not None:
            notes.append(f"not about the strategy {resources._named(self._strategy)} any more")
            self._strategy = None
        out("new conversation" + (f" ({'; '.join(notes)})" if notes else ""))
        await self._show_mode()

    async def _open_command(self, target: str) -> None:
        """`/open <id>`; `/open` and `/chats` let the user pick the chat first."""
        chat_id = target or await self._pick_chat()
        if chat_id and await self._open_chat(chat_id):
            await self._show_mode()

    async def _pick_chat(self) -> str | None:
        try:
            chats = await self._load(
                lambda: resources.recent_chats(self.access, _RECENT, _LOAD_TIMEOUT)
            )
        except (ApiError, AuthError) as exc:
            err(f"could not load the chats: {exc}")
            return None
        if not chats:
            out("no chats yet")
            return None
        for number, (_chat_id, line) in enumerate(chats, 1):
            out(f"{number}. {line}")
        if not self.interactive:
            return None
        while True:
            try:
                answer = await self._on_thread(
                    lambda: self.read_line("open chat number (empty cancels): "), idle=True
                )
            except EOFError:
                out("")
                return None
            if answer.strip() == "":
                return None
            picked = cards._index(answer.strip(), 1, len(chats))
            if picked is not None:
                return chats[picked - 1][0]
            err(f"type a number from 1 to {len(chats)}")

    async def _open_chat(self, chat_id: str) -> bool:
        """Switch to a chat and print its end; False (and no switch) when the server does not know it."""
        history = None
        try:
            history = await self._load(
                lambda: resources.history(self.access, chat_id, _LOAD_TIMEOUT)
            )
        except (ApiError, AuthError) as exc:
            if isinstance(exc, ApiError) and exc.status in (400, 404):  # invalid id, unknown id
                err(f"no such chat: {chat_id}")
                return False
            err(f"could not load the chat history: {exc}")
        self.conversation_id = chat_id
        self._started = True
        self._failed = None
        self.mode = None
        self._files = filecmds.of_history(history)
        if history is not None:
            resources.show_recent(chat_id, history, _RECENT)
            if self._files:
                out(f"files in this chat: {len(self._files)} (save the last one: /download)")
            if isinstance(history, dict) and history.get("running") is True:
                out("Coco still works on this chat; open it again later to see the answer.")
        self._announced = None
        self._announce()
        # as loadConversation of the web app: the server has the model of the chat, and no strategy for it
        if self._model is not None:
            out(f"This chat uses its own saved model, not {self._model.label}.")
        if self._strategy is not None:
            out(f"It is not about the strategy {resources._named(self._strategy)}.")
        self._model = self._old_model = self._strategy = None
        return True

    async def _startup_chat(self) -> int | None:
        """`--conversation <id>`: an unknown id ends a script; a person gets a new chat."""
        if not self.conversation_id:
            return None
        try:
            if await self._open_chat(self.conversation_id):
                return None
        except _Stop as stop:
            return stop.code
        if not self.interactive:
            return Exit.BACKEND
        self.conversation_id = None
        out("new conversation")
        return None

    async def _startup_choices(self) -> int | None:
        """`--strategy` and `--model`, before the first turn. The server ignores a wrong strategy without
        a word, so it is checked here: a wrong one ends the run and never becomes a normal chat."""
        strategy, model = self._asked
        try:
            if strategy is not None:
                row = await self._load(lambda: resources._find_strategy(self.access, strategy.strip()))
                if row.get("archived_at"):
                    raise ApiError(f"{resources._named(row)} is archived; "
                                   "`coco strategies unarchive` brings it back")
                self._strategy = row
            if model is not None and not await self._model_command(model) and not self.interactive:
                return Exit.BACKEND  # a script must not go on with another model
        except _Stop as stop:
            return stop.code
        except (ApiError, AuthError) as exc:
            err(str(exc))
            err("No chat was started.")
            return Exit.AUTH if isinstance(exc, AuthError) else _exit_for(exc)
        return None

    async def _startup_setup(self) -> int | None:
        """As the web app at the start: the company form if needed, then the onboarding cards (COC-2420)."""
        if not self.interactive or self.script is not None:
            return None  # a card is never answered without a person; the card itself says so
        try:
            left = self._budget_left()  # a slow server costs the startup budget, not more
            limit = _LOAD_TIMEOUT if left is None else max(min(_LOAD_TIMEOUT, left), 0.1)
            found = await self._load(lambda: onboarding.status(self.access, limit), limit)
        except _Stop as stop:
            return stop.code
        except (ApiError, AuthError):
            return None  # as the web app: a status that cannot be read counts as complete
        if not found or found.get("onboardingComplete") is not False:
            return None
        if found.get("workspaceSetupPending") is True:
            out(onboarding.MEMBER)
            return None
        if found.get("companyReviewed") is False:  # Layout.tsx sends this admin to /company-setup first
            try:
                await self._on_thread(lambda: onboarding.company_setup(self.access, self.read_line), idle=True)
            except cards.Abort:
                err(f"Company setup stopped. Run `coco` again, or finish it in the web: {self.app}/company-setup")
                return Exit.OK
            except InvalidGrant:
                return await self._revoked(_EXPIRED)
            except AuthError:
                err(_REJECTED)
                return Exit.AUTH
            # the form took the person's time, not the server's: the connect gets its own budget
            self._startup_deadline = time.monotonic() + _STARTUP_BUDGET
        self._setup = True
        return None

    async def _onboard(self) -> int | None:
        """The cards that the server sends after session_ready, before the first `> `: one turn with no message."""
        client = self._client
        try:
            async with asyncio.timeout(_SETUP_WAIT):
                while True:
                    frame = await client.recv()
                    if self._bootstrap_notice(frame):
                        continue  # a review: asked after the turn
                    if onboarding.is_card(frame):
                        break
                    if frame.get("type") == "error":
                        err("error: " + cards._r(frame.get("message")))
                        return None
        except (TimeoutError, WsError, AuthRejected):
            return None  # no card came: the chat opens; the first message reconnects, or ends a revoked login
        out(onboarding.WELCOME)
        return await self._turn("", first=frame)

    async def _startup_connect(self) -> int | None:
        """Best effort within the startup budget: keep auth exits, but a slow or unavailable backend
        waits for the first chat, which connects with the normal timeouts (COC-2283)."""
        # a new user stays in the onboarding chat: newChat would leave out its first-strategy card (COC-1887)
        self._new_chat = self.conversation_id is None and not self._setup
        try:
            if self._ctrl_c:  # Ctrl-C already ended a wait of the start: the prompt comes at once
                return None
            left = self._budget_left()
            if left is not None and left <= 0:
                raise TimeoutError
            async with asyncio.timeout(left):
                status = await self._open()
            if status is None or status == Exit.AUTH:
                return status
        except TimeoutError:
            err("connection timed out")  # transient: the first chat connects again
        except (asyncio.CancelledError, KeyboardInterrupt):
            self._ctrl_c = True  # Ctrl-C during startup cancels only this connection attempt
        finally:
            self._new_chat = False
            self._startup_deadline = None  # later connects have the normal timeouts
        try:
            await self._drop()
            await asyncio.sleep(0)  # a Ctrl-C that came during blocking code lands here: never exit 130
        except asyncio.CancelledError:
            self._ctrl_c = True
        return Exit.AUTH if self._revoked_seen else None

    def _budget_left(self) -> float | None:
        """Seconds left of the startup budget; None outside the startup."""
        deadline = self._startup_deadline
        return None if deadline is None else max(0.0, deadline - time.monotonic())

    def _handle_close(self, code: int | None, reason: str):
        """The one place a close is judged: a revoked login is remembered for every exit path."""
        found = classify_close(code, reason)
        if isinstance(found, LoginRevoked):
            self._revoked_seen = True
        return found

    def _absorb(self, client: WsClient | None) -> None:
        """A client's first close is the record of it; read it before the client goes away."""
        first = None if client is None else client.first_close
        if first is not None:
            self._handle_close(*first)

    def _moved(self) -> bool:
        """A request found that the chosen workspace is gone. What was typed for it must not go to another one."""
        if not self.access.lost or self._lost_seen:
            return False
        err("No message was sent." + (" Start `coco` again to work in your login workspace." if self.interactive else ""))
        return True

    async def _turn(
        self, text: str, failed: _FailedTurn | None = None, first: dict | None = None, request: dict | None = None
    ) -> int | None:
        """One turn; with `failed` the same turn again, as resendLastUserMessage of the web app.

        With `first`, a card that came without a message: the turn sends nothing and starts with that card.
        With `request`, the turn sends that frame in place of a message: it asks the server for a card.
        """
        self._failed = None  # as on the server: a new turn ends what could be retried
        if self._moved():
            return Exit.BACKEND
        if self._owed is not None or self._owed_first:
            # a cancelled turn's late complete would end this one on a reused socket: start on a fresh one
            if self._owed_first and not self.conversation_id:
                self._started = False  # the cancelled first chat never started a conversation: this one must
            self._owed, self._owed_first, self._resume = None, False, None
            await self._drop()
        frame = self._chat_frame(text) if failed is None else {**failed.frame, "retryTurnId": failed.turn_id}
        if first is not None:
            frame = {}
        if request is not None:
            frame = request
        if failed is not None and self.conversation_id:  # the first turn of a chat, which has an id by now
            frame.pop("startNew", None)
            frame["conversationId"] = self.conversation_id
        self._frame = frame if request is None else {}  # a request is nothing to retry
        self._new_chat = bool(frame.get("startNew"))
        self._first_chat = self._new_chat
        self._streamed = False
        self._turn_state = cards.Turn(setup=self._turn_state.setup)
        self._cancelling = False
        self._sent_files = frame.get("attachments", [])
        self._sent_now = set()
        self._left_chat = False
        self.answer, self.outcome = [], None
        end_answer()  # a stopped answer may hold an unfinished line
        sent = first is not None  # nothing to send, so nothing to send again
        self._side_effect = False
        self._expiries = self._unavailable = 0
        plain_drops = 0
        while plain_drops < 3:
            try:
                status = await self._open()
                if status is None and failed is not None and self._client is not failed.client:
                    err(_RETRY_GONE)
                    return None
                if status is None and not sent and failed is None:
                    status = await self._refresh_if_low(_SEND_REFRESH)
            except asyncio.CancelledError:
                await self._drop()  # a connect cut short leaves no half-open session behind
                return None
            if status is not None:
                return status
            resume_sent = self._resume_sent
            self._resume_sent = False
            try:
                if not sent:
                    sent = self.sent = True  # a send that raises may already have written it: never resend
                    # ... and its files may be in a saved message: only `_say_not_sent` makes them deletable again
                    self._sent_now = self._unsent & {item["fileId"] for item in self._sent_files}
                    self._unsent -= self._sent_now
                    await self._client.send(frame)
                    if "attachments" in frame and failed is None:
                        self.attachments = []  # cleared only once the chat frame is out
                    if request is None:  # a request starts no chat
                        self._started = True
                        self._new_chat = False
                await self._read_until_end(resume_pending=resume_sent, first=first)
                first = None
            except asyncio.CancelledError:
                try:
                    return await self._on_cancel()
                finally:
                    self._run_not_started()
            except AuthRejected as exc:
                if isinstance(exc, LoginRevoked):
                    return await self._mid_turn_close(exc)
                return await self._interrupted()
            except WsClosed as exc:
                if sent:
                    return await self._mid_turn_close(exc)
                if isinstance(exc, (TokenExpired, AuthUnavailable)):
                    status = await self._on_auth_close(exc)
                    if status is not None:
                        return status
                else:
                    plain_drops += 1
                client = self._client
                if client is not None and isinstance(client.session_token, str):
                    self._resume = (client.session_token, client.last_seq)
                else:
                    self._resume = None
                await self._drop()
                continue
            except WsError as exc:
                err(str(exc))
                return _exit_for(exc)
            return await self._ask_sent_reviews()
        err("connection lost")
        self._resume = None
        await self._drop()
        return None

    async def _run_may_start(self) -> bool:
        """The turn is over. As the web app: start the approved run once, if the server shows it active."""
        if self._approved_run is None:
            return False
        grant_id, chat_id = self._approved_run
        listed = None
        if chat_id == self.conversation_id:
            try:
                listed = await self._load(lambda: cards.grants(self.access.request, chat_id))
            except (ApiError, AuthError):  # Ctrl-C
                pass
        if cards.run_active(listed, grant_id):
            self._approved_run = None
            self._started_runs.add(grant_id)
            self._report("working")
            out("Starting the approved run.")
            return True
        if listed is None:
            self._run_not_started()
        else:
            self._approved_run = None
            err("The approved run is not active any more. It does not start.")
        status = await self._ask_sent_reviews()  # they waited for the run
        if status is not None:
            raise _Stop(status)
        return False

    def _run_not_started(self) -> None:
        """An approved run stays active on the server: say how to start it, or how to stop it."""
        run, self._approved_run = self._approved_run, None
        if run is not None:
            chat = "" if run[1] == self.conversation_id else f"open its chat with /open {run[1]} and "
            err(f"The run is approved, but it did not start. To start it, {chat}send a message. /stop-run stops it.")

    def _keep_failed(self, frame: dict) -> None:
        """The turn ended with an error: keep it for /retry when the server says that it can run again."""
        turn_id, pause = frame.get("turnId"), credits.pause(frame)
        again = frame.get("retryable") is True and frame.get("code") != "turn_interrupted"
        if pause is not None:
            again = pause.resumable
        again = again and isinstance(turn_id, str) and turn_id.strip() != ""
        again = again and bool(self._frame)  # a turn the server started (onboarding) has no request to send again
        if pause is not None:
            self._set_balance(pause.balance)
            err("Turn paused. " + (credits.paused(pause.needed, pause.resume_at) if again else credits.NOT_SAFE))
            err(credits.billing(self.app))
        if again:
            resume_at = None if pause is None else pause.resume_at
            self._failed = _FailedTurn(self._frame, turn_id, self._client, self.mode, resume_at)
            self._retry_told = False

    def _retry_open(self) -> bool:
        failed = self._failed
        return failed is not None and failed.client is self._client and not failed.client.closed

    def _say_retry(self) -> None:
        """Once, before the prompt: here the turn is really over and its socket is still the same."""
        if not self.interactive or self._retry_told or not self._retry_open():
            return
        self._retry_told = True
        resume_at = self._failed.resume_at
        if resume_at is None:
            out("Type /retry to run the failed turn again.")
        else:
            out(f"When your balance reaches {resume_at:,}, type /retry to continue the paused turn.")

    async def _retry_command(self) -> _FailedTurn | None:
        """The turn to send again, or None after a line that says why not."""
        failed = self._failed
        if failed is None:
            err(_NO_RETRY)
            return None
        if not self._retry_open():
            self._failed = None
            err(_RETRY_GONE)
            return None
        if failed.mode is not None and self.mode != failed.mode:  # the server refuses another mode
            err(f"The failed turn ran in the mode {failed.mode}. Type /mode {failed.mode} and then /retry, "
                "or send the message again as a new one. Nothing was sent.")
            return None
        if failed.resume_at is not None and (self._balance is None or self._balance < failed.resume_at):
            try:
                found = await self._load(lambda: credits.lookup(self.access, _LOAD_TIMEOUT))
            except (ApiError, AuthError):
                err("Couldn’t refresh balance. Try again.")
                return None
            self._set_balance(found["balance"])
            if self._balance < failed.resume_at:
                err(credits.paused(failed.resume_at - self._balance, failed.resume_at))
                return None
        first = failed.frame.get("model")
        if self._model is not None and first != self._model.id:
            out(f"The retry uses the model of the first try{f': {first}' if first else ''}. "
                f"{self._model.label} starts with your next message.")
        return failed

    def _look_up_credits(self, loop: asyncio.AbstractEventLoop) -> None:
        """The balance at the start of a chat. Nothing waits for it, and a failure is silent."""
        if not self.interactive:
            return
        seen = self._balances

        def found(balance: float) -> None:
            if self._balances == seen:
                self._set_balance(balance, start=True)

        def work() -> None:
            try:
                balance = credits.lookup(self.access, _LOAD_TIMEOUT)["balance"]
                loop.call_soon_threadsafe(found, balance)
            except Exception:  # noqa: BLE001, S110 - a dead login or a closed loop is reported elsewhere
                pass

        threading.Thread(target=work, daemon=True).start()

    def _set_balance(self, balance: float, start: bool = False) -> None:
        """Note a balance; a warning is due at the start of a chat and when it crosses a limit."""
        level = credits.level(balance)
        self._warn = level > 0 and (start or self._warn or level > self._level)
        self._balance, self._level = balance, level
        self._balances += 1
        if self._at_prompt and self._editor is not None and self._editor.draws:
            self._say_credits()  # above the open prompt; else before the next one

    def _say_credits(self) -> None:
        due, self._warn = self._warn, False
        if due:
            (out if self.interactive else err)(credits.warning(self.app, self._balance))

    async def _credits_command(self) -> None:
        try:
            found = await self._load(lambda: credits.lookup(self.access, _LOAD_TIMEOUT))
        except (ApiError, AuthError) as exc:
            err(f"{credits.UNAVAILABLE}: {exc}")
            return
        self._set_balance(found["balance"])
        self._warn = False  # it is in the next lines
        credits.show(self.app, found["balance"])

    def _new_client(self) -> WsClient:
        client = WsClient(self.app, self.access)
        client.on_balance = self._set_balance
        return client

    async def _mid_turn_close(self, exc: BaseException) -> int | None:
        """A close with no terminal frame: the server cancelled the turn, so never replay it.

        Report it, forget the session token and cursor, and reconnect on a fresh session;
        the next chat reconnects (and continues the last saved conversation).
        """
        err(_PARTLY_RAN if self._side_effect else _INTERRUPTED)
        if not isinstance(exc, LoginRevoked):
            self._after_stop()
        if isinstance(exc, (LoginRevoked, TokenExpired, AuthUnavailable)):
            status = await self._on_auth_close(exc)
            if status is not None:
                return status
        self._resume = None
        await self._drop()  # the next chat's _open reconnects; a silent server never ends the REPL here
        return None

    def _after_stop(self) -> None:
        """A turn ended before its `complete`: say where the chat is, or that the next message starts another."""
        self._announce()
        if self.conversation_id or not self._first_chat:
            return
        self._started = False
        err(_UNNAMED)
        if self._sent_files:
            err("The attached files went with the stopped message. To send them again: /attach")

    async def _refresh_if_low(self, floor: float) -> int | None:
        """Swap to a fresh JWT before the old one lapses: same refresh and resume as a 4401."""
        client = self._client
        if client is None or client.closed or self.access.seconds_left() >= floor:
            return None
        self.access.invalidate()
        self._after_expiry = True  # a refresh the server rejects means revoked, as after a 4401
        if isinstance(client.session_token, str):
            self._resume = (client.session_token, client.last_seq)
        await self._drop()
        return await self._open()

    def _report(self, state: str) -> None:
        if state == self._reported:
            return
        self._reported = state
        herdr.report(state)

    async def _open(self) -> int | None:
        if self._revoked_seen:
            return await self._revoked()
        client = self._client
        if client is not None:
            # ponytail: optimisation only (lets a close that already arrived be seen);
            # a missed close surfaces as WsClosed on send and is handled as an interrupted turn
            await asyncio.sleep(0.05)
        if client is not None and not client.closed:
            return None
        if client is not None:
            self._absorb(client)
            if self._revoked_seen:
                return await self._revoked()
            pending = client.close_error()  # closed between turns with a v1.2 reason
            if pending is not None:
                status = await self._on_auth_close(pending)
                if status is not None:
                    return status
        if (
            client is not None
            and client.closed
            and self._resume is None
            and isinstance(client.session_token, str)
        ):
            self._resume = (client.session_token, client.last_seq)
        if client is not None:
            await client.close()  # the old reader goes with it
        self._client = self._new_client()
        resume = self._resume
        self._resume = None
        new_chat = self._new_chat or self.conversation_id is not None  # as the web: no onboarding picker mid-chat
        attempt = 0
        while True:
            try:
                left = self._budget_left()  # the startup refresh blocks the loop: cap it to the budget
                await self._client.connect(
                    resume=resume, new_chat=new_chat, token_timeout=None if left is None else max(left, 0.1)
                )
                self._resume_sent = resume is not None
                self._after_expiry = False
                early, self._client.early = self._client.early, []
                for frame in early:
                    self._bootstrap_notice(frame)
                return None
            except (LoginRevoked, TokenExpired, AuthUnavailable) as exc:
                status = await self._on_auth_close(exc)
                if status is not None:
                    return status
                await self._drop()
                self._client = self._new_client()
            except AuthRejected:
                attempt += 1
                if attempt >= 2:
                    err(_REJECTED)
                    return Exit.AUTH
                self.access.invalidate()
                await self._client.close()
            except InvalidGrant:
                return await self._revoked(_REVOKED if self._after_expiry else _EXPIRED)
            except AuthError as exc:
                err(str(exc))
                return Exit.AUTH
            except (ApiError, WsError) as exc:
                if self._after_expiry and isinstance(exc, ApiError) and not isinstance(exc, WorkspaceLost):
                    err(_REJECTED)  # the refresh behind a Token expired close failed
                    return Exit.AUTH
                err(str(exc))
                return _exit_for(exc)

    async def _on_cancel(self) -> int | None:
        client = self._client
        if client is None:
            return await self._mid_turn_close(WsClosed("connection closed"))
        self._cancelling = True
        try:
            # whole messages already received come first, before and after the cancel attempt
            if not await self._read_until_end(buffered_only=True):
                try:
                    async with asyncio.timeout(_DRAIN):  # neither a stalled write nor a silent server blocks
                        if not client.closed:
                            await client.send(cancel_frame())
                        await self._read_until_end()
                except (WsClosed, AuthRejected):
                    if not await self._read_until_end(buffered_only=True):
                        raise
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            return await self._mid_turn_close(WsClosed("cancel not answered"))
        except AuthRejected as exc:
            if isinstance(exc, LoginRevoked):
                return await self._mid_turn_close(exc)
            return await self._interrupted()
        except WsClosed as exc:
            return await self._mid_turn_close(exc)
        except WsError as exc:
            err(str(exc))
            self._resume = None
            self._after_stop()
            await self._drop()  # frames still queued would answer the next chat
        self._absorb(self._client)  # a revoked close that landed with the answer ends the run
        return await self._revoked() if self._revoked_seen else None

    async def _on_auth_close(self, exc: BaseException) -> int | None:
        """Contract v1.2 closes: an exit status ends the run, None means reconnect."""
        close = getattr(exc, "close", None)
        if close is not None:
            self._handle_close(*close)
        if self._revoked_seen:
            return await self._revoked()
        if isinstance(exc, TokenExpired):
            self._expiries += 1  # reset by each turn: only the next chat reconnects after an idle expiry
            if self._expiries >= 2:  # one refresh per close; keep the refresh token
                await self._drop()
                err(_REJECTED)
                return Exit.AUTH
            self.access.invalidate()
            self._after_expiry = True
            return None
        if self._unavailable >= len(_BACKOFF):
            await self._drop()
            err(_UNAVAILABLE)
            return Exit.BACKEND
        await asyncio.sleep(_BACKOFF[self._unavailable])
        self._unavailable += 1
        return None

    async def _revoked(self, message: str | None = None) -> int:
        """The stored login is dead: no retry, no refresh, no inline login. Exit to `coco login`.

        The hint and the credential delete happen once, in `_finish`, on every exit path.
        """
        self._revoked_seen = True
        if message is not None:
            self._revoked_message = message
        self._resume = None
        try:
            await self._drop()
        except asyncio.CancelledError:  # Ctrl-C during teardown: the run is ending at AUTH anyway
            pass
        return Exit.AUTH

    async def _interrupted(self) -> int | None:
        self.access.invalidate()
        await self._drop()
        self._client = self._new_client()
        try:
            await self._client.connect()
        except AuthRejected:
            err(_REJECTED)
            return Exit.AUTH
        except InvalidGrant:
            return await self._revoked(_EXPIRED)
        except AuthError as exc:
            err(str(exc))
            return Exit.AUTH
        except (ApiError, WsError) as exc:
            err(str(exc))
            return _exit_for(exc)
        err("request interrupted; resend")
        return None

    async def _read_until_end(
        self, *, resume_pending: bool = False, buffered_only: bool = False, first: dict | None = None
    ) -> bool:
        """Render frames to the turn's end; True when it ended, False when `buffered_only` ran dry."""
        while True:
            if first is not None:
                frame, first = first, None
            elif buffered_only and not self._client.buffered():
                return False
            else:
                frame = await self._client.recv()
            if resume_pending:
                resume_pending = False
                message = frame.get("message")
                if (
                    frame.get("type") == "error"
                    and isinstance(message, str)
                    and _rejected_resume(message)
                ):
                    continue
            kind = frame.get("type")
            if kind == "session":  # the old session was gone at the resume; recv() took the new token
                continue
            if _is_side_effect(kind):
                self._side_effect = True
            if kind == "token":
                content = frame.get("content")
                if isinstance(content, str):
                    self._say_answer(content, end="")
                    self._streamed = True
                continue
            if kind == "container_session":  # before the first text: the chat of this turn, also a new one
                chat_id = frame.get("session_id")
                if isinstance(chat_id, str) and chat_id.strip():
                    self.conversation_id = chat_id
                continue
            if kind == "complete":
                done = frame.get("conversationId")
                if self._owed is not None and done == self._owed and done != self.conversation_id:
                    self._owed = None  # late complete of a cancelled turn on another conversation
                    continue
                if self._owed_first and self.conversation_id and done != self.conversation_id:
                    self._owed_first = False  # ponytail: no id to match; assumes the first foreign complete
                    continue
                if done == self._owed:
                    self._owed = None
                self._owed_first = False
                message = frame.get("message")
                if not self._streamed and isinstance(message, str):
                    self._say_answer(message)
                else:
                    self._say_answer("")
                conversation_id = frame.get("conversationId")
                if isinstance(conversation_id, str):
                    self.conversation_id = conversation_id
                self._announce()
                self.outcome = "complete"
                return True
            if kind == "error" and onboarding.retry(frame, self._turn_state):
                continue  # the server sends the card again
            if kind == "error":
                self.outcome = "error"
                message = frame.get("message")
                if message == _LOST_CHAT:
                    self._leave_lost_chat()
                    return True
                line = "error: " + (message if isinstance(message, str) else "")
                hint = cards._r(frame.get("hint")) if frame.get("code") == onboarding.NO_OPTIONS else ""
                code = frame.get("code")
                if code is not None:
                    line += f" ({code})"
                err(line)
                if hint:
                    err(hint)
                if frame.get("turnId") is None and code in (*models.REFUSED, models.UNCHECKED):
                    self._leave_model(code)
                else:
                    self._keep_failed(frame)
                return True
            if kind == "cancelled":
                self.outcome = "cancelled"
                self._owed = self.conversation_id  # server may still emit that turn's complete
                self._owed_first = self.conversation_id is None
                out("cancelled")
                self._after_stop()
                self._run_not_started()
                return True
            if self._bootstrap_notice(frame):  # not this turn's
                continue
            if kind == "approval_needed":
                self._crm_names.update(crmcard.names(frame))
            if isinstance(kind, str) and kind in cards.HANDLERS:
                if await self._card(kind, frame):  # a skip: the server answers nothing, also no `complete`
                    out(onboarding.SKIPPED)
                    self.outcome = "complete"
                    return True
                continue
            if isinstance(kind, str) and cards.display(kind, frame, self._turn_state):
                continue
            if not isinstance(kind, str):
                continue
            if kind in BOOTSTRAP_CARDS and self._queue_review(frame):
                continue
            if kind in cards.DISPLAY or kind in cards.INFO:
                expired = toolresult.expired(frame.get("result")) if kind == "tool_result" else None
                if expired is not None and expired not in self._expired:
                    self._expired.append(expired)
                command = self._add_file(frame) if kind == "artifact_ready" else ""
                notice(kind, describe(frame, self._card_url(frame), command, self._crm_names))
            else:
                self._link(kind, frame)

    def _say_answer(self, text: str, end: str = "\n") -> None:
        """Coco's answer: stdout in the chat; for `coco ask` the only text that reaches stdout."""
        if text:
            self.answer.append(text)
        if self.script is None:
            answer(text, end=end)
        else:
            self.script.write(text, end)

    def _leave_lost_chat(self) -> None:
        """As the web app: forget the chat, so that the next message starts a new one."""
        chat = f": {self.conversation_id[:80]}" if self.conversation_id else ""
        err(f"this chat does not exist{chat}")
        self._say_not_sent()
        err("The next message starts a new chat, as after `/new`. To find a chat: `coco chats list`.")
        if self._strategy is not None:
            err(f"It stays about the strategy {resources._named(self._strategy)}.")
        self.conversation_id = None
        self._files = []
        self._started = False
        self._left_chat = True

    def _say_not_sent(self) -> None:
        back = "Press Up to get it back." if self._editor is not None else "Type it again to send it."
        err(f"Your message was not sent. {back}")
        if self._sent_files:
            later = [item for item in self.attachments if item not in self._sent_files]
            self.attachments = [*self._sent_files, *later]  # `later`: added before a /retry
            self._unsent |= self._sent_now
            err("The attached files stay ready for the next message.")

    def _leave_model(self, code: str) -> None:
        """The server refused the model before the turn. As the web app: back to the old one, and no resend."""
        self._say_not_sent()
        if not self.conversation_id:
            self._started = False  # no chat was made: the next message starts it
        if code == models.UNCHECKED:
            return
        if self._model is None:
            err("Choose another model with /model.")
            return
        if self._frame.get("model") != self._model.id:  # a /retry with the model of the first try
            err(f"The next message uses {self._model.label}.")
            return
        self._model, self._old_model = self._old_model, None
        back = models.NONE if self._model is None else f"The model is {self._model.label} again."
        err(f"{back} To choose another: /model")
        if not self.interactive:
            raise _Stop(Exit.BACKEND)  # a script must not go on with another model

    def _bootstrap_notice(self, frame: dict) -> bool:
        kind = frame.get("type")
        if not (isinstance(kind, str) and kind in BOOTSTRAP_CARDS and not frame.get("conversationId")):
            return False
        if not self._queue_review(frame):
            out(f"{kind}: review in the web app: {self._card_url(frame)}")
        return True

    def _count_reviews(self, loop: asyncio.AbstractEventLoop) -> None:
        """Look for what waits on the user at the start of a chat. Nothing waits for it, and a failure is silent."""
        if not self.interactive:
            return

        def found(waiting: list[reviews.Review], more: int) -> None:
            self._know_reviews(waiting)
            self._counted_reviews, self._other_items = waiting, more
            if self._at_prompt and self._editor is not None and self._editor.draws:
                self._say_reviews()  # above the open prompt; else before the next one

        def work() -> None:
            try:
                waiting, failed = reviews.waiting(self.access, _LOAD_TIMEOUT)
                if not failed:
                    more = pending.others(self.access, _LOAD_TIMEOUT, waiting)
                    loop.call_soon_threadsafe(found, waiting, more)
            except Exception:  # noqa: BLE001, S110 - a dead login or a closed loop is reported elsewhere
                pass

        threading.Thread(target=work, daemon=True).start()

    def _know_reviews(self, found: list[reviews.Review]) -> None:
        """The user is told about these: a turn does not ask them again."""
        ids = {r.id for r in found}
        self._known_reviews |= ids
        self._sent_reviews = [r for r in self._sent_reviews if r.id not in ids]

    def _say_reviews(self) -> None:
        counted, self._counted_reviews = self._counted_reviews, []
        more, self._other_items = self._other_items, 0
        line = pending.start_line([r for r in counted if r.id not in self._closed_reviews], more)
        if line:
            out(line)

    async def _say_expired(self) -> None:
        """After a turn: the command that connects each tool which needed a new sign-in, once."""
        expired, self._expired = self._expired, []
        if not expired:
            return
        try:
            lines = await self._load(
                lambda: integrations.repair_lines(self.access, expired, _MODE_WAIT), _MODE_WAIT
            )
        except (ApiError, AuthError):
            lines = [integrations.REPAIR]
        for line in lines:
            err(line)

    def _queue_review(self, frame: dict) -> bool:
        """Keep a review that the server sent for the end of the turn; False: it needs the web link."""
        review = reviews.from_frame(frame) if self.interactive else None
        if review is None:
            return False
        if review.id in self._known_reviews | self._closed_reviews:
            return True
        self._known_reviews.add(review.id)
        self._sent_reviews.append(review)
        return True

    async def _ask_sent_reviews(self) -> int | None:
        """The turn is over and its answer is on the screen: now ask what came with it."""
        if self._approved_run is not None:  # the run starts first
            return None
        sent, self._sent_reviews = self._sent_reviews, []
        try:
            if sent:
                await self._answer_reviews(sent)
        except _Stop as stop:
            return stop.code
        return None

    async def _review_command(self) -> None:
        if not self.interactive:
            out(f"reviews need an interactive terminal. open in web: {self._card_url({})}")
            return
        self._counted_reviews = []
        try:
            found, failed = await self._load(lambda: reviews.waiting(self.access, _LOAD_TIMEOUT))
        except (ApiError, AuthError) as exc:
            err(f"could not load the reviews: {exc}")
            return
        for line in failed:
            err(line)
        found = [r for r in found if r.id not in self._closed_reviews]
        self._know_reviews(found)
        if found:
            await self._answer_reviews(found)
        elif not failed:
            out("No reviews wait for your answer.")

    async def _answer_reviews(self, found: list[reviews.Review]) -> None:
        """The questions run like a card, but over REST: no frame is sent and no turn is cancelled."""
        state = self._turn_state = cards.Turn()
        self._cancelling = False
        closed = self._closed_reviews
        gone: list[bool] = []
        ask = lambda prompt: self._ask(state, prompt, gone)
        try:
            try:
                await self._on_thread(
                    lambda: reviews.answer_all(found, ask, self.access.request, closed, gone), idle=True
                )
            finally:
                gone.append(True)  # first: a save that ends later prints nothing over the next prompt
        except InvalidGrant:
            raise _Stop(await self._revoked(_EXPIRED)) from None
        except (cards.Abort, asyncio.CancelledError):  # q, Ctrl-D, a command, or Ctrl-C
            out("Reviews stopped. /review shows the open ones.")
        else:
            left = sum(r.id not in closed for r in found)
            if left:
                out(f"{left} still open (/review)")
        finally:
            self._report("idle")

    def _ask(self, state: cards.Turn, prompt: str, gone: list | None = None) -> str:
        # ponytail: without the line editor, a reader thread already blocked in input() after Ctrl-C
        # can still swallow one line of the next prompt.
        def stale() -> bool:
            return self._cancelling or state is not self._turn_state or bool(gone)

        if stale():
            raise cards.Abort
        self._reading = True  # claim stdin before anything slow, so a Ctrl-C here is still handed off
        try:
            self._report("blocked")
            # cancelled during the report: never draw a card prompt nobody can answer
            line = _RETRY if stale() else self.read_line(prompt)  # a stale read hands its line over below
        except BaseException as exc:
            if stale():
                self._orphaned(True, exc)
                raise cards.Abort from None
            self._reading = False
            raise
        if stale() or line is _RETRY:  # _RETRY also when the editor was told to close the prompt
            self._orphaned(False, line)  # _RETRY: nothing was read, the chat prompt reads itself
            raise cards.Abort
        self._reading = False
        return line

    async def _card(self, kind: str, frame: dict) -> bool | None:
        """Answer one card the user is shown; a failed send is an ordinary mid-turn close. True: it ends the turn."""
        if self._cancelling:
            return
        state = self._turn_state
        gone: list[bool] = []  # set on every exit from the await below: the worker never reads again
        ask = lambda prompt: self._ask(state, prompt, gone)
        setup = onboarding.is_card(frame)
        if setup and (not self.interactive or self.script is not None):  # the onboarding needs a person
            self.refused = True
            if "notty:onboarding" not in state.linked:
                state.linked.add("notty:onboarding")
                err(onboarding.no_terminal(self._card_url(frame)))
            self._cancelling = True
            raise asyncio.CancelledError  # _turn -> _on_cancel: the server waits for no answer then
        if not self.interactive and kind in cards.WRITE_CARDS:
            ask = cards.reject_all
            self.refused = True
            if f"notty:{kind}" not in state.linked:
                state.linked.add(f"notty:{kind}")
                out(f"approval needs an interactive terminal; rejected. open in web: "
                    f"{self._card_url(frame)}")
        elif self.script is not None and kind == "strategy_options":
            ask = lambda _prompt: ""  # an optional card: skipped, as Enter skips it
        elif self.script is not None:  # never an answer from stdin: stop, and send the person to the web
            self.refused = True
            err(f"Coco asks a question that a script cannot answer; the answer stops here. "
                f"open in web: {self._card_url(frame)}")
            self._cancelling = True
            raise asyncio.CancelledError  # _turn -> _on_cancel, as after Ctrl-C at a card
        if not self.interactive and kind in cards.INTERACTIVE_ONLY:
            out(f"this card needs an interactive terminal. open in web: {self._card_url(frame)}")
            return
        extra = {}
        if kind == "run_approval_needed":
            extra = {"api": self.access.request, "conversation_id": self.conversation_id}
        elif kind == "choice_card":
            extra = {"access": self.access}  # the CRM question of the onboarding uses the REST API
        if setup and frame.get("cardId") not in state.answered:
            out(onboarding.heading(frame, state))
        try:
            replies = await self._on_thread(lambda: cards.HANDLERS[kind](frame, ask, state, **extra))
        except cards.Abort:
            if setup:
                err(onboarding.left(frame))
            self._cancelling = True
            raise asyncio.CancelledError from None  # _turn -> _on_cancel: one bounded cancel and drain
        finally:
            gone.append(True)
        if replies is None:
            self._link(kind, frame)
            if setup:  # the server waits for this answer: give the prompt back
                err(onboarding.PAUSED)
                self._cancelling = True
                raise asyncio.CancelledError
            return
        run, state.approved_run = state.approved_run, None
        if run is not None and run[0] not in self._started_runs:
            self._approved_run = run
            out("The run starts when this turn ends.")
        for reply in replies:
            await self._client.send(reply)  # WsClosed lands in _turn -> _mid_turn_close
            state.answered.add(cards.reply_id(reply))
            state.pending.pop(cards.reply_id(reply), None)
        if setup and replies:
            state.setup.add(onboarding.question(frame))
        after, state.after = state.after, None
        if after is not None:  # a step in the browser, after the answer (the CRM sign-in)
            stop: list[bool] = []
            try:
                await self._on_thread(lambda: after(lambda: bool(stop)))
            except asyncio.CancelledError:
                err(onboarding.PAUSED)
                raise
            finally:
                stop.append(True)
        self._report("working")
        return any(reply.get("optionId") == cards.SKIP for reply in replies)

    def _link(self, kind: str, frame: dict) -> None:
        if kind in self._turn_state.linked:
            return
        self._turn_state.linked.add(kind)
        out(f"open in web to answer: {self._card_url(frame)}")

    def _print_mode(self, start: bool = False) -> None:
        line = f"mode: {self.mode or 'unknown'} ({self._mode_note})"
        if start and self._model is not None:
            line += f" | model: {self._model.label}"
        if start and self._strategy is not None:
            line += f" | strategy: {resources._named(self._strategy)}"
        if not self.interactive:
            err(line)  # a script may read stdout
            return
        if start:
            chosen = self.access.workspace or {}
            names = (("company", self._company), ("workspace", self._workspace or _safe(chosen.get("name"))))
            line = "".join(f"{key}: {name} | " for key, name in names if name) + line + " | type /help"
        out(line)

    def _look_up_start(self, chat_id: str | None) -> tuple[str, str, str]:
        """The mode, and beside it the name of the workspace, which is worth only a short wait."""
        self.access.get(_MODE_WAIT)  # one refresh for both requests
        name = workspaces.name_beside(self.access, _MODE_WAIT) if self.interactive else None
        try:
            return autonomy.lookup(self.access, chat_id, _MODE_WAIT)
        finally:
            self._workspace = name(_NAME_WAIT) if name else ""

    async def _show_mode(self, start: bool = False) -> None:
        """Print the mode of the next turn: the choice for a new chat, else what the server says."""
        chat_id = self.conversation_id
        if self._chosen and not chat_id:
            self.mode, self._mode_note = self._chosen, "chosen in this session"
        else:
            self.mode = None
            try:
                self.mode, self._mode_note, self._company = await self._load(
                    lambda: self._look_up_start(chat_id) if start else autonomy.lookup(self.access, chat_id, _MODE_WAIT),
                    _MODE_WAIT,
                )
            except (ApiError, AuthError) as exc:
                self._mode_note = str(exc)
        self._print_mode(start)

    async def _mode_command(self, value: str) -> ApiError | AuthError | None:
        """`/mode` shows the mode; `/mode <value>` saves it, or keeps it for a chat with no id yet.

        Returns the error when the save failed (`coco ask` exits with its code)."""
        chat_id = self.conversation_id
        if value and value not in autonomy.MODES:
            err("usage: /mode " + "|".join(autonomy.MODES))
            return
        if value and chat_id:
            try:
                await self._load(
                    lambda: autonomy.store(self.access, chat_id, value, _LOAD_TIMEOUT)
                )
            except (ApiError, AuthError) as exc:
                err(f"could not save the mode: {exc}")
                if self.mode in autonomy.STRICT:
                    self._print_mode()  # still true: the next chat frame carries it
                else:
                    await self._show_mode()
                return exc
            self.mode, self._mode_note, self._chosen = value, autonomy.SAVED, value
            self._print_mode()
        else:
            self._chosen = value or self._chosen
            await self._show_mode()
        if value == "autonomous":
            (out if self.interactive else err)(autonomy.AUTONOMOUS)
        return None

    async def _model_command(self, name: str | None) -> bool:
        """List the models, or set the one with this name for the next messages. False: nothing changed."""
        if name is not None and name.casefold() == models.DEFAULT:
            self._model = self._old_model = None
            return True
        try:
            found = await self._load(lambda: models.lookup(self.access, _LOAD_TIMEOUT))
        except (ApiError, AuthError) as exc:
            err(f"could not load the models: {exc}")
            return False
        stays = models.NONE if self._model is None else f"The model stays: {self._model.label}"
        if name is None:
            for line in models.lines(found, self._model):
                out(line)
            out(models.NONE if self._model is None else f"model: {self._model.label}")
            return True
        picked = models.named(found, name)
        if len(picked) != 1:
            if picked:
                err(f"{len(picked)} models have the name '{name}'; type the id of one:")
            else:
                err(f"no model has the name or the id '{name}'; the choices are:")
            for line in models.lines(picked or found, self._model):
                err(line)
            err(stays)
            return False
        if picked[0].locked:
            err(f"{picked[0].label} is not available: {picked[0].reason}")
            err(stays)
            return False
        if self._model is None or self._model.id != picked[0].id:
            self._old_model, self._model = self._model, picked[0]
        return True

    def _add_file(self, frame: dict) -> str:
        """Remember a file that Coco made; returns the command that saves it."""
        row = filecmds.known(frame.get("file"))
        if row is None:
            return ""
        ids = [known["fileId"] for known in self._files]
        if row["fileId"] not in ids:  # a resumed turn can send it again
            self._files.append(row)
            ids.append(row["fileId"])
        return "/download" if len(ids) == 1 else f"/download {ids.index(row['fileId']) + 1}"

    async def _question(self, prompt: str) -> str | None:
        """One question of a chat command. None after Ctrl-C or Ctrl-D: only the command stops."""
        state = self._turn_state = cards.Turn()
        self._cancelling = False
        gone: list[bool] = []
        try:
            return (
                await self._on_thread(lambda: self._ask(state, prompt, gone), idle=True)
            ).strip()
        except (cards.Abort, EOFError, KeyboardInterrupt, asyncio.CancelledError):
            return None
        finally:
            gone.append(True)
            self._report("idle")

    def _download(self, runner: asyncio.Runner, which: str) -> None:
        """`/download`. The bytes arrive on the main thread, where Ctrl-C ends the wait for them."""
        try:
            row = filecmds.choose(self._files, which)
            path, exists = filecmds.target(row)
            if exists and not self.interactive:
                raise filecmds.in_the_way(path)
            if exists:
                answer = runner.run(self._question(filecmds.question(path)))
                if (answer or "").casefold() not in filecmds.YES:
                    err(filecmds.CANCELLED)
                    return
            url = runner.run(self._load(lambda: filecmds.signed_url(self.access, row)))
            out(filecmds.save(self.access.app, url, row, path, exists))
        except KeyboardInterrupt:
            err(filecmds.CANCELLED)
        except (ApiError, AuthError) as exc:
            err(f"cannot download: {exc}")

    async def _attach_from_library(self) -> None:
        """`/attach --library`: pick a file that is in Coco, as in the file list of the web app."""
        try:
            rows = await self._load(lambda: filecmds.library(self.access, _LOAD_TIMEOUT))
        except (ApiError, AuthError) as exc:
            err(f"could not load the files: {exc}")
            return
        if not rows:
            out("no CSV files in Coco yet")
        for number, row in enumerate(rows, 1):
            out(f"{number}. {filecmds.line(row)}")
        picked = None
        while rows and self.interactive and picked is None:
            answer = await self._question("attach file number (empty cancels): ")
            if not answer:
                if answer is None:
                    err("cancelled; no file was added")
                return
            picked = cards._index(answer, 1, len(rows))
            if picked is None:
                err(f"type a number from 1 to {len(rows)}")
        if picked is not None:
            item = filecmds.attachment(rows[picked - 1])
            if item["fileId"] not in [queued["fileId"] for queued in self.attachments]:
                self.attachments.append(item)
            out(f"attached: {filecmds.queued(item)}")

    def _attach(self, path: str) -> None:
        if path == "--clear":
            self._clear_attachments()
            return
        if path == "":
            if not self.attachments:
                out("usage: /attach <file.csv> (10 MiB max), or /attach --library for a file that is in Coco. "
                    "The file goes with your next message.")
            for item in self.attachments:
                out(f"queued: {filecmds.queued(item)}")
            return
        self._upload(files.attach_path(path))  # only the typed /attach; `coco ask` gets the path from the shell

    def _clear_attachments(self) -> None:
        """Empty the queue, and delete what this session uploaded only for it. A file of the library stays."""
        queued, self.attachments = self.attachments, []
        if not queued:
            out("no file is queued")
        for item in queued:
            file_id, name = item["fileId"], filecmds.shown({"name": item["displayName"]})
            if file_id not in self._unsent:  # from the library, or an earlier message has it
                out(f"removed from your next message: {name}")
                continue
            self._unsent.discard(file_id)
            self._uploads = {key: up for key, up in self._uploads.items() if up["fileId"] != file_id}
            try:
                filecmds.delete(self.access, file_id)
            except (ApiError, AuthError) as exc:
                if getattr(exc, "status", None) != 404:  # 404: it is gone already
                    out(f"removed from your next message: {name}")
                    err(f"{name} is still in Coco: {exc}. To delete it: coco files delete {file_id}")
                    continue
            out(f"removed from your next message and deleted from Coco: {name}")

    def _upload(self, path: str) -> Exception | None:
        """Add a file of this computer to the next message; the error when it cannot be added.

        The same file (name and content) is uploaded once in a session."""
        try:
            data, name = files.read_csv(path)
            key = (name, hashlib.sha256(data).hexdigest())
            item = self._uploads.get(key)
            if item is not None and item["fileId"] in [queued["fileId"] for queued in self.attachments]:
                out(f"already attached: {name}")
                return None
            if item is None or not self._in_coco(item["fileId"]):
                item = files.upload(self.access.app, self.access.get(), data, name)
                self._uploads[key] = item
                self._unsent.add(item["fileId"])
        except (files.AttachError, AuthError, ApiError) as exc:
            err(f"cannot attach: {exc}")
            return exc
        self.attachments.append(item)
        out(f"attached: {item['displayName']} ({item['sizeBytes']} bytes)")
        return None

    def _in_coco(self, file_id: str) -> bool:
        """False also when the list does not load: one more upload is better than a message without its file."""
        try:
            return file_id in [row["fileId"] for row in filecmds.library(self.access, _LOAD_TIMEOUT)]
        except (ApiError, AuthError):
            return False

    def _chat_frame(self, message: str) -> dict:
        extra: dict = {}
        # The server saves this mode for the chat before the turn. Safe and Ask go with each message, so
        # a change made elsewhere never makes the turn less strict than the screen. Autonomous goes only
        # until the chat has an id: after that it could undo a stricter choice made in the web app.
        if self.mode in autonomy.STRICT or (self._chosen and not self.conversation_id):
            extra["autonomyMode"] = self.mode
        if self.attachments:
            extra["attachments"] = list(self.attachments)
        if self._model is not None:
            extra["model"] = self._model.id
        if self._strategy is not None:
            extra["strategyId"] = self._strategy["id"]
        if self.conversation_id:
            return chat_frame(message, conversation_id=self.conversation_id, **extra)
        if not self._started:
            return chat_frame(message, start_new=True, **extra)
        return chat_frame(message, **extra)

    def _announce(self) -> None:
        conversation_id = self.conversation_id
        if not isinstance(conversation_id, str) or conversation_id == "":
            return
        if conversation_id == self._announced:
            return
        self._announced = conversation_id
        quoted = urllib.parse.quote(conversation_id, safe="")
        out(f"web: {self.app}/coco?session=" + quoted)

    def _card_url(self, frame: dict) -> str:
        conversation_id = frame.get("conversationId")
        if not isinstance(conversation_id, str) or conversation_id == "":
            conversation_id = self.conversation_id
        if not isinstance(conversation_id, str) or conversation_id == "":
            return f"{self.app}/coco"
        quoted = urllib.parse.quote(conversation_id, safe="")
        return f"{self.app}/coco?session={quoted}"

    async def _drop(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            try:
                await client.close()
            finally:
                self._absorb(client)
