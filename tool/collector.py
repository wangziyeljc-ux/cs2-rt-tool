"""实时双流采集器：多品牌磁轴键盘 HID 真实毫米行程 + CS2 本地创意工坊 UDP 速度/开枪流。

  python collector.py baseline                        静息/触底基线采集（只需键盘）
  python collector.py record                          正式采集，满 150 次有效急停自动停止并计算推荐参数（零 Y/N 弹窗）
  python collector.py record --target-shots 150 --min-shots 30 --port 27999
"""
from __future__ import annotations

import argparse
import json
import msvcrt
import os
import queue
import socket
import statistics
import sys
import threading
import time
from collections import deque

import console_guard
import hid_universal as hu
import qpc
import strafe_core as core

console_guard.init_console()
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")


class Writer(threading.Thread):
    def __init__(self, path: str):
        super().__init__(daemon=True)
        self.path = path
        self.q: queue.Queue = queue.Queue()
        self.f = open(path, "w", encoding="utf-8", newline="\n")
        self._stop_evt = threading.Event()

    def put(self, rec: dict) -> None:
        self.q.put(rec)

    def run(self) -> None:
        last_flush = time.perf_counter()
        while not (self._stop_evt.is_set() and self.q.empty()):
            try:
                rec = self.q.get(timeout=0.2)
                self.f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
            except queue.Empty:
                pass
            if time.perf_counter() - last_flush > 0.5:
                self.f.flush()
                last_flush = time.perf_counter()
        self.f.flush()
        self.f.close()

    def close(self) -> None:
        self._stop_evt.set()
        self.join(timeout=5)


class HidThread(threading.Thread):
    def __init__(self, kb: dict, writer: Writer | None, stop: threading.Event):
        super().__init__(daemon=True)
        self.kb, self.writer, self.stop = kb, writer, stop
        self.ok = self.fail = 0
        self.key_samples = 0
        self.connected = False
        self.last_error = ""
        self.device_name = "未连接"
        self.protocol_name = ""
        self.range_mm = core.FULL_MM

    def run(self) -> None:
        while not self.stop.is_set():
            try:
                drv = hu.open_any_keyboard()
            except hu.HidError as e:
                self.connected = False
                if str(e) != self.last_error:
                    self.last_error = str(e)
                    print(f"\n[键盘 HID] {e}（2 秒后自动重试）", flush=True)
                self.stop.wait(2.0)
                continue

            self.connected = True
            self.last_error = ""
            self.device_name = drv.name
            self.protocol_name = drv.protocol_name
            self.range_mm = drv.range_mm
            if self.writer:
                self.writer.put({
                    "s": "kb_map", "q": qpc.now(),
                    "kb_name": drv.name, "kb_protocol": drv.protocol_name,
                    "range_um": drv.range_um, "vid": drv.info["vid"], "pid": drv.info["pid"],
                    "mapping": drv.describe_mapping(),
                })
            print(f"\n[键盘 HID] 已识别并握手：{drv.name} [{drv.protocol_name}，量程 0~{drv.range_mm:.2f}mm]", flush=True)
            prev_kt: dict[str, tuple[float, float]] = {}
            try:
                while not self.stop.is_set():
                    kv_um, tq, tf, td = drv.poll_wasd()
                    self.range_mm = drv.range_mm
                    t_ms = qpc.to_ms(tf)
                    rec = {"s": "kb", "q0": tq, "q": tf, "q1": td}
                    for k, um in kv_um.items():
                        mm = um / 1000.0
                        vel = 0.0
                        if k in prev_kt:
                            pt, pm = prev_kt[k]
                            if t_ms > pt:
                                vel = (mm - pm) / (t_ms - pt) * 1000.0
                        prev_kt[k] = (t_ms, mm)
                        rec[k] = um
                        rec["v" + k] = round(vel, 1)
                        self.kb[k].add(t_ms, mm)
                        self.key_samples += 1
                    if self.writer:
                        self.writer.put(rec)
                    self.ok += 1
            except hu.HidError as e:
                self.fail += 1
                print(f"\n[键盘 HID] 会话中断：{e}，正在自动重连…", flush=True)
            finally:
                drv.close()
                self.connected = False


