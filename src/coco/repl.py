"""Interactive chat session over one asyncio runner."""

from __future__ import annotations

import asyncio
import urllib.parse

from coco import creds, herdr
from coco.authapi import AccessToken, ApiError, ApiTimeout, AuthError, InvalidGrant
from coco.config import Exit
from coco.output import err, notice, out
from coco.ws_client import (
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
)

_SIGNED_OUT = "not signed in; run `coco login`"
_EXPIRED = "Your CLI login expired or was revoked. Run `coco login`."
_REJECTED = "authentication rejected; run `coco login`"
_REVOKED = "Your CLI login was revoked. Run `coco login`."
_UNAVAILABLE = "login check unavailable; try again shortly"
_IDLE_REFRESH = 600  # seconds of JWT left below which an idle session refreshes
_SEND_REFRESH = 300  # ... and below which a chat is not sent on the old socket
_BACKOFF = (1, 2, 4)  # seconds before each retry after a 1011 `auth check unavailable`

# S5 replaces this with in-terminal cards
_BLOCKED_KINDS = frozenset(
    {
        "approval_needed",
        "approval_batch_ready",
        "choice_card",
        "text_question",
        "strategy_options",
        "save_strategy",
        "strategy_draft",
    }
)
_LINK_KINDS = frozenset(
    {
        "belief_review",
        "meta_review",
        "multi_select_card",
        "composite_card",
        "scrape_confirm",
    }
)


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


