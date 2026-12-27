"""统一单调时钟：Windows QueryPerformanceCounter。

CS2 插件端使用 .NET Stopwatch.GetTimestamp()，在 Windows 上同样直接调用
QueryPerformanceCounter，因此键盘 HID 流与 CS2 UDP 流共享同一个时钟源，
不存在跨时钟换算误差。
"""
import ctypes

_k32 = ctypes.WinDLL("kernel32")
_f = ctypes.c_int64()
if not _k32.QueryPerformanceFrequency(ctypes.byref(_f)):
    raise OSError("QueryPerformanceFrequency 失败")
FREQ = _f.value
_qpc = _k32.QueryPerformanceCounter


def now() -> int:
    v = ctypes.c_int64()
    _qpc(ctypes.byref(v))
    return v.value


def to_ms(q: int) -> float:
    return q * 1000.0 / FREQ


def now_ms() -> float:
    return to_ms(now())
