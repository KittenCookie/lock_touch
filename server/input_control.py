"""
Windows keyboard and mouse input control.

This module uses low-level Windows keyboard/mouse hooks to block physical input
while keeping Ctrl+S available as an emergency unlock chord.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
from ctypes import wintypes
from typing import Callable

logger = logging.getLogger("lock_touch.input")

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
WM_KEYUP = 0x0101
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
VK_CONTROL = 0x11
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_S = 0x53

HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG)),
    ]


user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = ctypes.c_long
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = wintypes.SHORT
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.restype = wintypes.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = wintypes.LPARAM


class HookInputBlocker:
    """Blocks mouse/keyboard input with low-level hooks and catches Ctrl+S."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._unlock_requested = threading.Event()
        self._blocked = False
        self._ctrl_down = False
        self._keyboard_hook: wintypes.HHOOK | None = None
        self._mouse_hook: wintypes.HHOOK | None = None
        self._emergency_unlock: Callable[[], None] | None = None
        self._keyboard_proc = HOOKPROC(self._keyboard_callback)
        self._mouse_proc = HOOKPROC(self._mouse_callback)

    def set_emergency_unlock(self, callback: Callable[[], None]) -> None:
        self._emergency_unlock = callback

    def lock(self) -> bool:
        """Install hooks and start swallowing mouse/keyboard input."""
        with self._lock:
            if self._blocked:
                logger.info("Input hooks already active")
                return True
            self._stop.clear()
            self._unlock_requested.clear()
            self._ready.clear()
            self._thread = threading.Thread(target=self._run, name="LockTouchInputHooks", daemon=True)
            self._thread.start()

        if not self._ready.wait(timeout=3):
            logger.warning("Input hook thread did not become ready")
            return False

        with self._lock:
            ok = bool(self._keyboard_hook and self._mouse_hook)
            self._blocked = ok
        if ok:
            logger.info("Keyboard and mouse input hooks active")
        return ok

    def unlock(self) -> bool:
        """Remove hooks and allow normal mouse/keyboard input."""
        with self._lock:
            if not self._blocked and not self._thread:
                logger.info("Input hooks already inactive")
                return True
            self._blocked = False
            self._stop.set()
            thread_id = self._thread_id
            thread = self._thread

        if thread_id:
            user32.PostThreadMessageW(thread_id, WM_QUIT, 0, 0)
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2)

        logger.info("Keyboard and mouse input hooks inactive")
        return True

    @property
    def blocked(self) -> bool:
        return self._blocked

    def _run(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()
        module = kernel32.GetModuleHandleW(None)
        ctypes.set_last_error(0)
        self._keyboard_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._keyboard_proc, module, 0)
        keyboard_error = ctypes.get_last_error()
        ctypes.set_last_error(0)
        self._mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_proc, module, 0)
        mouse_error = ctypes.get_last_error()
        if not self._keyboard_hook or not self._mouse_hook:
            logger.warning(
                "Could not install input hooks keyboard_hook=%s mouse_hook=%s keyboard_error=%s mouse_error=%s module=%s",
                bool(self._keyboard_hook),
                bool(self._mouse_hook),
                keyboard_error if not self._keyboard_hook else 0,
                mouse_error if not self._mouse_hook else 0,
                module,
            )
            self._cleanup_hooks()
            self._ready.set()
            return

        self._ready.set()
        msg = wintypes.MSG()
        try:
            while not self._stop.is_set():
                result = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if result <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
                if self._unlock_requested.is_set():
                    self._unlock_requested.clear()
                    if self._emergency_unlock:
                        try:
                            self._emergency_unlock()
                        except Exception:
                            logger.exception("Emergency unlock callback failed")
        finally:
            self._cleanup_hooks()
            with self._lock:
                self._blocked = False
                self._ctrl_down = False
                self._thread = None
                self._thread_id = None

    def _cleanup_hooks(self) -> None:
        if self._keyboard_hook:
            user32.UnhookWindowsHookEx(self._keyboard_hook)
            self._keyboard_hook = None
        if self._mouse_hook:
            user32.UnhookWindowsHookEx(self._mouse_hook)
            self._mouse_hook = None

    def _keyboard_callback(self, n_code: int, w_param: wintypes.WPARAM, l_param: wintypes.LPARAM) -> int:
        if n_code >= 0 and self._blocked:
            info = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if info.vkCode in (VK_CONTROL, VK_LCONTROL, VK_RCONTROL):
                if w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                    self._ctrl_down = True
                elif w_param in (WM_KEYUP, WM_SYSKEYUP):
                    self._ctrl_down = False
                return 1
            if w_param in (WM_KEYDOWN, WM_SYSKEYDOWN) and info.vkCode == VK_S and self._ctrl_down:
                logger.warning("Ctrl+S emergency unlock triggered from keyboard hook")
                self._unlock_requested.set()
                user32.PostThreadMessageW(self._thread_id, 0, 0, 0)
                return 1
            return 1
        return user32.CallNextHookEx(self._keyboard_hook, n_code, w_param, l_param)

    def _mouse_callback(self, n_code: int, w_param: wintypes.WPARAM, l_param: wintypes.LPARAM) -> int:
        if n_code >= 0 and self._blocked:
            return 1
        return user32.CallNextHookEx(self._mouse_hook, n_code, w_param, l_param)

_input_blocker = HookInputBlocker()


def is_admin() -> bool:
    """Return True when the current process has administrator privileges."""
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        logger.exception("Unable to determine administrator state")
        return False


def relaunch_as_admin() -> None:
    """Prompt UAC and relaunch the current Python process as Administrator."""
    params = " ".join(f'"{arg}"' for arg in sys.argv)
    executable = sys.executable
    result = shell32.ShellExecuteW(None, "runas", executable, params, None, 1)
    if result <= 32:
        raise RuntimeError(f"ShellExecuteW runas failed with code {result}")


def ensure_admin_or_prompt() -> None:
    """Relaunch elevated when needed, then exit the non-elevated process."""
    if is_admin():
        return

    print("Lock Touch needs Administrator privileges.")
    print("A Windows UAC prompt will open now.")
    relaunch_as_admin()
    raise SystemExit(0)


def lock_input() -> bool:
    """Lock mouse and keyboard input globally while keeping Ctrl+S available."""
    logger.info("Locking keyboard and mouse input")
    return _input_blocker.lock()


def unlock_input() -> bool:
    """Unlock mouse and keyboard input globally."""
    logger.info("Unlocking keyboard and mouse input")
    return _input_blocker.unlock()


class EmergencyEscUnlock:
    """Registers the Ctrl+S emergency unlock callback used by HookInputBlocker."""

    def __init__(self, on_unlock: Callable[[], None]) -> None:
        self._on_unlock = on_unlock

    def start(self) -> None:
        _input_blocker.set_emergency_unlock(self._on_unlock)
        logger.info("Ctrl+S emergency unlock hook registered")

    def stop(self) -> None:
        unlock_input()
        logger.info("Ctrl+S emergency unlock hook stopped")


def current_executable_command() -> str:
    """Return a quoted command suitable for Windows Run registry autostart."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    main_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "main.py"))
    return f'"{sys.executable}" "{main_path}"'