class UdpThread(threading.Thread):
    def __init__(self, port: int, ticks: core.TickStream, fires: deque, writer: Writer, stop: threading.Event,
                 cfg: core.MoveCfg):
        super().__init__(daemon=True)
        self.port, self.ticks, self.fires, self.writer, self.stop, self.cfg = port, ticks, fires, writer, stop, cfg
        self.n_tick = self.n_fire = 0
        self.meta: dict = {}
        self.slot = None
        self.transport_ms: deque = deque(maxlen=512)
        self.freq_ok = None
        self.bind_error = ""

    def run(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1048576)
            sock.bind(("127.0.0.1", self.port))
        except OSError as e:
            self.bind_error = f"无法监听 UDP 端口 127.0.0.1:{self.port}（{e}）——请检查是否已打开了另一个测算窗口！"
            sock.close()
            return
        sock.settimeout(0.2)
        while not self.stop.is_set():
            try:
                data, _ = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                continue
            rx = qpc.now()
            try:
                pkt = json.loads(data)
            except ValueError:
                continue
            rec = {"s": "cs2", "rq": rx}
            rec.update(pkt)
            self.writer.put(rec)
            typ = pkt.get("t")
            if typ == "meta":
                self.meta = pkt
                self.freq_ok = int(pkt.get("f", 0)) == qpc.FREQ
                self.cfg.update_from_meta(pkt)
                continue
            q = pkt.get("q")
            if q is None:
                continue
            self.transport_ms.append(qpc.to_ms(rx - q))
            t = qpc.to_ms(q)
            if typ == "tick":
                if self.slot is None:
                    self.slot = pkt.get("sl")
                if pkt.get("sl") != self.slot:
                    continue
                self.ticks.add(core.Tick(t, pkt["vx"], pkt["vy"], pkt["sp"], pkt["og"], pkt["yaw"], pkt["b"]))
                self.n_tick += 1
            elif typ == "fire":
                if self.slot is not None and pkt.get("sl") != self.slot:
                    continue
                self.n_fire += 1
                self.fires.append((t, float(pkt.get("sp", 0.0)), str(pkt.get("w", ""))))
        sock.close()


def ensure_data_dir() -> str:
    d = os.path.abspath(DATA_DIR)
    os.makedirs(d, exist_ok=True)
    return d


# ----------------------------------------------------------------- baseline
def summarize(vals: list[float]) -> dict:
    return {"n": len(vals), "mean": statistics.fmean(vals), "std": statistics.pstdev(vals) if len(vals) > 1 else 0.0,
            "p1": core.pct(vals, 0.01), "p50": core.pct(vals, 0.5), "p99": core.pct(vals, 0.99),
            "max": max(vals), "min": min(vals)}


def collect(kb: dict, key_list, seconds: float, settle: float = 0.0) -> dict:
    t_start = qpc.now_ms() + settle * 1000
    t_end = t_start + seconds * 1000
    while qpc.now_ms() < t_end:
        left = (t_end - qpc.now_ms()) / 1000
        cur = "  ".join(f"{k} {kb[k].v[-1] if len(kb[k]) else 0:4.2f}" for k in core.KEYS)
        print(f"\r    剩余 {left:4.1f}s   {cur}   ", end="", flush=True)
        time.sleep(0.05)
    print()
    out = {}
    for k in key_list:
        i0, i1 = kb[k].span(t_start, t_end)
        out[k] = kb[k].v[i0:i1]
    return out


