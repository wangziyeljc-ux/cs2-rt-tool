"""多品牌磁轴键盘硬件 HID 读数自检（基于本地 HallJoy 开源协议库自动识别）。

用法：
  python hid_selftest.py                 自动识别当前接入的磁轴键盘 + 15 秒 W/A/S/D 实时行程自检
  python hid_selftest.py --seconds 20    实时显示 20 秒
  python hid_selftest.py --raw           同时打印每个原始报文（hex）
  python hid_selftest.py --enum-all      枚举本机全部 HID 接口（定位未知新型号接口用）
  python hid_selftest.py --listen VID:PID[:UP] --seconds 10
                                         只读监听某接口主动上报的原始输入报文（绝不发送猜测命令）
"""
from __future__ import annotations

import argparse
import ctypes as C
import sys
import time

import console_guard
import hid_universal as hu
import mg75pro as mg
import qpc

console_guard.init_console()


def hexs(b: bytes) -> str:
    return " ".join(f"{x:02X}" for x in b)


def enum_all() -> int:
    infos = mg.enumerate_all()
    cands = {d.info["path"]: d for d in hu.discover_candidates(infos)}
    print(f"共 {len(infos)} 个 HID 接口：")
    print(f"{'VID:PID':10} {'UP:U':10} {'in':>4} {'out':>4} {'feat':>4}  {'厂商 / 产品'}")
    for i in sorted(infos, key=lambda x: (x["vid"], x["pid"], x["usage_page"])):
        d = cands.get(i["path"])
        mark = f"  <== 已适配 [{d.name} | {d.protocol_name}]" if d else ""
        print(f"{i['vid']:04X}:{i['pid']:04X}  {i['usage_page']:04X}:{i['usage']:04X}  {i['in_len']:>4} "
              f"{i['out_len']:>4} {i['feat_len']:>4}  {i['manufacturer']} / {i['product']}{mark}")
    return 0


def listen(spec: str, seconds: float) -> int:
    parts = [int(x, 16) for x in spec.split(":")]
    if len(parts) < 2:
        print("格式：VID:PID[:USAGEPAGE]")
        return 2
    cands = [i for i in mg.enumerate_all() if i["vid"] == parts[0] and i["pid"] == parts[1]
             and (len(parts) < 3 or i["usage_page"] == parts[2])]
    if not cands:
        print("未找到匹配接口")
        return 1
    k32 = mg._k32
    for info in cands:
        print(f"监听 {info['vid']:04X}:{info['pid']:04X} UP={info['usage_page']:04X} in={info['in_len']}  {info['path']}")
        h = k32.CreateFileW(info["path"], mg.GENERIC_READ, mg.FILE_SHARE_READ | mg.FILE_SHARE_WRITE, None,
                            mg.OPEN_EXISTING, mg.FILE_FLAG_OVERLAPPED, None)
        if h in (None, mg.INVALID_HANDLE):
            print("  无法以只读共享方式打开：", mg._err_text(C.get_last_error()), "（键盘/鼠标主接口被系统独占属正常）")
            continue
        dev = mg.Mg75Pro(info)
        dev.h = h
        dev._ev_r = k32.CreateEventW(None, True, False, None)
        dev._ev_w = k32.CreateEventW(None, True, False, None)
        size = max(1, info["in_len"])
        rbuf = (C.c_ubyte * size)()
        end = time.perf_counter() + seconds
        count = 0
        try:
            while time.perf_counter() < end:
                C.memset(C.byref(dev._ov_r), 0, C.sizeof(dev._ov_r))
                k32.ResetEvent(dev._ev_r)
                dev._ov_r.hEvent = dev._ev_r
                n = mg.W.DWORD(0)
                if not k32.ReadFile(h, rbuf, size, None, C.byref(dev._ov_r)):
                    if C.get_last_error() != mg.ERROR_IO_PENDING:
                        print("  读失败", mg._err_text(C.get_last_error()))
                        break
                    if k32.WaitForSingleObject(dev._ev_r, 200) != 0:
                        k32.CancelIoEx(h, C.byref(dev._ov_r))
                        k32.GetOverlappedResult(h, C.byref(dev._ov_r), C.byref(n), True)
                        continue
                if k32.GetOverlappedResult(h, C.byref(dev._ov_r), C.byref(n), False):
                    count += 1
                    print(f"  {qpc.now_ms():14.3f}ms [{n.value}] {hexs(bytes(rbuf[:n.value]))}")
        finally:
            dev.close()
        print(f"  共 {count} 个报文")
    return 0


def bar(mm: float, full_mm: float = 3.5, width: int = 12) -> str:
    n = max(0, min(width, round(mm / max(1.0, full_mm) * width)))
    return "█" * n + "·" * (width - n)


