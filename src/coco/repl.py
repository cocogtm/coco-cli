"""Interactive chat session over one asyncio runner."""

from __future__ import annotations

import asyncio
import signal
import sys
import threading
import urllib.parse

from coco import cards, creds, files, herdr
from coco.authapi import AccessToken, ApiError, ApiTimeout, AuthError, InvalidGrant
from coco.config import Exit
from coco.output import err, notice, out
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
)

_SIGNED_OUT = "not signed in; run `coco login`"
_EXPIRED = "Your CLI login expired or was revoked. Run `coco login`."
_REJECTED = "authentication rejected; run `coco login`"
_REVOKED = "Your CLI login was revoked. Run `coco login`."
_UNAVAILABLE = "login check unavailable; try again shortly"
_IDLE_REFRESH = 600  # seconds of JWT left below which an idle session refreshes
_SEND_REFRESH = 300  # ... and below which a chat is not sent on the old socket
# ponytail: judgement number; a connection that lived this long and then hit an expiry earns a refresh
_HEALTHY_CONNECTION = 30.0  # seconds
_BACKOFF = (1, 2, 4)  # seconds before each retry after a 1011 `auth check unavailable`
_SIGINT = 130


class _Stop(Exception):
    """The run ends with this exit status (a close seen while idle at the prompt)."""

    def __init__(self, code: int) -> None:
        self.code = code


_DRAIN = 2  # seconds to wait for a cancel to be answered

_INTERRUPTED = "request interrupted; resend"
_PARTLY_RAN = "request interrupted; it may have partly run - check before resending"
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


_RETRY = object()  # a stale card reader released stdin without reading: the prompt reads itself


