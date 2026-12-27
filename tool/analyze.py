"""离线分析与参数反推：触发行程 / RT(触发、重置灵敏度) / 顶部与底部死区。

  python analyze.py data\\session_xxx.jsonl --baseline data\\baseline_latest.json
  可选：--rt-mode standard|continuous  --step 0.05  --min-shots 30
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time

import console_guard
import strafe_core as core

console_guard.init_console()


def load_session(path: str):
    kb = {k: core.Series() for k in core.KEYS}
    ticks = core.TickStream()
    fires = []
    cfg = core.MoveCfg()
    freq = None
    plugin_freq = None
    slot = None
    meta = {}
    kb_meta = {"kb_name": "IROK MG75 PRO", "kb_protocol": "JingTai V1 (0x12)", "range_mm": core.FULL_MM}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            s = r.get("s")
            if s == "session":
                freq = r["freq"]
                if r.get("range_um"):
                    kb_meta["range_mm"] = float(r["range_um"]) / 1000.0
                if r.get("kb_name"):
                    kb_meta["kb_name"] = r["kb_name"]
                if r.get("kb_protocol"):
                    kb_meta["kb_protocol"] = r["kb_protocol"]
            elif s == "kb_map":
                if r.get("kb_name"):
                    kb_meta["kb_name"] = r["kb_name"]
                if r.get("kb_protocol"):
                    kb_meta["kb_protocol"] = r["kb_protocol"]
                if r.get("range_um"):
                    kb_meta["range_mm"] = float(r["range_um"]) / 1000.0
            elif s == "kb":
                t = r["q"] * 1000.0 / freq
                for k in core.KEYS:
                    if k in r:
                        kb[k].add(t, r[k] / 1000.0)
            elif s == "cs2":
                typ = r.get("t")
                if typ == "meta":
                    plugin_freq = r.get("f")
                    cfg.update_from_meta(r)
                    meta = r
                    continue
                if "q" not in r:
                    continue
                t = r["q"] * 1000.0 / freq
                if typ == "tick":
                    if slot is None:
                        slot = r.get("sl")
                    if r.get("sl") == slot:
                        ticks.add(core.Tick(t, r["vx"], r["vy"], r["sp"], r["og"], r["yaw"], r["b"]))
                elif typ == "fire" and (slot is None or r.get("sl") == slot):
                    fires.append((t, float(r.get("sp", 0.0)), str(r.get("w", ""))))
    if freq is None:
        raise SystemExit("文件缺少 session 头")
    if plugin_freq is not None and int(plugin_freq) != int(freq):
        raise SystemExit(f"插件 QPC 频率 {plugin_freq} != 采集端 {freq}，时钟不同源，拒绝分析")
    fires.sort()
    meta["_kb"] = kb_meta
    return kb, ticks, fires, cfg, meta


def press_cycles(s: core.Series, rest_limit: float):
    """把真实行程切分为 静止->按下->回到静止 的完整按压周期。"""
    out = []
    active = False
    t_start = peak = t_peak = 0.0
    for t, v in zip(s.t, s.v):
        if not active:
            if v > rest_limit + 0.1:
                active, t_start, peak, t_peak = True, t, v, t
        else:
            if v > peak:
                peak, t_peak = v, t
            if v <= rest_limit:
                active = False
                if peak > rest_limit + 0.3:
                    out.append({"t0": t_start, "t1": t, "peak": peak,
                                "press": s.max_rate(t_start - 30, t_peak, +1),
                                "release": s.max_rate(t_peak, t + 30, -1)})
    return out


def _stats(vals: list[float]) -> dict:
    return {"n": len(vals), "mean": statistics.fmean(vals), "std": statistics.pstdev(vals) if len(vals) > 1 else 0.0,
            "p1": core.pct(vals, 0.01), "p50": core.pct(vals, 0.5), "p99": core.pct(vals, 0.99),
            "max": max(vals), "min": min(vals)}


def derive_session_baseline(kb: dict, full: float = core.FULL_MM) -> dict:
    """当未单独录制 baseline_latest.json 时，从实盘行程流中的稳态静息窗口与触底平台自动提取基线。"""
    hover_map: dict[str, dict] = {}
    bottom_samples: dict[str, list[float]] = {}
    all_bottom: list[float] = []
    global_peak = max(((core.pct(kb[k].v, 0.998) or 0.0) for k in core.KEYS if kb[k].v), default=0.0)
    min_true_bottom = max(2.2, 0.78 * full, global_peak - 0.35)
    for k in core.KEYS:
        vs = kb[k].v
        h_vals: list[float] = []
        # 取连续约 300ms+（180 个采样点）保持静止不动的真正静息悬停窗口，避免把急停中途的短暂抬手误判为静息搭键
        win = 180 if len(vs) >= 400 else max(16, len(vs) // 4)
        step_w = max(8, win // 3)
        for i in range(0, max(0, len(vs) - win), step_w):
            blk = vs[i:i + win]
            if max(blk) < 0.35 and (max(blk) - min(blk)) <= 0.03:
                h_vals.extend(blk)
        if not h_vals and vs:
            low = sorted(vs)[:max(10, len(vs) // 3)]
            h_vals = [x for x in low if x < 0.30] or low[:10]
        if h_vals:
            st = _stats(h_vals)
            # 实盘自动提取时，以 P99 作为静息上界，剔除窗口边缘单点毛刺
            st["max"] = st["p99"]
            hover_map[k] = st
        else:
            hover_map[k] = _stats([0.0, 0.01])

        b_vals: list[float] = []
        if vs:
            top_peak = core.pct(vs, 0.998) or max(vs)
            if top_peak >= min_true_bottom:
                bwin = 8
                for i in range(0, max(0, len(vs) - bwin), bwin // 2):
                    blk = vs[i:i + bwin]
                    if min(blk) >= top_peak - 0.12 and (max(blk) - min(blk)) <= 0.10:
                        b_vals.extend(blk)
                if not b_vals:
                    b_vals = [x for x in vs if x >= top_peak - 0.10]
        bottom_samples[k] = b_vals
        all_bottom.extend(b_vals)

    fallback_bottom = _stats(all_bottom) if all_bottom else _stats([full - 0.04, full - 0.02])
    bottom_map = {k: (_stats(bottom_samples[k]) if len(bottom_samples[k]) >= 8 else fallback_bottom)
                  for k in core.KEYS}
    return {"created": "auto_from_session", "range_mm": full, "hover": hover_map, "bottom": bottom_map}


def fmt(x, nd=2):
    return "-" if x is None else f"{x:.{nd}f}"


def run(path: str, baseline_path: str | None = None, mode: str = "standard", step: float = 0.05,
        min_shots: int = 30) -> int:
    t_begin = time.perf_counter()
    kb, ticks, fires, cfg, meta = load_session(path)
    kb_meta = meta.get("_kb", {"kb_name": "IROK MG75 PRO", "kb_protocol": "Native HID", "range_mm": core.FULL_MM})
    sess_range = float(kb_meta.get("range_mm", core.FULL_MM))
    bl = None
    bl_label = ""
    if not baseline_path:
        cand = os.path.join(os.path.dirname(os.path.abspath(path)), "baseline_latest.json")
        if os.path.exists(cand):
            baseline_path = cand
    if baseline_path and os.path.exists(baseline_path):
        with open(baseline_path, encoding="utf-8") as f:
            cand_bl = json.load(f)
        bl_kb = cand_bl.get("keyboard")
        if bl_kb and bl_kb != kb_meta["kb_name"]:
            print(f"  提示：基线文件属于 {bl_kb}，与本次键盘 {kb_meta['kb_name']} 不同，改为自动提取本次会话基线。")
        else:
            bl = cand_bl
            bl_label = os.path.basename(baseline_path)
    if bl is None:
        bl = derive_session_baseline(kb, sess_range)
        bl_label = "从本次会话稳态窗口自动提取"
    obs_max = max([bl["bottom"][k]["max"] for k in core.KEYS] + [max(kb[k].v, default=0.0) for k in core.KEYS])
    full = max(float(bl.get("range_mm", sess_range)), sess_range, core.ceil_step(obs_max, step))
    print(f"会话：{path}\n  键盘：{kb_meta['kb_name']} [{kb_meta['kb_protocol']}，量程 0~{full:.2f}mm]")
    print(f"  键盘采样 {sum(len(kb[k]) for k in core.KEYS)}  CS2 tick {len(ticks.t)}  开枪 {len(fires)}")
    print(f"  运动参数(来自服务器 cvar)：sv_accelerate={cfg.accel} sv_friction={cfg.friction} sv_stopspeed={cfg.stopspeed}")

    # -------- 1. 急停样本
    shots, rejects = [], {}
    last = -1e18
    prev_eval = -1e18
    for tf, sp, w in fires:
        burst = tf - last < core.BURST_GAP_MS
        last = tf
        if burst:
            continue
        s, why = core.build_shot(kb, ticks, tf, sp, w, prev_tf=prev_eval)
        prev_eval = tf
        if s is None:
            rejects[why.split("，")[0]] = rejects.get(why.split("，")[0], 0) + 1
        else:
            shots.append(s)
    print(f"  有效急停样本 {len(shots)}；剔除 {sum(rejects.values())} {rejects if rejects else ''}")
    if len(shots) < min_shots:
        print(f"样本不足：需要至少 {min_shots} 个有效急停开枪样本（当前 {len(shots)}），继续采集后再分析。")
        return 2

    # -------- 2. 基线 -> 安全约束（自动剔除偶发误按或未按到底的异常基线键，确保寻优永不崩溃）
    hover_raw_max = max(bl["hover"][k]["max"] for k in core.KEYS)
    hover_p99 = max(bl["hover"][k]["p99"] for k in core.KEYS)
    if hover_raw_max > 0.55:
        print(f"  提示：静息基线存在偶发按压峰值 ({hover_raw_max:.2f} mm)，改用 99% 分位静息深度 ({min(0.55, hover_p99):.3f} mm) 防误触。")
        hover_max = min(0.55, hover_p99)
    else:
        hover_max = hover_raw_max
    bot_keys = [k for k in core.KEYS if bl["bottom"][k]["p50"] >= 0.75 * full]
    if not bot_keys:
        bot_keys = list(core.KEYS)
    hover_clean_keys = [k for k in core.KEYS if bl["hover"][k]["max"] <= 0.55] or list(core.KEYS)
    noise = min(0.08, max([bl["hover"][k]["std"] for k in hover_clean_keys] + [bl["bottom"][k]["std"] for k in bot_keys]))
    jitter = min(0.30, max(bl["bottom"][k]["p99"] - bl["bottom"][k]["p1"] for k in bot_keys))
    bottom_p1 = min(bl["bottom"][k]["p1"] for k in bot_keys)
    if bottom_p1 < 0.75 * full:
        bottom_p1 = full - 0.05
    rest_limit = hover_max + 0.05
    top = min(0.60, max(step, core.ceil_step(hover_max + 0.05, step)))
    bot = min(0.50, max(step, core.ceil_step(full - bottom_p1 + 0.02, step)))
    safety = min(0.40, max(0.1, core.ceil_step(max(4 * noise, jitter + 0.05), step)))
    rp = safety
    a_lo = max(top + 0.1, hover_max + 0.2)
    a_hi = full - bot - safety
    rr_lo, rr_hi = safety, 1.5

    # -------- 3. 按压轻重
    cycles = {k: press_cycles(kb[k], rest_limit) for k in core.KEYS}
    style_rows = []
    for k in core.KEYS:
        c = cycles[k]
        if not c:
            style_rows.append((k, 0, None, None, None, None, None))
            continue
        peaks = [x["peak"] for x in c]
        bottom_rate = sum(1 for p in peaks if p >= bottom_p1 - 0.05) / len(peaks)
        style_rows.append((k, len(c), statistics.median(peaks), bottom_rate,
                           statistics.median(x["press"] for x in c), core.pct([x["press"] for x in c], 0.9),
                           statistics.median(x["release"] for x in c)))

    # -------- 4. 当前生效参数 + 链路延迟
    cur = core.estimate_current(kb, ticks, rest_limit, full)
    if "error" in cur:
        print("无法反推链路延迟：", cur["error"])
        return 3
    lag = cur["lag_ms"]

    # -------- 5. 运动模型验证（CS2 自身按键位驱动）
    maxspeed = core.weapon_maxspeed(shots)
    val = core.validate_model(shots, cfg, maxspeed)

    # -------- 6. 当前参数下端到端复现
    if cur.get("release_model") == "rt":
        p_cur = core.FwParams(cur["act_cur"], rp, cur["release_value"], top, bot, mode, full)
    else:
        p_cur = core.FwParams(cur["act_cur"], rp, 1.0, top, bot, "off", full)
    _, pred_cur = core.evaluate(shots, kb, p_cur, lag, cfg, maxspeed)
    e2e = [abs(p - s["delta_ms"]) for p, s in zip(pred_cur, shots) if p is not None and s["delta_ms"] is not None]

    # -------- 7. 网格寻优（目标：开枪时刻精准命中 CS2 水平速度 = 0，即最小化开火瞬间仿真残余水平速度 |v(tf)|）
    a_grid = core.frange(a_lo, min(a_hi, 2.20), step)
    rr_grid = core.frange(rr_lo, rr_hi, step)
    if not a_grid or not rr_grid:
        print(f"约束区间为空：触发 [{a_lo:.2f},{a_hi:.2f}] RT 重置 [{rr_lo:.2f},{rr_hi:.2f}]，请检查基线是否正确")
        return 4
    total = len(a_grid) * len(rr_grid)
    print(f"  寻优网格 触发 {a_grid[0]:.2f}~{a_grid[-1]:.2f} × RT重置 {rr_grid[0]:.2f}~{rr_grid[-1]:.2f}，共 {total} 组 × {len(shots)} 样本")
    results = []
    done = 0
    for a in a_grid:
        for rr in rr_grid:
            p_cand = core.FwParams(a, rp, rr, top, bot, mode, full)
            vfs = core.evaluate_fire_speeds(shots, kb, p_cand, lag, cfg, maxspeed)
            mean_vf = statistics.fmean(vfs)
            results.append((mean_vf, a, rr, vfs))
            done += 1
        print(f"\r  寻优进度 {done}/{total}", end="", flush=True)
    print()
    results.sort(key=lambda x: (x[0], x[1], x[2]))
    best_vf, best_a, best_rr, _ = results[0]
    # 在最优残余速度 +0.15 u/s 极窄平局带内，仅允许在最优触发点 +0.15mm 范围内适度取稳以防误触，避免平缓尾部把触发推高到迟钝区间
    near = [r for r in results if r[0] <= best_vf + 0.15 and r[1] <= best_a + 0.15 and r[2] <= best_rr + 0.10]
    near.sort(key=lambda r: (-r[1], -r[2]))
    vf_b, a_b, rr_b, vfire_rec = near[0]
    p_rec = core.FwParams(a_b, rp, rr_b, top, bot, mode, full)
    _, errs_b = core.evaluate(shots, kb, p_rec, lag, cfg, maxspeed)
    errs_ok = [e for e in errs_b if e is not None]
    loss_b = statistics.fmean(abs(x) for x in errs_ok) if errs_ok else 0.0
    real = [s["delta_ms"] for s in shots if s["delta_ms"] is not None]
    vfire_real = [s["fire_speed"] for s in shots]
    acc_real = sum(1 for s in shots if s["fire_speed"] <= 0.34 * maxspeed[s["weapon"]]) / max(1, len(shots)) * 100
    acc_rec = sum(1 for vf, s in zip(vfire_rec, shots) if vf <= 0.34 * maxspeed[s["weapon"]]) / max(1, len(shots)) * 100

    # -------- 8. 输出
    L = []
    L.append(f"# 急停参数反推报告\n\n- 会话：`{os.path.basename(path)}`\n- 基线：`{bl_label}`\n"
             f"- 键盘：{kb_meta['kb_name']}（{kb_meta['kb_protocol']} 真实行程，量程 0–{full:.2f} mm）\n- 有效急停样本：{len(shots)}\n"
             f"- RT 模式假设：{mode}（standard=RT 只在触发点以下生效；continuous=回到顶部死区才复位）\n")
    L.append("## 推荐值\n")
    L.append("| 参数 | 推荐值 | 数据依据 |\n|---|---|---|")
    L.append(f"| 触发行程 Actuation | **{a_b:.2f} mm** | 网格寻优使开枪瞬间仿真水平速度 |v(tf)| 最小（{vf_b:.1f} u/s，实测 {statistics.fmean(vfire_real):.1f} u/s），"
             f"在最优 +0.15 u/s 平局带内适度取稳防误触；下限 {a_lo:.2f} = max(顶部死区+0.1, 悬停最大 {hover_max:.3f}+0.2) |")
    L.append(f"| RT 重置(抬起)灵敏度 | **{rr_b:.2f} mm** | 同一寻优结果；下限 {rr_lo:.2f} = max(0.1, 4σ噪声 {4 * noise:.3f}, 触底抖动 {jitter:.3f}+0.05) |")
    L.append(f"| RT 触发(按下)灵敏度 | **{rp:.2f} mm** | 急停不依赖 RT 再按下；取不被噪声/触底抖动误触发的最小值 = max(0.1, 4σ {4 * noise:.3f}, 抖动+0.05) |")
    L.append(f"| 顶部死区 Top DZ | **{top:.2f} mm** | 静息悬停最大深度 {hover_max:.3f} mm（P99 {hover_p99:.3f}）+0.05 余量，手指搭键永不触发 |")
    L.append(f"| 底部死区 Bottom DZ | **{bot:.2f} mm** | 触底平台最低读数 P1 {bottom_p1:.3f} mm，量程 {full:.2f}：{full:.2f}−{bottom_p1:.3f}+0.02，触底抖动全部被钳位，RT 不会在底部连发 |")
    L.append("\n> 推荐值按 0.05 mm 网格给出；驱动里若步进不同，取最接近的值。\n")

    L.append("## 效果预测（同一批真实波形）\n")
    L.append("| 指标 | 实测(当前键盘设置) | 推荐参数仿真 |\n|---|---|---|")
    L.append(f"| 开枪瞬间水平速度 平均 | {fmt(statistics.fmean(vfire_real), 1)} u/s | {fmt(statistics.fmean(vfire_rec), 1)} u/s |")
    L.append(f"| 开枪瞬间水平速度 中位 | {fmt(statistics.median(vfire_real), 1)} u/s | {fmt(statistics.median(vfire_rec), 1)} u/s |")
    L.append(f"| CS2 首弹精准达标率 (≤34%武器移速) | {acc_real:.0f}% | {acc_rec:.0f}% |")
    L.append(f"| 开枪−归零 平均 | {fmt(statistics.fmean(real), 1) if real else '-'} ms | {fmt(statistics.fmean(errs_ok), 1) if errs_ok else '-'} ms |")
    L.append(f"| 开枪−归零 中位 | {fmt(statistics.median(real), 1) if real else '-'} ms | {fmt(statistics.median(errs_ok), 1) if errs_ok else '-'} ms |")
    L.append(f"| 平均绝对偏差 | {fmt(statistics.fmean(abs(x) for x in real), 1) if real else '-'} ms | {loss_b:.1f} ms |")
    L.append(f"| 开枪前未归零比例 | {sum(1 for x in real if x < 0) / max(1, len(real)) * 100:.0f}% | {sum(1 for x in errs_ok if x < 0) / max(1, len(errs_ok)) * 100:.0f}% |")
    L.append("\n正值=速度归零后才开枪（晚），负值=开枪时仍有速度（早）。\n")

    L.append("## 模型可信度\n")
    L.append(f"- 当前键盘实际生效触发点（CS2 按键位 × HID 行程反推）：**{cur['act_cur']:.2f} mm**，"
             f"{cur['n_used']} 个静止起按边沿中 {cur['press_consistency'] * 100:.0f}% 落入各自 tick 区间，"
             f"区间外平均 {cur['press_penalty_ms']:.2f} ms")
    if "release_model" in cur:
        rm = "RT 抬起 %.2f mm" % cur["release_value"] if cur["release_model"] == "rt" else "固定深度 %.2f mm 释放" % cur["release_value"]
        L.append(f"- 当前释放行为：{rm}（{cur['n_release']} 个边沿，一致率 {cur['release_consistency'] * 100:.0f}%，"
                 f"区间外平均 {cur['release_penalty_ms']:.2f} ms）")
    L.append(f"- HID→CS2 服务器 tick 链路延迟：{lag:.1f} ms（与触发点联合拟合）")
    if val:
        L.append(f"- 运动模型误差（用 CS2 自身按键位驱动，tick 偏移 {val[1]}）：平均 {val[0]:.1f} ms，n={len(val[2])}")
    if e2e:
        L.append(f"- 端到端复现误差（HID 波形 + 反推的当前参数 → 预测开枪−归零，对比实测）：平均 {statistics.fmean(e2e):.1f} ms，"
                 f"中位 {statistics.median(e2e):.1f} ms，n={len(e2e)}")
    L.append("")

    L.append("## 按压轻重 / 误触基线\n")
    L.append("| 键 | 按压次数 | 峰值深度中位 | 触底比例 | 下压速度中位 | 下压 P90 | 回弹速度中位 | 悬停最大 | 触底抖动 |\n|---|---|---|---|---|---|---|---|---|")
    for k, n, pk, br, pr, pr90, rl in style_rows:
        L.append(f"| {k} | {n} | {fmt(pk)} mm | {fmt(br * 100 if br is not None else None, 0)}% | {fmt(pr, 0)} mm/s | {fmt(pr90, 0)} mm/s | "
                 f"{fmt(rl, 0)} mm/s | {bl['hover'][k]['max']:.3f} mm | {bl['bottom'][k]['p99'] - bl['bottom'][k]['p1']:.3f} mm |")
    L.append("")

    L.append("## 寻优前 10 组\n")
    L.append("| 触发 | RT重置 | 开枪瞬间平均水平速度 u/s |\n|---|---|---|")
    for mvf, a, rr, _ in results[:10]:
        L.append(f"| {a:.2f} | {rr:.2f} | {mvf:.1f} |")
    L.append("")

    L.append("## 逐枪明细\n")
    L.append("| # | 武器 | 开枪速度 | 实测 开枪−归零 ms | 当前参数预测 | 推荐参数预测 | 原键 | 开枪时原键 mm | 回弹 mm/s | 反键 | 开枪时反键 mm | 下压 mm/s |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for i, s in enumerate(shots):
        L.append(f"| {i + 1} | {s['weapon']} | {s['fire_speed']:.1f} | {fmt(s['delta_ms'], 1)} | {fmt(pred_cur[i], 1)} | {fmt(errs_b[i], 1)} | "
                 f"{s['orig']} | {s['o_at']:.2f} | {s['o_release_speed']:.0f} | {s['counter']} | {s['c_at']:.2f} | {s['c_press_speed']:.0f} |")
    report = "\n".join(L) + "\n"

    base = os.path.splitext(path)[0]
    with open(base + "_report.md", "w", encoding="utf-8") as f:
        f.write(report)
    with open(base + "_result.json", "w", encoding="utf-8") as f:
        json.dump({"recommend": {"actuation_mm": a_b, "rt_press_mm": rp, "rt_release_mm": rr_b,
                                 "top_deadzone_mm": top, "bottom_deadzone_mm": bot, "rt_mode": mode},
                   "loss_ms": loss_b, "current_estimate": cur, "lag_ms": lag,
                   "model_validation_mae_ms": val[0] if val else None,
                   "e2e_mae_ms": statistics.fmean(e2e) if e2e else None,
                   "shots": [core.public_shot(s) for s in shots]}, f, ensure_ascii=False, indent=1)

    print("\n" + "=" * 68)
    print(f"   【专属推荐参数】 适用键盘: {kb_meta['kb_name']}（基于 {len(shots)} 次真实急停）")
    print("=" * 68)
    print(f"  1. 触发行程 (Actuation / 首次触发点)   :  {a_b:.2f} mm")
    print(f"  2. RT 按下灵敏度 (RT Press / 触发灵敏度):  {rp:.2f} mm")
    print(f"  3. RT 抬起灵敏度 (RT Release / 重置断开):  {rr_b:.2f} mm")
    print(f"  4. 顶部死区 (Top Deadzone / 防搭键误触) :  {top:.2f} mm")
    print(f"  5. 底部死区 (Bottom Deadzone / 防断触)  :  {bot:.2f} mm")
    print("-" * 68)
    print(f"  * 预测平均|开枪−归零|偏差 : {loss_b:.1f} ms（实测当前设置: {fmt(statistics.fmean(abs(x) for x in real), 1) if real else '-'} ms）")
    print(f"  * 预测开枪瞬间水平残余速度: 平均 {statistics.fmean(vfire_rec):.1f} u/s，首弹精准率 {acc_rec:.0f}%（实测: {statistics.fmean(vfire_real):.1f} u/s / {acc_real:.0f}%）")
    print(f"  * 反推你当前键盘触发点    : {cur['act_cur']:.2f} mm   |  本机链路延迟: {lag:.1f} ms")
    if e2e:
        print(f"  * 物理模型端到端复现误差  : {statistics.fmean(e2e):.1f} ms")
    print("-" * 68)
    print("  填写方法：打开你的键盘网页驱动/客户端，将 W / A / S / D 设为上面 5 项数值并保存。")
    print("  重要提醒：去打官匹 / 完美 / 5E 之前，请回主菜单按【6】一键恢复 CS2 纯净模式！")
    print("=" * 68)
    print(f"详细报告：{base}_report.md\nJSON结果：{base}_result.json   （计算耗时 {time.perf_counter() - t_begin:.1f}s）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("session")
    ap.add_argument("--baseline", default=None, help="可选：baseline JSON 路径（省略则自动查找 baseline_latest.json 或从会话提取）")
    ap.add_argument("--rt-mode", choices=["standard", "continuous"], default="standard")
    ap.add_argument("--step", type=float, default=0.05)
    ap.add_argument("--min-shots", type=int, default=30)
    a = ap.parse_args()
    return run(a.session, a.baseline, a.rt_mode, a.step, a.min_shots)


if __name__ == "__main__":
    sys.exit(main())
