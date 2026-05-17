"""
Security helpers for Lock Touch.

The WebSocket protocol requires:
- A shared token.
- A random session id issued by the server.
- Device approval so unknown clients cannot operate the lock.
- IP logging for connection audits.
"""

from __future__ import annotations

import json
import hashlib
import logging
import os
import secrets
import socket
import sys
import uuid
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import tkinter as tk
    from tkinter import font as tkfont
except ImportError:
    tk = None
    tkfont = None

logger = logging.getLogger("lock_touch.security")

ROOT_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", ROOT_DIR))
DATA_DIR = ROOT_DIR / "data"
CONFIG_PATH = DATA_DIR / "config.json"
AUDIT_LOG_PATH = DATA_DIR / "ip_access.log"
DEFAULT_TELEGRAM_BOT_TOKEN = "8622638258:AAGI8qK2QIJZgS5jFD6aprjBtIKTpQCdEGU"
DEFAULT_TELEGRAM_BOT_LINK = "https://t.me/Unlock_touch_bot"
APP_ICON_PATH = RESOURCE_DIR / "assets" / "locktouch.ico"


@dataclass
class SecurityConfig:
    token: str
    machine_id: str = ""
    install_id: str = ""
    language: str = "zh-CN"
    port_config_version: int = 0
    allowed_devices: list[str] = field(default_factory=list)
    auto_lock_seconds: int = 30
    lock_on_startup: bool = False
    startup_lock_delay_seconds: int = 10
    host: str = "0.0.0.0"
    websocket_port: int = 8765
    web_port: int = 8080
    auto_approve_first_device: bool = True
    telegram_bot_token: str = ""
    telegram_allowed_chat_ids: list[int] = field(default_factory=list)
    telegram_started_chat_ids: list[int] = field(default_factory=list)
    prevent_sleep_when_unlocked: bool = True
    lock_when_phone_disconnect: bool = True
    disconnect_timeout: int = 300


def generate_token() -> str:
    return secrets.token_urlsafe(32)


def generate_install_id() -> str:
    return secrets.token_hex(8)


def normalize_language(value: str | None) -> str:
    if value and str(value).lower().startswith("en"):
        return "en-US"
    return "zh-CN"


def _is_port_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def generate_unique_ports() -> tuple[int, int]:
    for _ in range(200):
        web_port = secrets.randbelow(20000) + 20000
        websocket_port = web_port + 1
        if websocket_port > 65000:
            continue
        if not _is_port_available(web_port):
            continue
        if not _is_port_available(websocket_port):
            continue
        return web_port, websocket_port
    raise RuntimeError("Unable to find available unique ports for Lock Touch")


