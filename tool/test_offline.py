"""离线自测：用 HallJoy 仓库中“执行真实固件代码生成”的字节夹具校验报文编解码，并检查核心算法。
无需键盘与 CS2：python test_offline.py
"""
import sys

import mg75pro as mg
import strafe_core as core

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# HallJoy tests/mg75_pro_protocol_test.cpp：Pro 1.1.0 序列化器 0x0804951C 输出，63 个深度 i*53
WIRE = bytes([
    92, 128, 146, 175, 0, 2, 0, 0, 53, 0, 106, 0, 159, 0, 212,
    0, 9, 1, 62, 1, 115, 1, 168, 1, 221, 1, 18, 2, 71, 2,
    124, 2, 177, 2, 230, 2, 27, 3, 80, 3, 133, 3, 186, 3, 239,
    3, 36, 4, 89, 4, 142, 4, 195, 4, 248, 4, 45, 5, 98, 5,
    151, 5, 204, 5, 1, 6, 54, 6, 107, 6, 160, 6, 213, 6, 10,
    7, 63, 7, 116, 7, 169, 7, 222, 7, 19, 8, 72, 8, 125, 8,
    178, 8, 231, 8, 28, 9, 81, 9, 134, 9, 187, 9, 240, 9, 37,
    10, 90, 10, 143, 10, 196, 10, 249, 10, 46, 11, 99, 11, 152, 11,
    205, 11, 2, 12, 55, 12, 108, 12, 161, 12, 214, 12])
WIRE_MAP = bytes([92, 57, 163, 109, 0, 41, 0, 41, 0, 58, 0, 58, 0, 59, 0, 59,
                  0, 60, 0, 60, 0, 61, 0, 61, 0, 62, 0, 62, 0, 63, 0, 63,
                  0, 64, 0, 64, 0, 65, 0, 65, 0, 66, 0, 66, 0, 67, 0, 67,
                  0, 68, 0, 68, 0, 69, 0, 69, 0, 70, 0, 70, 0])


