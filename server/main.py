"""
Lock Touch Windows service entry point.

Run this file as Administrator:
    python server/main.py

It starts:
- A WebSocket server for the phone controller.
- A small HTTP server for /web/index.html.
- A system tray icon.
- A Ctrl+S emergency unlock hotkey.
- Optional Windows startup registration.
"""

from __future__ import annotations

import asyncio
import atexit
import ctypes
import logging
import os
import socket
import subprocess
import sys
import threading
import webbrowser
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import winreg

try:
    from PIL import Image, ImageDraw
    from pystray import Icon, Menu, MenuItem
except ImportError:
    Image = None
    ImageDraw = None
    Icon = None
    Menu = None
    MenuItem = None

from input_control import (
    EmergencyEscUnlock,
    current_executable_command,
    ensure_admin_or_prompt,
    lock_input,
    unlock_input,
)
from power_manager import PowerManager
from security import CONFIG_PATH, DEFAULT_TELEGRAM_BOT_LINK, SecurityConfig, generate_unique_ports, load_config, normalize_language, run_startup_panel, save_config
from telegram_bot import TelegramBotController
from websocket_server import LockTouchWebSocketServer

ROOT_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
WEB_DIR = Path(getattr(sys, "_MEIPASS", ROOT_DIR)) / "web"
LOG_DIR = ROOT_DIR / "logs"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "LockTouch"
FIREWALL_RULE_WEB_PREFIX = "LockTouch Web"
FIREWALL_RULE_WS_PREFIX = "LockTouch WebSocket"

logger = logging.getLogger("lock_touch")


def tr(language: str, zh_text: str, en_text: str) -> str:
    return zh_text if normalize_language(language) == "zh-CN" else en_text


