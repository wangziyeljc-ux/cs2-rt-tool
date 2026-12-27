"""急停分析核心：时间序列、开枪样本切片、键盘固件(触发/RT/死区)仿真、CS2 地面运动模型、参数反推。

所有时间单位为毫秒（由同一个 QPC 计数换算），行程单位 mm，速度单位 u/s（Hammer 单位/秒）。
"""
from __future__ import annotations

import bisect
import math
import statistics
from dataclasses import dataclass

FULL_MM = 3.5
KEYS = ("W", "A", "S", "D")
OPP = {"W": "S", "S": "W", "A": "D", "D": "A"}
# CounterStrikeSharp PlayerButtons: Forward=1<<3, Back=1<<4, Moveleft=1<<9, Moveright=1<<10
BTN_BIT = {"W": 1 << 3, "S": 1 << 4, "A": 1 << 9, "D": 1 << 10}
ZERO_EPS = 0.5            # u/s，低于此值视为水平速度已归零
TICK_MS = 1000.0 / 64.0   # CS2 固定 64 tick
PRE_MS = 700.0            # 开枪前分析窗口
POST_MS = 400.0           # 开枪后分析窗口
BURST_GAP_MS = 300.0      # 与上一枪间隔小于此值视为连发，不计入急停样本
MIN_STRAFE_SPEED = 60.0   # 开枪前最高速度低于此值视为原地开枪


# ----------------------------------------------------------------- 时间序列
class Series:
    """单调时间序列。写线程先 append v 再 append t，读线程以 len(t) 为准，可无锁并发。"""

    __slots__ = ("t", "v")

    def __init__(self):
        self.t: list[float] = []
        self.v: list[float] = []

    def add(self, t: float, v: float) -> None:
        self.v.append(v)
        self.t.append(t)

    def __len__(self):
        return len(self.t)

    def last_time(self):
        n = len(self.t)
        return self.t[n - 1] if n else None

    def span(self, t0: float, t1: float) -> tuple[int, int]:
        n = len(self.t)
        return bisect.bisect_left(self.t, t0, 0, n), bisect.bisect_right(self.t, t1, 0, n)

    def at(self, t: float):
        n = len(self.t)
        if n == 0:
            return None
        ts, vs = self.t, self.v
        i = bisect.bisect_left(ts, t, 0, n)
        if i <= 0:
            return vs[0]
        if i >= n:
            return vs[n - 1]
        t0, t1 = ts[i - 1], ts[i]
        if t1 <= t0:
            return vs[i]
        return vs[i - 1] + (t - t0) / (t1 - t0) * (vs[i] - vs[i - 1])

    def max_in(self, t0: float, t1: float):
        i0, i1 = self.span(t0, t1)
        return max(self.v[i0:i1]) if i1 > i0 else None

    def max_rate(self, t0: float, t1: float, sign: int):
        """窗口内最大下压(sign=+1)/回弹(sign=-1)速度 mm/s，用跨 2 个采样的差分抑制量化噪声。"""
        i0, i1 = self.span(t0, t1)
        best = 0.0
        ts, vs = self.t, self.v
        for i in range(max(i0, 2), i1):
            dt = ts[i] - ts[i - 2]
            if dt <= 0:
                continue
            r = sign * (vs[i] - vs[i - 2]) / dt * 1000.0
            if r > best:
                best = r
        return best


@dataclass(slots=True)
class Tick:
    t: float
    vx: float
    vy: float
    sp: float
    og: int
    yaw: float
    b: int


class TickStream:
    def __init__(self):
        self.t: list[float] = []
        self.items: list[Tick] = []

    def add(self, tk: Tick) -> None:
        self.items.append(tk)
        self.t.append(tk.t)

    def span(self, t0: float, t1: float) -> tuple[int, int]:
        n = len(self.t)
        return bisect.bisect_left(self.t, t0, 0, n), bisect.bisect_right(self.t, t1, 0, n)

    def last_time(self):
        n = len(self.t)
        return self.t[n - 1] if n else None


@dataclass
class MoveCfg:
    accel: float = 5.5
    friction: float = 5.2
    stopspeed: float = 80.0
    dt: float = 1.0 / 64.0

    def update_from_meta(self, m: dict) -> None:
        if m.get("acc", -1) > 0:
            self.accel = float(m["acc"])
        if m.get("fr", -1) > 0:
            self.friction = float(m["fr"])
        if m.get("ss", -1) > 0:
            self.stopspeed = float(m["ss"])


