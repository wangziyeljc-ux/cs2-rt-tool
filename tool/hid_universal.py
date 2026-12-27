"""多品牌磁轴键盘统一原生 HID 行程直读引擎（纯 Win32 ctypes，零第三方依赖，只读不写设置）。

全部协议与 VID/PID 准入表 100% 提取自本地 HallJoy 开源仓库：
  1. JingTai / SparkLink V1 (0xFFA0:0001, 0x5C/0x12) —— IROK MG75 PRO / NA87 PRO / ND63 / Mercury68、IYX MU68 PRO、WLMOUSE Ying75
  2. SparkPlayJoy 6x21 (0xFFA0:0001, 0x5C/0x01+0x2B+0x12) —— AULA WIN60/68 HE、HERO68 HE PRO、GravaStar Mercury V75 全系
  3. SparkLink V2 (0xFFB0:0001, 01 02 / 03 01 / 04 03) —— HallJoy 官方 555 款型号表（ATK RS7/RS6/68、IROK MG75 Max/MG68+/ND68/Mars75、Everglide SU75、EWEADN、AULA AG75、Weikav、MCHOSE 等）
  4. Wooting V1 & V2 (0x31E3/0x03EB, 0xFF53 10-bit / 0xFF54 8-bit) —— Wooting 60HE / 60HE+ / 80HE / Two HE / UwU / One / Two 全系
  5. Madlions / FGG (0x373B, 0xFF60:0x61, 02 96 1C) —— MAD60HE / MAD68HE / MAD68R 全系
  6. DrunkDeer (0x352D ReportID 4 B6/FD & 0x19F5 NuPhy 平台 A0) —— DrunkDeer A75 / A75 Pro / A75 Ultra / A75 Master / G60 / G65 / G75 / X60 全系
  7. Keychron HE & Lemokey HE (0x3434/0x362D, 0xFF60:0x61, A9 01/30/31) —— Keychron Q1/Q2/Q3/Q4/Q5/K2/K4/K6 HE、Lemokey P1 HE
  8. NuPhy HE (0x19F5, 0x0001:0x0000, A0 16-bit) —— NuPhy Air60/Air75/Halo65/Field75 HE
  9. Razer Huntsman Analog (0x1532, ReportID 7/11) —— Huntsman V2 Analog / Mini Analog / V3 Pro / TKL / Mini
 10. RongYuan Feature Snapshot (0x3151/0x38EE/0x39AB, 0x8F/0xE6/0xE5) —— 276 款板型（MonsGeek FUN60/68/87/M1V5/MG75S、Akko MOD007/TAC75/Ray68、GamaKay、EPOMAKER、YUNZII、Keydous、Womier、URX、IROK Mars68 Pro）
"""
from __future__ import annotations

import ctypes as C
import ctypes.wintypes as W

import halljoy_catalog as cat
import mg75pro as mg
import qpc

WASD_HID = {"W": 26, "A": 4, "S": 22, "D": 7}
HID_TO_WASD = {v: k for k, v in WASD_HID.items()}
RAZER_TO_WASD = {0x12: "W", 0x1F: "A", 0x20: "S", 0x21: "D"}

_k32 = mg._k32
_hid = mg._hid

_hid.HidD_SetFeature.argtypes = [mg.HANDLE, C.c_void_p, W.ULONG]
_hid.HidD_SetFeature.restype = W.BOOLEAN
_hid.HidD_GetFeature.argtypes = [mg.HANDLE, C.c_void_p, W.ULONG]
_hid.HidD_GetFeature.restype = W.BOOLEAN
_hid.HidD_SetOutputReport.argtypes = [mg.HANDLE, C.c_void_p, W.ULONG]
_hid.HidD_SetOutputReport.restype = W.BOOLEAN

HidError = mg.HidError


class BaseAnalogDriver:
    protocol_name = "Unknown"

    def __init__(self, info: dict, name: str, range_mm: float):
        self.info = info
        self.name = name
        self.range_mm = float(range_mm)
        self.h = None
        self.shared = False
        self.raw_hook = None
        self._ev_r = None
        self._ev_w = None
        self._ov_r = mg.OVERLAPPED()
        self._ov_w = mg.OVERLAPPED()

    @property
    def range_um(self) -> int:
        return int(round(self.range_mm * 1000))

    def open_handle(self, access: int = mg.GENERIC_READ | mg.GENERIC_WRITE, prefer_exclusive: bool = False) -> None:
        self.shared = False
        h = None
        if prefer_exclusive:
            h = _k32.CreateFileW(self.info["path"], access, 0, None, mg.OPEN_EXISTING, mg.FILE_FLAG_OVERLAPPED, None)
        if h in (None, mg.INVALID_HANDLE):
            h = _k32.CreateFileW(self.info["path"], access, mg.FILE_SHARE_READ | mg.FILE_SHARE_WRITE,
                                 None, mg.OPEN_EXISTING, mg.FILE_FLAG_OVERLAPPED, None)
            self.shared = h not in (None, mg.INVALID_HANDLE)
        if h in (None, mg.INVALID_HANDLE):
            raise HidError(f"打开 {self.name} 接口失败：" + mg._err_text(C.get_last_error()))
        self.h = h
        _hid.HidD_SetNumInputBuffers(h, 64)
        _hid.HidD_FlushQueue(h)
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
        for attr in ("_ev_r", "_ev_w"):
            ev = getattr(self, attr, None)
            if ev:
                _k32.CloseHandle(ev)
                setattr(self, attr, None)

    def _write_raw(self, payload: bytes, timeout_ms: int = 80) -> None:
        size = len(payload)
        buf = (C.c_ubyte * size).from_buffer_copy(payload)
        C.memset(C.byref(self._ov_w), 0, C.sizeof(self._ov_w))
        _k32.ResetEvent(self._ev_w)
        self._ov_w.hEvent = self._ev_w
        n = W.DWORD(0)
        if not _k32.WriteFile(self.h, buf, size, None, C.byref(self._ov_w)):
            e = C.get_last_error()
            if e != mg.ERROR_IO_PENDING:
                if _hid.HidD_SetOutputReport(self.h, buf, size):
                    return
                raise HidError("写入失败：" + mg._err_text(e))
            if _k32.WaitForSingleObject(self._ev_w, max(1, timeout_ms)) != 0:
                _k32.CancelIoEx(self.h, C.byref(self._ov_w))
                _k32.GetOverlappedResult(self.h, C.byref(self._ov_w), C.byref(n), True)
                raise HidError("写入超时")
        if not _k32.GetOverlappedResult(self.h, C.byref(self._ov_w), C.byref(n), False):
            raise HidError("写入完成失败：" + mg._err_text(C.get_last_error()))

    def _read_raw(self, size: int, timeout_ms: int) -> bytes | None:
        buf = (C.c_ubyte * size)()
        C.memset(C.byref(self._ov_r), 0, C.sizeof(self._ov_r))
        _k32.ResetEvent(self._ev_r)
        self._ov_r.hEvent = self._ev_r
        n = W.DWORD(0)
        if not _k32.ReadFile(self.h, buf, size, None, C.byref(self._ov_r)):
            e = C.get_last_error()
            if e != mg.ERROR_IO_PENDING:
                raise HidError("读取失败：" + mg._err_text(e))
            if _k32.WaitForSingleObject(self._ev_r, max(0, timeout_ms)) != 0:
                _k32.CancelIoEx(self.h, C.byref(self._ov_r))
                _k32.GetOverlappedResult(self.h, C.byref(self._ov_r), C.byref(n), True)
                return None
        if not _k32.GetOverlappedResult(self.h, C.byref(self._ov_r), C.byref(n), False):
            raise HidError("读取完成失败：" + mg._err_text(C.get_last_error()))
        rep = bytes(buf[:n.value])
        if self.raw_hook and rep:
            self.raw_hook(0, rep)
        return rep

    def _flush_stale(self, size: int, max_packets: int = 8) -> None:
        for _ in range(max_packets):
            if self._read_raw(size, 0) is None:
                break

    def open_and_prove(self) -> None:
        raise NotImplementedError

    def poll_wasd(self) -> tuple[dict[str, int], int, int, int]:
        """返回 ({键名: 微米行程}, t_req_qpc, t_sample_qpc, t_done_qpc)。"""
        raise NotImplementedError

    def describe_mapping(self) -> str:
        return "W/A/S/D 已映射"