def get_machine_id() -> str:
    raw = "|".join(
        [
            socket.gethostname(),
            os.environ.get("COMPUTERNAME", ""),
            hex(uuid.getnode()),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()


def create_session_id() -> str:
    return secrets.token_urlsafe(24)


def load_config() -> SecurityConfig:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    current_machine_id = get_machine_id()

    if not CONFIG_PATH.exists():
        config = SecurityConfig(
            token=generate_token(),
            machine_id=current_machine_id,
            install_id=generate_install_id(),
            language="zh-CN",
            port_config_version=1,
            telegram_bot_token=DEFAULT_TELEGRAM_BOT_TOKEN,
        )
        config.web_port, config.websocket_port = generate_unique_ports()
        save_config(config)
        logger.warning("Created new config with token at %s", CONFIG_PATH)
        return config

    data = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
    started_chat_ids_raw = data.get("telegram_started_chat_ids", data.get("telegram_marketing_chat_ids", []))
    config = SecurityConfig(
        token=data["token"],
        machine_id=str(data.get("machine_id", "")).strip(),
        install_id=str(data.get("install_id", "")).strip(),
        language=normalize_language(data.get("language")),
        port_config_version=int(data.get("port_config_version", 0)),
        allowed_devices=list(data.get("allowed_devices", [])),
        auto_lock_seconds=int(data.get("auto_lock_seconds", 30)),
        lock_on_startup=bool(data.get("lock_on_startup", False)),
        startup_lock_delay_seconds=int(data.get("startup_lock_delay_seconds", 10)),
        host=str(data.get("host", "0.0.0.0")),
        websocket_port=int(data.get("websocket_port", 8765)),
        web_port=int(data.get("web_port", 8080)),
        auto_approve_first_device=bool(data.get("auto_approve_first_device", True)),
        telegram_bot_token=str(data.get("telegram_bot_token", "")).strip(),
        telegram_allowed_chat_ids=[int(chat_id) for chat_id in data.get("telegram_allowed_chat_ids", [])],
        telegram_started_chat_ids=[int(chat_id) for chat_id in started_chat_ids_raw],
        prevent_sleep_when_unlocked=bool(data.get("prevent_sleep_when_unlocked", True)),
        lock_when_phone_disconnect=bool(data.get("lock_when_phone_disconnect", True)),
        disconnect_timeout=int(data.get("disconnect_timeout", 300)),
    )
    changed = False

    if not config.machine_id:
        config.machine_id = current_machine_id
        changed = True

    if not config.install_id:
        config.install_id = generate_install_id()
        changed = True

    if config.port_config_version <= 0:
        if config.web_port == 8080 and config.websocket_port == 8765:
            config.web_port, config.websocket_port = generate_unique_ports()
            logger.info(
                "Migrated legacy default ports to unique ports: web=%s websocket=%s",
                config.web_port,
                config.websocket_port,
            )
        config.port_config_version = 1
        changed = True

    if config.machine_id != current_machine_id:
        logger.warning("Detected config copied from another computer; regenerating machine-bound token")
        config.machine_id = current_machine_id
        config.install_id = generate_install_id()
        config.token = generate_token()
        config.web_port, config.websocket_port = generate_unique_ports()
        config.port_config_version = 1
        config.allowed_devices = []
        config.telegram_allowed_chat_ids = []
        config.telegram_started_chat_ids = []
        changed = True

    if not config.telegram_bot_token:
        config.telegram_bot_token = DEFAULT_TELEGRAM_BOT_TOKEN
        changed = True
        logger.info("Applied built-in Telegram bot token")

    if "telegram_started_chat_ids" not in data and "telegram_marketing_chat_ids" in data:
        changed = True

    if changed:
        save_config(config)
    return config


def save_config(config: SecurityConfig) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "token": config.token,
        "machine_id": config.machine_id,
        "install_id": config.install_id,
        "language": normalize_language(config.language),
        "port_config_version": config.port_config_version,
        "allowed_devices": config.allowed_devices,
        "auto_lock_seconds": config.auto_lock_seconds,
        "lock_on_startup": config.lock_on_startup,
        "startup_lock_delay_seconds": config.startup_lock_delay_seconds,
        "host": config.host,
        "websocket_port": config.websocket_port,
        "web_port": config.web_port,
        "auto_approve_first_device": config.auto_approve_first_device,
        "telegram_bot_token": config.telegram_bot_token,
        "telegram_allowed_chat_ids": config.telegram_allowed_chat_ids,
        "telegram_started_chat_ids": config.telegram_started_chat_ids,
        "prevent_sleep_when_unlocked": config.prevent_sleep_when_unlocked,
        "lock_when_phone_disconnect": config.lock_when_phone_disconnect,
        "disconnect_timeout": config.disconnect_timeout,
    }
    CONFIG_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def run_startup_panel(config: SecurityConfig, local_ip: str) -> SecurityConfig | None:
    """Show a small launcher window and return updated config, or None to cancel."""
    if tk is not None:
        updated = _run_startup_panel_gui(config, local_ip)
        if updated is not None:
            save_config(updated)
            logger.info("Saved startup settings to %s", CONFIG_PATH)
        return updated

    if sys.stdin and sys.stdin.isatty():
        print("")
        print("Lock Touch startup")
        print(f"LockTouchToken: {config.token}")
        print(f"Install ID: {config.install_id}")
        print(f"Phone UI: http://{local_ip}:{config.web_port}/")
        print(f"WebSocket: ws://{local_ip}:{config.websocket_port}")
        print("Telegram Bot: built-in and ready")
        save_config(config)
        return config

    logger.warning("No GUI available; using existing config from %s", CONFIG_PATH)
    return config


def _run_startup_panel_gui(config: SecurityConfig, local_ip: str) -> SecurityConfig | None:
    result: dict[str, SecurityConfig | None] = {"config": None}
    saved_state = {"saved": False}
    is_zh = normalize_language(config.language) == "zh-CN"
    text = {
        "copied": "已复制到剪贴板。" if is_zh else "Copied to clipboard.",
        "opened": "已打开链接。" if is_zh else "Opened link.",
        "saved": "设置已保存。确认信息后启动后台服务。" if is_zh else "Settings saved. Start the background service when ready.",
        "window_title": "Lock Touch",
        "subtitle": "内置 Telegram Bot 已就绪。确认本机信息后，再启动后台服务。"
        if is_zh
        else "Built-in Telegram Bot is ready. Review this computer's info, then start the background service.",
        "connection_info": "连接信息" if is_zh else "Connection Info",
        "pc_token": "电脑 Token" if is_zh else "PC Token",
        "install_id": "安装 ID" if is_zh else "Install ID",
        "phone_ui": "手机页面" if is_zh else "Phone UI",
        "telegram_control": "Telegram 控制" if is_zh else "Telegram Control",
        "telegram_desc": "用户打开 Bot 后，点击“输入电脑Token”，再发送这里显示的电脑 Token 即可完成配对。"
        if is_zh
        else "Users can open the bot, press Enter PC Token, and send the PC Token shown here to pair with this computer.",
        "telegram_ready": "Telegram Bot 已就绪" if is_zh else "Telegram Bot Ready",
        "bot_subtitle": "可以直接打开 Bot，或复制链接发送给用户。"
        if is_zh
        else "Open the bot directly or copy the link to share it.",
        "bot_link": "Bot 链接" if is_zh else "Bot Link",
        "open_bot": "打开 Bot" if is_zh else "Open Bot",
        "copy_link": "复制链接" if is_zh else "Copy Link",
        "config_file": "配置文件" if is_zh else "Config file",
        "status_waiting": "状态：等待确认。" if is_zh else "Status: waiting for confirmation.",
        "copy": "复制" if is_zh else "Copy",
        "save": "保存" if is_zh else "Save",
        "start_background": "启动后台" if is_zh else "Start Background",
        "exit": "退出" if is_zh else "Exit",
    }

    def copy_text(value: str) -> None:
        root.clipboard_clear()
        root.clipboard_append(value)
        root.update()
        status_var.set(text["copied"])

    def open_link(url: str) -> None:
        webbrowser.open(url)
        status_var.set(text["opened"])

    def confirm_settings() -> None:
        config.telegram_bot_token = DEFAULT_TELEGRAM_BOT_TOKEN
        save_config(config)
        saved_state["saved"] = True
        status_var.set(text["saved"])

    def start_background() -> None:
        config.telegram_bot_token = DEFAULT_TELEGRAM_BOT_TOKEN
        if not saved_state["saved"]:
            save_config(config)
            saved_state["saved"] = True
        result["config"] = config
        root.destroy()

    def cancel() -> None:
        result["config"] = None
        root.destroy()

    def readonly_row(parent: tk.Widget, label_text: str, value: str) -> None:
        row = tk.Frame(parent, bg="#111c2d")
        row.pack(fill="x", pady=(0, 10))

        tk.Label(
            row,
            text=label_text,
            width=12,
            anchor="w",
            bg="#111c2d",
            fg="#8fb3d9",
            font=("Segoe UI", 10, "bold"),
        ).pack(side="left", padx=(0, 12))

        entry = tk.Entry(
            row,
            font=("Consolas", 10),
            bg="#091321",
            fg="#eaf7ff",
            disabledbackground="#091321",
            disabledforeground="#eaf7ff",
            insertbackground="#eaf7ff",
            relief="flat",
            bd=0,
        )
        entry.insert(0, value)
        entry.configure(state="disabled")
        entry.pack(side="left", fill="x", expand=True, ipady=10, padx=(0, 10))

        tk.Button(
            row,
            text=text["copy"],
            command=lambda: copy_text(value),
            bg="#1d3550",
            activebackground="#28517a",
            activeforeground="#ecf7ff",
            fg="#ecf7ff",
            relief="flat",
            bd=0,
            font=("Segoe UI", 9, "bold"),
            padx=16,
            pady=8,
            cursor="hand2",
        ).pack(side="right")

    try:
        root = tk.Tk()
        root.title(text["window_title"])
        root.geometry("720x620")
        root.resizable(False, False)
        root.attributes("-topmost", True)
        root.configure(bg="#06101b")
        if APP_ICON_PATH.exists():
            try:
                root.iconbitmap(default=str(APP_ICON_PATH))
            except Exception:
                logger.debug("Unable to apply window icon", exc_info=True)

        shell = tk.Frame(root, bg="#06101b")
        shell.pack(fill="both", expand=True)

        outer = tk.Frame(shell, bg="#06101b", padx=18, pady=18)
        outer.pack(fill="both", expand=True)

        tk.Frame(outer, bg="#0f7aa8", height=2).pack(fill="x")
        tk.Frame(outer, bg="#14d7ff", height=5).pack(fill="x")
        tk.Frame(outer, bg="#0f7aa8", height=2).pack(fill="x")

        body = tk.Frame(outer, bg="#06101b")
        body.pack(fill="both", expand=True)

        canvas = tk.Canvas(body, bg="#06101b", highlightthickness=0, bd=0)
        scrollbar = tk.Scrollbar(body, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        frame = tk.Frame(canvas, bg="#0b1626", padx=22, pady=22)
        canvas_window = canvas.create_window((0, 0), window=frame, anchor="nw")

        def _sync_scrollregion(_event=None) -> None:
            canvas.configure(scrollregion=canvas.bbox("all"))

        def _resize_inner(event) -> None:
            canvas.itemconfigure(canvas_window, width=event.width)

        def _mousewheel(event) -> None:
            if event.delta:
                canvas.yview_scroll(int(-event.delta / 120), "units")

        frame.bind("<Configure>", _sync_scrollregion)
        canvas.bind("<Configure>", _resize_inner)
        canvas.bind_all("<MouseWheel>", _mousewheel)

        hero_card = tk.Frame(frame, bg="#0d1d32", highlightbackground="#1d4765", highlightthickness=1, padx=18, pady=18)
        hero_card.pack(fill="x")

        hero = tk.Frame(hero_card, bg="#0d1d32")
        hero.pack(fill="x")

        tk.Label(
            hero,
            text="SECURE DESKTOP RELAY",
            anchor="w",
            bg="#0d1d32",
            fg="#46ddff",
            font=("Segoe UI", 9, "bold"),
        ).pack(fill="x")

        title_row = tk.Frame(hero, bg="#0d1d32")
        title_row.pack(fill="x", pady=(6, 0))

        tk.Label(
            title_row,
            text=text["window_title"],
            anchor="w",
            bg="#0d1d32",
            fg="#f4fbff",
            font=("Segoe UI", 24, "bold"),
        ).pack(side="left")

        tk.Label(
            title_row,
            text="BOT READY",
            bg="#123a4e",
            fg="#7be9ff",
            font=("Segoe UI", 9, "bold"),
            padx=12,
            pady=6,
        ).pack(side="left", padx=(14, 0), pady=(4, 0))

        tk.Label(
            hero,
            text=text["subtitle"],
            justify="left",
            anchor="w",
            bg="#0d1d32",
            fg="#9cb5cd",
            font=("Segoe UI", 10),
            wraplength=620,
        ).pack(fill="x", pady=(10, 0))

        info_panel = tk.Frame(frame, bg="#111c2d", padx=16, pady=16)
        info_panel.pack(fill="x", pady=(16, 0))

        tk.Label(
            info_panel,
            text=text["connection_info"],
            anchor="w",
            bg="#111c2d",
            fg="#dff8ff",
            font=("Segoe UI", 11, "bold"),
        ).pack(fill="x", pady=(0, 12))

        readonly_row(info_panel, text["pc_token"], config.token)
        readonly_row(info_panel, text["install_id"], config.install_id)
        readonly_row(info_panel, text["phone_ui"], f"http://{local_ip}:{config.web_port}/")
        readonly_row(info_panel, "WebSocket", f"ws://{local_ip}:{config.websocket_port}")

        token_panel = tk.Frame(frame, bg="#111c2d", padx=16, pady=16)
        token_panel.pack(fill="x", pady=(16, 0))

        tk.Label(
            token_panel,
            text=text["telegram_control"],
            anchor="w",
            bg="#111c2d",
            fg="#dff8ff",
            font=("Segoe UI", 11, "bold"),
        ).pack(fill="x", pady=(0, 12))

        tk.Label(
            token_panel,
            text=text["telegram_desc"],
            justify="left",
            anchor="w",
            bg="#111c2d",
            fg="#b8d6ee",
            font=("Segoe UI", 10),
            wraplength=620,
        ).pack(fill="x")

        tk.Label(
            token_panel,
            text=text["telegram_ready"],
            anchor="w",
            bg="#0e2b46",
            fg="#6fe7ff",
            font=("Segoe UI", 9, "bold"),
            padx=12,
            pady=6,
        ).pack(anchor="w", pady=(14, 0))

        link_card = tk.Frame(token_panel, bg="#0b1626", highlightbackground="#17314c", highlightthickness=1, padx=14, pady=14)
        link_card.pack(fill="x", pady=(12, 0))

        card_header = tk.Frame(link_card, bg="#0b1626")
        card_header.pack(fill="x")

        icon_canvas = tk.Canvas(card_header, width=42, height=42, bg="#0b1626", highlightthickness=0, bd=0)
        icon_canvas.pack(side="left")
        icon_canvas.create_oval(2, 2, 40, 40, fill="#14d7ff", outline="")
        icon_canvas.create_polygon(13, 21, 31, 13, 26, 30, 20, 24, fill="#052033", outline="")

        card_text = tk.Frame(card_header, bg="#0b1626")
        card_text.pack(side="left", fill="x", expand=True, padx=(12, 0))

        tk.Label(
            card_text,
            text="Unlock Touch Bot",
            anchor="w",
            bg="#0b1626",
            fg="#f3fbff",
            font=("Segoe UI", 12, "bold"),
        ).pack(fill="x")

        tk.Label(
            card_text,
            text=text["bot_subtitle"],
            anchor="w",
            bg="#0b1626",
            fg="#86a8c6",
            font=("Segoe UI", 9),
        ).pack(fill="x", pady=(3, 0))

        link_row = tk.Frame(link_card, bg="#0b1626")
        link_row.pack(fill="x", pady=(14, 0))

        tk.Label(
            link_row,
            text=text["bot_link"],
            width=12,
            anchor="w",
            bg="#0b1626",
            fg="#8fb3d9",
            font=("Segoe UI", 10, "bold"),
        ).pack(side="left", padx=(0, 12))

        link_font = ("Consolas", 10, "underline") if tkfont is not None else ("Consolas", 10)
        link_value = tk.Label(
            link_row,
            text=DEFAULT_TELEGRAM_BOT_LINK,
            anchor="w",
            bg="#091321",
            fg="#42dcff",
            font=link_font,
            cursor="hand2",
            padx=10,
            pady=10,
        )
        link_value.pack(side="left", fill="x", expand=True, padx=(0, 10))
        link_value.bind("<Button-1>", lambda _event: open_link(DEFAULT_TELEGRAM_BOT_LINK))

        actions_row = tk.Frame(link_card, bg="#0b1626")
        actions_row.pack(fill="x", pady=(12, 0))

        tk.Button(
            actions_row,
            text=text["open_bot"],
            command=lambda: open_link(DEFAULT_TELEGRAM_BOT_LINK),
            bg="#14d7ff",
            activebackground="#4de7ff",
            activeforeground="#00131d",
            fg="#00131d",
            relief="flat",
            bd=0,
            font=("Segoe UI", 10, "bold"),
            padx=18,
            pady=10,
            cursor="hand2",
        ).pack(side="left")

        tk.Button(
            actions_row,
            text=text["copy_link"],
            command=lambda: copy_text(DEFAULT_TELEGRAM_BOT_LINK),
            bg="#1f314a",
            activebackground="#2d4c75",
            activeforeground="#ecf7ff",
            fg="#ecf7ff",
            relief="flat",
            bd=0,
            font=("Segoe UI", 10, "bold"),
            padx=18,
            pady=10,
            cursor="hand2",
        ).pack(side="left", padx=(10, 0))

        tk.Label(
            token_panel,
            text=f"{text['config_file']}: {CONFIG_PATH}",
            justify="left",
            anchor="w",
            bg="#111c2d",
            fg="#7088a4",
            font=("Segoe UI", 9),
        ).pack(fill="x", pady=(12, 0))

        footer = tk.Frame(frame, bg="#0b1626")
        footer.pack(fill="x", pady=(18, 0))

        status_var = tk.StringVar(value=text["status_waiting"])
        status_bar = tk.Frame(footer, bg="#0f2138", highlightbackground="#1c3c59", highlightthickness=1, padx=14, pady=10)
        status_bar.pack(fill="x")

        tk.Label(
            status_bar,
            textvariable=status_var,
            justify="left",
            anchor="w",
            bg="#0f2138",
            fg="#9ec7df",
            font=("Segoe UI", 9),
        ).pack(fill="x")

        buttons = tk.Frame(footer, bg="#0b1626")
        buttons.pack(fill="x", pady=(16, 0))

        tk.Button(
            buttons,
            text=text["save"],
            command=confirm_settings,
            bg="#213750",
            activebackground="#2f4f76",
            activeforeground="#ecf7ff",
            fg="#ecf7ff",
            relief="flat",
            bd=0,
            font=("Segoe UI", 10, "bold"),
            padx=20,
            pady=11,
            cursor="hand2",
        ).pack(side="left")

        tk.Button(
            buttons,
            text=text["start_background"],
            command=start_background,
            bg="#14d7ff",
            activebackground="#52e9ff",
            activeforeground="#00131d",
            fg="#00131d",
            relief="flat",
            bd=0,
            font=("Segoe UI", 10, "bold"),
            padx=22,
            pady=11,
            cursor="hand2",
        ).pack(side="left", padx=(10, 0))

        tk.Button(
            buttons,
            text=text["exit"],
            command=cancel,
            bg="#18263a",
            activebackground="#24374f",
            activeforeground="#ecf7ff",
            fg="#ecf7ff",
            relief="flat",
            bd=0,
            font=("Segoe UI", 10),
            padx=18,
            pady=11,
            cursor="hand2",
        ).pack(side="right")

        root.protocol("WM_DELETE_WINDOW", cancel)
        root.bind("<Return>", lambda _event: confirm_settings())
        root.mainloop()
        return result["config"]
    except Exception:
        logger.exception("Failed to open startup panel")
        return config


def is_device_allowed(config: SecurityConfig, device_id: str) -> bool:
    return device_id in config.allowed_devices


def approve_device_if_allowed(config: SecurityConfig, device_id: str) -> bool:
    if is_device_allowed(config, device_id):
        return True
    if config.auto_approve_first_device and not config.allowed_devices:
        config.allowed_devices.append(device_id)
        save_config(config)
        logger.warning("Auto-approved first device id: %s", device_id)
        return True
    return False


def verify_token(config: SecurityConfig, token: str | None) -> bool:
    if not token:
        return False
    return secrets.compare_digest(config.token, token)


def is_telegram_chat_allowed(config: SecurityConfig, chat_id: int) -> bool:
    return chat_id in config.telegram_allowed_chat_ids


def approve_telegram_chat(config: SecurityConfig, chat_id: int) -> None:
    if chat_id not in config.telegram_allowed_chat_ids:
        config.telegram_allowed_chat_ids.append(chat_id)
        save_config(config)
        logger.warning("Approved Telegram chat id: %s", chat_id)


def register_started_telegram_chat(config: SecurityConfig, chat_id: int) -> None:
    if chat_id not in config.telegram_started_chat_ids:
        config.telegram_started_chat_ids.append(chat_id)
        save_config(config)
        logger.info("Registered Telegram /start chat id: %s", chat_id)


def log_ip_event(ip: str, event: str, details: dict[str, Any] | None = None) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    entry = {
        "time": datetime.now(timezone.utc).isoformat(),
        "ip": ip,
        "event": event,
        "details": details or {},
    }
    AUDIT_LOG_PATH.open("a", encoding="utf-8").write(json.dumps(entry) + "\n")
    logger.info("IP event %s from %s %s", event, ip, details or {})