def selftest(seconds: float, raw: bool) -> int:
    print("== 1/3 自动扫描本机磁轴键盘（HallJoy 多品牌协议库）==")
    infos = mg.enumerate_all()
    cands = hu.discover_candidates(infos)
    if not cands:
        print("FAIL：未检测到已支持的磁轴键盘厂商接口。")
        vendors = [i for i in infos if i["usage_page"] >= 0xFF00]
        if vendors:
            print("  本机检测到的厂商自定义 HID 接口（供定位实际型号，绝不盲发猜测指令）：")
            for i in vendors:
                print(f"    {i['vid']:04X}:{i['pid']:04X} UP={i['usage_page']:04X}:{i['usage']:04X} "
                      f"in={i['in_len']} out={i['out_len']} feat={i['feat_len']} "
                      f"'{i['manufacturer']} / {i['product']}'")
            v0 = vendors[0]
            print(f"  完整枚举命令：python hid_selftest.py --enum-all")
            print(f"  只读监听命令：python hid_selftest.py --listen {v0['vid']:04X}:{v0['pid']:04X}:{v0['usage_page']:04X} --seconds 10")
        else:
            print("  请确认键盘通过有线 USB 连接，且未处于纯蓝牙/无模拟通道的接收器模式。")
        return 1

    for c in cands:
        i = c.info
        print(f"  候选: {c.name} [{c.protocol_name}] ({i['vid']:04X}:{i['pid']:04X} UP={i['usage_page']:04X}:{i['usage']:04X})")

    print("== 2/3 打开厂商接口并执行只读协议握手 ==")
    drv = None
    for c in cands:
        if raw:
            c.raw_hook = lambda cmd, rep: print(f"    RX {hexs(rep)}")
        try:
            c.open_and_prove()
            drv = c
            break
        except hu.HidError as e:
            print(f"  候选 {c.name} 握手未通过：{e}")
            c.close()
    if drv is None:
        print("FAIL：所有候选接口握手均未通过（请先关闭键盘官方驱动客户端或网页驱动标签页后重试）。")
        return 1

    mode_str = "共享句柄" if drv.shared else "独占句柄"
    print(f"  PASS：已连接 {drv.name} | 协议: {drv.protocol_name} | {mode_str} | 量程: 0~{drv.range_mm:.2f} mm")
    print(f"  键位映射: {drv.describe_mapping()}")

    try:
        print(f"== 3/3 实时行程 {seconds:.0f}s（请把 W / A / S / D 四个键各按到底再松开）==")
        mins = {k: 9.9 for k in hu.WASD_HID}
        maxs = {k: 0.0 for k in hu.WASD_HID}
        cur = {k: 0.0 for k in hu.WASD_HID}
        prev_sample: dict[str, tuple[float, float]] = {}
        max_down = {k: 0.0 for k in hu.WASD_HID}
        max_up = {k: 0.0 for k in hu.WASD_HID}
        samples_per_key = {k: 0 for k in hu.WASD_HID}
        ok = bad = 0
        t0 = qpc.now()
        last_t = None
        intervals = []
        last_print = 0.0
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            try:
                kv_um, tq, tf, td = drv.poll_wasd()
            except hu.HidError as e:
                bad += 1
                print(f"\n  读取中断：{e}，尝试重连…")
                drv.close()
                time.sleep(0.2)
                drv.open_and_prove()
                continue
            ok += 1
            t_ms = qpc.to_ms(tf)
            if last_t is not None:
                intervals.append(qpc.to_ms(tf - last_t))
            last_t = tf
            for k, um in kv_um.items():
                mm = um / 1000.0
                samples_per_key[k] += 1
                if k in prev_sample:
                    pt, pm = prev_sample[k]
                    if t_ms > pt:
                        rate = (mm - pm) / (t_ms - pt) * 1000.0
                        if rate > max_down[k]:
                            max_down[k] = rate
                        elif -rate > max_up[k]:
                            max_up[k] = -rate
                prev_sample[k] = (t_ms, mm)
                cur[k] = mm
                mins[k] = min(mins[k], mm)
                maxs[k] = max(maxs[k], mm)
            now = time.perf_counter()
            if now - last_print > 0.05 and not raw:
                last_print = now
                dur_s = max(1e-9, qpc.to_ms(qpc.now() - t0) / 1000.0)
                avg_hz = sum(samples_per_key.values()) / 4.0 / dur_s
                print("\r  " + "  ".join(f"{k} {cur[k]:4.2f}mm {bar(cur[k], drv.range_mm)}" for k in hu.WASD_HID)
                      + f"  | 每键 {avg_hz:5.1f} Hz", end="", flush=True)
        print()
        dur = max(1e-9, qpc.to_ms(qpc.now() - t0) / 1000.0)
        intervals.sort()
        print("== 结果 ==")
        print(f"  识别型号: {drv.name} ({drv.protocol_name})")
        print(f"  采样事务 成功 {ok} 失败 {bad}；每键平均采样率 {sum(samples_per_key.values()) / 4.0 / dur:.1f} Hz")
        if intervals:
            print(f"  事务间隔 中位 {intervals[len(intervals) // 2]:.2f} ms  P99 {intervals[int(len(intervals) * 0.99)]:.2f} ms")
        for k in hu.WASD_HID:
            print(f"  {k}: 最小 {mins[k]:.3f} mm  最大 {maxs[k]:.3f} mm  峰值下压 {max_down[k]:5.0f} mm/s  "
                  f"峰值回弹 {max_up[k]:5.0f} mm/s  （量程 0~{drv.range_mm:.2f} mm）")
        passed = bad == 0 and all(maxs[k] > 1.8 for k in hu.WASD_HID)
        print("  自检结论：", "PASS（四个键均正常输出毫米行程！）" if passed else
              "未全部按到底（若某键最大值 < 1.8mm，说明自检期间未按压该键，重测时按到底即可）")
        return 0 if passed else 3
    finally:
        drv.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--enum-all", action="store_true")
    ap.add_argument("--listen", metavar="VID:PID[:UP]")
    ap.add_argument("--seconds", type=float, default=15)
    ap.add_argument("--raw", action="store_true")
    a = ap.parse_args()
    if a.enum_all:
        return enum_all()
    if a.listen:
        return listen(a.listen, a.seconds)
    return selftest(a.seconds, a.raw)


if __name__ == "__main__":
    sys.exit(main())