def local_components(vx: float, vy: float, yaw_deg: float) -> tuple[float, float]:
    """世界速度 -> (前向, 右向) 分量。Source: forward=(cos,sin), right=(sin,-cos)。"""
    r = math.radians(yaw_deg)
    c, s = math.cos(r), math.sin(r)
    return vx * c + vy * s, vx * s - vy * c


def find_zero(times, vals, k_from: int, t_to: float):
    """从 k_from 开始找沿原方向速度首次 <= ZERO_EPS 的时刻（与上一 tick 线性插值到 0）。"""
    for k in range(k_from + 1, len(times)):
        if times[k] > t_to:
            return None
        v = vals[k]
        if v <= ZERO_EPS:
            pt, pv = times[k - 1], vals[k - 1]
            if pv <= v:
                return times[k]
            frac = min(1.0, max(0.0, pv / (pv - v)))
            return pt + frac * (times[k] - pt)
    return None


# ----------------------------------------------------------------- 开枪样本
def build_shot(kb: dict, ticks: TickStream, tf: float, fire_speed: float, weapon: str, prev_tf: float = -1e18):
    """返回 (样本 dict, None) 或 (None, 原因)。prev_tf 防止高频点射时回溯窗口跨入上一枪的急停。"""
    t_lo = max(tf - PRE_MS, prev_tf + 30.0)
    i0, i1 = ticks.span(t_lo, tf + POST_MS)
    items = ticks.items[i0:i1]
    if len(items) < 8:
        return None, "CS2 tick 数据不足"
    pre = [x for x in items if x.t <= tf]
    if not pre:
        return None, "开枪前无 tick"
    idx_fast = None
    for idx in range(len(pre) - 1, -1, -1):
        if pre[idx].sp >= MIN_STRAFE_SPEED:
            idx_fast = idx
            break
    if idx_fast is None:
        peak0 = max(pre, key=lambda x: x.sp)
        return None, f"开枪前最高速度 {peak0.sp:.0f} u/s，原地开枪，非急停样本"
    ref = pre[idx_fast]
    rx, ry = ref.vx / ref.sp, ref.vy / ref.sp
    start_idx = idx_fast
    while start_idx > 0:
        cand = pre[start_idx - 1]
        if cand.vx * rx + cand.vy * ry < 20.0:
            break
        start_idx -= 1
    peak = max(pre[start_idx:], key=lambda x: x.sp)
    decel_ticks = [x for x in pre if x.t >= peak.t]
    if pre[-1].og == 0 or (decel_ticks and sum(1 for x in decel_ticks if x.og == 0) > 0.2 * len(decel_ticks)):
        return None, "跳跃/腾空开枪(on_ground=0)，非地面急停样本"
    fwd, side = local_components(peak.vx, peak.vy, peak.yaw)
    if abs(side) >= abs(fwd):
        orig = "D" if side > 0 else "A"
    else:
        orig = "W" if fwd > 0 else "S"
    counter = OPP[orig]
    ux, uy = peak.vx / peak.sp, peak.vy / peak.sp
    times = [x.t for x in items]
    vpar = [x.vx * ux + x.vy * uy for x in items]
    btn = [x.b for x in items]
    kp = items.index(peak)
    ks = kp
    while ks > start_idx and items[ks - 1].sp >= 0.95 * peak.sp and (items[ks - 1].vx * ux + items[ks - 1].vy * uy) > 0:
        ks -= 1
    t_zero = find_zero(times, vpar, kp, tf + POST_MS)

    ko, kc = kb[orig], kb[counter]
    if len(ko) < 3 or len(kc) < 3:
        return None, "键盘行程数据缺失"
    i_a, i_b = ko.span(t_lo, tf + POST_MS)
    if i_b - i_a < 10:
        return None, "开枪窗口内键盘采样不足"
    o_peak = ko.max_in(max(t_lo, peak.t - 250), tf) or 0.0
    o_at = ko.at(tf)
    c_at = kc.at(tf)
    c_peak = kc.max_in(peak.t, tf + 100) or 0.0
    if (o_peak - o_at) < 0.15 and c_peak < 0.15:
        return None, "移动中未松原键且未按反键（纯跑打，非急停样本）"
    shot = {
        "tf": tf, "weapon": weapon, "fire_speed": fire_speed, "peak_speed": peak.sp,
        "orig": orig, "counter": counter, "t_peak": peak.t,
        "t_zero": t_zero, "delta_ms": (tf - t_zero) if t_zero is not None else None,
        "o_peak": o_peak, "o_at": o_at, "o_lift": o_peak - o_at,
        "o_release_speed": ko.max_rate(max(t_lo, peak.t - 120), tf + 50, -1),
        "c_at": c_at, "c_peak": c_peak,
        "c_press_speed": kc.max_rate(max(t_lo, peak.t - 120), tf + 50, +1),
        # 物理仿真所需
        "times": times, "vpar": vpar, "btn": btn, "ks": ks,
    }
    return shot, None


