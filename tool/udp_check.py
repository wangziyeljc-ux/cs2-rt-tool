"""CS2 插件 UDP 验货脚本：确认插件在推送真实 tick 速度 / 开枪事件，并验证 QPC 同源。

  python udp_check.py               监听 20 秒
  python udp_check.py --seconds 60 --port 27999
进入 CS2（-insecure）本地地图后运行；期间左右走动并开几枪。
"""
from __future__ import annotations

import argparse
import json
import socket
import statistics
import sys
import time

import console_guard
import qpc

console_guard.init_console()
REQ_TICK = ("q", "tk", "ct", "sl", "vx", "vy", "vz", "sp", "og", "yaw", "b")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=27999)
    ap.add_argument("--seconds", type=float, default=20)
    a = ap.parse_args()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("127.0.0.1", a.port))
    except OSError as e:
        print(f"无法绑定 127.0.0.1:{a.port}：{e}（collector.py 是否正在运行？）")
        return 1
    sock.settimeout(0.5)
    print(f"监听 127.0.0.1:{a.port} {a.seconds:.0f} 秒……")
    n = {"tick": 0, "fire": 0, "meta": 0, "bad": 0}
    transport, tick_dt, tick_gap = [], [], []
    last_q = last_tk = None
    meta = None
    max_sp = 0.0
    end = time.perf_counter() + a.seconds
    last_print = 0.0
    while time.perf_counter() < end:
        try:
            data, _ = sock.recvfrom(4096)
        except socket.timeout:
            continue
        rx = qpc.now()
        try:
            p = json.loads(data)
        except ValueError:
            n["bad"] += 1
            continue
        t = p.get("t")
        if t == "meta":
            n["meta"] += 1
            meta = p
            continue
        if t == "tick":
            if any(k not in p for k in REQ_TICK):
                n["bad"] += 1
                continue
            n["tick"] += 1
            transport.append(qpc.to_ms(rx - p["q"]))
            if last_q is not None:
                tick_dt.append(qpc.to_ms(p["q"] - last_q))
                tick_gap.append(p["tk"] - last_tk)
            last_q, last_tk = p["q"], p["tk"]
            max_sp = max(max_sp, p["sp"])
            if time.perf_counter() - last_print > 0.1:
                last_print = time.perf_counter()
                print(f"\r  tick {p['tk']:>8}  速度 {p['sp']:7.2f} u/s  vx {p['vx']:8.2f} vy {p['vy']:8.2f}  "
                      f"on_ground {p['og']}  yaw {p['yaw']:7.2f}  buttons 0x{p['b']:X}     ", end="", flush=True)
        elif t == "fire":
            n["fire"] += 1
            print(f"\n  开枪 {p.get('w')}  tick {p.get('tk')}  开枪瞬间水平速度 {p.get('sp', 0):.2f} u/s")
        else:
            n["bad"] += 1
    print("\n== 结果 ==")
    print(f"  tick 包 {n['tick']}  开枪包 {n['fire']}  meta 包 {n['meta']}  异常包 {n['bad']}")
    ok = True
    if n["tick"] == 0:
        print("  FAIL：没有收到 tick 包。检查：CS2 以 -insecure 启动、已进入地图且角色存活、控制台 css_plugins list 有 StrafeTelemetry")
        return 1
    rate = 1000.0 / statistics.median(tick_dt) if tick_dt else 0.0
    print(f"  tick 速率 ≈ {rate:.1f}/s（按相邻 tick 间隔中位数计算，CS2 应为 64）")
    if tick_dt:
        print(f"  相邻 tick QPC 间隔 中位 {statistics.median(tick_dt):.2f} ms，tick 号跳变 {sum(1 for g in tick_gap if g != 1)} 次")
    if meta:
        same = int(meta.get("f", 0)) == qpc.FREQ
        ok &= same
        print(f"  插件 QPC 频率 {meta.get('f')}  本机 {qpc.FREQ}  -> {'同源 OK' if same else 'FAIL 不同源'}；"
              f"高精度 {meta.get('hr')}  地图 {meta.get('map')}")
        print(f"  服务器 cvar：sv_accelerate {meta.get('acc')} sv_friction {meta.get('fr')} sv_stopspeed {meta.get('ss')} "
              f"sv_maxspeed {meta.get('ms')} sv_accelerate_use_weapon_speed {meta.get('auws')}")
    else:
        ok = False
        print("  FAIL：未收到 meta 包")
    if transport:
        transport.sort()
        med = transport[len(transport) // 2]
        print(f"  插件打点→本端接收（同一 QPC 时钟）中位 {med:.3f} ms  P99 {transport[int(len(transport) * 0.99)]:.3f} ms  "
              f"最小 {transport[0]:.3f} ms")
        if transport[0] < -0.05 or med > 20:
            ok = False
            print("  FAIL：传输时间为负或过大，时钟不同源")
    print(f"  期间最高水平速度 {max_sp:.1f} u/s；{'请走动一下再测' if max_sp < 50 else 'OK'}")
    if n["fire"] == 0:
        print("  提示：期间没有开枪事件，建议开几枪再测")
    print("  验货结论：", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