class Repl:
    def __init__(
        self, app: str, *, conversation=None, read_line=input, access=None, interactive=None
    ) -> None:
        self.app = app
        self.conversation_id = conversation
        self.read_line = read_line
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
        self._connected_at: float | None = None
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
        self.mode: str | None = None
        self.attachments: list[dict] = []

    async def _prompt(self) -> str:
        """read_line on a daemon thread, so the loop keeps parsing the socket while the prompt waits."""
        if self._revoked_seen:  # a revoke recorded while a socket was retired: no prompt wait can see it
            raise _Stop(await self._revoked())
        if self._carry is not None:  # typed at an abandoned card prompt: a card answer, never chat
            failed, value = self._carry
            self._carry = None
            if failed:
                raise value  # type: ignore[misc]
            self._not_sent(value)
        elif self._reading:  # that stale reader still owns stdin; its next line is not chat either
            self._orphan_wait = asyncio.get_running_loop().create_future()
            err("(card closed; type a line to continue)")  # the dead card prompt is still on screen
            line = await self._watch(self._orphan_wait, idle=True)
            if line is not _RETRY:
                self._not_sent(line)
        return await self._on_thread(lambda: self.read_line("> "), idle=True)

    @staticmethod
    def _not_sent(_line: object) -> None:
        err("(card closed \u2014 your line was not sent; type it again at > to send it as chat)")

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
        prompt is still blocked (see `_watch`).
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
        return await self._watch(fut, idle)

    async def _watch(self, fut: asyncio.Future, idle: bool):
        """Await a blocked read, but a close on the socket is judged the moment the reader parses it.

        Idle (`> `, or the stale-card wait before it): revoke ends the run, expiry/unavailable
        reconnect and resume. At a card prompt the dead card is abandoned and the close raised, so the
        turn's one `_mid_turn_close` refreshes or backs off; no answer is sent after it.
        """
        loop = asyncio.get_running_loop()
        try:
            while not fut.done() and self._client is not None:
                client = self._client
                gone = loop.create_task(client.gone.wait())
                try:
                    await asyncio.wait({fut, gone}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    gone.cancel()
                self._absorb(client)  # either wakeup: the reader may have recorded a revoke with a line ready
                if self._revoked_seen:  # a recorded revoke beats a completed line: it is never dispatched
                    if idle:
                        raise _Stop(await self._revoked())
                    raise LoginRevoked()
                if fut.done():
                    found = None if idle else client.close_error()
                    if found is not None:
                        raise found  # a recorded expiry/1011 close beats a completed card read: no answer on a dead socket
                    break
                found = client.close_error()
                if found is None:  # a plain drop: the next turn reconnects, as before
                    break
                if not idle:
                    raise found
                status = await self._open()  # revoke -> exit, expired/unavailable -> reconnect + resume
                if status is not None:
                    raise _Stop(status)
            return await fut
        finally:
            if not fut.done():
                fut.cancel()  # the thread may still hold stdin; its late line goes nowhere

    def prompt_blocked(self) -> bool:
        """True while a prompt thread still sits in read_line (after Ctrl-C at the prompt)."""
        thread = self._prompt_thread
        return thread is not None and thread.is_alive()

    def run(self) -> int:
        """Run the session; on every exit path a revoked login is deleted and ends in Exit.AUTH."""
        code = _SIGINT  # only a Ctrl-C that escaped everything leaves this value
        try:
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

    def _forget_owed(self, runner: asyncio.Runner) -> None:
        """A cancelled turn's late frames cannot reach a conversation the user moved on to: new socket."""
        if self._owed is not None or self._owed_first:
            if self._owed_first and not self.conversation_id:
                self._started = False
            self._owed, self._owed_first, self._resume = None, False, None
            runner.run(self._retire())

    def _finish(self, code: int) -> int:
        try:
            return self._finish_session(code)
        finally:
            herdr.release()  # last: a slow herdr must not delay the hint or the delete

    def _finish_session(self, code: int) -> int:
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
            self.access = AccessToken(self.app, refresh)
        code = Exit.OK
        with asyncio.Runner() as runner:
            try:
                while True:
                    try:
                        if self._reported != "blocked":
                            self._report("idle")
                        status = runner.run(self._refresh_if_low(_IDLE_REFRESH))
                        if status is not None:
                            code = status
                            break
                        line = runner.run(self._prompt())
                        self._absorb(self._client)  # a revoke recorded after the watcher's last look
                        if self._revoked_seen:
                            raise _Stop(runner.run(self._revoked()))
                    except _Stop as stop:
                        code = stop.code
                        break
                    except (KeyboardInterrupt, EOFError):
                        out("")
                        break
                    if not isinstance(line, str) or line.strip() == "":
                        continue
                    text = line.strip()
                    if text == "/quit":
                        break
                    if text == "/new" or text.startswith("/open "):
                        self._forget_owed(runner)
                        self._absorb(self._client)
                        if self._revoked_seen:  # a revoke the retired socket recorded: nothing more is sent
                            code = runner.run(self._revoked())
                            break
                    if text == "/new":
                        self.conversation_id = None
                        self._owed = None
                        self._owed_first = False
                        self._started = False
                        self.mode = None
                        out("new conversation")
                        self._set_mode("")
                        continue
                    if text == "/mode" or text.startswith("/mode "):
                        self._set_mode(text[5:].strip())
                        continue
                    if text == "/attach" or text.startswith("/attach "):
                        self._attach(text[7:].strip())
                        continue
                    if text == "/open" or text.startswith("/open "):
                        target = text[5:].strip()
                        if target == "":
                            err("usage: /open <id>")
                            continue
                        self.conversation_id = target
                        self._started = True
                        self.mode = None
                        self._set_mode("")
                        continue
                    try:
                        self._report("working")
                        status = runner.run(self._turn(text))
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

    async def _turn(self, text: str) -> int | None:
        if self._owed is not None or self._owed_first:
            # a cancelled turn's late complete would end this one on a reused socket; keep the conversation id
            if self._owed_first and not self.conversation_id:
                self._started = False  # the cancelled first chat never started a conversation: B must
            self._owed, self._owed_first, self._resume = None, False, None
            if await self._retire():
                return None
        frame = self._chat_frame(text)
        self._new_chat = bool(frame.get("startNew"))
        self._first_chat = self._new_chat
        self._streamed = False
        self._turn_state = cards.Turn()
        self._cancelling = False
        sent = False
        self._side_effect = False
        self._expiries = self._unavailable = 0
        plain_drops = 0
        while plain_drops < 3:
            try:
                status = await self._open()
                if status is None and not sent:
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
                    sent = True  # a send that raises may already have written it: never resend
                    await self._client.send(frame)
                    if "attachments" in frame:
                        self.attachments = []  # cleared only once the chat frame is out
                    self._started = True
                    self._new_chat = False
                await self._read_until_end(resume_pending=resume_sent)
            except asyncio.CancelledError:
                return await self._on_cancel()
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
            return None
        err("connection lost")
        self._resume = None
        await self._drop()
        return None

    async def _mid_turn_close(self, exc: BaseException) -> int | None:
        """A close with no terminal frame: the server cancelled the turn, so never replay it.

        Report it, forget the session token and cursor, and reconnect on a fresh session;
        the next chat reconnects (and continues the last saved conversation).
        """
        err(_PARTLY_RAN if self._side_effect else _INTERRUPTED)
        if not self.conversation_id and self._first_chat:
            self._started = False  # resend must start a new conversation
        if isinstance(exc, (LoginRevoked, TokenExpired, AuthUnavailable)):
            status = await self._on_auth_close(exc)
            if status is not None:
                return status
        self._resume = None
        await self._drop()  # the next chat's _open reconnects; a silent server never ends the REPL here
        return None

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
        self._client = WsClient(self.app, self.access)
        resume = self._resume
        self._resume = None
        new_chat = self._new_chat
        attempt = 0
        while True:
            try:
                await self._client.connect(resume=resume, new_chat=new_chat)
                self._connected_at = asyncio.get_running_loop().time()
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
                self._client = WsClient(self.app, self.access)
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
                if self._after_expiry and isinstance(exc, (ApiError, ApiTimeout)):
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
            closed: BaseException | None = None
            try:
                answered = await self._read_until_end(buffered_only=True)  # an answer that landed first is kept
            except Exception as exc:  # noqa: BLE001 - the interrupted path below reports it
                answered, closed = False, exc  # a buffered classified close (TokenExpired, ...) wins
            if not answered:
                return await self._mid_turn_close(closed or WsClosed("cancel not answered"))
            self._resume = None
            await self._drop()  # the stalled socket is not reused
            first = client.first_close  # a 4401 that landed during the stalled write: the cached JWT is dead
            if first is not None and isinstance(classify_close(*first), TokenExpired):
                self.access.invalidate()
                self._after_expiry = True  # a refresh the server then rejects means revoked: Exit.AUTH
        except AuthRejected as exc:
            if isinstance(exc, LoginRevoked):
                return await self._mid_turn_close(exc)
            return await self._interrupted()
        except WsClosed as exc:
            return await self._mid_turn_close(exc)
        except WsError as exc:
            err(str(exc))
            self._resume = None
            if not self.conversation_id and self._first_chat:
                self._started = False  # the next connection must start the conversation again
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
            born, self._connected_at = self._connected_at, None
            if born is not None and asyncio.get_running_loop().time() - born >= _HEALTHY_CONNECTION:
                self._expiries = 0  # it expired after a healthy life, not on the fresh token
            self._expiries += 1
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
        self._client = WsClient(self.app, self.access)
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
        self, *, resume_pending: bool = False, buffered_only: bool = False
    ) -> bool:
        """Render frames to the turn's end; True when it ended, False when `buffered_only` ran dry."""
        while True:
            if buffered_only and not self._client.buffered():
                return False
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
            if _is_side_effect(kind):
                self._side_effect = True
            if kind == "token":
                content = frame.get("content")
                if isinstance(content, str):
                    out(content, end="")
                    self._streamed = True
                continue
            if kind == "container_session":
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
                    out(message)
                else:
                    out("")
                conversation_id = frame.get("conversationId")
                if isinstance(conversation_id, str):
                    self.conversation_id = conversation_id
                self._announce()
                return True
            if kind == "error":
                message = frame.get("message")
                line = "error: " + (message if isinstance(message, str) else "")
                code = frame.get("code")
                if code is not None:
                    line += f" ({code})"
                err(line)
                return True
            if kind == "cancelled":
                self._owed = self.conversation_id  # server may still emit that turn's complete
                self._owed_first = self.conversation_id is None
                out("cancelled")
                return True
            if self._bootstrap_notice(frame):  # not this turn's
                continue
            if isinstance(kind, str) and kind in cards.HANDLERS:
                await self._card(kind, frame)
                continue
            if isinstance(kind, str) and cards.display(kind, frame, self._turn_state):
                continue
            if not isinstance(kind, str):
                continue
            if kind in cards.DISPLAY or kind == "session":
                notice(kind)
            else:
                self._link(kind, frame)

    def _bootstrap_notice(self, frame: dict) -> bool:
        kind = frame.get("type")
        if not (isinstance(kind, str) and kind in BOOTSTRAP_CARDS and not frame.get("conversationId")):
            return False
        out(f"{kind}: review in the web app: {self.app}/coco")  # never the user-entered target
        return True

    def _ask(self, state: cards.Turn, prompt: str, gone: list | None = None) -> str:
        # ponytail: a reader thread already blocked in input() after Ctrl-C can still swallow one
        # line of the next prompt; upgrade path is loop.add_reader / a cancellable reader.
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
        if stale():
            self._orphaned(False, line)  # _RETRY: nothing was read, the chat prompt reads itself
            raise cards.Abort
        self._reading = False
        return line

    async def _card(self, kind: str, frame: dict) -> None:
        """Answer one card the user is shown; a failed send is an ordinary mid-turn close."""
        if self._cancelling:
            return
        state = self._turn_state
        gone: list[bool] = []  # set on every exit from the await below: the worker never reads again
        ask = lambda prompt: self._ask(state, prompt, gone)
        if not self.interactive and kind in cards.WRITE_CARDS:
            ask = cards.reject_all
            if f"notty:{kind}" not in state.linked:
                state.linked.add(f"notty:{kind}")
                out(f"approval needs an interactive terminal; rejected. open in web: "
                    f"{self._card_url(frame)}")
        try:
            replies = await self._on_thread(lambda: cards.HANDLERS[kind](frame, ask, state))
        except cards.Abort:
            self._cancelling = True
            raise asyncio.CancelledError from None  # _turn -> _on_cancel: one bounded cancel and drain
        finally:
            gone.append(True)
        if replies is None:
            self._link(kind, frame)
            return
        for reply in replies:
            await self._client.send(reply)  # WsClosed lands in _turn -> _mid_turn_close
            state.answered.add(cards.reply_id(reply))
            state.pending.pop(cards.reply_id(reply), None)
        self._report("working")

    def _link(self, kind: str, frame: dict) -> None:
        if kind in self._turn_state.linked:
            return
        self._turn_state.linked.add(kind)
        out(f"open in web to answer: {self._card_url(frame)}")

    def _set_mode(self, value: str) -> None:
        if value == "":
            out(f"mode: {self.mode or 'not set (server default)'}")
        elif value not in ("ask", "autonomous"):
            err("usage: /mode ask|autonomous")
        else:
            self.mode = value
            out(f"mode: {value}")
            if value == "autonomous":
                out("autonomous: record writes run without asking; sends, deletes and paid "
                    "lookups still ask.")

    def _attach(self, path: str) -> None:
        if path == "":
            for item in self.attachments:
                out(f"queued: {item['displayName']} ({item['sizeBytes']} bytes)")
            return
        try:
            item = files.upload(self.access.app, self.access.get(), path)
        except (files.AttachError, AuthError, ApiError) as exc:
            err(f"cannot attach: {exc}")
            return
        self.attachments.append(item)
        out(f"attached: {item['displayName']} ({item['sizeBytes']} bytes)")

    def _chat_frame(self, message: str) -> dict:
        extra: dict = {}
        if self.mode:
            extra["autonomyMode"] = self.mode
        if self.attachments:
            extra["attachments"] = list(self.attachments)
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

    async def _retire(self) -> bool:
        """Close the owed client once and let Ctrl-C only cut the wait: True when interrupted."""
        client = self._client
        self._client = None
        if client is None:
            return False
        task = asyncio.ensure_future(client.close())
        interrupted = False
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            interrupted = True
            try:
                async with asyncio.timeout(_DRAIN):
                    await asyncio.shield(task)  # the same close, not a second one on a detached socket
            except (asyncio.CancelledError, TimeoutError):
                pass
        finally:
            self._absorb(client)
        return interrupted

    async def _drop(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            try:
                await client.close()
            finally:
                self._absorb(client)
