"""IROK（艾石头）MG75 PRO 原生 HID 行程读取层（纯 ctypes，无第三方依赖）。

协议全部来自本地 HallJoy 仓库，逐项对应：
  HallJoy-main/src/HallJoyProject/HallJoy/mg75_pro_protocol.h
  HallJoy-main/src/HallJoyProject/HallJoy/mg75_pro_backend.cpp
  HallJoy-main/src/HallJoyProject/tests/mg75_pro_protocol_test.cpp （固件执行生成的字节夹具）

  * 身份: VID 0x1CA5 / PID 0x0807 / 产品串 "IROK MG75 PRO"
  * 接口: UsagePage 0xFFA0, Usage 0x0001, 输入/输出报文 65 字节 (ReportID 0 + 64)
  * 请求: [0x00, 0x5C, len, cmd, chk, payload...]  chk = 0x35+0x5C+len+cmd+payload[-1]
  * 握手/身份证明: 0x2B 读出厂矩阵第 0/2/4 行(各两行)并与固件 1.1.0 矩阵逐字节比对
  * 行程: 0x12 {2, half, FF, FF}，回包 132 字节分 3 个报文，63 个 uint16 LE，单位 µm，量程 0..3500
  * 键位: 0x23 读基础层分配（14 条记录，61 字节回包）

本模块只发送“读”命令，绝不写入键盘设置。
"""
from __future__ import annotations

import ctypes as C
import ctypes.wintypes as W

import qpc

VID, PID = 0x1CA5, 0x0807
USAGE_PAGE, USAGE = 0xFFA0, 0x0001
PRODUCT = "IROK MG75 PRO"
REPORT_BYTES = 65
RANGE_UM = 3500
FN = 0x409

# MG75 Pro 1.1.0 出厂矩阵（固件文件偏移 0x1F720），6x21 = 126 槽
FACTORY_ACTIONS = [
    41, 58, 59, 60, 61, 62, 63, 64, 65, 66, 67, 68, 69, 70, 76, 0,
    0, 0, 0, 0, 0, 53, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39,
    45, 46, 42, 73, 0, 0, 0, 0, 0, 0, 43, 20, 26, 8, 21, 23,
    28, 24, 12, 18, 19, 47, 48, 49, 75, 0, 0, 0, 0, 0, 0, 57,
    4, 22, 7, 9, 10, 11, 13, 14, 15, 51, 52, 0, 40, 78, 0, 0,
    0, 0, 0, 0, 225, 0, 29, 27, 6, 25, 5, 17, 16, 54, 55, 56,
    0, 229, 82, 0, 0, 0, 0, 0, 0, 224, 227, 226, 0, 0, 0, 44,
    0, 0, 0, 230, 61441, 80, 81, 79, 0, 0, 0, 0, 0, 0,
]
assert len(FACTORY_ACTIONS) == 126

