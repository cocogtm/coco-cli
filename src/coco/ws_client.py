"""WebSocket session. Handshake logs stay off the token-bearing logger."""

from __future__ import annotations

import asyncio
import json
import logging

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


def build_ws_url(app: str) -> str:
    base = app.rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://") :]
    return base + "/ws"


def chat_frame(message: str, conversation_id: str | None = None, start_new: bool = False) -> dict:
    frame: dict = {"type": "chat", "message": message}
    if conversation_id:
        frame["conversationId"] = conversation_id
    if start_new:
        frame["startNew"] = True
    return frame


def cancel_frame() -> dict:
    return {"type": "cancel", "reason": "user_stop"}


def resume_frame(session_token: str, last_seq: int) -> dict:
    return {"type": "resume", "session_token": session_token, "last_seq": int(last_seq)}


class WsClient:
    def __init__(self, app: str, access) -> None:
        self.app = app
        self.access = access
        self.session_token: str | None = None
        self.last_seq = 0
        self.conversation_id: str | None = None
        self._ws = None

    @property
    def closed(self) -> bool:
        ws = self._ws
        if ws is None:
            return True
        return ws.state.name != "OPEN"

    async def connect(self) -> None:
        token = self.access.get()
        url = build_ws_url(self.app)
        try:
            self._ws = await ws_connect(
                url,
                subprotocols=[f"coco.token.{token}", "coco.v1"],
                open_timeout=15,
                logger=_SILENT,
            )
        except InvalidStatus as exc:
            self._ws = None
            if exc.response.status_code == 401:
                raise AuthRejected() from None
            raise WsError("connection failed") from None
        except (OSError, TimeoutError, InvalidHandshake):
            self._ws = None
            raise WsError("connection failed") from None
        try:
            async with asyncio.timeout(15):
                while True:
                    frame = await self.recv()
                    if frame.get("type") == "session":
                        return
        except AuthRejected:
            await self.close()
            raise
        except (TimeoutError, WsClosed):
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
            raise WsError("protocol error")
        try:
            frame = json.loads(message)
        except json.JSONDecodeError:
            raise WsError("protocol error") from None
        if not isinstance(frame, dict):
            raise WsError("protocol error")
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
        seq = frame.get("seq")
        if type(seq) is int:
            self.last_seq = seq
        kind = frame.get("type")
        if kind == "session":
            token = frame.get("token")
            if isinstance(token, str):
                self.session_token = token
            self.last_seq = 0
        elif kind == "complete":
            conversation_id = frame.get("conversationId")
            if isinstance(conversation_id, str):
                self.conversation_id = conversation_id

    def _raise_closed(self, exc: ConnectionClosed) -> None:
        if exc.rcvd is not None and exc.rcvd.code == 4401:
            raise AuthRejected() from None
        raise WsClosed("connection closed") from None