def _can_bind(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def ensure_runtime_ports(config: SecurityConfig) -> SecurityConfig:
    web_ok = _can_bind(config.host, config.web_port)
    ws_ok = _can_bind(config.host, config.websocket_port)
    if web_ok and ws_ok:
        return config

    old_web = config.web_port
    old_ws = config.websocket_port
    config.web_port, config.websocket_port = generate_unique_ports()
    save_config(config)
    logger.warning(
        "Port conflict detected on web=%s websocket=%s; reassigned to web=%s websocket=%s",
        old_web,
        old_ws,
        config.web_port,
        config.websocket_port,
    )
    return config


class LockTouchHTTPRequestHandler(SimpleHTTPRequestHandler):
    """Static file handler that logs through the app logger for windowed EXEs."""

    def log_message(self, format: str, *args: object) -> None:
        logger.info("HTTP %s", format % args)


class LockTouchApp:
    """Coordinates Windows input control, WebSocket state, HTTP UI, and tray."""

    def __init__(self, config: SecurityConfig, local_ip: str) -> None:
        self.config = config
        self.locked = False
        self.local_ip = local_ip
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tray_icon: Icon | None = None
        self._esc_unlock = EmergencyEscUnlock(self.emergency_unlock_from_thread)
        self._http_server: ThreadingHTTPServer | None = None
        self._auto_lock_task: asyncio.Task | None = None
        self._phone_connected = False
        self._last_phone_seen = 0.0
        self._disconnect_watch_task: asyncio.Task | None = None
        self.power = PowerManager(LOG_DIR)
        atexit.register(self._restore_power_on_exit)

    async def run(self) -> None:
        """Start all services and keep the background process alive."""
        self._loop = asyncio.get_running_loop()
        self._esc_unlock.start()
        self._start_http_server()
        self._start_tray()
        self._disconnect_watch_task = asyncio.create_task(self._disconnect_timeout_watchdog())

        if self.config.lock_on_startup:
            logger.warning(
                "Startup lock is enabled; locking after %s seconds",
                self.config.startup_lock_delay_seconds,
            )
            await asyncio.sleep(self.config.startup_lock_delay_seconds)
            await self.lock()
        else:
            await self.unlock()
        self._print_startup_info()

        websocket_server = LockTouchWebSocketServer(
            self.config,
            lock_cb=self.lock,
            explicit_lock_cb=self.lock_desktop_awake,
            unlock_cb=self.unlock,
            status_cb=self.status,
            clients_changed_cb=self.on_phone_clients_changed,
        )
        telegram_bot = TelegramBotController(
            self.config,
            lock_cb=self.lock_desktop_awake,
            unlock_cb=self.unlock,
            keep_awake_cb=self.keep_awake,
            status_cb=self.status,
            startup_info_cb=self.startup_info,
        )
        await asyncio.gather(websocket_server.start(), telegram_bot.run())

    async def lock(self) -> None:
        """Lock input and update process state."""
        self.power.restore_sleep("lock")
        self.power.lock_workstation("lock")
        if lock_input():
            self.locked = True
        else:
            self.locked = True
        self._update_tray_title()

    async def lock_desktop_awake(self) -> None:
        """Lock mouse/keyboard while keeping the current desktop visible and awake."""
        if self.config.prevent_sleep_when_unlocked:
            self.power.prevent_sleep("telegram_lock_desktop_awake")
        if lock_input():
            self.locked = True
        else:
            self.locked = True
        self._update_tray_title()

    async def unlock(self) -> None:
        """Unlock input and update process state."""
        if unlock_input():
            self.locked = False
        else:
            self.locked = False
        if self.config.prevent_sleep_when_unlocked:
            self.power.prevent_sleep("unlock")
        self._update_tray_title()

    async def keep_awake(self) -> None:
        """Keep display and system active without changing lock/input state."""
        self.power.prevent_sleep("telegram_keep_awake")
        self._update_tray_title()

    async def unlock_temporarily(self) -> None:
        """Unlock now, then lock again after the configured timeout."""
        await self.unlock()
        if self._auto_lock_task and not self._auto_lock_task.done():
            self._auto_lock_task.cancel()
        self._auto_lock_task = asyncio.create_task(self._auto_lock_after_delay())

    async def _auto_lock_after_delay(self) -> None:
        try:
            await asyncio.sleep(self.config.auto_lock_seconds)
            await self.lock()
        except asyncio.CancelledError:
            return

    def emergency_unlock_from_thread(self) -> None:
        """Thread-safe callback used by the Ctrl+S hotkey watcher."""
        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self.unlock(), self._loop)
        else:
            unlock_input()
            self.locked = False
            if self.config.prevent_sleep_when_unlocked:
                self.power.prevent_sleep("emergency_unlock")

    async def on_phone_clients_changed(self, count: int) -> None:
        """Receive WebSocket phone connection count changes."""
        self._phone_connected = count > 0
        self._last_phone_seen = asyncio.get_running_loop().time()
        logger.info("Phone connection state changed: count=%s", count)
        self._update_tray_title()

    def status(self) -> dict[str, Any]:
        """Return the current lock and server state sent to web clients."""
        return {
            "locked": self.locked,
            "power_protected": self.power.protected,
            "phone_connected": self._phone_connected,
            "auto_lock_seconds": self.config.auto_lock_seconds,
            "websocket_port": self.config.websocket_port,
            "web_port": self.config.web_port,
        }

    def startup_info(self) -> dict[str, str]:
        """Return startup connection info for Telegram notifications."""
        return {
            "phone_ui": f"http://{self.local_ip}:{self.config.web_port}/",
            "websocket": f"ws://{self.local_ip}:{self.config.websocket_port}",
        }

    async def _disconnect_timeout_watchdog(self) -> None:
        """Lock, black screen, and restore sleep after the phone is gone too long."""
        while True:
            await asyncio.sleep(30)
            if self._phone_connected or self._last_phone_seen <= 0:
                continue
            elapsed = asyncio.get_running_loop().time() - self._last_phone_seen
            if elapsed < self.config.disconnect_timeout:
                continue
            logger.warning("Phone disconnect timeout reached: %.1fs", elapsed)
            self.power.restore_sleep("phone_disconnect_timeout")
            self.power.lock_workstation("phone_disconnect_timeout")
            await self.lock()
            self.power.turn_monitor_off("phone_disconnect_timeout")
            self._last_phone_seen = 0.0

    def _start_http_server(self) -> None:
        handler = partial(LockTouchHTTPRequestHandler, directory=str(WEB_DIR))
        self._http_server = ThreadingHTTPServer((self.config.host, self.config.web_port), handler)
        thread = threading.Thread(
            target=self._http_server.serve_forever,
            name="LockTouchWeb",
            daemon=True,
        )
        thread.start()
        logger.info("Web UI server started on %s:%s", self.config.host, self.config.web_port)

    def _start_tray(self) -> None:
        if not all((Image, ImageDraw, Icon, Menu, MenuItem)):
            logger.warning("System tray is disabled because Pillow or pystray is unavailable")
            return

        image = self._create_tray_image()
        menu = Menu(
            MenuItem(lambda _item: f"{tr(self.config.language, '电脑 Token', 'Computer Token')}: {self._short_token()}", self._tray_copy_token),
            MenuItem(lambda _item: tr(self.config.language, "复制电脑 Token", "Copy computer token"), self._tray_copy_token),
            MenuItem(lambda _item: tr(self.config.language, "显示完整电脑 Token", "Show full computer token"), self._tray_show_token),
            MenuItem(lambda _item: f"{tr(self.config.language, '安装 ID', 'Install ID')}: {self._short_install_id()}", self._tray_show_machine_info),
            MenuItem(lambda _item: tr(self.config.language, "显示机器信息", "Show machine info"), self._tray_show_machine_info),
            MenuItem(lambda _item: tr(self.config.language, "显示连接信息", "Show connection info"), self._tray_show_connection_info),
            MenuItem(lambda _item: tr(self.config.language, "复制连接信息", "Copy connection info"), self._tray_copy_connection_info),
            MenuItem(lambda _item: tr(self.config.language, "打开手机页面", "Open phone UI"), self._tray_open_ui),
            MenuItem(lambda _item: tr(self.config.language, "打开 Telegram Bot", "Open Telegram Bot"), self._tray_open_bot),
            MenuItem(lambda _item: tr(self.config.language, "切换到中文", "Switch to Chinese"), self._tray_set_language_zh),
            MenuItem(lambda _item: tr(self.config.language, "切换到英文", "Switch to English"), self._tray_set_language_en),
            MenuItem(lambda _item: tr(self.config.language, "立即锁定", "Lock now"), self._tray_lock),
            MenuItem(lambda _item: tr(self.config.language, "紧急解锁", "Emergency unlock"), self._tray_unlock),
            MenuItem(lambda _item: tr(self.config.language, "启用开机启动", "Enable startup"), self._tray_enable_startup),
            MenuItem(lambda _item: tr(self.config.language, "禁用开机启动", "Disable startup"), self._tray_disable_startup),
            MenuItem(lambda _item: tr(self.config.language, "退出", "Quit"), self._tray_quit),
        )
        self._tray_icon = Icon("LockTouch", image, "Lock Touch", menu)
        threading.Thread(target=self._tray_icon.run, name="LockTouchTray", daemon=True).start()

    def _update_tray_title(self) -> None:
        if self._tray_icon:
            parts = [
                tr(self.config.language, "已保护", "Protected")
                if self.power.protected
                else tr(self.config.language, "允许睡眠", "Sleeping Allowed"),
                tr(self.config.language, "手机已连接", "Phone Connected")
                if self._phone_connected
                else tr(self.config.language, "手机未连接", "Phone Disconnected"),
                tr(self.config.language, "已锁定", "Locked")
                if self.locked
                else tr(self.config.language, "已解锁", "Unlocked"),
            ]
            self._tray_icon.title = "Lock Touch - " + " | ".join(parts)

    def _tray_open_ui(self, *_args: object) -> None:
        webbrowser.open(f"http://127.0.0.1:{self.config.web_port}/")

    def _tray_open_bot(self, *_args: object) -> None:
        webbrowser.open(DEFAULT_TELEGRAM_BOT_LINK)

    def _tray_set_language_zh(self, *_args: object) -> None:
        self._set_language("zh-CN")

    def _tray_set_language_en(self, *_args: object) -> None:
        self._set_language("en-US")

    def _set_language(self, language: str) -> None:
        self.config.language = normalize_language(language)
        from security import save_config
        save_config(self.config)
        self._update_tray_title()
        if self._tray_icon:
            self._tray_icon.update_menu()

    def _tray_copy_token(self, *_args: object) -> None:
        if self._copy_text_to_clipboard(self.config.token):
            logger.info("Copied computer token to clipboard from tray menu")
        else:
            logger.warning("Failed to copy computer token to clipboard from tray menu")

    def _tray_show_token(self, *_args: object) -> None:
        try:
            ctypes.windll.user32.MessageBoxW(
                0,
                tr(self.config.language, "当前电脑 Token", "Current computer token") + f":\n\n{self.config.token}",
                "Lock Touch",
                0x00000040,
            )
        except Exception:
            logger.exception("Failed to show computer token dialog")

    def _tray_show_machine_info(self, *_args: object) -> None:
        try:
            ctypes.windll.user32.MessageBoxW(
                0,
                f"{tr(self.config.language, '安装 ID', 'Install ID')}:\n{self.config.install_id}\n\n"
                f"{tr(self.config.language, '机器 ID', 'Machine ID')}:\n{self.config.machine_id}\n\n"
                f"{tr(self.config.language, '电脑 Token', 'Computer Token')}:\n{self.config.token}",
                "Lock Touch",
                0x00000040,
            )
        except Exception:
            logger.exception("Failed to show machine info dialog")

    def _tray_show_connection_info(self, *_args: object) -> None:
        try:
            ctypes.windll.user32.MessageBoxW(
                0,
                f"{tr(self.config.language, '手机页面', 'Phone UI')}:\nhttp://{self.local_ip}:{self.config.web_port}/\n\n"
                f"WebSocket:\nws://{self.local_ip}:{self.config.websocket_port}\n\n"
                f"{tr(self.config.language, '电脑 Token', 'Computer Token')}:\n{self.config.token}",
                "Lock Touch",
                0x00000040,
            )
        except Exception:
            logger.exception("Failed to show connection info dialog")

    def _tray_copy_connection_info(self, *_args: object) -> None:
        payload = (
            f"{tr(self.config.language, '手机页面', 'Phone UI')}: http://{self.local_ip}:{self.config.web_port}/\n"
            f"WebSocket: ws://{self.local_ip}:{self.config.websocket_port}\n"
            f"{tr(self.config.language, '电脑 Token', 'Computer Token')}: {self.config.token}\n"
            f"{tr(self.config.language, '安装 ID', 'Install ID')}: {self.config.install_id}\n"
            f"Telegram Bot: {DEFAULT_TELEGRAM_BOT_LINK}"
        )
        if self._copy_text_to_clipboard(payload):
            logger.info("Copied connection info to clipboard from tray menu")
        else:
            logger.warning("Failed to copy connection info to clipboard from tray menu")

    def _tray_lock(self, *_args: object) -> None:
        if self._loop:
            asyncio.run_coroutine_threadsafe(self.lock(), self._loop)

    def _tray_unlock(self, *_args: object) -> None:
        if self._loop:
            asyncio.run_coroutine_threadsafe(self.unlock(), self._loop)

    def _tray_enable_startup(self, *_args: object) -> None:
        enable_startup()

    def _tray_disable_startup(self, *_args: object) -> None:
        disable_startup()

    def _tray_quit(self, *_args: object) -> None:
        self._esc_unlock.stop()
        if self._http_server:
            self._http_server.shutdown()
        self.power.restore_sleep("tray_quit")
        unlock_input()
        if self._tray_icon:
            self._tray_icon.stop()
        os._exit(0)

    def _create_tray_image(self):
        if Image is None or ImageDraw is None:
            raise RuntimeError("Pillow is required for tray icon creation")

        image = Image.new("RGBA", (64, 64), (8, 16, 32, 255))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((12, 26, 52, 54), radius=8, fill=(0, 170, 255, 255))
        draw.arc((20, 8, 44, 38), 180, 360, fill=(0, 220, 255, 255), width=6)
        draw.rectangle((18, 25, 46, 31), fill=(8, 16, 32, 255))
        return image

    def _short_token(self) -> str:
        token = self.config.token
        if len(token) <= 22:
            return token
        return f"{token[:10]}...{token[-8:]}"

    def _short_install_id(self) -> str:
        install_id = self.config.install_id or "unknown"
        if len(install_id) <= 12:
            return install_id
        return install_id[:12]

    @staticmethod
    def _copy_text_to_clipboard(text: str) -> bool:
        try:
            subprocess.run(
                ["cmd", "/c", "clip"],
                input=text,
                text=True,
                check=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return True
        except Exception:
            logger.exception("clip.exe copy failed")
            return False

    def _print_startup_info(self) -> None:
        print("")
        print(tr(self.config.language, "Lock Touch 正在运行。", "Lock Touch is running."))
        print(f"Phone UI: http://{self.local_ip}:{self.config.web_port}/")
        print(f"WebSocket: ws://{self.local_ip}:{self.config.websocket_port}")
        print(f"Install ID: {self.config.install_id}")
        print(f"Token: {self.config.token}")
        print(f"Config: {CONFIG_PATH}")
        print(
            tr(self.config.language, "Telegram：已启用", "Telegram: enabled")
            if self.config.telegram_bot_token
            else tr(self.config.language, "Telegram：已禁用", "Telegram: disabled")
        )
        print(tr(self.config.language, "按下电脑键盘 Ctrl+S 可紧急解锁。", "Press Ctrl+S on the PC keyboard for emergency unlock."))
        print(
            tr(self.config.language, "电源保护：解锁时启用", "Power protection: enabled when unlocked")
            if self.config.prevent_sleep_when_unlocked
            else tr(self.config.language, "电源保护：已禁用", "Power protection: disabled")
        )
        print("")
        logger.info("Phone UI: http://%s:%s", self.local_ip, self.config.web_port)

    def _restore_power_on_exit(self) -> None:
        self.power.restore_sleep("process_exit")


def setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(LOG_DIR / "lock_touch.log", encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )


def get_local_ip() -> str:
    """Best-effort LAN IP detection for the phone URL."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def enable_startup() -> None:
    """Register this app in HKCU Run for login startup."""
    command = current_executable_command()
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, RUN_VALUE_NAME, 0, winreg.REG_SZ, command)
    logger.info("Enabled startup: %s", command)


def disable_startup() -> None:
    """Remove this app from HKCU Run."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, RUN_VALUE_NAME)
        logger.info("Disabled startup")
    except FileNotFoundError:
        logger.info("Startup value was not present")


def _firewall_rule_name(prefix: str, config: SecurityConfig) -> str:
    return f"{prefix} {config.install_id}"


def _ensure_firewall_rule(rule_name: str, port: int) -> None:
    show_cmd = [
        "netsh",
        "advfirewall",
        "firewall",
        "show",
        "rule",
        f"name={rule_name}",
    ]
    result = subprocess.run(
        show_cmd,
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode == 0 and "No rules match" not in result.stdout:
        logger.info("Firewall rule already present: %s", rule_name)
        return

    add_cmd = [
        "netsh",
        "advfirewall",
        "firewall",
        "add",
        "rule",
        f"name={rule_name}",
        "dir=in",
        "action=allow",
        "protocol=TCP",
        f"localport={port}",
    ]
    subprocess.run(
        add_cmd,
        check=True,
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    logger.info("Added firewall rule: %s port=%s", rule_name, port)


def ensure_firewall_rules(config: SecurityConfig) -> None:
    try:
        _ensure_firewall_rule(_firewall_rule_name(FIREWALL_RULE_WEB_PREFIX, config), config.web_port)
        _ensure_firewall_rule(_firewall_rule_name(FIREWALL_RULE_WS_PREFIX, config), config.websocket_port)
    except Exception:
        logger.exception("Failed to ensure firewall rules")


def main() -> None:
    setup_logging()
    ensure_admin_or_prompt()
    local_ip = get_local_ip()
    config = load_config()
    if not getattr(sys, "frozen", False):
        config = run_startup_panel(config, local_ip)
        if config is None:
            logger.info("Startup panel cancelled by user")
            return
    config = ensure_runtime_ports(config)
    ensure_firewall_rules(config)
    app = LockTouchApp(config, local_ip)
    try:
        asyncio.run(app.run())
    except KeyboardInterrupt:
        app.power.restore_sleep("keyboard_interrupt")
        unlock_input()
        logger.info("Stopped by Ctrl+C")
    except Exception:
        app.power.restore_sleep("exception_exit")
        unlock_input()
        logger.exception("Stopped by unhandled exception")
        raise


if __name__ == "__main__":
    main()
