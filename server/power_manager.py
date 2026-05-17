"""
Windows power-state management for Lock Touch.

This module prevents sleep and display-off only by using Windows APIs:
- SetThreadExecutionState keeps the system/display awake.
- LockWorkStation locks the current Windows session.
- SendMessageW(SC_MONITORPOWER) turns the display off for forced black screen.

It does not move the mouse, simulate keyboard input, or use third-party tools.
"""

from __future__ import annotations

import atexit
import ctypes
import logging
from pathlib import Path
from ctypes import wintypes

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002

HWND_BROADCAST = 0xFFFF
WM_SYSCOMMAND = 0x0112
SC_MONITORPOWER = 0xF170
MONITOR_OFF = 2

kernel32 = ctypes.windll.kernel32
user32 = ctypes.windll.user32


class PowerManager:
    """Idempotent Windows sleep/display protection manager."""

    def __init__(self, log_dir: Path) -> None:
        self._protected = False
        self._logger = logging.getLogger("lock_touch.power")
        self._configure_file_logger(log_dir)
        atexit.register(self.restore_sleep)

    @property
    def protected(self) -> bool:
        """Return True when sleep/display protection is currently active."""
        return self._protected

    def prevent_sleep(self, source: str = "system") -> bool:
        """Prevent system sleep and display power-off until restore_sleep()."""
        if self._protected:
            self._logger.info("prevent_sleep skipped; already protected source=%s", source)
            return True

        flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
        result = kernel32.SetThreadExecutionState(flags)
        if result == 0:
            self._logger.warning("prevent_sleep failed source=%s", source)
            return False

        self._protected = True
        self._logger.info("prevent_sleep active source=%s", source)
        return True

    def restore_sleep(self, source: str = "system") -> bool:
        """Restore Windows default power policy and allow sleep/display-off."""
        if not self._protected:
            self._logger.info("restore_sleep skipped; already sleeping_allowed source=%s", source)
            return True

        result = kernel32.SetThreadExecutionState(ES_CONTINUOUS)
        if result == 0:
            self._logger.warning("restore_sleep failed source=%s", source)
            return False

        self._protected = False
        self._logger.info("restore_sleep restored source=%s", source)
        return True

    def lock_workstation(self, source: str = "system") -> bool:
        """Lock the current Windows desktop session."""
        ok = bool(user32.LockWorkStation())
        if ok:
            self._logger.info("LockWorkStation success source=%s", source)
        else:
            self._logger.warning("LockWorkStation failed source=%s", source)
        return ok

    def turn_monitor_off(self, source: str = "system") -> bool:
        """Turn off the display without simulating user input."""
        result = user32.SendMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, MONITOR_OFF)
        self._logger.info("monitor_off sent source=%s result=%s", source, result)
        return True

    def _configure_file_logger(self, log_dir: Path) -> None:
        log_dir.mkdir(parents=True, exist_ok=True)
        power_log = log_dir / "power.log"
        for handler in self._logger.handlers:
            if isinstance(handler, logging.FileHandler) and Path(handler.baseFilename) == power_log:
                return
        handler = logging.FileHandler(power_log, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        self._logger.addHandler(handler)
        self._logger.setLevel(logging.INFO)
        self._logger.propagate = True
