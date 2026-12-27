"""一键傻瓜式启动菜单与命令行分发器（支持全品牌 HallJoy 磁轴协议库 + 150 次有效急停全自动出参数）。

用法：
  CS2磁轴急停测算.exe / run.cmd           交互式图形化文本菜单
  run.cmd record                          满 150 次有效急停自动停止并计算推荐参数
  run.cmd hid / baseline / analyze / deploy / launch / udp / enum / unpatch / test
"""
from __future__ import annotations

import glob
import os
import subprocess
import sys

import console_guard
import cs2_deploy
import hid_universal as hu

console_guard.init_console()

TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(TOOL_DIR)
PLUGIN_DIR = os.path.join(ROOT_DIR, "plugin")
DATA_DIR = os.path.join(ROOT_DIR, "data")
PY = sys.executable


def _py(*args: str) -> int:
    p = subprocess.Popen([PY, *args], cwd=TOOL_DIR)
    while True:
        try:
            return p.wait()
        except KeyboardInterrupt:
            pass


def _analyze_latest(extra: list[str]) -> int:
    if extra:
        return _py("analyze.py", *extra)
    files = sorted(glob.glob(os.path.join(DATA_DIR, "session_*.jsonl")), key=os.path.getmtime, reverse=True)
    if not files:
        print(f"未在 {DATA_DIR} 中找到 session_*.jsonl 会话记录，请先运行【开始 150 次实战急停测算】。")
        return 1
    return _py("analyze.py", files[0])


ACTIONS = {
    "setup": ("【首次必点】一键安装 CS2 测速插件并以 -insecure 启动游戏（内置离线包，无需翻墙）",
              lambda extra: cs2_deploy.install_all_and_launch(launch=True)),
    "hid": ("键盘行程自检（自动识别你的磁轴键盘，15 秒验证 W/A/S/D 实时毫米读数）",
            lambda extra: _py("hid_selftest.py", *(extra or ["--seconds", "15"]))),
    "baseline": ("采集手指轻重/防误触基线（30 秒，测手指搭键微压与触底抖动，只需键盘）",
                 lambda extra: _py("collector.py", "baseline", *extra)),
    "record": ("【核心开测】开始 150 次有效急停测算（满 150 次自动停并直接出 5 项推荐参数！）",
               lambda extra: _py("collector.py", "record", *extra)),
    "analyze": ("重新计算 / 查看最近一次急停测算推荐参数与报告",
                _analyze_latest),
    "unpatch": ("【打官匹前必点】一键还原 CS2 纯净模式（正常打官匹 / 完美 / 5E）",
                lambda extra: cs2_deploy.unpatch_gameinfo(interactive=True)),
    "launch": ("单独以 -insecure 模式启动 CS2（插件已装好时使用）",
               lambda extra: cs2_deploy.launch_cs2_insecure()),
    "udp": ("CS2 插件通讯验货（检查 64tick 速度流与开枪事件是否连通）",
            lambda extra: _py("udp_check.py", *(extra or ["--seconds", "15"]))),
    "enum": ("枚举本机全部 HID 设备接口（排查未知新型号磁轴键盘）",
             lambda extra: _py("hid_selftest.py", "--enum-all", *extra)),
    "plugin": ("仅部署 CS2 插件（不启动游戏）",
               lambda extra: cs2_deploy.install_all_and_launch(launch=False)),
    "install-css": ("仅部署 CS2 插件底座（兼容旧命令）",
                    lambda extra: cs2_deploy.install_all_and_launch(launch=False)),
    "test": ("运行底层协议与物理模型离线自测",
             lambda extra: _py("test_offline.py", *extra)),
}

MENU_ITEMS = [
    ("setup", "【首次必点】一键安装 CS2 插件并启动游戏（离线秒装，进创意工坊练枪图）"),
    ("hid", "键盘实时毫米行程自检（自动识别本机磁轴键盘协议，先关键盘网页/官方驱动）"),
    ("baseline", "测手指搭键轻重基线（约 30 秒，推荐测前做一次；跳过也会自动提取）"),
    ("record", "【开始测算】打满 150 次有效急停自动出推荐参数（无需按 Y/N，满 30 次按回车也可提前出）"),
    ("analyze", "重新查看最近一次推荐参数（报告保存在 data 文件夹）"),
    ("unpatch", "【打比赛前必点】一键恢复 CS2 官匹纯净状态（打官匹 / 完美 / 5E 前点一次）"),
    ("launch", "单独启动 CS2（-insecure 本地创意工坊模式）"),
    ("udp", "高级诊断：CS2 实时速度 UDP 连通性验货（15 秒）"),
    ("enum", "高级诊断：查看本机全部键盘 HID 接口列表"),
    ("test", "高级诊断：协议与物理引擎离线自检"),
]


def main() -> int:
    if len(sys.argv) > 1:
        key = sys.argv[1].lower()
        if key not in ACTIONS:
            print(f"未知命令: {key}\n可选: {', '.join(ACTIONS)}")
            return 2
        return ACTIONS[key][1](sys.argv[2:])

    while True:
        kb_summary = hu.peek_connected_summary()
        print("\n" + "=" * 74)
        print("   CS2 磁轴键盘真实急停参数测算工具（全品牌 HallJoy 原生协议 · 本地自动寻优）")
        print("=" * 74)
        print(f"  当前识别键盘: {kb_summary}")
        print("  提示: 测算前请先关闭键盘官方驱动/网页驱动标签页（以免占用 HID 通道）")
        print("-" * 74)
        for idx, (k, desc) in enumerate(MENU_ITEMS, 1):
            print(f"  {idx:>2}. {desc}")
        print("   0. 退出程序")
        print("-" * 74)
        try:
            choice = input("请输入数字编号并按回车: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if choice in ("0", "q", "quit", "exit"):
            return 0
        if choice.isdigit() and 1 <= int(choice) <= len(MENU_ITEMS):
            key = MENU_ITEMS[int(choice) - 1][0]
        elif choice in ACTIONS:
            key = choice
        else:
            print("输入无效，请输入 0~10 之间的数字。")
            continue
        print()
        rc = ACTIONS[key][1]([])
        print("\n" + "-" * 74)
        try:
            input(f"[操作已完成 (状态码 {rc})，按回车键返回主菜单...] ")
        except (EOFError, KeyboardInterrupt):
            return 0


if __name__ == "__main__":
    sys.exit(main())