def format_shot(n: int, s: dict) -> str:
    if s["delta_ms"] is None:
        d = "开枪后 400ms 内速度未归零"
    else:
        d = f"开枪-归零 {s['delta_ms']:+6.1f} ms ({'晚' if s['delta_ms'] > 0 else '早'})"
    return (f"#{n:<3} {s['weapon']:<14} 开枪速度 {s['fire_speed']:6.1f} u/s | {d} | "
            f"原键{s['orig']} 峰{s['o_peak']:.2f}→开枪时{s['o_at']:.2f}mm 抬起{s['o_lift']:.2f} 回弹{s['o_release_speed']:5.0f}mm/s | "
            f"反键{s['counter']} 开枪时{s['c_at']:.2f}mm 峰{s['c_peak']:.2f} 下压{s['c_press_speed']:5.0f}mm/s")


def public_shot(s: dict) -> dict:
    return {k: v for k, v in s.items() if k not in ("times", "vpar", "btn", "ks")}


# ----------------------------------------------------------------- 固件仿真
@dataclass(frozen=True)
class FwParams:
    act: float              # 触发行程
    rp: float               # RT 触发(再次按下)灵敏度
    rr: float               # RT 重置(抬起)灵敏度
    top: float              # 顶部死区：深度 <= top 视为完全松开
    bot: float              # 底部死区：深度 >= FULL-bot 视为触底（钳位，防触底抖动）
    mode: str = "standard"  # standard: RT 仅在触发点以下生效；continuous: 直到回到顶部死区才复位；off: 无 RT
    full: float = FULL_MM


def simulate_edges(series: Series, t0: float, t1: float, p: FwParams):
    """用真实行程波形逐采样跑固件状态机，返回 (边沿时刻列表, 状态列表)。边沿时刻在相邻采样间线性插值。"""
    i0, i1 = series.span(t0, t1)
    ts, vs = series.t, series.v
    maxd = p.full - p.bot
    et: list[float] = []
    es: list[bool] = []
    st = 0  # 0 复位松开, 1 按下, 2 RT 松开(未复位)
    peak = valley = 0.0
    pt = pd = None
    for i in range(i0, i1):
        t = ts[i]
        d = vs[i]
        if d > maxd:
            d = maxd
        if d <= p.top:
            d = 0.0
        thr = None
        if st == 0:
            if d >= p.act and d > 0:
                st, peak, thr = 1, d, p.act
                on = True
        elif st == 1:
            if d > peak:
                peak = d
            if p.mode == "off":
                rel = p.act
                if d < rel:
                    st, thr, on = 0, rel, False
            else:
                rel = max(0.0, peak - p.rr)
                if d <= rel or d <= 0.0:
                    thr, on = rel, False
                    valley = d
                    st = 0 if (d <= 0.0 or (p.mode == "standard" and d < p.act)) else 2
        else:  # st == 2
            if d <= 0.0 or (p.mode == "standard" and d < p.act):
                st = 0
            else:
                if d < valley:
                    valley = d
                if d >= valley + p.rp:
                    thr = valley + p.rp
                    st, peak, on = 1, d, True
        if thr is not None:
            if pt is not None and d != pd:
                frac = min(1.0, max(0.0, (thr - pd) / (d - pd)))
                te = pt + frac * (t - pt)
            else:
                te = t
            et.append(te)
            es.append(on)
        pt, pd = t, d
    return et, es


def state_at(edges, t: float) -> bool:
    et, es = edges
    j = bisect.bisect_right(et, t) - 1
    return es[j] if j >= 0 else False