# ================================================================= 1. JingTai V1 & SparkPlayJoy 6x21
class JingTaiV1Driver(BaseAnalogDriver):
    protocol_name = "JingTai / SparkLink V1 (0x5C/0x12)"

    def __init__(self, info: dict, spec: dict):
        super().__init__(info, spec["name"], spec["range_um"] / 1000.0)
        self.spec = spec
        self.actions = list(spec.get("actions") or [])
        self.lenient = bool(spec.get("lenient", False))
        self.verify_2b = bool(spec.get("verify_2b", False))
        self.expected_board = spec.get("board")
        self._half = 1
        self._wasd_slots: dict[str, list[tuple[int, int]]] = {}
        self._latest_half: dict[str, dict[int, int]] = {k: {} for k in WASD_HID}

    def _exchange_5c(self, req: bytes, timeout_ms: int = 120):
        if self.shared:
            for _ in range(8):
                rx = self._read_raw(65, 0)
                if rx is None:
                    break
                if len(rx) == 65 and rx[1] == 0x5C and (rx[3] & 0x80):
                    raise HidError(f"检测到异源回包 (0x{rx[3]:02X})：请先关闭键盘网页驱动/官方驱动客户端后重试")
        cmd = req[3]
        tq = qpc.now()
        self._write_raw(req, 60)
        buf = bytearray()
        expected = 0
        reports = 0
        tf = None
        deadline = tq + timeout_ms * qpc.FREQ // 1000
        while not (expected and len(buf) >= expected):
            rem = int((deadline - qpc.now()) * 1000 // qpc.FREQ)
            if rem <= 0:
                raise HidError(f"命令 0x{cmd:02X} 回包超时（已收 {reports} 帧）")
            rep = self._read_raw(65, rem)
            if rep is None:
                raise HidError(f"命令 0x{cmd:02X} 读取超时")
            if tf is None:
                tf = qpc.now()
            if len(rep) != 65 or rep[0] != 0:
                raise HidError("HID 报文长度异常")
            reports += 1
            if not buf:
                if rep[1] != 0x5C or rep[3] != (cmd | 0x80):
                    raise HidError(f"回包帧头异常: {rep[1]:02X} {rep[3]:02X}")
                if self.lenient and cmd == 0x12:
                    expected = 132
                else:
                    if rep[2] > 252 or 4 + rep[2] < 5:
                        raise HidError("回包长度字段异常")
                    expected = 4 + rep[2]
            take = min(64, expected - len(buf))
            buf += rep[1:1 + take]
        if not self.lenient:
            if buf[4] != 0 or buf[3] != mg.checksum(buf):
                raise HidError("回包校验和或状态异常")
        return bytes(buf), tq, tf or qpc.now(), qpc.now()

    def open_and_prove(self) -> None:
        self.open_handle(prefer_exclusive=True)
        if self.expected_board is not None:
            # SparkPlayJoy 6x21: sync 0x01 check boardId + read 0x2B factory actions
            sync_req = mg.request(0x01, [0] * 4)
            buf, *_ = self._exchange_5c(sync_req, 180)
            if len(buf) >= 9:
                board = (buf[5] << 24) | (buf[6] << 16) | (buf[7] << 8) | buf[8]
                if board != self.expected_board:
                    raise HidError(f"板型 ID 0x{board:08X} != 预期 0x{self.expected_board:08X}")
            actions = [0] * 126
            for row in (0, 2, 4):
                fb, *_ = self._exchange_5c(mg.factory_request(row))
                if len(fb) != 49 or fb[2] != 0xAB or fb[5] != row or fb[27] != row + 1:
                    raise HidError("0x2B 默认键位矩阵读取失败")
                actions[row * 21:(row + 1) * 21] = list(fb[6:27])
                actions[(row + 1) * 21:(row + 2) * 21] = list(fb[28:49])
            self.actions = actions
        elif self.verify_2b:
            mac = list(self.actions)
            if len(mac) == 126:
                mac[106], mac[107] = mac[107], mac[106]
            for row in (0, 2, 4):
                fb, *_ = self._exchange_5c(mg.factory_request(row))
                if not (mg.match_factory(fb, row, self.actions) or mg.match_factory(fb, row, mac)):
                    raise HidError(f"出厂矩阵第 {row}/{row + 1} 行校验不匹配")

        for h in (1, 2):
            tb, *_ = self._exchange_5c(mg.travel_request(h))
            mg.parse_travel(tb)

        # 读取基础层 0x23 重映射（若支持）
        assigned = {}
        try:
            slot = 0
            while slot < 126:
                keys14, slots14, cnt = [0] * 14, [0] * 14, 0
                while slot < 126 and cnt < 14:
                    act = self.actions[slot]
                    if act:
                        slots14[cnt] = slot
                        keys14[cnt] = mg.selector(act)
                        cnt += 1
                    slot += 1
                if not cnt:
                    break
                lb, *_ = self._exchange_5c(mg.layout_request(keys14))
                vals = mg.parse_layout(lb, keys14)
                for i in range(cnt):
                    assigned[slots14[i]] = vals[i]
        except HidError:
            assigned = {}

        for k, u in WASD_HID.items():
            matched = [s for s, code in assigned.items() if code == u]
            if not matched:
                matched = [i for i, a in enumerate(self.actions) if mg.decode(a) == u]
            if not matched:
                raise HidError(f"未在键盘矩阵中找到 {k} 键")
            self._wasd_slots[k] = [(s // 63 + 1, s % 63) for s in matched]

    def describe_mapping(self) -> str:
        return ", ".join(f"{k}=槽{[(h - 1) * 63 + i for h, i in p]}" for k, p in self._wasd_slots.items())

    def poll_wasd(self):
        half = self._half
        self._half = 3 - half
        buf, tq, tf, td = self._exchange_5c(mg.travel_request(half))
        vals = mg.parse_travel(buf)
        out: dict[str, int] = {}
        for k, pairs in self._wasd_slots.items():
            sub = [vals[i] for h, i in pairs if h == half]
            if sub:
                self._latest_half[k][half] = max(sub)
                um = max(self._latest_half[k].values())
                if um > self.range_um and um <= 4200:
                    self.range_mm = round(um / 1000.0, 2)
                out[k] = um
        return out, tq, tf, td


# ================================================================= 2. SparkLink V2 (0xFFB0:0001)
class SparkLinkV2Driver(BaseAnalogDriver):
    protocol_name = "SparkLink V2 (0xFFB0:0001)"

    def __init__(self, info: dict):
        name = cat.SPARKLINK_V2_NAMES.get((info["vid"], info["pid"])) or (info["product"] or f"SparkLink V2 ({info['vid']:04X}:{info['pid']:04X})")
        super().__init__(info, name, 3.50)
        self.board_id = 0
        self._rows: list[int] = []
        self._row_idx = 0
        self._row_keys: dict[int, list[tuple[str, int]]] = {}

    def _pkt(self, init_bytes: list[int]) -> bytes:
        out_len = max(65, self.info["out_len"] or 65)
        b = bytearray(out_len)
        off = 1 if out_len > 64 else 0
        for i, v in enumerate(init_bytes):
            b[off + i] = v
        return bytes(b)

    def _transact(self, init_bytes: list[int], match_prefix: tuple[int, ...], timeout_ms: int = 200):
        tq = qpc.now()
        self._write_raw(self._pkt(init_bytes), 100)
        in_len = max(65, self.info["in_len"] or 65)
        deadline = tq + timeout_ms * qpc.FREQ // 1000
        while True:
            rem = int((deadline - qpc.now()) * 1000 // qpc.FREQ)
            if rem <= 0:
                raise HidError(f"SparkLink V2 命令 {init_bytes[:4]} 超时")
            rep = self._read_raw(in_len, rem)
            if rep is None:
                continue
            tf = qpc.now()
            for off in (0, 1):
                if off + 64 <= len(rep):
                    p = rep[off:off + 64]
                    if all(p[i] == m for i, m in enumerate(match_prefix)):
                        return p, tq, tf, qpc.now()

    def open_and_prove(self) -> None:
        self.open_handle(prefer_exclusive=False)
        self._flush_stale(max(65, self.info["in_len"] or 65))
        rsp, *_ = self._transact([0x01, 0x02], (0x01, 0x02), 250)
        self.board_id = (rsp[4] << 24) | (rsp[5] << 16) | (rsp[6] << 8) | rsp[7]
        row_keys: dict[int, list[tuple[str, int]]] = {}
        found_keys = set()
        empty_run = 0
        for row in range(8):
            try:
                lr, *_ = self._transact([0x03, 0x01, 0x00, row], (0x03, 0x01, 0x00, row), 200)
            except HidError:
                break
            codes = [lr[4 + 2 * c] | (lr[5 + 2 * c] << 8) for c in range(21)]
            if not any(codes):
                empty_run += 1
                if found_keys and empty_run >= 2:
                    break
                continue
            empty_run = 0
            for col, code in enumerate(codes):
                hid_code = code if code <= 0xFF else 0
                if hid_code in HID_TO_WASD:
                    k = HID_TO_WASD[hid_code]
                    row_keys.setdefault(row, []).append((k, col))
                    found_keys.add(k)
        if len(found_keys) < 4:
            raise HidError(f"SparkLink V2 键位表未找齐 W/A/S/D（仅找到 {sorted(found_keys)}）")
        for row in sorted(row_keys):
            tr, *_ = self._transact([0x04, 0x03, 0x01, row], (0x04, 0x03, 0x01, row), 200)
            vals = [tr[4 + 2 * c] | (tr[5 + 2 * c] << 8) for c in range(21)]
            if any(v > 6000 for v in vals):
                raise HidError("SparkLink V2 行程范围校验异常")
        self._row_keys = row_keys
        self._rows = sorted(row_keys)

    def describe_mapping(self) -> str:
        items = [f"行{r}:{[(k, c) for k, c in self._row_keys[r]]}" for r in self._rows]
        return f"Board=0x{self.board_id:08X} " + " ".join(items)

    def poll_wasd(self):
        row = self._rows[self._row_idx]
        self._row_idx = (self._row_idx + 1) % len(self._rows)
        tr, tq, tf, td = self._transact([0x04, 0x03, 0x01, row], (0x04, 0x03, 0x01, row), 120)
        per_key: dict[str, int] = {}
        for k, col in self._row_keys[row]:
            um = tr[4 + 2 * col] | (tr[5 + 2 * col] << 8)
            if um > self.range_um and um <= 4500:
                self.range_mm = round(um / 1000.0, 2)
            per_key[k] = max(per_key.get(k, 0), um)
        return per_key, tq, tf, td


# ================================================================= 3. Wooting V1 & V2 (0xFF54 / 0xFF53)
class WootingDriver(BaseAnalogDriver):
    def __init__(self, info: dict, v2: bool):
        label = info["product"] or ("Wooting (V2)" if v2 else "Wooting (V1)")
        super().__init__(info, label, 4.00)
        self.v2 = v2
        self.protocol_name = "Wooting Native V2 (10-bit)" if v2 else "Wooting Native V1 (8-bit)"
        self._cur = {k: 0 for k in WASD_HID}

    def open_and_prove(self) -> None:
        self.open_handle(access=mg.GENERIC_READ, prefer_exclusive=False)

    def poll_wasd(self):
        in_len = max(32, self.info["in_len"] or 65)
        tq = qpc.now()
        rep = self._read_raw(in_len, 8)
        tf = qpc.now()
        if rep is None:
            return dict(self._cur), tq, tf, tf
        data = rep[1:] if (len(rep) in (33, 65) and rep[0] == 0) else rep
        nxt = {k: 0 for k in WASD_HID}
        if self.v2:
            i = 0
            while i + 4 <= len(data):
                sc_lo = data[i + 1]
                if sc_lo == 0:
                    break
                packed = data[i + 2]
                val_hi = data[i + 3]
                sc = (((packed >> 2) & 0xF) << 8) | sc_lo
                val10 = (val_hi << 2) | ((packed >> 6) & 0x3)
                if sc in HID_TO_WASD:
                    k = HID_TO_WASD[sc]
                    nxt[k] = max(nxt[k], int(round(min(1023, val10) / 1023.0 * 4000)))
                i += 4
        else:
            i = 0
            while i + 3 <= len(data):
                sc = (data[i] << 8) | data[i + 1]
                if sc == 0:
                    break
                val8 = data[i + 2]
                if sc in HID_TO_WASD:
                    k = HID_TO_WASD[sc]
                    nxt[k] = int(round(val8 / 255.0 * 4000))
                i += 3
        self._cur = nxt
        return dict(self._cur), tq, tf, qpc.now()


# ================================================================= 4. Madlions MAD60HE / MAD68HE / MAD68R
class MadlionsDriver(BaseAnalogDriver):
    protocol_name = "Madlions / FGG (0xFF60:0x61)"

    def __init__(self, info: dict, model_name: str, layout_key: str):
        super().__init__(info, model_name, 3.50)
        lay = cat.MADLIONS_LAYOUTS[layout_key]
        self._wasd_idx = lay["wasd"]
        # 每次请求 4 个槽位 (offset = idx & ~3)
        chunks: dict[int, list[tuple[str, int]]] = {}
        for k, idx in self._wasd_idx.items():
            base = (idx // 4) * 4
            chunks.setdefault(base, []).append((k, idx - base))
        self._chunks = sorted(chunks.items())
        self._cidx = 0

    def open_and_prove(self) -> None:
        self.open_handle(prefer_exclusive=False)
        self._flush_stale(max(33, self.info["in_len"] or 33))
        out, *_ = self.poll_wasd()
        if not out:
            raise HidError("Madlions 行程块读取为空")

    def describe_mapping(self) -> str:
        return f"槽位 {self._wasd_idx}"

    def poll_wasd(self):
        offset, items = self._chunks[self._cidx]
        self._cidx = (self._cidx + 1) % len(self._chunks)
        out_len = max(33, self.info["out_len"] or 33)
        req = bytearray(out_len)
        req[1], req[2], req[3], req[7], req[8] = 0x02, 0x96, 0x1C, offset, 4
        tq = qpc.now()
        self._flush_stale(max(33, self.info["in_len"] or 33), 4)
        self._write_raw(bytes(req), 80)
        in_len = max(33, self.info["in_len"] or 33)
        rep = self._read_raw(in_len, 100)
        tf = qpc.now()
        if rep is None:
            raise HidError("Madlions 02 96 1C 回包超时")
        p = rep[1:] if len(rep) > 32 and rep[0] == 0 else rep
        if len(p) < 27:
            raise HidError(f"Madlions 回包过短 ({len(p)}B)")
        out: dict[str, int] = {}
        for k, sub_i in items:
            vo = 7 + sub_i * 5 + 3
            raw = min(350, (p[vo] << 8) | p[vo + 1])
            out[k] = raw * 10  # 0..350 -> 0..3500 µm
        return out, tq, tf, qpc.now()


# ================================================================= 5. DrunkDeer (0x352D ReportID 4)
class DrunkDeerDriver(BaseAnalogDriver):
    protocol_name = "DrunkDeer Antler (ReportID 4)"

    def __init__(self, info: dict, model_name: str):
        super().__init__(info, model_name, 4.00)
        self._mode = "legacy"  # legacy(40) | high(200) | wide(660, 3.3mm)
        self._wasd = cat.DRUNKDEER_WASD["A75Ansi"]

    def open_and_prove(self) -> None:
        self.open_handle(prefer_exclusive=False)
        in_len = max(64, self.info["in_len"] or 64)
        self._flush_stale(in_len)
        # 身份探测 04 A0 02
        id_req = bytearray(max(64, self.info["out_len"] or 64))
        id_req[0], id_req[1], id_req[2] = 0x04, 0xA0, 0x02
        try:
            self._write_raw(bytes(id_req), 80)
            rep = self._read_raw(in_len, 120)
            if rep and len(rep) >= 10 and rep[0] == 4 and rep[1] == 0xA0 and rep[2] == 2 and rep[3] == 0:
                sig = (rep[5], rep[6], rep[7])
                low, high = rep[8], rep[9]
                scale = 10
                tmp = low
                while tmp >= 10:
                    scale *= 10
                    tmp //= 10
                fw = high * scale + low
                if sig == (11, 4, 4):
                    self.name = "DrunkDeer A75 Ultra"
                    self.range_mm = 3.30
                    self._mode = "wide"
                    self._wasd = cat.DRUNKDEER_WASD["A75Ansi"]
                elif sig in ((11, 1, 1), (11, 4, 1)):
                    self.name = "DrunkDeer A75 ANSI"
                    self._mode = "high" if fw >= 35 else "legacy"
                    self._wasd = cat.DRUNKDEER_WASD["A75Ansi"]
                elif sig == (11, 4, 3):
                    self.name = "DrunkDeer A75 Pro"
                    self._mode = "high" if fw >= 17 else "legacy"
                    self._wasd = cat.DRUNKDEER_WASD["A75Pro"]
                elif sig == (11, 4, 2):
                    self.name = "DrunkDeer A75 ISO"
                    self._mode = "high" if fw >= 25 else "legacy"
                    self._wasd = cat.DRUNKDEER_WASD["A75Iso"]
                elif sig == (11, 3, 1):
                    self.name = "DrunkDeer G60"
                    self._wasd = cat.DRUNKDEER_WASD["G60"]
                elif sig in ((11, 2, 1), (15, 1, 1)):
                    self.name = "DrunkDeer G65"
                    self._wasd = cat.DRUNKDEER_WASD["G65"]
                elif sig == (11, 4, 5):
                    self.name = "DrunkDeer G75 ANSI"
                    self._wasd = cat.DRUNKDEER_WASD["G75Ansi"]
                elif sig == (11, 4, 7):
                    self.name = "DrunkDeer G75 JIS"
                    self._wasd = cat.DRUNKDEER_WASD["G75Jis"]
        except HidError:
            pass
        self.poll_wasd()

    def describe_mapping(self) -> str:
        return f"模式={self._mode} 槽位={self._wasd}"

    def poll_wasd(self):
        in_len = max(64, self.info["in_len"] or 64)
        out_len = max(64, self.info["out_len"] or 64)
        self._flush_stale(in_len, 4)
        req = bytearray(out_len)
        tq = qpc.now()
        if self._mode == "wide":
            req[0], req[1], req[2], req[3] = 0x04, 0xFD, 0x03, 0x01
            self._write_raw(bytes(req), 80)
            combined = [0] * 126
            seen = set()
            tf = None
            for _ in range(8):
                if len(seen) == 5:
                    break
                rep = self._read_raw(in_len, 80)
                if not rep or len(rep) < 64:
                    break
                if tf is None:
                    tf = qpc.now()
                if rep[0] == 4 and rep[1] == 0xFD and rep[2] == 6 and rep[3] < 5 and rep[3] not in seen:
                    ch = rep[3]
                    seen.add(ch)
                    cnt = 30 if ch < 4 else 6
                    for i in range(cnt):
                        combined[ch * 30 + i] = rep[4 + 2 * i] | (rep[5 + 2 * i] << 8)
            if len(seen) != 5:
                raise HidError("DrunkDeer Wide 帧不完整")
            out = {}
            for k, idx in self._wasd.items():
                raw = combined[idx]
                out[k] = 0 if raw < 40 else int(round(min(660, raw) / 660.0 * 3300))
            return out, tq, tf or qpc.now(), qpc.now()

        req[0], req[1], req[2], req[3] = 0x04, 0xB6, 0x03, 0x01
        self._write_raw(bytes(req), 80)
        chunks: dict[int, bytes] = {}
        tf = None
        for _ in range(5):
            if len(chunks) == 3:
                break
            rep = self._read_raw(in_len, 80)
            if not rep or len(rep) < 64:
                break
            if tf is None:
                tf = qpc.now()
            if rep[0] == 4 and rep[1] == 0xB7 and rep[4] < 3 and rep[4] not in chunks:
                chunks[rep[4]] = rep[5:64]
        if len(chunks) != 3:
            raise HidError("DrunkDeer B7 帧不完整")
        blob = chunks[0] + chunks[1] + chunks[2]
        full_scale = 200 if self._mode == "high" else 40
        floor = 2 if self._mode == "high" else 1
        out = {}
        for k, idx in self._wasd.items():
            raw = blob[idx]
            out[k] = 0 if raw < floor else int(round(min(full_scale, raw) / float(full_scale) * 4000))
        return out, tq, tf or qpc.now(), qpc.now()


# ================================================================= 6. NuPhy HE & DrunkDeer-on-NuPhy (0x19F5)
class NuphyStreamDriver(BaseAnalogDriver):
    def __init__(self, info: dict):
        is_dd = info["pid"] in (0xFB3E, 0xFB5E, 0xFB5C, 0xFB63, 0xFB50, 0xFB42, 0xFB7B)
        label = info["product"] or ("DrunkDeer (NuPhy Platform)" if is_dd else "NuPhy HE")
        super().__init__(info, label, 4.00)
        self.is_dd = is_dd
        self.protocol_name = "DrunkDeer A0 Stream (0x19F5)" if is_dd else "NuPhy A0 Stream (16-bit)"
        self._full_scale = 400 if is_dd else (1600 if info["pid"] in (0x6120, 0xFEE0) else 800)
        self._cur = {k: 0 for k in WASD_HID}

    def open_and_prove(self) -> None:
        self.open_handle(access=mg.GENERIC_READ, prefer_exclusive=False)

    def poll_wasd(self):
        in_len = max(16, self.info["in_len"] or 65)
        tq = qpc.now()
        rep = self._read_raw(in_len, 8)
        tf = qpc.now()
        if rep is None:
            return dict(self._cur), tq, tf, tf
        p = rep[1:] if (len(rep) > 8 and rep[0] == 0) else rep
        if not p:
            return dict(self._cur), tq, tf, tf
        if self.is_dd and p[0] == 0xA1:
            self._cur = {k: 0 for k in WASD_HID}
        elif p[0] == 0xA0 and len(p) >= 8:
            if self.is_dd:
                if p[1] == 16 and p[2] == 0 and p[3] in HID_TO_WASD:
                    raw = min(400, (p[6] << 8) | p[7])
                    self._cur[HID_TO_WASD[p[3]]] = raw * 10
            else:
                sc = (p[2] << 8) | p[3]
                val = (p[4] << 8) | p[5]
                if sc in HID_TO_WASD and val <= self._full_scale:
                    self._cur[HID_TO_WASD[sc]] = int(round(val / float(self._full_scale) * 4000))
        return dict(self._cur), tq, tf, qpc.now()


# ================================================================= 7. Keychron HE & Lemokey HE
class KeychronDriver(BaseAnalogDriver):
    protocol_name = "Keychron / Lemokey QMK Analog (0xFF60:0x61)"

    def __init__(self, info: dict, model_name: str, layout_key: str):
        super().__init__(info, model_name, 3.80)
        self._lay = cat.KEYCHRON_LAYOUTS[layout_key]
        self._am_ver = 0
        self._bulk = False
        self._keys_order = ["W", "A", "S", "D"]
        self._kidx = 0

    def _recv_a9(self, subcmd: int, timeout_ms: int = 120) -> tuple[bytes, int]:
        in_len = max(33, self.info["in_len"] or 33)
        deadline = qpc.now() + timeout_ms * qpc.FREQ // 1000
        while True:
            rem = int((deadline - qpc.now()) * 1000 // qpc.FREQ)
            if rem <= 0:
                raise HidError(f"Keychron A9 {subcmd:02X} 超时")
            rep = self._read_raw(in_len, rem)
            if rep is None:
                continue
            tf = qpc.now()
            p = rep[1:] if len(rep) == 33 and rep[0] == 0 else rep
            if len(p) >= 3 and p[0] == 0xA9 and p[1] == subcmd:
                return p, tf

    def open_and_prove(self) -> None:
        self.open_handle(prefer_exclusive=False)
        self._flush_stale(max(33, self.info["in_len"] or 33))
        req = bytearray(max(33, self.info["out_len"] or 33))
        req[1], req[2] = 0xA9, 0x01
        self._write_raw(bytes(req), 80)
        p, _ = self._recv_a9(0x01, 150)
        self._am_ver = p[2]
        self._bulk = (p[-1] == 0x45)
        if not self._bulk and self.info["pid"] in (0x0E60, 0x0B20, 0x0B40):
            raise HidError(f"{self.name} 需要 FAR 固件才能读取实时行程")
        self.poll_wasd()

    def describe_mapping(self) -> str:
        return f"协议版本={self._am_ver} 批量={self._bulk} 坐标={self._lay['wasd']}"

    def poll_wasd(self):
        out_len = max(33, self.info["out_len"] or 33)
        in_len = max(33, self.info["in_len"] or 33)
        self._flush_stale(in_len, 4)
        tq = qpc.now()
        if self._bulk:
            req = bytearray(out_len)
            req[1], req[2] = 0xA9, 0x31
            self._write_raw(bytes(req), 80)
            slots = self._lay["rows"] * self._lay["cols"]
            frags = slots // 30 + 1
            blob = bytearray()
            tf = None
            for _ in range(frags):
                p, t1 = self._recv_a9(0x31, 100)
                if tf is None:
                    tf = t1
                blob += p[2:32]
            out = {}
            for k, (_, _, idx) in self._lay["wasd"].items():
                raw = blob[idx]
                out[k] = 0 if raw < 5 else int(round(min(235, raw) / 235.0 * 3800))
            return out, tq, tf or qpc.now(), qpc.now()

        k = self._keys_order[self._kidx]
        self._kidx = (self._kidx + 1) % 4
        row, col, _ = self._lay["wasd"][k]
        req = bytearray(out_len)
        req[1], req[2], req[3], req[4] = 0xA9, 0x30, row, col
        self._write_raw(bytes(req), 80)
        p, tf = self._recv_a9(0x30, 80)
        t_idx = 6 if self._am_ver >= 4 else 3
        raw = p[t_idx] if len(p) > t_idx else 0
        um = 0 if raw < 5 else int(round(min(235, raw) / 235.0 * 3800))
        return {k: um}, tq, tf, qpc.now()


# ================================================================= 8. Razer Huntsman Analog (V2 / V3 Pro)
class RazerAnalogDriver(BaseAnalogDriver):
    protocol_name = "Razer Huntsman Analog Stream"

    def __init__(self, info: dict, model_name: str, v3: bool):
        super().__init__(info, model_name, 4.00)
        self.v3 = v3
        self.report_id = 11 if v3 else 7
        self._cur = {k: 0 for k in WASD_HID}

    def open_and_prove(self) -> None:
        self.open_handle(access=mg.GENERIC_READ, prefer_exclusive=False)

    def poll_wasd(self):
        in_len = max(32, self.info["in_len"] or 64)
        tq = qpc.now()
        rep = self._read_raw(in_len, 8)
        tf = qpc.now()
        if rep is None or len(rep) < 4 or rep[0] != self.report_id:
            return dict(self._cur), tq, tf, tf
        nxt = {k: 0 for k in WASD_HID}
        step = 3 if self.v3 else 2
        i = 1
        while i + step <= len(rep):
            sc = rep[i]
            if sc == 0:
                break
            val = rep[i + 1]
            if sc in RAZER_TO_WASD:
                nxt[RAZER_TO_WASD[sc]] = int(round(val / 255.0 * 4000))
            i += step
        self._cur = nxt
        return dict(self._cur), tq, tf, qpc.now()


# ================================================================= 9. RongYuan Feature Snapshot (0x3151/...)
class RongYuanFeatureDriver(BaseAnalogDriver):
    protocol_name = "RongYuan Feature Snapshot (0x8F/0xE5)"

    def __init__(self, info: dict):
        super().__init__(info, info["product"] or "RongYuan Magnetic Keyboard", 4.00)
        self.board_id = 0
        self.units = 100
        self._pages: dict[int, list[tuple[str, int]]] = {}
        self._page_list: list[int] = []
        self._pidx = 0

    @staticmethod
    def _req(cmd: int, a: int = 0, b: int = 0, page: int = 0) -> bytes:
        r = bytearray(65)
        r[1], r[2], r[3], r[4] = cmd, a, b, page
        s = sum(r[1:8]) & 0xFF
        r[8] = (255 - s) & 0xFF
        if cmd in (0xE5, 0x8A):
            for i in range(9, 65):
                r[i] = 0xFF
        return bytes(r)

    def _query(self, req: bytes, check_fn, timeout_ms: int = 60):
        tx = (C.c_ubyte * 65).from_buffer_copy(req)
        tq = qpc.now()
        if not _hid.HidD_SetFeature(self.h, tx, 65):
            raise HidError("HidD_SetFeature 失败：" + mg._err_text(C.get_last_error()))
        rx = (C.c_ubyte * 65)()
        deadline = tq + timeout_ms * qpc.FREQ // 1000
        is_travel = req[1] == 0xE5
        while True:
            C.memset(rx, 0, 65)
            if not _hid.HidD_GetFeature(self.h, rx, 65):
                raise HidError("HidD_GetFeature 失败：" + mg._err_text(C.get_last_error()))
            tf = qpc.now()
            b = bytes(rx)
            echo = is_travel and b[1:9] == req[1:9]
            if not echo and check_fn(b):
                return b, tq, tf, qpc.now()
            if qpc.now() >= deadline:
                raise HidError(f"RongYuan 命令 0x{req[1]:02X} 超时")

    def open_and_prove(self) -> None:
        self.open_handle(prefer_exclusive=True)
        b, *_ = self._query(self._req(0x8F), lambda x: x[0] == 0 and x[1] == 0x8F and any(x[2:6]), 100)
        board = b[2] | (b[3] << 8) | (b[4] << 16) | (b[5] << 24)
        spec = cat.RONGYUAN_BOARDS.get(board)
        if not spec:
            raise HidError(f"未收录的荣源板型 ID {board}")
        self.board_id = board
        self.name = spec["name"]
        self.range_mm = spec["range_um"] / 1000.0
        ver = b[8] | (b[9] << 8)
        try:
            fb, *_ = self._query(self._req(0xE6), lambda x: x[0] == 0 and x[1] == 0xE6 and x[2] == 0xAA, 60)
            self.units = (100, 200, 1000)[fb[3]] if fb[3] < 3 else 100
        except HidError:
            self.units = 200 if ver >= 0x500 else (100 if ver >= 0x300 else 10)
        pages: dict[int, list[tuple[str, int]]] = {}
        for k, slot in spec["wasd"].items():
            pages.setdefault(slot // 32, []).append((k, slot % 32))
        self._pages = pages
        self._page_list = sorted(pages)
        self.poll_wasd()

    def describe_mapping(self) -> str:
        return f"Board={self.board_id} 精度=1/{self.units}mm 页={self._pages}"

    def poll_wasd(self):
        page = self._page_list[self._pidx]
        self._pidx = (self._pidx + 1) % len(self._page_list)
        req = self._req(0xE5, 0xFE, 1, page)
        lim = 6 * self.units

        def _ok(x: bytes) -> bool:
            if x[0] != 0:
                return False
            for i in range(32):
                if (x[1 + 2 * i] | (x[2 + 2 * i] << 8)) > lim:
                    return False
            return True

        b, tq, tf, td = self._query(req, _ok, 60)
        out: dict[str, int] = {}
        for k, idx in self._pages[page]:
            raw = b[1 + 2 * idx] | (b[2 + 2 * idx] << 8)
            out[k] = int(round(raw * 1000.0 / self.units))
        return out, tq, tf, td


# ================================================================= 统一自动探测与连接
KEYCHRON_PID_MAP = {
    (0x3434, 0x0E60): ("Keychron K6 HE ANSI", "k6_ansi"),
    (0x3434, 0x0B20): ("Keychron Q2 HE ANSI", "q2_ansi"),
    (0x3434, 0x0B40): ("Keychron Q4 HE ANSI", "q4_ansi"),
    (0x3434, 0x0B10): ("Keychron Q1 HE", "keychron_q1_he"),
    (0x3434, 0x0B11): ("Keychron Q1 HE ISO", "keychron_q1_he"),
    (0x3434, 0x0B12): ("Keychron Q1 HE JIS", "keychron_q1_he"),
    (0x3434, 0x0B30): ("Keychron Q3 HE", "keychron_q3_he"),
    (0x3434, 0x0B50): ("Keychron Q5 HE", "keychron_q5_he"),
    (0x3434, 0x0E20): ("Keychron K2 HE", "keychron_k2_he"),
    (0x3434, 0x0E21): ("Keychron K2 HE ISO", "keychron_k2_he"),
    (0x3434, 0x0E22): ("Keychron K2 HE JIS", "keychron_k2_he"),
    (0x3434, 0x0E40): ("Keychron K4 HE ANSI", "keychron_k4_he_ansi"),
    (0x362D, 0x0610): ("Lemokey P1 HE ANSI", "lemokey_p1_he_ansi"),
    (0x362D, 0x0611): ("Lemokey P1 HE ISO", "lemokey_p1_he_iso"),
}

MADLIONS_60_PIDS = {0x1053, 0x1054, 0x1055, 0x1056, 0x105D}
MADLIONS_68_PIDS = {0x1058, 0x1059, 0x105A, 0x105C, 0x10A7}

DRUNKDEER_NAMES = {
    0x2382: "DrunkDeer G65",
    0x2383: "DrunkDeer A75 / A75 Pro / Ultra",
    0x2384: "DrunkDeer G60",
    0x2386: "DrunkDeer G75 ANSI",
    0x2391: "DrunkDeer G75 JIS",
}

RAZER_MODELS = {
    0x0266: ("Razer Huntsman V2 Analog", False),
    0x0282: ("Razer Huntsman Mini Analog", False),
    0x02A6: ("Razer Huntsman V3 Pro", True),
    0x02A7: ("Razer Huntsman V3 Pro TKL", True),
    0x02B0: ("Razer Huntsman V3 Pro Mini", True),
}


def discover_candidates(infos: list[dict] | None = None) -> list[BaseAnalogDriver]:
    """扫描本机全部 HID 接口，按 HallJoy 优先级返回匹配的候选磁轴键盘驱动实例列表（绝不向未知设备发探测包）。"""
    infos = infos if infos is not None else mg.enumerate_all()
    drivers: list[BaseAnalogDriver] = []

    # 1. JingTai V1 (精确 VID + PID + Product + FFA0:0001 + 65B)
    for i in infos:
        if i["usage_page"] == 0xFFA0 and i["usage"] == 1 and i["in_len"] == 65 and i["out_len"] == 65:
            prod_up = i["product"].upper()
            for spec in cat.JINGTAI_V1_IDENTITIES:
                if i["vid"] == spec["vid"] and i["pid"] == spec["pid"] and prod_up == spec["product"]:
                    drivers.append(JingTaiV1Driver(i, spec))
                    break

    # 2. SparkPlayJoy 6x21 (AULA WIN60/68 HE, HERO68 HE PRO, GravaStar V75)
    for i in infos:
        if i["usage_page"] == 0xFFA0 and i["usage"] == 1 and i["in_len"] == 65 and i["out_len"] == 65:
            for spec in cat.AULA_6X21_IDENTITIES:
                if i["vid"] == spec["vid"] and i["pid"] == spec["pid"]:
                    drivers.append(JingTaiV1Driver(i, spec))
                    break

    # 3. SparkLink V2 (FFB0:0001 + HallJoy 555 款官方白名单，严禁裸扫 FFB0 以免重置赛睿)
    for i in infos:
        key32 = (i["vid"] << 16) | i["pid"]
        if i["usage_page"] == 0xFFB0 and i["usage"] == 1 and key32 in cat.SPARKLINK_V2_IDS:
            if (i["in_len"] or 0) >= 64 and (i["out_len"] or 0) >= 64:
                drivers.append(SparkLinkV2Driver(i))

    # 4. Wooting V2 (0xFF53) 优先于 V1 (0xFF54)
    for up, is_v2 in ((0xFF53, True), (0xFF54, False)):
        for i in infos:
            if i["vid"] in (0x31E3, 0x03EB) and i["usage_page"] == up:
                drivers.append(WootingDriver(i, is_v2))

    # 5. Madlions (0x373B, FF60:0061)
    for i in infos:
        if i["vid"] == 0x373B and i["usage_page"] == 0xFF60 and i["usage"] == 0x61:
            if i["pid"] in MADLIONS_60_PIDS:
                drivers.append(MadlionsDriver(i, "Madlions MAD60HE", "mad60he"))
            elif i["pid"] in MADLIONS_68_PIDS:
                nm = "Madlions MAD68R" if i["pid"] == 0x10A7 else "Madlions MAD68HE"
                drivers.append(MadlionsDriver(i, nm, "mad68he"))

    # 6. DrunkDeer (0x352D, 64B Vendor/ReportID 4)
    for i in infos:
        if i["vid"] == 0x352D and i["in_len"] == 64 and i["out_len"] == 64:
            nm = DRUNKDEER_NAMES.get(i["pid"]) or (i["product"] or f"DrunkDeer ({i['pid']:04X})")
            drivers.append(DrunkDeerDriver(i, nm))

    # 7. Keychron HE & Lemokey HE (FF60:0061)
    for i in infos:
        if i["usage_page"] == 0xFF60 and i["usage"] == 0x61 and (i["vid"], i["pid"]) in KEYCHRON_PID_MAP:
            nm, lk = KEYCHRON_PID_MAP[(i["vid"], i["pid"])]
            drivers.append(KeychronDriver(i, nm, lk))

    # 8. NuPhy HE & DrunkDeer-on-NuPhy (0x19F5, UP=1, U=0)
    for i in infos:
        if i["vid"] == 0x19F5 and i["usage_page"] == 0x0001 and i["usage"] == 0x0000 and (i["in_len"] or 0) >= 8:
            drivers.append(NuphyStreamDriver(i))

    # 9. Razer Huntsman Analog (0x1532)
    for i in infos:
        if i["vid"] == 0x1532 and i["pid"] in RAZER_MODELS:
            nm, is_v3 = RAZER_MODELS[i["pid"]]
            min_in = 46 if is_v3 else 23
            if (i["in_len"] or 0) >= min_in and i["usage_page"] in (0x0001, 0xFF00, 0x000C):
                drivers.append(RazerAnalogDriver(i, nm, is_v3))

    # 10. RongYuan Feature Snapshot (UsagePage FFFF/FF00, Usage 2, Feature 65B)
    for i in infos:
        if ((i["vid"], i["pid"]) in cat.RONGYUAN_CANDIDATE_IDS
                and i["usage_page"] in (0xFFFF, 0xFF00) and i["usage"] == 2 and i["feat_len"] == 65):
            drivers.append(RongYuanFeatureDriver(i))

    return drivers


def open_any_keyboard() -> BaseAnalogDriver:
    """自动识别并握手本机接入的任意支持款磁轴键盘。"""
    infos = mg.enumerate_all()
    cands = discover_candidates(infos)
    if not cands:
        vendors = [
            f"{i['vid']:04X}:{i['pid']:04X}(UP={i['usage_page']:04X}, '{i['product']}')"
            for i in infos
            if i["usage_page"] >= 0xFF00 and i["product"]
        ]
        hint = ("；检测到的自定义 HID 设备: " + ", ".join(vendors[:6])) if vendors else ""
        raise HidError("未识别到已支持的磁轴键盘（请确认使用有线 USB 连接，若为未知新型号请运行菜单【枚举 HID 接口】定位）" + hint)

    errors = []
    for drv in cands:
        try:
            drv.open_and_prove()
            return drv
        except HidError as e:
            drv.close()
            errors.append(f"{drv.name}: {e}")
    raise HidError("发现候选磁轴键盘但握手未通过 -> " + " | ".join(errors))


def peek_connected_summary() -> str:
    """无阻塞快速摘要（用于主菜单顶部展示当前插入的键盘型号，不长时间占用接口）。"""
    cands = discover_candidates()
    if not cands:
        return "未检测到已适配磁轴键盘（请确认有线连接，或用菜单查看 HID 接口）"
    seen = []
    for d in cands:
        tag = f"{d.name} [{d.protocol_name}, 默认量程 {d.range_mm:.2f}mm]"
        if tag not in seen:
            seen.append(tag)
    return " / ".join(seen)
