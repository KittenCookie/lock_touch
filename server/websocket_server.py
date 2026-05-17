"""
Async WebSocket server for Lock Touch.

Expected phone message:
{
  "type": "auth",
  "token": "...",
  "device_id": "...",
  "auth": true
}

        When authenticated and approved, the server unlocks the PC.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Awaitable, Callable

import websockets
from websockets.server import WebSocketServerProtocol

from security import (
    SecurityConfig,
    approve_device_if_allowed,
    create_session_id,
    log_ip_event,
    verify_token,
)

logger = logging.getLogger("lock_touch.websocket")

LockCallback = Callable[[], Awaitable[None]]
ClientsChangedCallback = Callable[[int], Awaitable[None]]


@dataclass
class ClientState:
    ip: str
    session_id: str
    device_id: str | None = None
    authenticated: bool = False


class LockTouchWebSocketServer:
    """WebSocket service coordinating phone authentication and PC lock state."""

    def __init__(
        self,
        config: SecurityConfig,
        lock_cb: LockCallback,
        explicit_lock_cb: LockCallback | None,
        unlock_cb: LockCallback,
        status_cb: Callable[[], dict],
        clients_changed_cb: ClientsChangedCallback | None = None,
    ) -> None:
        self.config = config
        self._lock_cb = lock_cb
        self._explicit_lock_cb = explicit_lock_cb or lock_cb
        self._unlock_cb = unlock_cb
        self._status_cb = status_cb
        self._clients_changed_cb = clients_changed_cb
        self._clients: set[WebSocketServerProtocol] = set()
        self._client_states: dict[WebSocketServerProtocol, ClientState] = {}

    async def start(self) -> None:
        """Run the WebSocket server until cancelled."""
        logger.info(
            "Starting WebSocket server on %s:%s",
            self.config.host,
            self.config.websocket_port,
        )
        async with websockets.serve(
            self._handler,
            self.config.host,
            self.config.websocket_port,
            ping_interval=15,
            ping_timeout=10,
        ):
            await asyncio.Future()

    async def _handler(self, websocket: WebSocketServerProtocol) -> None:
        ip = self._client_ip(websocket)
        session_id = create_session_id()
        state = ClientState(ip=ip, session_id=session_id)
        self._clients.add(websocket)
        self._client_states[websocket] = state
        log_ip_event(ip, "connected", {"session_id": session_id})
        await self._notify_clients_changed()

        try:
            await self._send(websocket, "hello", {"session_id": session_id, **self._status_cb()})
            await self._broadcast_status()

            async for raw_message in websocket:
                await self._process_message(websocket, raw_message)
        except websockets.ConnectionClosed:
            logger.info("Client disconnected: %s", ip)
        except Exception:
            logger.exception("Unhandled WebSocket client error from %s", ip)
        finally:
            self._clients.discard(websocket)
            self._client_states.pop(websocket, None)
            log_ip_event(ip, "disconnected", {"session_id": session_id})
            await self._notify_clients_changed()
            if self.config.lock_when_phone_disconnect:
                await self._lock_cb()
            await self._broadcast_status()

    async def _process_message(self, websocket: WebSocketServerProtocol, raw_message: str) -> None:
        state = self._client_states[websocket]
        try:
            message = json.loads(raw_message)
        except json.JSONDecodeError:
            await self._send(websocket, "error", {"message": "Invalid JSON"})
            log_ip_event(state.ip, "bad_json", {"session_id": state.session_id})
            return

        message_type = message.get("type")
        if message_type == "ping":
            await self._send(websocket, "pong", self._status_cb())
            return

        if message_type == "control":
            await self._process_control_message(websocket, message)
            return

        if message_type != "auth":
            await self._send(websocket, "error", {"message": "Unsupported message type"})
            return

        token = message.get("token")
        device_id = str(message.get("device_id", "")).strip()
        requested_unlock = bool(message.get("auth"))

        if not verify_token(self.config, token):
            log_ip_event(state.ip, "token_rejected", {"session_id": state.session_id})
            await self._send(websocket, "auth_result", {"ok": False, "reason": "bad_token"})
            await self._lock_cb()
            return

        if not device_id:
            await self._send(websocket, "auth_result", {"ok": False, "reason": "missing_device_id"})
            await self._lock_cb()
            return

        if not approve_device_if_allowed(self.config, device_id):
            log_ip_event(
                state.ip,
                "device_rejected",
                {"session_id": state.session_id, "device_id": device_id},
            )
            await self._send(websocket, "auth_result", {"ok": False, "reason": "unknown_device"})
            await self._lock_cb()
            return

        state.device_id = device_id
        state.authenticated = True
        log_ip_event(
            state.ip,
            "auth_accepted",
            {"session_id": state.session_id, "device_id": device_id},
        )

        if requested_unlock:
            await self._unlock_cb()
            await self._send(
                websocket,
                "auth_result",
                {
                    "ok": True,
                    "session_id": state.session_id,
                    "action": "unlock",
                },
            )
            await self._broadcast_status()
        else:
            await self._explicit_lock_cb()
            await self._send(websocket, "auth_result", {"ok": True, "session_id": state.session_id, "action": "lock"})
            await self._broadcast_status()

    async def _process_control_message(self, websocket: WebSocketServerProtocol, message: dict) -> None:
        state = self._client_states[websocket]
        if not state.authenticated:
            await self._send(websocket, "error", {"message": "Authenticate first"})
            return

        action = str(message.get("action", "")).strip().lower()
        if action == "unlock":
            await self._unlock_cb()
            await self._send(websocket, "control_result", {"ok": True, "action": "unlock", "session_id": state.session_id})
            await self._broadcast_status()
            return
        if action == "lock":
            await self._explicit_lock_cb()
            await self._send(websocket, "control_result", {"ok": True, "action": "lock", "session_id": state.session_id})
            await self._broadcast_status()
            return

        await self._send(websocket, "error", {"message": "Unsupported action"})

    async def _broadcast_status(self) -> None:
        payload = self._status_cb()
        dead_clients: list[WebSocketServerProtocol] = []
        for client in self._clients:
            try:
                await self._send(client, "status", payload)
            except websockets.ConnectionClosed:
                dead_clients.append(client)
        for client in dead_clients:
            self._clients.discard(client)
            self._client_states.pop(client, None)
        if dead_clients:
            await self._notify_clients_changed()

    async def _notify_clients_changed(self) -> None:
        if self._clients_changed_cb:
            await self._clients_changed_cb(len(self._clients))

    async def _send(self, websocket: WebSocketServerProtocol, message_type: str, payload: dict) -> None:
        await websocket.send(json.dumps({"type": message_type, **payload}))

    @staticmethod
    def _client_ip(websocket: WebSocketServerProtocol) -> str:
        remote = websocket.remote_address
        if isinstance(remote, tuple) and remote:
            return str(remote[0])
        return "unknown"
