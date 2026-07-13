from __future__ import annotations

import ctypes
import os


SEM_FAILCRITICALERRORS = 0x0001
SEM_NOGPFAULTERRORBOX = 0x0002
SEM_NOOPENFILEERRORBOX = 0x8000
SUPPRESSED_WINDOWS_ERROR_MODE = (
    SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX
)


def disable_windows_error_dialogs() -> bool:
    """Prevent crashed child processes from blocking on Windows error dialogs."""
    if os.name != "nt":
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetErrorMode.argtypes = []
    kernel32.GetErrorMode.restype = ctypes.c_uint
    kernel32.SetErrorMode.argtypes = [ctypes.c_uint]
    kernel32.SetErrorMode.restype = ctypes.c_uint
    current = int(kernel32.GetErrorMode())
    kernel32.SetErrorMode(current | SUPPRESSED_WINDOWS_ERROR_MODE)
    return True