# ----------------------------------------------------------------- CS2 运动模型
def sim_zero(times, v0: float, ks: int, orig_on, counter_on, cfg: MoveCfg, maxspeed: float, t_end: float):
    """一维 Source 地面运动（摩擦 -> 加速），orig_on/counter_on 为每个 tick 的按键状态列表。返回仿真归零时刻。"""
    v = v0
    pt, pv = times[ks], v0
    acc_step = cfg.accel * cfg.dt * maxspeed
    for k in range(ks + 1, len(times)):
        t = times[k]
        if t > t_end:
            return None
        sp = abs(v)
        if sp > 0.1:
            control = sp if sp > cfg.stopspeed else cfg.stopspeed
            ns = sp - control * cfg.friction * cfg.dt
            if ns < 0:
                ns = 0.0
            v = math.copysign(ns, v)
        else:
            v = 0.0
        wish = (1 if orig_on[k] else 0) - (1 if counter_on[k] else 0)
        if wish:
            add = maxspeed - v * wish
            if add > 0:
                v += wish * (acc_step if acc_step < add else add)
        if v <= ZERO_EPS:
            if pv <= v:
                return t
            frac = min(1.0, max(0.0, pv / (pv - v)))
            return pt + frac * (t - pt)
        pt, pv = t, v
    return None


def button_states(shot: dict, key: str, offset: int = 0):
    bit = BTN_BIT[key]
    b = shot["btn"]
    n = len(b)
    return [bool(b[min(n - 1, max(0, k + offset))] & bit) for k in range(n)]


def hid_states(shot: dict, edges, lag_ms: float):
    return [state_at(edges, t - lag_ms) for t in shot["times"]]


