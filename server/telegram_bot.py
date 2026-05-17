"""
Telegram Bot control for Lock Touch.

Pairing flow:
- The computer stores the bot token locally.
- Any chat that sends /start can pair with the computer.
- The user sends the computer token to pair the chat.
- Paired chats can control the computer.
"""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.parse
import urllib.request
from typing import Awaitable, Callable
from urllib.error import HTTPError

from security import (
    SecurityConfig,
    approve_telegram_chat,
    is_telegram_chat_allowed,
    log_ip_event,
    normalize_language,
    register_started_telegram_chat,
    verify_token,
)

logger = logging.getLogger("lock_touch.telegram")

AsyncAction = Callable[[], Awaitable[None]]
StatusGetter = Callable[[], dict]
StartupInfoGetter = Callable[[], dict[str, str]]


class TelegramBotController:
    """Long-polling Telegram controller for pairing and computer control."""

    def __init__(
        self,
        config: SecurityConfig,
        lock_cb: AsyncAction,
        unlock_cb: AsyncAction,
        keep_awake_cb: AsyncAction,
        status_cb: StatusGetter,
        startup_info_cb: StartupInfoGetter,
    ) -> None:
        self.config = config
        self._lock_cb = lock_cb
        self._unlock_cb = unlock_cb
        self._keep_awake_cb = keep_awake_cb
        self._status_cb = status_cb
        self._startup_info_cb = startup_info_cb
        self._offset = 0
        self._base_url = f"https://api.telegram.org/bot{config.telegram_bot_token}"
        self._startup_notice_sent = False
        self._pending_token_entry: set[int] = set()

    def _t(self, zh_text: str, en_text: str) -> str:
        return zh_text if normalize_language(self.config.language) == "zh-CN" else en_text

    async def run(self) -> None:
        if not self.config.telegram_bot_token:
            logger.info("Telegram bot is disabled; telegram_bot_token is empty")
            return

        logger.info("Telegram bot controller started")
        await self._send_startup_notifications()
        while True:
            try:
                updates = await asyncio.to_thread(self._get_updates)
                for update in updates:
                    self._offset = max(self._offset, int(update["update_id"]) + 1)
                    await self._handle_update(update)
            except asyncio.CancelledError:
                logger.info("Telegram bot controller stopped")
                raise
            except Exception:
                logger.exception("Telegram polling error")
                await asyncio.sleep(3)

    async def _send_startup_notifications(self) -> None:
        if self._startup_notice_sent or not self.config.telegram_allowed_chat_ids:
            return
        info = self._startup_info_cb()
        text = (
            self._t("Lock Touch 已启动。\n\n", "Lock Touch started.\n\n")
            + f"{self._t('电脑 Token', 'Computer Token')}:\n{self.config.token}\n\n"
            + f"{self._t('手机页面', 'Phone UI')}:\n{info['phone_ui']}\n\n"
            + f"WebSocket:\n{info['websocket']}"
        )
        for chat_id in self.config.telegram_allowed_chat_ids:
            try:
                await self._send_message(chat_id, text, reply_markup=self._control_keyboard())
            except Exception:
                logger.exception("Failed to send startup notification to chat %s", chat_id)
        self._startup_notice_sent = True

    def _get_updates(self) -> list[dict]:
        params = urllib.parse.urlencode(
            {
                "timeout": 5,
                "offset": self._offset,
                "allowed_updates": json.dumps(["message", "callback_query"]),
            }
        )
        with urllib.request.urlopen(f"{self._base_url}/getUpdates?{params}", timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if not payload.get("ok"):
            raise RuntimeError(f"Telegram getUpdates failed: {payload}")
        return list(payload.get("result", []))

    async def _handle_update(self, update: dict) -> None:
        if "callback_query" in update:
            await self._handle_callback_query(update["callback_query"])
            return

        message = update.get("message") or {}
        chat = message.get("chat") or {}
        chat_id = int(chat.get("id", 0))
        text = str(message.get("text", "")).strip()
        username = chat.get("username") or chat.get("first_name") or "unknown"

        if not chat_id or not text:
            return

        if chat_id in self._pending_token_entry:
            await self._handle_token_entry(chat_id, text, username)
            return

        command, _, arg = text.partition(" ")
        command = command.split("@", 1)[0].lower()
        arg = arg.strip()
        log_ip_event("telegram", "message", {"chat_id": chat_id, "user": username, "command": command})

        if command in ("/start", "/help"):
            register_started_telegram_chat(self.config, chat_id)
            await self._handle_start(chat_id)
            return
        if command == "/status":
            await self._handle_status(chat_id)
            return
        if command == "/pair":
            await self._handle_pair_command(chat_id, arg)
            return
        if command in ("/unlock", "/lock", "/awake"):
            await self._handle_control_command(chat_id, command)
            return

    async def _handle_start(self, chat_id: int) -> None:
        if not is_telegram_chat_allowed(self.config, chat_id):
            await self._send_message(
                chat_id,
                self._t(
                    "当前聊天尚未配对。\n\n点击“输入电脑Token”，再发送电脑上显示的 Token。",
                    "This chat is not paired.\n\nPress Enter PC Token, then send the computer token shown on the PC.",
                ),
                reply_markup=self._pairing_keyboard(),
            )
            return

        await self._send_message(
            chat_id,
            self._t(
                "Lock Touch 已就绪。\n\n命令：\n/unlock - 解锁电脑\n/awake - 仅保持亮屏\n/lock - 锁定输入并保持亮屏\n/status - 查看状态",
                "Lock Touch is ready.\n\nCommands:\n/unlock - unlock computer\n/awake - keep display on only\n/lock - lock input and keep display on\n/status - show status",
            ),
            reply_markup=self._control_keyboard(),
        )

    async def _handle_status(self, chat_id: int) -> None:
        if not is_telegram_chat_allowed(self.config, chat_id):
            await self._send_message(
                chat_id,
                self._t(
                    "当前聊天尚未配对。点击“输入电脑Token”，再发送电脑上的 Token。",
                    "This chat is not paired.\nPress Enter PC Token and send the computer token from the PC.",
                ),
                reply_markup=self._pairing_keyboard(),
            )
            return
        await self._send_status(chat_id)

    async def _handle_pair_command(self, chat_id: int, token: str) -> None:
        token = token.strip()
        if not token:
            self._pending_token_entry.add(chat_id)
            await self._send_message(
                chat_id,
                self._t("请发送电脑上显示的 Token。", "Send the computer token shown on the PC."),
                reply_markup=self._pairing_keyboard(),
            )
            return
        await self._try_pair_chat(chat_id, token)

    async def _handle_token_entry(self, chat_id: int, text: str, username: str) -> None:
        self._pending_token_entry.discard(chat_id)
        log_ip_event("telegram", "token_entry", {"chat_id": chat_id, "user": username})
        await self._try_pair_chat(chat_id, text.strip())

    async def _try_pair_chat(self, chat_id: int, token: str) -> None:
        if not verify_token(self.config, token):
            log_ip_event("telegram", "bad_token", {"chat_id": chat_id, "command": "pair"})
            await self._send_message(
                chat_id,
                self._t(
                    "配对失败：电脑 Token 不正确。点击“输入电脑Token”后重试。",
                    "Rejected: bad computer token. Press Enter PC Token and try again.",
                ),
                reply_markup=self._pairing_keyboard(),
            )
            return

        approve_telegram_chat(self.config, chat_id)
        await self._send_message(
            chat_id,
            self._t(
                "配对成功，现在可以控制这台电脑。",
                "Paired successfully. You can now control this computer.",
            ),
            reply_markup=self._control_keyboard(),
        )
        await self._send_status(chat_id)

    async def _handle_control_command(self, chat_id: int, command: str) -> None:
        if not is_telegram_chat_allowed(self.config, chat_id):
            await self._send_message(
                chat_id,
                self._t(
                    "当前聊天尚未配对。点击“输入电脑Token”，再发送电脑上的 Token。",
                    "This chat is not paired.\nPress Enter PC Token and send the computer token from the PC.",
                ),
                reply_markup=self._pairing_keyboard(),
            )
            return

        if command == "/unlock":
            await self._unlock_cb()
            await self._send_message(chat_id, self._t("已解锁。", "Unlocked."), reply_markup=self._control_keyboard())
            return
        if command == "/awake":
            await self._keep_awake_cb()
            await self._send_message(
                chat_id,
                self._t("已开启保持亮屏。系统睡眠会被阻止，屏幕保持点亮。", "Keep-awake enabled. Sleep is blocked and display will stay active."),
                reply_markup=self._control_keyboard(),
            )
            return

        await self._lock_cb()
        await self._send_message(
            chat_id,
            self._t("输入已锁定。屏幕会保持点亮，桌面继续可见。", "Input locked. Display will stay on and desktop remains visible."),
            reply_markup=self._control_keyboard(),
        )

    async def _handle_callback_query(self, callback_query: dict) -> None:
        callback_id = str(callback_query.get("id", ""))
        data = str(callback_query.get("data", ""))
        message = callback_query.get("message") or {}
        chat = message.get("chat") or {}
        chat_id = int(chat.get("id", 0))
        username = chat.get("username") or chat.get("first_name") or "unknown"

        if not chat_id:
            return

        log_ip_event("telegram", "button", {"chat_id": chat_id, "user": username, "action": data})

        if data == "enter_token":
            self._pending_token_entry.add(chat_id)
            await self._answer_callback(callback_id, self._t("请发送电脑 Token", "Send computer token"))
            await self._send_message(
                chat_id,
                self._t("请发送电脑上显示的 Token。", "Please send the computer token shown on the PC."),
                reply_markup=self._pairing_keyboard(),
            )
            return

        if not is_telegram_chat_allowed(self.config, chat_id):
            await self._answer_callback(callback_id, self._t("尚未配对", "Not paired"))
            await self._send_message(
                chat_id,
                self._t(
                    "当前聊天尚未配对。点击“输入电脑Token”，再发送电脑上的 Token。",
                    "This chat is not paired.\nPress Enter PC Token and send the computer token from the PC.",
                ),
                reply_markup=self._pairing_keyboard(),
            )
            return

        if data == "unlock":
            await self._unlock_cb()
            await self._answer_callback(callback_id, self._t("已解锁", "Unlocked"))
            await self._send_message(chat_id, self._t("已解锁。", "Unlocked."), reply_markup=self._control_keyboard())
            return
        if data == "awake":
            await self._keep_awake_cb()
            await self._answer_callback(callback_id, self._t("已开启亮屏保持", "Keep-awake enabled"))
            await self._send_message(
                chat_id,
                self._t("已开启保持亮屏。系统睡眠会被阻止，屏幕保持点亮。", "Keep-awake enabled. Sleep is blocked and display will stay active."),
                reply_markup=self._control_keyboard(),
            )
            return
        if data == "lock":
            await self._lock_cb()
            await self._answer_callback(callback_id, self._t("已锁定输入", "Input locked"))
            await self._send_message(
                chat_id,
                self._t("输入已锁定。屏幕会保持点亮，桌面继续可见。", "Input locked. Display will stay on and desktop remains visible."),
                reply_markup=self._control_keyboard(),
            )
            return
        if data == "status":
            await self._answer_callback(callback_id, self._t("状态已刷新", "Status refreshed"))
            await self._send_status(chat_id)
            return

        await self._answer_callback(callback_id, self._t("未知操作", "Unknown action"))

    async def _send_status(self, chat_id: int) -> None:
        status = self._status_cb()
        await self._send_message(
            chat_id,
            f"{self._t('状态', 'Status')}: {self._t('已锁定', 'locked') if status.get('locked') else self._t('已解锁', 'unlocked')}\n"
            f"{self._t('电源', 'Power')}: {self._t('已保护', 'Protected') if status.get('power_protected') else self._t('允许睡眠', 'Sleeping Allowed')}\n"
            f"{self._t('手机', 'Phone')}: {self._t('已连接', 'Connected') if status.get('phone_connected') else self._t('未连接', 'Disconnected')}",
            reply_markup=self._control_keyboard(),
        )

    async def _send_message(self, chat_id: int, text: str, reply_markup: dict | None = None) -> None:
        await asyncio.to_thread(self._send_message_sync, chat_id, text, reply_markup)

    async def _answer_callback(self, callback_id: str, text: str) -> None:
        if not callback_id:
            return
        try:
            await asyncio.to_thread(self._answer_callback_sync, callback_id, text)
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            logger.warning("Telegram callback answer failed: HTTP %s %s", exc.code, body)
        except Exception:
            logger.exception("Telegram callback answer failed")

    def _pairing_keyboard(self) -> dict:
        return {
            "inline_keyboard": [
                [{"text": self._t("输入电脑Token", "Enter PC Token"), "callback_data": "enter_token"}],
            ]
        }

    def _control_keyboard(self) -> dict:
        return {
            "inline_keyboard": [
                [{"text": self._t("解锁电脑", "Unlock PC"), "callback_data": "unlock"}],
                [{"text": self._t("保持亮屏", "Keep Awake"), "callback_data": "awake"}],
                [{"text": self._t("锁定并保持亮屏", "Lock and Keep Awake"), "callback_data": "lock"}],
                [{"text": self._t("查看状态", "Show Status"), "callback_data": "status"}],
            ]
        }

    def _send_message_sync(self, chat_id: int, text: str, reply_markup: dict | None = None) -> None:
        payload = {"chat_id": chat_id, "text": text}
        if reply_markup:
            payload["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
        data = urllib.parse.urlencode(payload).encode("utf-8")
        request = urllib.request.Request(f"{self._base_url}/sendMessage", data=data, method="POST")
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if not payload.get("ok"):
            raise RuntimeError(f"Telegram sendMessage failed: {payload}")

    def _answer_callback_sync(self, callback_id: str, text: str) -> None:
        data = urllib.parse.urlencode({"callback_query_id": callback_id, "text": text}).encode("utf-8")
        request = urllib.request.Request(f"{self._base_url}/answerCallbackQuery", data=data, method="POST")
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if not payload.get("ok"):
            raise RuntimeError(f"Telegram answerCallbackQuery failed: {payload}")
