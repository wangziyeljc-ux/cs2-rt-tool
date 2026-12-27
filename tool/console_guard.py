"""Windows 控制台防卡死与编码保护：
1. 关闭控制台快速编辑模式 (QuickEdit Mode)，防止玩家鼠标误点黑框导致线程挂起丢包；
2. 强制切换 UTF-8 代码页，确保任何中文 Windows 环境下零乱码。
"""
from __future__ import annotations

import ctypes as C
import ctypes.wintypes as W
import sys

STD_INPUT_HANDLE = -10
ENABLE_QUICK_EDIT_MODE = 0x0040
ENABLE_EXTENDED_FLAGS = 0x0080


def init_console() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        k32 = C.WinDLL("kernel32", use_last_error=True)
        k32.SetConsoleOutputCP(65001)
        k32.SetConsoleCP(65001)
        h_in = k32.GetStdHandle(W.DWORD(STD_INPUT_HANDLE & 0xFFFFFFFF))
        mode = W.DWORD(0)
        if k32.GetConsoleMode(h_in, C.byref(mode)):
            new_mode = (mode.value & ~ENABLE_QUICK_EDIT_MODE) | ENABLE_EXTENDED_FLAGS
            k32.SetConsoleMode(h_in, W.DWORD(new_mode))
    except Exception:
        pass