# ----------------------------------------------------------------- 统计工具
def pct(vals, q: float):
    if not vals:
        return None
    s = sorted(vals)
    k = (len(s) - 1) * q
    f = math.floor(k)
    c = min(len(s) - 1, f + 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def ceil_step(x: float, step: float) -> float:
    return round(math.ceil(x / step - 1e-9) * step, 4)


def frange(lo: float, hi: float, step: float):
    out = []
    x = ceil_step(lo, step)
    while x <= hi + 1e-9:
        out.append(round(x, 4))
        x += step
    return out


# ----------------------------------------------------------------- 当前生效参数反推
def game_edges(ticks: TickStream, key: str):
    """返回 (上一 tick 时刻, 本 tick 时刻, 新状态)：真实触发发生在两 tick 之间（再加链路延迟）。"""
    bit = BTN_BIT[key]
    out = []
    prev = None
    prev_t = None
    for x in ticks.items:
        on = bool(x.b & bit)
        if prev is not None and on != prev and x.t - prev_t < 3 * TICK_MS:
            out.append((prev_t, x.t, on))
        prev, prev_t = on, x.t
    return out


def _interval_penalty(tc_list, edges, lag: float) -> float:
    """每个边沿要求 t_prev - lag < tc <= t_k - lag；返回落在区间外的总距离(ms)。"""
    pen = 0.0
    for tc, (tp, tk) in zip(tc_list, edges):
        if tc is None:
            pen += TICK_MS * 4
            continue
        lo, hi = tp - lag, tk - lag
        if tc <= lo:
            pen += lo - tc
        elif tc > hi:
            pen += tc - hi
    return pen


def _fit(cands, edges, lags):
    """cands: [(参数, [各边沿 HID 穿越时刻])]；在 参数×延迟 网格上最小化区间外总距离，
    取所有接近最小值组合的中心，返回 (参数, 延迟, 平均每边沿惩罚 ms, 区间一致率)。"""
    grid = []
    for val, tcs in cands:
        for lag in lags:
            grid.append((_interval_penalty(tcs, edges, lag), val, lag, tcs))
    if not grid:
        return None
    best = min(g[0] for g in grid)
    tol = best + 0.1 * len(edges)
    near = [g for g in grid if g[0] <= tol]
    val = statistics.fmean(g[1] for g in near)
    lag = statistics.fmean(g[2] for g in near)
    _, _, _, tcs = min(near, key=lambda g: abs(g[1] - val) + abs(g[2] - lag) / 100)
    inside = sum(1 for tc, (tp, tk) in zip(tcs, edges) if tc is not None and tp - lag < tc <= tk - lag)
    return val, lag, best / len(edges), inside / len(edges)


def _last_cross(series: Series, level: float, t_lo: float, t_hi: float, up: bool):
    i0, i1 = series.span(t_lo, t_hi)
    vs, ts = series.v, series.t
    for i in range(i1 - 1, max(i0, 1) - 1, -1):
        a, b = vs[i - 1], vs[i]
        if (up and a < level <= b) or (not up and a > level >= b):
            frac = (level - a) / (b - a) if b != a else 1.0
            return ts[i - 1] + frac * (ts[i] - ts[i - 1])
    return None


def estimate_current(kb: dict, ticks: TickStream, rest_limit: float, full: float = FULL_MM):
    """利用 CS2 服务器端按键位边沿 + HID 真实行程反推键盘“当前实际生效”的触发点、释放规则与链路延迟。

    原理：CS2 在 tick k-1 未见按下、tick k 见到按下，则真实触发时刻 T 满足
    t(k-1) - L < T <= t(k) - L（L 为 键盘→系统→游戏→服务器 tick 的链路延迟）。
    对候选触发深度 A，T 取 HID 行程穿越 A 的时刻；不同按压速度的大量边沿只有在正确的 (A, L)
    下才会同时落入各自的 tick 区间。在 A×L 网格上最小化“落在区间外的总距离”。
    """
    presses, releases = [], []
    for key in KEYS:
        s = kb[key]
        if len(s) < 10:
            continue
        for tp, tk, on in game_edges(ticks, key):
            if on:
                seg = s.v[slice(*s.span(tk - 260, tk - 110))]
                if seg and min(seg) <= rest_limit:
                    presses.append((key, tp, tk))
            else:
                releases.append((key, tp, tk))
    res = {"n_press": len(presses), "n_release": len(releases)}
    if len(presses) < 8:
        res["error"] = "从静止开始的按下边沿不足 8 个，无法反推"
        return res
    lags = [x * 0.5 for x in range(0, 161)]  # 0~80ms
    p_edges = [(tp, tk) for _, tp, tk in presses]
    cands = []
    for a in frange(max(0.1, rest_limit + 0.05), full - 0.1, 0.05):
        cands.append((a, [_last_cross(kb[key], a, tk - 200, tk, True) for key, _, tk in presses]))
    fit = _fit(cands, p_edges, lags)
    if fit is None:
        res["error"] = "反推失败"
        return res
    a, lag, pen, inside = fit
    res.update(act_cur=round(a, 3), lag_ms=round(lag, 2), press_penalty_ms=pen, press_consistency=inside,
               n_used=len(presses))

    if len(releases) >= 8:
        r_edges = [(tp, tk) for _, tp, tk in releases]
        fixed = []
        for r in frange(0.1, full - 0.1, 0.05):
            fixed.append((r, [_last_cross(kb[key], r, tk - 200, tk, False) for key, _, tk in releases]))
        rt = []
        for rr in frange(0.05, 2.0, 0.05):
            tcs = []
            for key, _, tk in releases:
                s = kb[key]
                i0, i1 = s.span(tk - 800, tk)
                tc = None
                if i1 - i0 >= 3:
                    seg_v = s.v[i0:i1]
                    ip = max(range(len(seg_v)), key=seg_v.__getitem__)
                    lvl = seg_v[ip] - rr
                    for j in range(i0 + ip + 1, i1):
                        if s.v[j] <= lvl:
                            a0, b0 = s.v[j - 1], s.v[j]
                            frac = (lvl - a0) / (b0 - a0) if b0 != a0 else 1.0
                            tc = s.t[j - 1] + frac * (s.t[j] - s.t[j - 1])
                            break
                tcs.append(tc)
            rt.append((rr, tcs))
        ff = _fit(fixed, r_edges, [lag])
        fr = _fit(rt, r_edges, [lag])
        best = min([("fixed", ff), ("rt", fr)], key=lambda x: x[1][2] if x[1] else 1e9)
        if best[1]:
            res.update(release_model=best[0], release_value=round(best[1][0], 3),
                       release_penalty_ms=best[1][2], release_consistency=best[1][3])
    return res


# ----------------------------------------------------------------- 参数寻优
def evaluate(shots, kb, p: FwParams, lag_ms: float, cfg: MoveCfg, maxspeed: dict, miss_penalty: float = 300.0):
    errs = []
    for s in shots:
        t0, t1 = s["tf"] - PRE_MS - 300, s["tf"] + POST_MS
        eo = simulate_edges(kb[s["orig"]], t0, t1, p)
        ec = simulate_edges(kb[s["counter"]], t0, t1, p)
        tz = sim_zero(s["times"], s["vpar"][s["ks"]], s["ks"], hid_states(s, eo, lag_ms),
                      hid_states(s, ec, lag_ms), cfg, maxspeed[s["weapon"]], s["tf"] + POST_MS)
        errs.append(None if tz is None else s["tf"] - tz)
    absum = sum(abs(e) if e is not None else miss_penalty for e in errs)
    return absum / max(1, len(errs)), errs


# CS2 常见武器最大持枪移动速度（sv_accelerate_use_weapon_speed=1 时加速度以此为准）
CS2_WEAPON_SPEED = {
    "weapon_ak47": 215.0, "weapon_m4a1": 225.0, "weapon_m4a1_silencer": 225.0,
    "weapon_galilar": 215.0, "weapon_famas": 220.0, "weapon_aug": 220.0, "weapon_sg556": 210.0,
    "weapon_awp": 200.0, "weapon_ssg08": 230.0, "weapon_scar20": 215.0, "weapon_g3sg1": 215.0,
    "weapon_deagle": 230.0, "weapon_revolver": 220.0, "weapon_usp_silencer": 240.0,
    "weapon_hkp2000": 240.0, "weapon_glock": 240.0, "weapon_p250": 240.0,
    "weapon_fiveseven": 240.0, "weapon_tec9": 240.0, "weapon_cz75a": 240.0, "weapon_elite": 240.0,
    "weapon_mp9": 240.0, "weapon_mac10": 240.0, "weapon_mp7": 220.0, "weapon_mp5sd": 235.0,
    "weapon_ump45": 230.0, "weapon_p90": 230.0, "weapon_bizon": 240.0,
}


def sim_fire_speed(times, v0: float, ks: int, orig_on, counter_on, cfg: MoveCfg, maxspeed: float, tf: float) -> float:
    """用同一一维 Source 地面运动模型推进到开枪时刻 tf，返回开枪瞬间的仿真水平速度 |v(tf)| (u/s)。"""
    v = v0
    pt, pv = times[ks], v0
    acc_step = cfg.accel * cfg.dt * maxspeed
    for k in range(ks + 1, len(times)):
        t = times[k]
        sp = abs(v)
        if sp > 0.1:
            control = sp if sp > cfg.stopspeed else cfg.stopspeed
            ns = sp - control * cfg.friction * cfg.dt
            v = math.copysign(ns if ns > 0 else 0.0, v)
        else:
            v = 0.0
        wish = (1 if orig_on[k] else 0) - (1 if counter_on[k] else 0)
        if wish:
            add = maxspeed - v * wish
            if add > 0:
                v += wish * (acc_step if acc_step < add else add)
        if t >= tf:
            if t > pt:
                frac = min(1.0, max(0.0, (tf - pt) / (t - pt)))
                return abs(pv + frac * (v - pv))
            return abs(v)
        pt, pv = t, v
    return abs(v)


def evaluate_fire_speeds(shots, kb, p: FwParams, lag_ms: float, cfg: MoveCfg, maxspeed: dict) -> list[float]:
    out = []
    for s in shots:
        t0, t1 = s["tf"] - PRE_MS - 300, s["tf"] + POST_MS
        eo = simulate_edges(kb[s["orig"]], t0, t1, p)
        ec = simulate_edges(kb[s["counter"]], t0, t1, p)
        out.append(sim_fire_speed(s["times"], s["vpar"][s["ks"]], s["ks"], hid_states(s, eo, lag_ms),
                                  hid_states(s, ec, lag_ms), cfg, maxspeed[s["weapon"]], s["tf"]))
    return out


def weapon_maxspeed(shots) -> dict:
    out: dict[str, float] = {}
    for s in shots:
        w = s["weapon"]
        known = CS2_WEAPON_SPEED.get(w, 0.0)
        out[w] = max(out.get(w, 0.0), known, s["peak_speed"])
    return out


def validate_model(shots, cfg: MoveCfg, maxspeed: dict):
    """用 CS2 服务器自己的按键位驱动运动模型，对比真实归零时刻 -> 运动模型误差（与键盘无关）。"""
    best = None
    for off in (0, -1, 1):
        errs = []
        for s in shots:
            if s["t_zero"] is None:
                continue
            tz = sim_zero(s["times"], s["vpar"][s["ks"]], s["ks"], button_states(s, s["orig"], off),
                          button_states(s, s["counter"], off), cfg, maxspeed[s["weapon"]], s["tf"] + POST_MS)
            if tz is not None:
                errs.append(tz - s["t_zero"])
        if errs:
            mae = statistics.fmean(abs(e) for e in errs)
            if best is None or mae < best[0]:
                best = (mae, off, errs)
    return best