class Repl:
    def __init__(self, app: str, *, conversation=None, read_line=input, access=None) -> None:
        self.app = app
        self.conversation_id = conversation
        self.read_line = read_line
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
        self._needs_drain = False  # a resumed socket whose replay has not gone quiet yet
        self._expiries = 0
        self._unavailable = 0
        self._after_expiry = False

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
                        status = runner.run(self._refresh_if_low(_IDLE_REFRESH))
                        if status is not None:
                            code = status
                            break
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
                        self._started = False
                        out("new conversation")
                        continue
                    if text == "/open" or text.startswith("/open "):
                        target = text[5:].strip()
                        if target == "":
                            err("usage: /open <id>")
                            continue
                        self.conversation_id = target
                        self._started = True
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
        sent = False
        self._side_effect = False
        self._expiries = self._unavailable = 0
        plain_drops = 0
        while plain_drops < 3:
            try:
                status = await self._open()
                if status is None and not sent:
                    status = await self._refresh_if_low(_SEND_REFRESH)
                if status is None and not sent and self._needs_drain:
                    status = await self._reconnect_idle()
                    if status is None and self._needs_drain:
                        err(_INTERRUPTED)  # still unsettled after retries: do not chat into a replay
                        return None
            except asyncio.CancelledError:
                return None
            if status is not None:
                return status
            resume_sent = self._resume_sent
            self._resume_sent = False
            try:
                if not sent:
                    sent = True  # a send that raises may already have written it: never resend
                    await self._client.send(frame)
                    self._started = True
                    self._new_chat = False
                await self._read_until_end(resume_pending=resume_sent)
            except asyncio.CancelledError:
                return await self._on_cancel()
            except LoginRevoked:
                return await self._revoked()
            except AuthRejected:
                return await self._interrupted()
            except WsClosed as exc:
                auth_close = isinstance(exc, (TokenExpired, AuthUnavailable))
                if auth_close:
                    status = await self._on_auth_close(exc)
                    if status is not None:
                        return status
                else:
                    plain_drops += 1
                client = self._client
                if sent:
                    # the server drops an in-flight turn with the socket: never wait for it
                    err(_PARTLY_RAN if self._side_effect else _INTERRUPTED)
                    if not self.conversation_id and self._first_chat:
                        self._started = False  # resend must start a new conversation
                    self._keep_cursor()
                    await self._drop()
                    return await self._reconnect_idle()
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

    def _keep_cursor(self) -> None:
        client = self._client
        if client is not None and isinstance(client.session_token, str):
            self._resume = (client.session_token, client.last_seq)
            self._needs_drain = True  # resuming replays the dead turn: drain before any chat

    async def _refresh_if_low(self, floor: float) -> int | None:
        """Swap to a fresh JWT before the old one lapses: same refresh and resume as a 4401."""
        client = self._client
        if client is None or client.closed or self.access.seconds_left() >= floor:
            return None
        self.access.invalidate()
        self._after_expiry = True  # a refresh the server rejects means revoked, as after a 4401
        self._keep_cursor()
        await self._drop()
        return await self._reconnect_idle()

    async def _reconnect_idle(self) -> int | None:
        """Resume the session while no turn is active; replay frames belong to the dead turn."""
        self._needs_drain = True  # cleared only by a quiet window, so a cancel keeps it owed
        for _ in range(3):  # a socket that closes again while draining is reopened
            status = await self._open()
            if status is not None:
                return status
            self._resume_sent = False  # the replay is drained here, not by the next turn
            # ponytail: quiet-window drain, the server sends no end-of-replay marker
            while True:
                try:
                    await asyncio.wait_for(self._client.recv(), 0.3)
                except LoginRevoked:
                    return await self._revoked()
                except TimeoutError:
                    self._needs_drain = False
                    return None
                except (WsError, AuthRejected):
                    break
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
            # a missed close surfaces as WsClosed on send and is handled as an interrupted turn
            await asyncio.sleep(0.05)
        if client is not None and not client.closed:
            return None
        if client is not None:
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
        self._client = WsClient(self.app, self.access)
        resume = self._resume
        self._resume = None
        new_chat = self._new_chat
        attempt = 0
        while True:
            try:
                await self._client.connect(resume=resume, new_chat=new_chat)
                self._resume_sent = resume is not None
                self._after_expiry = False
                return None
            except (LoginRevoked, TokenExpired, AuthUnavailable) as exc:
                status = await self._on_auth_close(exc)
                if status is not None:
                    return status
                await self._client.close()
            except AuthRejected:
                attempt += 1
                if attempt >= 2:
                    err(_REJECTED)
                    return Exit.AUTH
                self.access.invalidate()
                await self._client.close()
            except InvalidGrant:
                if self._after_expiry:  # refresh rejected after a 4401: the login is revoked
                    return await self._revoked()
                err(_EXPIRED)
                return Exit.AUTH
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
        if client is None or client.closed:
            return None
        try:
            await client.send(cancel_frame())
            await self._read_until_end()
        except asyncio.CancelledError:
            raise
        except LoginRevoked:
            return await self._revoked()
        except AuthRejected:
            return await self._interrupted()
        except (TokenExpired, AuthUnavailable) as exc:
            status = await self._on_auth_close(exc)  # refresh / backoff, as in a turn
            self._keep_cursor()
            await self._drop()
            if status is not None:
                return status
            return await self._reconnect_idle()
        except WsClosed:
            err(_PARTLY_RAN if self._side_effect else "connection lost")
            self._keep_cursor()
            await self._drop()
        except WsError as exc:
            err(str(exc))
        return None

    async def _on_auth_close(self, exc: BaseException) -> int | None:
        """Contract v1.2 closes: an exit status ends the run, None means reconnect."""
        if isinstance(exc, LoginRevoked):
            return await self._revoked()
        if isinstance(exc, TokenExpired):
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

    async def _revoked(self) -> int:
        """Stop for good: no retry, no refresh; the stored login is useless now."""
        await self._drop()
        creds.delete(self.app, only_if_refresh=self.access.refresh_token)  # never a newer login
        err(_REVOKED)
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

    async def _read_until_end(self, *, resume_pending: bool = False) -> None:
        while True:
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
                out("cancelled")
                return
            if isinstance(kind, str) and (kind in _BLOCKED_KINDS or kind in _LINK_KINDS):
                if kind in _BLOCKED_KINDS:
                    self._report("blocked")
                out(f"{kind}: answer in the web app: {self._card_url(frame)}")
                return
            if isinstance(kind, str):
                notice(kind)

    def _chat_frame(self, message: str) -> dict:
        if self.conversation_id:
            return chat_frame(message, conversation_id=self.conversation_id)
        if not self._started:
            return chat_frame(message, start_new=True)
        return chat_frame(message)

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