def reports(wire: bytes, fill=0xEE):
    out = []
    for part in range((len(wire) + 63) // 64):
        r = bytearray([fill] * 65)
        r[0] = 0
        chunk = wire[part * 64:part * 64 + 64]
        r[1:1 + len(chunk)] = chunk
        out.append(bytes(r))
    return out


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        raise SystemExit(1)


def main():
    req = mg.travel_request(1)
    check("Travel(1) 请求字节 = 5C 04 12 A6 02 01", list(req[1:7]) == [0x5C, 4, 0x12, 0xA6, 2, 1])
    check("出厂矩阵 81 键 / Fn 在 116", sum(1 for a in mg.FACTORY_ACTIONS if a) == 81 and mg.FACTORY_ACTIONS[116] == 0xF001)
    check("WASD 槽位 44/64/65/66", mg.KEY_SLOT == {"W": 44, "A": 64, "S": 65, "D": 66})
    f = mg.Frame(0x12)
    for r in reports(WIRE):
        f.push(r)
    vals = mg.parse_travel(bytes(f.buf))
    check("固件行程帧解析 values[i]==i*53", vals == [i * 53 for i in range(63)])
    bad = bytearray(WIRE)
    bad[3] ^= 1
    f2 = mg.Frame(0x12)
    try:
        for r in reports(bytes(bad)):
            f2.push(r)
        check("坏校验和被拒绝", False)
    except mg.FrameError:
        check("坏校验和被拒绝", True)
    keys = [41, 58, 59, 60, 61, 62, 63, 64, 65, 66, 67, 68, 69, 70]
    f3 = mg.Frame(0x23)
    f3.push(reports(WIRE_MAP)[0])
    check("固件键位帧解析", mg.parse_layout(bytes(f3.buf), keys) == keys)
    check("layout 请求校验和", mg.checksum(mg.layout_request(keys)[1:]) == mg.layout_request(keys)[4])

    # 固件仿真：线性按下 0->3.5mm(100ms) 保持 50ms 再线性抬起(100ms)，5ms 采样
    s = core.Series()
    t = 0.0
    while t <= 300:
        d = min(3.5, t / 100 * 3.5) if t < 150 else max(0.0, 3.5 - (t - 150) / 100 * 3.5)
        s.add(t, d)
        t += 5
    p = core.FwParams(act=1.75, rp=0.2, rr=0.5, top=0.1, bot=0.1)
    et, es = core.simulate_edges(s, 0, 300, p)
    check("触发 1.75mm 在 50ms 按下", abs(et[0] - 50) < 0.01 and es[0])
    # 底部死区钳位到 3.4，抬起 0.5 => 2.9mm，对应 t=150+ (3.5-2.9)/3.5*100 = 167.14ms
    check("RT 抬起 0.5mm（含底部死区钳位）在 167.1ms 松开", abs(et[1] - 167.142857) < 0.01 and not es[1])

    # 运动模型：250 u/s 反向急停，归零应在 ~100ms 量级
    times = [i * core.TICK_MS for i in range(64)]
    on_o = [k < 1 for k in range(64)]
    on_c = [k >= 1 for k in range(64)]
    tz = core.sim_zero(times, 250.0, 0, on_o, on_c, core.MoveCfg(), 250.0, 1000)
    check(f"运动模型反向急停归零 {tz:.1f}ms 落在 50~200ms", tz is not None and 50 < tz < 200)
    tz2 = core.sim_zero(times, 250.0, 0, [False] * 64, [False] * 64, core.MoveCfg(), 250.0, 1000)
    check(f"只松键滑停 {tz2:.1f}ms 晚于反向急停", tz2 is not None and tz2 > tz)

    # 多品牌 HallJoy 协议库完整性校验
    import halljoy_catalog as cat
    import hid_universal as hu
    check(f"SparkLink V2 官方白名单 ({len(cat.SPARKLINK_V2_IDS)}) >= 550", len(cat.SPARKLINK_V2_IDS) >= 550)
    check(f"JingTai V1 型号表 ({len(cat.JINGTAI_V1_IDENTITIES)}) >= 30", len(cat.JINGTAI_V1_IDENTITIES) >= 30)
    check(f"RongYuan 板型表 ({len(cat.RONGYUAN_BOARDS)}) >= 270", len(cat.RONGYUAN_BOARDS) >= 270)
    # 校验模拟 HID 枚举匹配：MG75 Pro、Wooting V2、Madlions 68HE、DrunkDeer A75、SparkLink V2 (MG75 Max)、Keychron Q1 HE
    mock_infos = [
        {"path": "p1", "vid": 0x1CA5, "pid": 0x0807, "usage_page": 0xFFA0, "usage": 1, "in_len": 65, "out_len": 65, "feat_len": 0, "product": "IROK MG75 PRO", "manufacturer": "IROK"},
        {"path": "p2", "vid": 0x31E3, "pid": 0x1312, "usage_page": 0xFF53, "usage": 1, "in_len": 65, "out_len": 0, "feat_len": 0, "product": "Wooting 60HE (ARM)", "manufacturer": "Wooting"},
        {"path": "p3", "vid": 0x373B, "pid": 0x1058, "usage_page": 0xFF60, "usage": 0x61, "in_len": 33, "out_len": 33, "feat_len": 0, "product": "MAD68HE", "manufacturer": "FGG"},
        {"path": "p4", "vid": 0x352D, "pid": 0x2383, "usage_page": 0xFF00, "usage": 1, "in_len": 64, "out_len": 64, "feat_len": 0, "product": "DrunkDeer A75", "manufacturer": "DrunkDeer"},
        {"path": "p5", "vid": 0x1CA6, "pid": 0x0529, "usage_page": 0xFFB0, "usage": 1, "in_len": 65, "out_len": 65, "feat_len": 0, "product": "MG75 Max", "manufacturer": "IROK"},
        {"path": "p6", "vid": 0x3434, "pid": 0x0B10, "usage_page": 0xFF60, "usage": 0x61, "in_len": 33, "out_len": 33, "feat_len": 0, "product": "Keychron Q1 HE", "manufacturer": "Keychron"},
        {"path": "p7", "vid": 0x1038, "pid": 0x161C, "usage_page": 0xFFB0, "usage": 1, "in_len": 65, "out_len": 65, "feat_len": 0, "product": "SteelSeries Apex Pro", "manufacturer": "SteelSeries"},
    ]
    matched = hu.discover_candidates(mock_infos)
    matched_paths = [d.info["path"] for d in matched]
    check("多品牌发现覆盖 6 种目标设备且安全拦截未授权赛睿 FFB0(p7)",
          set(matched_paths) == {"p1", "p2", "p3", "p4", "p5", "p6"})
    print("全部离线自测通过")


if __name__ == "__main__":
    main()
