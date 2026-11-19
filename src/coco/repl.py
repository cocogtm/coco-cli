"""Interactive chat session over one asyncio runner."""

from __future__ import annotations

import asyncio
import sys
import urllib.parse

from coco import cards, creds, files, herdr
from coco.authapi import AccessToken, ApiError, ApiTimeout, AuthError, InvalidGrant
from coco.config import Exit
from coco.output import err, notice, out
from coco.ws_client import (
    AuthRejected,
    WsClient,
    WsClosed,
    WsError,
    WsProtocolError,
    WsTimeout,
    cancel_frame,
    chat_frame,
)

_SIGNED_OUT = "not signed in; run `coco login`"
_EXPIRED = "Your CLI login expired or was revoked. Run `coco login`."
_REJECTED = "authentication rejected; run `coco login`"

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
        self._got_frame = False
        self._turn_state = cards.Turn()
        self._cancelling = False
        self._owed: str | None = None
        self._owed_first = False  # cancelled turn whose conversation id was not known yet
        self.mode: str | None = None
        self.attachments: list[dict] = []

    def run(self) -> int:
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
                        line = self.read_line("> ")
                    except (KeyboardInterrupt, EOFError):
                        out("")
                        break
                    if not isinstance(line, str) or line.strip() == "":
                        continue
                    text = line.strip()
                    if text == "/quit":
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
                        break
                    if status is not None:
                        code = status
                        break
            finally:
                herdr.release()
                client = self._client
                self._client = None
                if client is not None:
                    try:
                        runner.run(client.close())
                    except Exception:  # noqa: BLE001, S110
                        pass
        return code

    async def _turn(self, text: str) -> int | None:
        frame = self._chat_frame(text)
        self._new_chat = bool(frame.get("startNew"))
        self._first_chat = self._new_chat
        self._streamed = False
        self._turn_state = cards.Turn()
        self._cancelling = False
        sent = False
        self._got_frame = False
        for _attempt in range(3):
            try:
                status = await self._open()
            except asyncio.CancelledError:
                return None
            if status is not None:
                return status
            resume_sent = self._resume_sent
            self._resume_sent = False
            try:
                just_sent = False
                if not sent:
                    await self._client.send(frame)
                    sent = True
                    if "attachments" in frame:
                        self.attachments = []  # cleared only once the chat frame is out
                    just_sent = True
                    self._started = True
                    self._new_chat = False
                await self._read_until_end(
                    resume_pending=resume_sent, mid_turn=not just_sent
                )
            except asyncio.CancelledError:
                return await self._on_cancel()
            except AuthRejected:
                return await self._interrupted()
            except WsClosed:
                client = self._client
                if sent:
                    # resume only when the server provably saw the chat; never resend it
                    if (
                        self._got_frame
                        and client is not None
                        and isinstance(client.session_token, str)
                    ):
                        self._resume = (client.session_token, client.last_seq)
                        await self._drop()
                        continue
                    err("request interrupted; resend")
                    if not self.conversation_id and self._first_chat:
                        self._started = False  # resend must start a new conversation
                    await self._drop()
                    return None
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

    def _report(self, state: str) -> None:
        if state == self._reported:
            return
        self._reported = state
        herdr.report(state)

    async def _open(self) -> int | None:
        client = self._client
        if client is not None:
            # ponytail: optimisation only (lets a close that already arrived be seen);
            # correctness rests on _got_frame, not on this timer
            await asyncio.sleep(0.05)
        if client is not None and not client.closed:
            return None
        if (
            client is not None
            and client.closed
            and self._resume is None
            and isinstance(client.session_token, str)
        ):
            self._resume = (client.session_token, client.last_seq)
        self._client = WsClient(self.app, self.access)
        resume = self._resume
        self._resume = None
        new_chat = self._new_chat
        attempt = 0
        while True:
            try:
                await self._client.connect(resume=resume, new_chat=new_chat)
                self._resume_sent = resume is not None
                return None
            except AuthRejected:
                attempt += 1
                if attempt >= 2:
                    err(_REJECTED)
                    return Exit.AUTH
                self.access.invalidate()
                await self._client.close()
            except InvalidGrant:
                err(_EXPIRED)
                return Exit.AUTH
            except AuthError as exc:
                err(str(exc))
                return Exit.AUTH
            except (ApiError, WsError) as exc:
                err(str(exc))
                return _exit_for(exc)

    async def _on_cancel(self) -> int | None:
        client = self._client
        if client is None or client.closed:
            return None
        self._cancelling = True
        try:
            await client.send(cancel_frame())
            await self._read_until_end()
        except asyncio.CancelledError:
            raise
        except AuthRejected:
            return await self._interrupted()
        except WsClosed:
            err("connection lost")
            await self._drop()
        except WsError as exc:
            err(str(exc))
        return None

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
            err(_EXPIRED)
            return Exit.AUTH
        except AuthError as exc:
            err(str(exc))
            return Exit.AUTH
        except (ApiError, WsError) as exc:
            err(str(exc))
            return _exit_for(exc)
        err("request interrupted; resend")
        return None

    async def _read_until_end(
        self, *, resume_pending: bool = False, mid_turn: bool = False
    ) -> None:
        while True:
            frame = await self._client.recv()
            self._got_frame = True
            if resume_pending:
                resume_pending = False
                message = frame.get("message")
                if (
                    frame.get("type") == "error"
                    and isinstance(message, str)
                    and _rejected_resume(message)
                ):
                    if mid_turn:
                        err("request interrupted; resend")
                        return
                    continue
            kind = frame.get("type")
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
                return
            if kind == "error":
                message = frame.get("message")
                line = "error: " + (message if isinstance(message, str) else "")
                code = frame.get("code")
                if code is not None:
                    line += f" ({code})"
                err(line)
                return
            if kind == "cancelled":
                self._owed = self.conversation_id  # server may still emit that turn's complete
                self._owed_first = self.conversation_id is None
                out("cancelled")
                return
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

    def _ask(self, state: cards.Turn, prompt: str, gone: list | None = None) -> str:
        # ponytail: a reader thread already blocked in input() after Ctrl-C can still swallow one
        # line of the next prompt; upgrade path is loop.add_reader / a cancellable reader.
        def stale() -> bool:
            return self._cancelling or state is not self._turn_state or bool(gone)

        if stale():
            raise cards.Abort
        self._report("blocked")
        line = self.read_line(prompt)
        if stale():
            raise cards.Abort
        return line

    async def _card(self, kind: str, frame: dict) -> None:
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
            replies = await asyncio.to_thread(cards.HANDLERS[kind], frame, ask, state)
        except cards.Abort:
            self._cancelling = True
            await self._client.send(cancel_frame())
            return
        finally:
            gone.append(True)
        if replies is None:
            self._link(kind, frame)
            return
        for reply in replies:
            try:
                await self._client.send(reply)
            except WsClosed:
                err("connection lost while answering; the card may be asked again")
                raise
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
        except files.AttachError as exc:
            err(f"cannot attach: {exc}")
            return
        except (AuthError, ApiError) as exc:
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

    async def _drop(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            await client.close()
