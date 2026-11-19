"""Interactive chat session over one asyncio runner."""

from __future__ import annotations

import asyncio
import urllib.parse

from coco import creds
from coco.authapi import AccessToken, ApiError, AuthError, InvalidGrant
from coco.config import Exit
from coco.output import err, notice, out
from coco.ws_client import (
    AuthRejected,
    WsClient,
    WsClosed,
    WsError,
    cancel_frame,
    chat_frame,
)

_SIGNED_OUT = "not signed in; run `coco login`"
_EXPIRED = "Your CLI login expired or was revoked. Run `coco login`."
_REJECTED = "authentication rejected; run `coco login`"


class Repl:
    def __init__(self, app: str, *, conversation=None, read_line=input, access=None) -> None:
        self.app = app
        self.conversation_id = conversation
        self.read_line = read_line
        self.access = access
        self._started = False
        self._client: WsClient | None = None
        self._seen_complete = False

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
                        status = runner.run(self._turn(text))
                    except KeyboardInterrupt:
                        break
                    if status is not None:
                        code = status
                        break
            finally:
                client = self._client
                self._client = None
                if client is not None:
                    try:
                        runner.run(client.close())
                    except Exception:  # noqa: BLE001, S110
                        pass
        return code

    async def _turn(self, text: str) -> int | None:
        try:
            status = await self._open()
        except asyncio.CancelledError:
            return None
        if status is not None:
            return status
        try:
            await self._client.send(self._chat_frame(text))
            await self._read_until_end()
        except asyncio.CancelledError:
            return await self._on_cancel()
        except AuthRejected:
            return await self._interrupted()
        except WsClosed:
            err("connection lost")
            await self._drop()
            return None
        except WsError as exc:
            err(str(exc))
            return Exit.BACKEND
        return None

    async def _open(self) -> int | None:
        if self._client is not None and not self._client.closed:
            return None
        self._client = WsClient(self.app, self.access)
        attempt = 0
        while True:
            try:
                await self._client.connect()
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
                return Exit.BACKEND

    async def _on_cancel(self) -> int | None:
        client = self._client
        if client is None or client.closed:
            return None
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
            return Exit.BACKEND
        err("request interrupted; resend")
        return None

    async def _read_until_end(self) -> None:
        streamed = False
        while True:
            frame = await self._client.recv()
            kind = frame.get("type")
            if kind == "token":
                content = frame.get("content")
                if isinstance(content, str):
                    out(content, end="")
                    streamed = True
                continue
            if kind == "container_session":
                continue
            if kind == "complete":
                message = frame.get("message")
                if not streamed and isinstance(message, str):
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
            if isinstance(kind, str):
                notice(kind)

    def _chat_frame(self, message: str) -> dict:
        if self.conversation_id:
            frame = chat_frame(message, conversation_id=self.conversation_id)
        elif not self._started:
            frame = chat_frame(message, start_new=True)
        else:
            frame = chat_frame(message)
        self._started = True
        return frame

    def _announce(self) -> None:
        if self._seen_complete:
            return
        self._seen_complete = True
        conversation_id = self.conversation_id
        if not isinstance(conversation_id, str) or conversation_id == "":
            return
        quoted = urllib.parse.quote(conversation_id, safe="")
        out(f"web: {self.app}/coco?session=" + quoted)

    async def _drop(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            await client.close()
