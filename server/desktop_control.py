"""
Always-on-top desktop controls for Lock Touch.

The panel is intentionally small and dependency-free. It runs Tkinter in a
daemon thread and dispatches button presses back to the asyncio app thread.
"""

from __future__ import annotations

import logging
import threading
import tkinter as tk
from typing import Callable

logger = logging.getLogger("lock_touch.desktop")


class DesktopControlPanel:
    """Tiny always-on-top desktop panel with lock and keep-awake buttons."""

    def __init__(self, lock_cb: Callable[[], None], keep_awake_cb: Callable[[], None]) -> None:
        self._lock_cb = lock_cb
        self._keep_awake_cb = keep_awake_cb
        self._thread: threading.Thread | None = None
        self._root: tk.Tk | None = None

    def start(self) -> None:
        """Start the desktop panel in a daemon thread."""
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name="LockTouchDesktopPanel", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Close the desktop panel if it is running."""
        if self._root:
            self._root.after(0, self._root.destroy)

    def _run(self) -> None:
        try:
            root = tk.Tk()
            self._root = root
            root.title("Lock Touch")
            root.geometry("220x118+24+24")
            root.resizable(False, False)
            root.attributes("-topmost", True)
            root.protocol("WM_DELETE_WINDOW", self._keep_visible)
            try:
                root.attributes("-toolwindow", True)
            except tk.TclError:
                pass

            frame = tk.Frame(root, bg="#07111d", padx=10, pady=10)
            frame.pack(fill="both", expand=True)

            lock_button = tk.Button(
                frame,
                text="\u9501\u5b9a\u7535\u8111",
                command=self._safe_lock,
                bg="#ff4b6b",
                fg="#ffffff",
                activebackground="#d83a58",
                activeforeground="#ffffff",
                relief="flat",
                font=("Segoe UI", 12, "bold"),
            )
            lock_button.pack(fill="x", ipady=8)

            awake_button = tk.Button(
                frame,
                text="\u4fdd\u6301\u4eae\u5c4f",
                command=self._safe_keep_awake,
                bg="#00b7ff",
                fg="#00111b",
                activebackground="#52f2ff",
                activeforeground="#00111b",
                relief="flat",
                font=("Segoe UI", 12, "bold"),
            )
            awake_button.pack(fill="x", ipady=8, pady=(8, 0))

            root.mainloop()
        except Exception:
            logger.exception("Desktop control panel crashed")

    def _keep_visible(self) -> None:
        if self._root:
            self._root.deiconify()
            self._root.lift()
            self._root.attributes("-topmost", True)

    def _safe_lock(self) -> None:
        try:
            self._lock_cb()
        except Exception:
            logger.exception("Desktop lock button failed")

    def _safe_keep_awake(self) -> None:
        try:
            self._keep_awake_cb()
        except Exception:
            logger.exception("Desktop keep-awake button failed")
