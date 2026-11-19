"""WebSocket session. Handshake logs stay off the token-bearing logger."""

from __future__ import annotations

import asyncio
import json
import logging
import re

from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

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


class WsTimeout(WsError):
    pass


class WsProtocolError(WsError):
    pass


class _NoRedirectConnect(ws_connect):
    def process_redirect(self, exc):
        return exc


_ACCESS_TOKEN = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*")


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


class WsClient:
    def __init__(self, app: str, access) -> None:
        self.app = app
        self.access = access
        self.session_token: str | None = None
        self.last_seq = 0
        self._ws = None

    @property
    def closed(self) -> bool:
        ws = self._ws
        if ws is None:
            return True
        return ws.state.name != "OPEN"

    async def connect(
        self, resume: tuple[str, int] | None = None, new_chat: bool = False
    ) -> None:
        token = self.access.get()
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
        try:
            if resume is not None:
                # Reconnect: resume goes first and the server replays; no `session` reply.
                self.session_token, self.last_seq = resume
                await self.send(resume_frame(resume[0], resume[1], new_chat))
                return
            await self.send({"type": "session_ready", **({"newChat": True} if new_chat else {})})
            async with asyncio.timeout(15):
                while True:
                    frame = await self.recv()
                    if frame.get("type") == "session":
                        return
        except AuthRejected:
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

    async def recv(self) -> dict:
        ws = self._ws
        if ws is None:
            raise WsError("connection failed")
        try:
            message = await ws.recv()
        except ConnectionClosed as exc:
            self._raise_closed(exc)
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

    async def close(self) -> None:
        ws = self._ws
        self._ws = None
        if ws is None:
            return
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            return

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
        if exc.rcvd is not None and exc.rcvd.code == 4401:
            raise AuthRejected() from None
        raise WsClosed("connection closed") from None