def baseline_mode(args) -> int:
    d = ensure_data_dir()
    stamp = time.strftime("%Y%m%d_%H%M%S")
    writer = Writer(os.path.join(d, f"baseline_{stamp}.jsonl"))
    writer.start()
    kb = {k: core.Series() for k in core.KEYS}
    stop = threading.Event()
    hid = HidThread(kb, writer, stop)
    hid.start()
    try:
        t0 = time.perf_counter()
        while not hid.connected:
            if time.perf_counter() - t0 > 15:
                print("15 秒内未能连接磁轴键盘，退出基线采集。")
                return 1
            time.sleep(0.1)
        writer.put({"s": "session", "kind": "baseline", "freq": qpc.FREQ, "start_qpc": qpc.now(),
                    "kb_name": hid.device_name, "kb_protocol": hid.protocol_name,
                    "range_um": int(round(hid.range_mm * 1000)), "version": 2})
        print(f"\n当前键盘：{hid.device_name}（量程 0~{hid.range_mm:.2f} mm）")
        print("【阶段 1/2 静息悬停】把手指像打游戏一样自然搭在 W/A/S/D 上，不要主动按下。3 秒后开始，采集 15 秒。")
        hover = collect(kb, core.KEYS, 15, settle=3)
        bottom = {}
        for k in core.KEYS:
            print(f"【阶段 2/2 触底】把 {k} 按到底并保持（手指像平时一样用力），2 秒后开始，采集 4 秒。")
            raw = collect(kb, [k], 4, settle=2)[k]
            mx = max(raw) if raw else 0.0
            plateau = [v for v in raw if v >= 0.8 * mx] if (raw and mx > 0.5) else raw
            bottom[k] = plateau
        range_mm = max(hid.range_mm, core.ceil_step(max((max(v) for v in bottom.values() if v), default=hid.range_mm), 0.05))
        res = {"created": stamp, "keyboard": hid.device_name, "protocol": hid.protocol_name,
               "range_mm": range_mm,
               "hover": {k: summarize(v) for k, v in hover.items() if v},
               "bottom": {k: summarize(v) for k, v in bottom.items() if v}}
        bad = [k for k in core.KEYS if k not in res["hover"] or k not in res["bottom"]]
        if bad:
            print("采集失败的键：", bad)
            return 1
        low = [k for k in core.KEYS if res["bottom"][k]["p50"] < 2.0]
        if low:
            print(f"警告：{low} 触底阶段中位深度 < 2.0mm，可能没有按到底，建议重测。")
        writer.put({"s": "baseline", **res})
        path = os.path.join(d, f"baseline_{stamp}.json")
        for p in (path, os.path.join(d, "baseline_latest.json")):
            with open(p, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        print("\n基线结果：")
        for k in core.KEYS:
            h, b = res["hover"][k], res["bottom"][k]
            print(f"  {k}: 悬停 均值 {h['mean']:.3f} P99 {h['p99']:.3f} 最大 {h['max']:.3f} mm σ {h['std']:.4f} | "
                  f"触底 P1 {b['p1']:.3f} 中位 {b['p50']:.3f} 最大 {b['max']:.3f} mm 抖动 {b['p99'] - b['p1']:.3f}")
        print(f"已保存：{path}")
        return 0
    finally:
        stop.set()
        hid.join(timeout=3)
        writer.close()


def _drain_console_keys() -> None:
    while msvcrt.kbhit():
        msvcrt.getwch()


def _user_requested_settle() -> bool:
    """无须按 Ctrl+C（彻底规避批处理 Y/N 弹窗）：在窗口按 Q 或回车即可提前进入计算。"""
    hit = False
    while msvcrt.kbhit():
        ch = msvcrt.getwch()
        if ch in ("\r", "\n", "q", "Q"):
            hit = True
    return hit


# ----------------------------------------------------------------- record
def record_mode(args) -> int:
    target = max(args.min_shots, args.target_shots)
    d = ensure_data_dir()
    stamp = time.strftime("%Y%m%d_%H%M%S")
    path = os.path.join(d, f"session_{stamp}.jsonl")
    writer = Writer(path)
    writer.start()
    writer.put({"s": "session", "kind": "record", "freq": qpc.FREQ, "start_qpc": qpc.now(),
                "udp_port": args.port, "target_shots": target, "version": 2})
    kb = {k: core.Series() for k in core.KEYS}
    ticks = core.TickStream()
    fires: deque = deque()
    cfg = core.MoveCfg()
    stop = threading.Event()
    hid = HidThread(kb, writer, stop)
    udp = UdpThread(args.port, ticks, fires, writer, stop, cfg)
    hid.start()
    udp.start()
    time.sleep(0.25)
    if udp.bind_error:
        print(f"\n[错误] {udp.bind_error}")
        stop.set()
        writer.close()
        return 1

    _drain_console_keys()
    print(f"数据文件：{path}")
    print(f"目标样本：满 {target} 次有效急停后【全自动停止并直接计算推荐参数】（无需按 Ctrl+C，无 Y/N 提示！）")
    print(f"提前结算：打满 {args.min_shots} 次后，点一下本窗口按【回车】或【Q】也可随时提前生成参数。")
    pending: deque = deque()
    last_fire_t = -1e18
    prev_eval_tf = -1e18
    n_shot = n_valid = 0
    last_status = 0.0
    ks0, tick0, t_stat0 = 0, 0, time.perf_counter()
    try:
        while True:
            time.sleep(0.02)
            if udp.bind_error:
                print(f"\n[错误] {udp.bind_error}")
                break
            while fires:
                tf, sp, w = fires.popleft()
                burst = tf - last_fire_t < core.BURST_GAP_MS
                last_fire_t = tf
                if burst:
                    writer.put({"s": "shot", "tf": tf, "burst": True, "weapon": w})
                    continue
                pending.append((tf, sp, w))
            now = qpc.now_ms()
            while pending and pending[0][0] + core.POST_MS + 60 < now:
                tf, sp, w = pending.popleft()
                p_tf = prev_eval_tf
                prev_eval_tf = tf
                n_shot += 1
                kb_ok = all((kb[k].last_time() or 0) >= tf + core.POST_MS - 30 for k in core.KEYS)
                if not kb_ok:
                    print(f"\n#{n_shot:<3} 跳过：开枪时键盘行程流不完整（请确认磁轴键盘在线且已关闭官方驱动）")
                    writer.put({"s": "shot", "tf": tf, "valid": False, "reason": "kb_gap", "weapon": w})
                    continue
                shot, reason = core.build_shot(kb, ticks, tf, sp, w, prev_tf=p_tf)
                if shot is None:
                    print(f"\n#{n_shot:<3} {w}  开枪速度 {sp:6.1f} u/s | {reason}")
                    writer.put({"s": "shot", "tf": tf, "valid": False, "reason": reason, "weapon": w,
                                "fire_speed": sp})
                    continue
                n_valid += 1
                print(f"\n[{n_valid}/{target}] " + core.format_shot(n_valid, shot))
                writer.put({"s": "shot", "valid": True, **core.public_shot(shot)})
                if n_valid >= target:
                    print(f"\n\n[达成目标] 已集满 {n_valid}/{target} 次有效急停样本！自动停止录制并开始本地寻优计算……", flush=True)
                    break
            if n_valid >= target:
                break
            if _user_requested_settle():
                if n_valid >= args.min_shots:
                    print(f"\n\n[提前结算] 当前已采集 {n_valid} 次有效急停（≥{args.min_shots}），停止录制并开始计算……", flush=True)
                    break
                print(f"\n[提示] 当前有效急停 {n_valid} 次，还差 {args.min_shots - n_valid} 次才满最低计算要求（{args.min_shots} 次）；若确实要放弃退出请按 Ctrl+C。", flush=True)

            if time.perf_counter() - last_status > 2.5:
                el = time.perf_counter() - t_stat0
                hz = (hid.key_samples - ks0) / 4.0 / el if el > 0 else 0
                th = (udp.n_tick - tick0) / el if el > 0 else 0
                ks0, tick0, t_stat0 = hid.key_samples, udp.n_tick, time.perf_counter()
                tr = sorted(udp.transport_ms)
                lat = f"{tr[len(tr) // 2]:.2f}ms" if tr else "-"
                fq = {None: "等待CS2进图", True: "时钟同源OK", False: "!!时钟频率不一致"}[udp.freq_ok]
                kb_tag = f"{hid.device_name} {hz:5.1f}Hz" if hid.connected else "离线(等待连接)"
                print(f"\r[状态] 键盘: {kb_tag} | CS2: {th:4.1f}tick/s ({fq} {lat}) | "
                      f"有效急停进度: {n_valid}/{target}   ", end="", flush=True)
                last_status = time.perf_counter()
    except KeyboardInterrupt:
        print("\n收到中断信号，正在保存数据…")
    finally:
        stop.set()
        hid.join(timeout=3)
        udp.join(timeout=3)
        writer.close()

    print(f"已保存原始会话：{path}（有效急停样本 {n_valid} 次）")
    bl = os.path.join(d, "baseline_latest.json")
    if n_valid >= args.min_shots:
        import analyze
        use_bl = bl if os.path.exists(bl) else None
        if not use_bl:
            print("提示：未单独采集手指基线，正在从本次实盘稳态窗口自动提取静息悬停与触底基线……")
        return analyze.run(path, use_bl, mode=args.rt_mode, step=0.05, min_shots=args.min_shots)
    print(f"有效急停样本仅 {n_valid} 次（少于最低要求 {args.min_shots} 次），本次不生成参数。")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["baseline", "record"])
    ap.add_argument("--port", type=int, default=27999)
    ap.add_argument("--target-shots", type=int, default=150, help="集满多少次有效急停后自动停止并出参数（默认 150）")
    ap.add_argument("--min-shots", type=int, default=30, help="允许提前按回车结算的最少有效急停数（默认 30）")
    ap.add_argument("--rt-mode", choices=["standard", "continuous"], default="standard")
    a = ap.parse_args()
    return baseline_mode(a) if a.mode == "baseline" else record_mode(a)


if __name__ == "__main__":
    sys.exit(main())
