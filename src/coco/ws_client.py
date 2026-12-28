"""WebSocket session. Handshake logs stay off the token-bearing logger."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading

from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from coco.output import _num

_SILENT = logging.Logger("coco.ws")  # noqa: LOG001 - standalone on purpose, not in the hierarchy
_SILENT.setLevel(logging.CRITICAL + 1)
_SILENT.addHandler(logging.NullHandler())
_SILENT.propagate = False


class AuthRejected(Exception):
    pass


class WsError(Exception):
    pass


class WsClosed(WsError):
    pass


class LoginRevoked(AuthRejected):
    """4401 with exactly `CLI login revoked`: the stored login is dead."""


class TokenExpired(WsClosed):
    """Any other 4401 (`Token expired`, empty, unknown): refresh the JWT and reconnect."""


class AuthUnavailable(WsClosed):
    """1011 `auth check unavailable`: transient; keep the token and back off."""


class WsTimeout(WsError):
    pass


class WsProtocolError(WsError):
    pass


class _NoRedirectConnect(ws_connect):
    def process_redirect(self, exc):
        return exc


CLOSE_TIMEOUT = 2  # seconds any close or drain may wait on a peer
_REVOKED_REASON = "CLI login revoked"
_UNAVAILABLE_REASON = "auth check unavailable"
_ACCESS_TOKEN = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*")


def classify_close(code: int | None, reason: str) -> WsError | AuthRejected | None:
    found: WsError | AuthRejected | None = None
    if code == 4401:
        if reason == _REVOKED_REASON:
            found = LoginRevoked()
        else:  # a refresh the server rejects then means revoked
            found = TokenExpired("connection closed")
    elif code == 1011 and reason == _UNAVAILABLE_REASON:
        found = AuthUnavailable("connection closed")
    if found is not None:
        found.close = (code, reason)  # type: ignore[union-attr]
    return found


async def _off_loop(fn):
    """Run a blocking call (the token refresh) on a daemon thread, so Ctrl-C and timeouts end the wait.

    A daemon thread, not the default executor: asyncio.Runner waits for that one at exit (COC-2284).
    """
    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()

    def deliver(setter, value) -> None:
        if not fut.done():
            setter(value)

    def work() -> None:
        try:
            value = fn()
        except BaseException as exc:  # noqa: BLE001 - goes back to the waiter
            setter, value = fut.set_exception, exc
        else:
            setter = fut.set_result
        try:
            loop.call_soon_threadsafe(deliver, setter, value)
        except RuntimeError:  # the loop is gone: nobody is waiting
            pass

    threading.Thread(target=work, daemon=True).start()
    return await fut


def build_ws_url(app: str) -> str:
    base = app.rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://") :]
    return base + "/ws"


def chat_frame(
    message: str,
    conversation_id: str | None = None,
    start_new: bool = False,
    **extra: object,
) -> dict:
    """`extra` carries optional contract fields (autonomyMode, attachments, ...)."""
    frame: dict = {"type": "chat", "message": message, **extra}
    if conversation_id:
        frame["conversationId"] = conversation_id
    if start_new:
        frame["startNew"] = True
    return frame


def cancel_frame() -> dict:
    return {"type": "cancel", "reason": "user_stop"}


def approval_response_frame(
    task_id: str,
    approved: bool,
    response_text: str | None = None,
    cancel_after: bool = False,
    activation_mode: str | None = None,
) -> dict:
    frame: dict = {"type": "approval_response", "taskId": task_id, "approved": approved}
    if response_text:
        frame["responseText"] = response_text
    if cancel_after:
        frame["cancelAfterResponse"] = True
    if activation_mode:
        frame["activationMode"] = activation_mode
    return frame


def choice_response_frame(
    card_id: str,
    question_id: str,
    choice_id: str,
    detail: str | None = None,
    custom: str | None = None,
) -> dict:
    frame: dict = {
        "type": "choice_response",
        "cardId": card_id,
        "questionId": question_id,
        "choiceId": choice_id,
    }
    if detail:
        frame["detailText"] = detail
    if custom:
        frame["customAnswer"] = custom
    return frame


def text_response_frame(card_id: str, question_id: str, answer: str) -> dict:
    return {"type": "text_response", "cardId": card_id, "questionId": question_id, "answer": answer}


def multi_select_response_frame(
    card_id: str, question_id: str, selected: list[str], primary: str | None = None
) -> dict:
    frame: dict = {
        "type": "multi_select_response", "cardId": card_id, "questionId": question_id, "selectedIds": selected,
    }
    if primary:
        frame["primaryId"] = primary
    return frame


def composite_response_frame(card_id: str, question_id: str, values: dict) -> dict:
    return {"type": "composite_response", "cardId": card_id, "questionId": question_id, "values": values}


def scrape_review_frame(card_id: str, profile: dict) -> dict:
    return {"type": "scrape_review", "cardId": card_id, "profile": profile}


def strategy_options_request_frame() -> dict:
    """Show the first-strategy card again (COC-2450); the server answers with the card or an error."""
    return {"type": "strategy_options_request"}


def strategy_pick_frame(
    card_id: str, option_id: str, save: bool | None = None, custom: str | None = None
) -> dict:
    frame: dict = {"type": "strategy_pick", "cardId": card_id, "optionId": option_id}
    if save is not None:
        frame["save"] = save
    if custom:
        frame["customAnswer"] = custom
    return frame


def resume_frame(session_token: str, last_seq: int, new_chat: bool = False) -> dict:
    frame = {"type": "resume", "session_token": session_token, "last_seq": int(last_seq)}
    if new_chat:
        frame["newChat"] = True
    return frame


# the server pushes these at connect, with no conversationId: never the answer to a chat
BOOTSTRAP_CARDS = frozenset({"meta_review", "belief_review"})


class WsClient:
    def __init__(self, app: str, access) -> None:
        self.app = app
        self.access = access
        self.session_token: str | None = None
        self.last_seq = 0
        self._ws = None
        # ponytail: unbounded queue, one turn's output in memory; bound it only if turns can stream unbounded output
        self._inbox: asyncio.Queue = asyncio.Queue()  # whole messages, or the end; the reader never blocks
        self._first_close: tuple[int | None, str] | None = None
        self._pump_task: asyncio.Task | None = None
        self.early: list[dict] = []  # bootstrap cards that arrived before `session`
        self.on_balance = None  # told at once, also while nobody reads: the balance comes after the turn
        self.gone = asyncio.Event()  # set by the reader when the socket ends, so a waiter can race it

    @property
    def closed(self) -> bool:
        ws = self._ws
        if ws is None:
            return True
        return ws.state.name != "OPEN"

    async def connect(
        self, resume: tuple[str, int] | None = None, new_chat: bool = False,
        token_timeout: float | None = None,
    ) -> None:
        """`token_timeout` caps a token refresh (the startup budget); it runs off the loop, so Ctrl-C ends it."""
        access = self.access
        token = await _off_loop(
            access.get if token_timeout is None else lambda: access.get(timeout=token_timeout)
        )
        if not isinstance(token, str) or _ACCESS_TOKEN.fullmatch(token) is None:
            raise AuthRejected()
        url = build_ws_url(self.app)
        try:
            self._ws = await _NoRedirectConnect(
                url,
                subprotocols=[f"coco.token.{token}", "coco.v1"],
                open_timeout=15,
                logger=_SILENT,
            )
        except InvalidStatus as exc:
            self._ws = None
            status = exc.response.status_code
            if 300 <= status < 400:
                raise WsProtocolError("unexpected redirect") from None
            if status == 401:
                raise AuthRejected() from None
            raise WsError("connection failed") from None
        except TimeoutError:
            self._ws = None
            raise WsTimeout("connection timed out") from None
        except (OSError, InvalidHandshake):
            self._ws = None
            raise WsError("connection failed") from None
        self._pump_task = asyncio.create_task(self._pump(self._ws))
        try:
            if resume is not None:
                # Reconnect: resume goes first and the server replays; no `session` reply.
                self.session_token, self.last_seq = resume
                await self.send(resume_frame(resume[0], resume[1], new_chat))
                return
            # prewarm: the server starts the workspace now, not at the first message.
            await self.send({"type": "session_ready", "prewarm": True, **({"newChat": True} if new_chat else {})})
            async with asyncio.timeout(15):
                while True:
                    frame = await self.recv()
                    kind = frame.get("type")
                    if kind == "session":
                        return
                    if isinstance(kind, str) and kind in BOOTSTRAP_CARDS and not frame.get("conversationId"):
                        self.early.append(frame)
        except (AuthRejected, TokenExpired, AuthUnavailable):
            await self.close()
            raise
        except TimeoutError:
            await self.close()
            raise WsTimeout("connection timed out") from None
        except WsClosed:
            await self.close()
            raise WsError("connection failed") from None
        except Exception:
            await self.close()
            raise

    async def send(self, frame: dict) -> None:
        ws = self._ws
        if ws is None:
            raise WsError("connection failed")
        try:
            await ws.send(json.dumps(frame))
        except ConnectionClosed as exc:
            self._raise_closed(exc)

    async def _pump(self, ws) -> None:
        """Move whole messages to the inbox, so `buffered` never counts a partial fragment."""
        while True:
            try:
                item = await ws.recv()
            except Exception as exc:  # noqa: BLE001 - the reader sees it as the end
                item = exc
                self._record_close(ws)
            self._tell_balance(item)
            await self._inbox.put(item)
            if isinstance(item, Exception):
                self.gone.set()
                return

    def _tell_balance(self, item: object) -> None:
        if self.on_balance is None or not isinstance(item, str) or '"balance_update"' not in item:
            return
        try:
            frame = json.loads(item)
            if frame["type"] != "balance_update" or not _num(frame["balance"]):
                return
        except (ValueError, OverflowError, KeyError, TypeError):  # recv() reports what matters
            return
        asyncio.get_running_loop().call_soon(self.on_balance, frame["balance"])  # never break the reader

    async def recv(self) -> dict:
        if self._ws is None:
            raise WsError("connection failed")
        message = await self._inbox.get()
        if isinstance(message, Exception):
            self._inbox.put_nowait(message)  # the end stays the end for every later read
            if isinstance(message, ConnectionClosed):
                self._raise_closed(message)
            raise WsError("connection failed")
        if not isinstance(message, str):
            raise WsProtocolError("protocol error")
        try:
            frame = json.loads(message)
        except json.JSONDecodeError:
            raise WsProtocolError("protocol error") from None
        if not isinstance(frame, dict):
            raise WsProtocolError("protocol error")
        self._apply(frame)
        return frame

    def buffered(self) -> bool:
        """True while a whole message (or the close) is waiting: `recv` then never blocks."""
        return not self._inbox.empty()

    async def close(self) -> None:
        ws = self._ws
        self._ws = None
        pump, self._pump_task = self._pump_task, None
        try:
            if pump is not None:
                pump.cancel()
                await asyncio.wait({pump})  # no leaked reader; never raises into a cancelled caller
            while not self._inbox.empty():
                self._inbox.get_nowait()  # nothing from a dropped socket is read again
            if ws is None:
                return
            self._record_close(ws)
            try:
                async with asyncio.timeout(CLOSE_TIMEOUT):
                    await ws.close()
            except Exception:  # noqa: BLE001, S110 - TimeoutError included: never block on a dead peer
                pass
        finally:
            if ws is not None:
                self._record_close(ws)  # a revoked close landing during any await above still counts

    @property
    def first_close(self) -> tuple[int | None, str] | None:
        """The first close code and reason this socket received; later closes never replace it."""
        ws = self._ws
        if ws is not None:
            self._record_close(ws)
        return self._first_close

    def close_error(self) -> WsError | AuthRejected | None:
        """The v1.2 auth close the server already sent on this socket, if any."""
        first = self.first_close
        return None if first is None else classify_close(*first)

    def _record_close(self, ws) -> None:
        if self._first_close is not None:
            return
        rcvd = ws.protocol.close_rcvd  # close_code/close_reason stay None while CLOSING
        if rcvd is not None:
            self._first_close = (rcvd.code, rcvd.reason or "")
        elif ws.close_code is not None:
            self._first_close = (ws.close_code, ws.close_reason or "")

    def _apply(self, frame: dict) -> None:
        kind = frame.get("type")
        if kind == "session":
            # the backend sends `token`; contract v1 names it `session_token`
            token = frame.get("session_token")
            if not isinstance(token, str) or token == "":
                token = frame.get("token")
            if not isinstance(token, str) or token == "":
                raise WsProtocolError("protocol error")
            self.session_token = token
            self.last_seq = 0
            return
        seq = frame.get("seq")
        if type(seq) is int:
            self.last_seq = seq

    def _raise_closed(self, exc: ConnectionClosed) -> None:
        rcvd = exc.rcvd
        if rcvd is not None and self._first_close is None:
            self._first_close = (rcvd.code, rcvd.reason or "")
        found = classify_close(None if rcvd is None else rcvd.code, "" if rcvd is None else rcvd.reason)
        if found is not None:
            raise found from None
        raise WsClosed("connection closed") from None