KEY_USAGE = {"W": 26, "A": 4, "S": 22, "D": 7}
KEY_SLOT = {k: FACTORY_ACTIONS.index(u) for k, u in KEY_USAGE.items()}  # W44 A64 S65 D66
KEY_HALF_INDEX = {k: (s // 63 + 1, s % 63) for k, s in KEY_SLOT.items()}


def decode(action: int) -> int:
    return FN if action == 0xF001 else (action if action <= 0xFF else 0)


def selector(action: int) -> int:
    return 1 if action == 0xF001 else action & 0xFF


# ----------------------------------------------------------------- 报文编解码
def checksum(p) -> int:
    """p 从 0x5C 开始。对应 HallJoy Checksum()。"""
    ln = p[1]
    return (0x35 + p[0] + p[1] + p[2] + (p[3 + ln] if ln else 0)) & 0xFF


def request(cmd: int, payload) -> bytes:
    payload = bytes(payload)
    if len(payload) > 60:
        raise ValueError("payload too long")
    r = bytearray(REPORT_BYTES)
    r[1] = 0x5C
    r[2] = len(payload)
    r[3] = cmd
    r[5:5 + len(payload)] = payload
    r[4] = checksum(r[1:])
    return bytes(r)


def travel_request(half: int) -> bytes:
    if half not in (1, 2):
        raise ValueError("half must be 1 or 2")
    return request(0x12, [2, half, 0xFF, 0xFF])


def factory_request(row: int) -> bytes:
    return request(0x2B, [0, row, row + 1])


def layout_request(keys14) -> bytes:
    r = bytearray(REPORT_BYTES)
    r[1] = 0x5C
    r[2] = 57
    r[3] = 0x23
    for i, k in enumerate(keys14):
        r[6 + 4 * i] = k
    r[4] = checksum(r[1:])
    return bytes(r)


class HidError(Exception):
    pass


class FrameError(HidError):
    pass


class Frame:
    """严格模式帧装配，等价于 HallJoy mg75pro::Frame (lenient=false)。"""

    def __init__(self, cmd: int):
        self.cmd = cmd
        self.buf = bytearray()
        self.size = 0
        self.reports = 0

    @property
    def complete(self) -> bool:
        return self.size > 0 and len(self.buf) == self.size

    def push(self, rep: bytes) -> None:
        if len(rep) != REPORT_BYTES or rep[0] != 0:
            raise FrameError(f"报文长度/ReportID 异常 len={len(rep)} id={rep[0] if rep else -1}")
        if self.size and len(self.buf) >= self.size:
            raise FrameError("帧溢出")
        self.reports += 1
        if not self.buf:
            if rep[1] != 0x5C:
                raise FrameError(f"帧头 0x{rep[1]:02X} != 0x5C")
            if rep[3] != (self.cmd | 0x80):
                raise FrameError(f"命令回显 0x{rep[3]:02X} != 0x{self.cmd | 0x80:02X}")
            if rep[2] > 252:
                raise FrameError("长度字段越界")
            self.size = 4 + rep[2]
            if self.size < 5:
                raise FrameError("长度字段过短")
        n = min(64, self.size - len(self.buf))
        self.buf += rep[1:1 + n]
        if len(self.buf) == self.size:
            if self.buf[4] != 0:
                raise FrameError(f"状态字节 {self.buf[4]} != 0")
            if self.buf[3] != checksum(self.buf):
                raise FrameError("校验和错误")


def parse_travel(buf: bytes) -> list[int]:
    if len(buf) != 132 or buf[2] != 0x92 or buf[5] != 2:
        raise FrameError("行程帧结构不符")
    vals = [buf[6 + 2 * i] | (buf[7 + 2 * i] << 8) for i in range(63)]
    if any(v > 6000 for v in vals):
        raise FrameError("行程值越界(>6000µm)")
    return vals


def match_factory(buf: bytes, row: int, actions=FACTORY_ACTIONS) -> bool:
    if row > 4 or row % 2 or len(buf) != 49 or buf[2] != 0xAB or buf[5] != row or buf[27] != row + 1:
        return False
    for c in range(21):
        if buf[6 + c] != selector(actions[row * 21 + c]) or buf[28 + c] != selector(actions[(row + 1) * 21 + c]):
            return False
    return True


def parse_layout(buf: bytes, keys14) -> list[int]:
    if len(buf) != 61 or buf[2] != 0xA3:
        raise FrameError("键位帧结构不符")
    out = [0] * 14
    for i, k in enumerate(keys14):
        if not k:
            continue
        off = 5 + 4 * i
        if buf[off] != k or buf[off + 1] != 0:
            raise FrameError("键位记录回显不符")
        out[i] = decode(buf[off + 2] | (buf[off + 3] << 8))
    return out


# ----------------------------------------------------------------- Win32 HID
_k32 = C.WinDLL("kernel32", use_last_error=True)
_setup = C.WinDLL("setupapi", use_last_error=True)
_hid = C.WinDLL("hid", use_last_error=True)
HANDLE = C.c_void_p
INVALID_HANDLE = C.c_void_p(-1).value
GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
FILE_SHARE_READ, FILE_SHARE_WRITE = 1, 2
OPEN_EXISTING = 3
FILE_FLAG_OVERLAPPED = 0x40000000
ERROR_IO_PENDING = 997
ERROR_NO_MORE_ITEMS = 259
HIDP_STATUS_SUCCESS = 0x00110000


class GUID(C.Structure):
    _fields_ = [("Data1", W.DWORD), ("Data2", W.WORD), ("Data3", W.WORD), ("Data4", C.c_ubyte * 8)]


class SP_DEVICE_INTERFACE_DATA(C.Structure):
    _fields_ = [("cbSize", W.DWORD), ("InterfaceClassGuid", GUID), ("Flags", W.DWORD), ("Reserved", C.c_size_t)]


class HIDD_ATTRIBUTES(C.Structure):
    _fields_ = [("Size", W.ULONG), ("VendorID", W.USHORT), ("ProductID", W.USHORT), ("VersionNumber", W.USHORT)]


class HIDP_CAPS(C.Structure):
    _fields_ = [("Usage", W.USHORT), ("UsagePage", W.USHORT),
                ("InputReportByteLength", W.USHORT), ("OutputReportByteLength", W.USHORT),
                ("FeatureReportByteLength", W.USHORT), ("Reserved", W.USHORT * 17),
                ("NumberLinkCollectionNodes", W.USHORT),
                ("NumberInputButtonCaps", W.USHORT), ("NumberInputValueCaps", W.USHORT),
                ("NumberInputDataIndices", W.USHORT),
                ("NumberOutputButtonCaps", W.USHORT), ("NumberOutputValueCaps", W.USHORT),
                ("NumberOutputDataIndices", W.USHORT),
                ("NumberFeatureButtonCaps", W.USHORT), ("NumberFeatureValueCaps", W.USHORT),
                ("NumberFeatureDataIndices", W.USHORT)]


class OVERLAPPED(C.Structure):
    _fields_ = [("Internal", C.c_size_t), ("InternalHigh", C.c_size_t),
                ("Offset", W.DWORD), ("OffsetHigh", W.DWORD), ("hEvent", HANDLE)]


_k32.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, C.c_void_p, W.DWORD, W.DWORD, HANDLE]
_k32.CreateFileW.restype = HANDLE
_k32.CloseHandle.argtypes = [HANDLE]
_k32.CreateEventW.argtypes = [C.c_void_p, W.BOOL, W.BOOL, W.LPCWSTR]
_k32.CreateEventW.restype = HANDLE
_k32.ResetEvent.argtypes = [HANDLE]
_k32.ReadFile.argtypes = [HANDLE, C.c_void_p, W.DWORD, C.POINTER(W.DWORD), C.POINTER(OVERLAPPED)]
_k32.WriteFile.argtypes = [HANDLE, C.c_void_p, W.DWORD, C.POINTER(W.DWORD), C.POINTER(OVERLAPPED)]
_k32.WaitForSingleObject.argtypes = [HANDLE, W.DWORD]
_k32.WaitForSingleObject.restype = W.DWORD
_k32.GetOverlappedResult.argtypes = [HANDLE, C.POINTER(OVERLAPPED), C.POINTER(W.DWORD), W.BOOL]
_k32.CancelIoEx.argtypes = [HANDLE, C.POINTER(OVERLAPPED)]
_hid.HidD_GetHidGuid.argtypes = [C.POINTER(GUID)]
_hid.HidD_GetAttributes.argtypes = [HANDLE, C.POINTER(HIDD_ATTRIBUTES)]
_hid.HidD_GetAttributes.restype = W.BOOLEAN
_hid.HidD_GetPreparsedData.argtypes = [HANDLE, C.POINTER(C.c_void_p)]
_hid.HidD_GetPreparsedData.restype = W.BOOLEAN
_hid.HidD_FreePreparsedData.argtypes = [C.c_void_p]
_hid.HidP_GetCaps.argtypes = [C.c_void_p, C.POINTER(HIDP_CAPS)]
_hid.HidP_GetCaps.restype = C.c_long
_hid.HidD_GetProductString.argtypes = [HANDLE, C.c_void_p, W.ULONG]
_hid.HidD_GetProductString.restype = W.BOOLEAN
_hid.HidD_GetManufacturerString.argtypes = [HANDLE, C.c_void_p, W.ULONG]
_hid.HidD_GetManufacturerString.restype = W.BOOLEAN
_hid.HidD_SetNumInputBuffers.argtypes = [HANDLE, W.ULONG]
_hid.HidD_SetNumInputBuffers.restype = W.BOOLEAN
_hid.HidD_FlushQueue.argtypes = [HANDLE]
_hid.HidD_FlushQueue.restype = W.BOOLEAN
_setup.SetupDiGetClassDevsW.argtypes = [C.POINTER(GUID), W.LPCWSTR, W.HWND, W.DWORD]
_setup.SetupDiGetClassDevsW.restype = HANDLE
_setup.SetupDiEnumDeviceInterfaces.argtypes = [HANDLE, C.c_void_p, C.POINTER(GUID), W.DWORD,
                                               C.POINTER(SP_DEVICE_INTERFACE_DATA)]
_setup.SetupDiGetDeviceInterfaceDetailW.argtypes = [HANDLE, C.POINTER(SP_DEVICE_INTERFACE_DATA), C.c_void_p,
                                                    W.DWORD, C.POINTER(W.DWORD), C.c_void_p]
_setup.SetupDiDestroyDeviceInfoList.argtypes = [HANDLE]


def iter_hid_paths():
    guid = GUID()
    _hid.HidD_GetHidGuid(C.byref(guid))
    hset = _setup.SetupDiGetClassDevsW(C.byref(guid), None, None, 0x12)  # PRESENT | DEVICEINTERFACE
    if hset in (None, INVALID_HANDLE):
        return
    try:
        i = 0
        while True:
            iface = SP_DEVICE_INTERFACE_DATA()
            iface.cbSize = C.sizeof(iface)
            if not _setup.SetupDiEnumDeviceInterfaces(hset, None, C.byref(guid), i, C.byref(iface)):
                if C.get_last_error() == ERROR_NO_MORE_ITEMS:
                    break
                i += 1
                if i > 4096:
                    break
                continue
            i += 1
            need = W.DWORD(0)
            _setup.SetupDiGetDeviceInterfaceDetailW(hset, C.byref(iface), None, 0, C.byref(need), None)
            if need.value < 8:
                continue
            buf = C.create_string_buffer(need.value)
            C.cast(buf, C.POINTER(W.DWORD))[0] = 8 if C.sizeof(C.c_void_p) == 8 else 6
            if not _setup.SetupDiGetDeviceInterfaceDetailW(hset, C.byref(iface), buf, need, None, None):
                continue
            yield C.wstring_at(C.addressof(buf) + 4)
    finally:
        _setup.SetupDiDestroyDeviceInfoList(hset)


def query_info(path: str) -> dict | None:
    h = _k32.CreateFileW(path, 0, FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None)
    if h in (None, INVALID_HANDLE):
        return None
    try:
        a = HIDD_ATTRIBUTES()
        a.Size = C.sizeof(a)
        if not _hid.HidD_GetAttributes(h, C.byref(a)):
            return None
        info = {"path": path, "vid": a.VendorID, "pid": a.ProductID, "ver": a.VersionNumber,
                "usage_page": 0, "usage": 0, "in_len": 0, "out_len": 0, "feat_len": 0,
                "product": "", "manufacturer": ""}
        pp = C.c_void_p()
        if _hid.HidD_GetPreparsedData(h, C.byref(pp)):
            caps = HIDP_CAPS()
            if _hid.HidP_GetCaps(pp, C.byref(caps)) == HIDP_STATUS_SUCCESS:
                info.update(usage_page=caps.UsagePage, usage=caps.Usage, in_len=caps.InputReportByteLength,
                            out_len=caps.OutputReportByteLength, feat_len=caps.FeatureReportByteLength)
            _hid.HidD_FreePreparsedData(pp)
        sbuf = C.create_unicode_buffer(128)
        if _hid.HidD_GetProductString(h, sbuf, C.sizeof(sbuf)):
            info["product"] = sbuf.value.strip()
        sbuf = C.create_unicode_buffer(128)
        if _hid.HidD_GetManufacturerString(h, sbuf, C.sizeof(sbuf)):
            info["manufacturer"] = sbuf.value.strip()
        return info
    finally:
        _k32.CloseHandle(h)


def enumerate_all() -> list[dict]:
    out = []
    for p in iter_hid_paths():
        info = query_info(p)
        if info:
            out.append(info)
    return out


def is_exact(info: dict) -> bool:
    return (info["vid"] == VID and info["pid"] == PID and info["usage_page"] == USAGE_PAGE
            and info["usage"] == USAGE and info["in_len"] == REPORT_BYTES
            and info["out_len"] == REPORT_BYTES and info["product"].upper() == PRODUCT)


def find_devices() -> tuple[list[dict], list[dict]]:
    """返回 (精确匹配的厂商接口, 同 VID/PID 的全部接口)。"""
    same = [i for i in enumerate_all() if i["vid"] == VID and i["pid"] == PID]
    return [i for i in same if is_exact(i)], same


def _err_text(e: int) -> str:
    if e == 32:
        return ("ERROR_SHARING_VIOLATION：厂商接口已被独占。请关闭艾石头官方驱动/网页驱动(WebHID 标签页)/"
                "HallJoy 等程序后重试")
    if e == 5:
        return "ERROR_ACCESS_DENIED：无权访问该 HID 接口"
    if e == 1167:
        return "ERROR_DEVICE_NOT_CONNECTED：键盘已断开"
    return f"Win32 错误 {e}"


class Mg75Pro:
    """一次只有一个请求在途；任何异常都应视为会话失效并重新打开（与 HallJoy 一致）。"""

    def __init__(self, info: dict):
        self.info = info
        self.h = None
        self.shared = False
        self.raw_hook = None
        self._ev_r = self._ev_w = None
        self._ov_r = OVERLAPPED()
        self._ov_w = OVERLAPPED()
        self._rbuf = (C.c_ubyte * REPORT_BYTES)()
        self._wbuf = (C.c_ubyte * REPORT_BYTES)()

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()

    def open(self) -> None:
        self.shared = False
        h = _k32.CreateFileW(self.info["path"], GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING,
                             FILE_FLAG_OVERLAPPED, None)
        if h in (None, INVALID_HANDLE) and C.get_last_error() == 32:
            # Windows HID 服务或浏览器枚举可能持有共享句柄；按 HallJoy Ying75/JingTai V1 路径回退为共享打开，
            # 并在每次 exchange 前执行非阻塞异源回包检测以防止半帧混包。
            h = _k32.CreateFileW(self.info["path"], GENERIC_READ | GENERIC_WRITE,
                                 FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING,
                                 FILE_FLAG_OVERLAPPED, None)
            self.shared = h not in (None, INVALID_HANDLE)
        if h in (None, INVALID_HANDLE):
            raise HidError("打开厂商接口失败：" + _err_text(C.get_last_error()))
        self.h = h
        if not _hid.HidD_SetNumInputBuffers(h, 64) or not _hid.HidD_FlushQueue(h):
            e = C.get_last_error()
            self.close()
            raise HidError("设置输入缓冲失败：" + _err_text(e))
        self._ev_r = _k32.CreateEventW(None, True, False, None)
        self._ev_w = _k32.CreateEventW(None, True, False, None)
        if not self._ev_r or not self._ev_w:
            self.close()
            raise HidError("CreateEventW 失败")

    def close(self) -> None:
        if self.h:
            _k32.CancelIoEx(self.h, None)
            _k32.CloseHandle(self.h)
            self.h = None
        for name in ("_ev_r", "_ev_w"):
            ev = getattr(self, name)
            if ev:
                _k32.CloseHandle(ev)
                setattr(self, name, None)

    def _io(self, write: bool, buf, ov: OVERLAPPED, ev, timeout_ms: int) -> int:
        C.memset(C.byref(ov), 0, C.sizeof(ov))
        _k32.ResetEvent(ev)
        ov.hEvent = ev
        n = W.DWORD(0)
        fn = _k32.WriteFile if write else _k32.ReadFile
        if not fn(self.h, buf, REPORT_BYTES, None, C.byref(ov)):
            e = C.get_last_error()
            if e != ERROR_IO_PENDING:
                raise HidError(("写" if write else "读") + "失败：" + _err_text(e))
            if _k32.WaitForSingleObject(ev, max(0, timeout_ms)) != 0:
                _k32.CancelIoEx(self.h, C.byref(ov))
                _k32.GetOverlappedResult(self.h, C.byref(ov), C.byref(n), True)
                raise HidError(("写" if write else "读") + "超时")
        if not _k32.GetOverlappedResult(self.h, C.byref(ov), C.byref(n), False):
            raise HidError(("写" if write else "读") + "完成失败：" + _err_text(C.get_last_error()))
        return n.value

    def _drain_foreign(self) -> None:
        """共享句柄模式下检查是否有其他程序（如网页驱动）正在轮询键盘；若有异源 0x5C 回包立即报错终止。"""
        for _ in range(8):
            C.memset(C.byref(self._ov_r), 0, C.sizeof(self._ov_r))
            _k32.ResetEvent(self._ev_r)
            self._ov_r.hEvent = self._ev_r
            n = W.DWORD(0)
            ok = _k32.ReadFile(self.h, self._rbuf, REPORT_BYTES, None, C.byref(self._ov_r))
            if not ok:
                if C.get_last_error() != ERROR_IO_PENDING:
                    break
                if _k32.WaitForSingleObject(self._ev_r, 0) != 0:
                    _k32.CancelIoEx(self.h, C.byref(self._ov_r))
                    _k32.GetOverlappedResult(self.h, C.byref(self._ov_r), C.byref(n), True)
                    break
            if not _k32.GetOverlappedResult(self.h, C.byref(self._ov_r), C.byref(n), False) or not n.value:
                break
            if self._rbuf[1] == 0x5C and (self._rbuf[3] & 0x80):
                raise HidError(f"检测到异源回包 (cmd=0x{self._rbuf[3]:02X})：另一个驱动/网页驱动正在并发访问键盘，请关闭后重试")

    def exchange(self, req: bytes, timeout_ms: int = 120):
        """返回 (完整帧 bytes, t_req, t_first_report, t_done)，时间均为 QPC 原始计数。"""
        if not self.h:
            raise HidError("设备未打开")
        if self.shared:
            self._drain_foreign()
        cmd = req[3]
        C.memmove(self._wbuf, req, REPORT_BYTES)
        t_req = qpc.now()
        if self._io(True, self._wbuf, self._ov_w, self._ev_w, 50) != REPORT_BYTES:
            raise HidError("写入长度不足")
        frame = Frame(cmd)
        t_first = None
        deadline = t_req + timeout_ms * qpc.FREQ // 1000
        while not frame.complete:
            rem = (deadline - qpc.now()) * 1000 // qpc.FREQ
            if rem <= 0:
                raise HidError(f"命令 0x{cmd:02X} 回包超时（已收 {frame.reports} 个报文）")
            n = self._io(False, self._rbuf, self._ov_r, self._ev_r, int(rem))
            rep = bytes(self._rbuf[:n])
            if t_first is None:
                t_first = qpc.now()
            if self.raw_hook:
                self.raw_hook(cmd, rep)
            frame.push(rep)
        return bytes(frame.buf), t_req, t_first, qpc.now()

    def prove_identity(self) -> None:
        """HallJoy Proof()：三次出厂矩阵读取 + 两半行程读取全部通过才算握手成功（兼容 Win/Mac 键位切换）。"""
        mac_actions = list(FACTORY_ACTIONS)
        mac_actions[106], mac_actions[107] = mac_actions[107], mac_actions[106]
        for row in (0, 2, 4):
            buf, *_ = self.exchange(factory_request(row))
            if not (match_factory(buf, row, FACTORY_ACTIONS) or match_factory(buf, row, mac_actions)):
                hx = " ".join(f"{b:02X}" for b in buf[:49])
                raise HidError(f"出厂矩阵第 {row}/{row + 1} 行不匹配（非 MG75 Pro 1.1.0 矩阵，原始回包: {hx}），拒绝继续")
        for half in (1, 2):
            buf, *_ = self.exchange(travel_request(half))
            parse_travel(buf)

    def read_assignments(self, usages: dict[str, int]) -> dict[str, int]:
        names = list(usages)
        keys14 = [selector(usages[n]) for n in names] + [0] * (14 - len(names))
        buf, *_ = self.exchange(layout_request(keys14))
        vals = parse_layout(buf, keys14)
        return {n: vals[i] for i, n in enumerate(names)}

    def read_full_keymap(self) -> dict[int, int]:
        """按 HallJoy ReadMap() 分 6 批读取全部 81 个有效物理槽位的基础层 HID 键码分配。"""
        assigned: dict[int, int] = {}
        slot = 0
        while slot < len(FACTORY_ACTIONS):
            keys14 = [0] * 14
            slots = [0] * 14
            count = 0
            while slot < len(FACTORY_ACTIONS) and count < 14:
                act = FACTORY_ACTIONS[slot]
                if act:
                    slots[count] = slot
                    keys14[count] = selector(act)
                    count += 1
                slot += 1
            if not count:
                break
            buf, *_ = self.exchange(layout_request(keys14))
            vals = parse_layout(buf, keys14)
            for i in range(count):
                assigned[slots[i]] = vals[i]
        return assigned

    def read_travel(self, half: int):
        buf, t_req, t_first, t_done = self.exchange(travel_request(half))
        return parse_travel(buf), t_req, t_first, t_done


def resolve_wasd_slots(slot_map: dict[int, int] | None) -> dict[str, list[tuple[int, int]]]:
    """根据基础层映射解析驱动 W/A/S/D 的物理槽位列表 [(half, idx), ...]；未重映射时退回出厂槽位。"""
    out: dict[str, list[tuple[int, int]]] = {}
    for k, u in KEY_USAGE.items():
        matched = [s for s, code in (slot_map or {}).items() if code == u]
        if not matched:
            matched = [KEY_SLOT[k]]
        out[k] = [(s // 63 + 1, s % 63) for s in matched]
    return out


def open_first() -> Mg75Pro:
    exact, same = find_devices()
    if not exact:
        if same:
            raise HidError("找到 1CA5:0807 但没有符合 FFA0:0001/65 字节/产品串 'IROK MG75 PRO' 的接口，"
                           "请运行 hid_selftest.py --enum-all 查看")
        raise HidError("未找到 IROK MG75 PRO（1CA5:0807），请确认有线连接")
    last = None
    for info in exact:
        dev = Mg75Pro(info)
        try:
            dev.open()
            dev.prove_identity()
            return dev
        except HidError as e:
            last = e
            dev.close()
    raise last
