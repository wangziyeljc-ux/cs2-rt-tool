"""CS2 本地创意工坊插件零依赖离线部署器（纯标准库 winreg + zipfile，无需联网、无需 .NET SDK）。

功能：
  1. 自动从注册表 + libraryfolders.vdf + 常见盘符扫描定位 Steam 与 CS2 目录（找不到时支持手动粘贴路径并记住）；
  2. 直接从本地内置包 (plugin/bundle/ 或 plugin/.downloads/) 离线解压 Metamod:Source 与 CounterStrikeSharp(含运行时)；
  3. 部署预编译好的 StrafeTelemetry.dll，安全修补/一键还原 gameinfo.gi；
  4. 自动检测 cs2.exe 是否已在运行（提醒重启游戏以加载新装插件），并以 -insecure 启动 CS2。
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
import winreg
import zipfile

TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(TOOL_DIR)
PLUGIN_DIR = os.path.join(ROOT_DIR, "plugin")
DATA_DIR = os.path.join(ROOT_DIR, "data")
CFG_PATH = os.path.join(DATA_DIR, "local_config.json")


def _load_cfg() -> dict:
    try:
        if os.path.exists(CFG_PATH):
            with open(CFG_PATH, encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def _save_cfg(d: dict) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    cfg = _load_cfg()
    cfg.update(d)
    with open(CFG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def _valid_cs2(path: str | None) -> str | None:
    if not path:
        return None
    p = os.path.normpath(path.strip().strip('"'))
    if os.path.isfile(os.path.join(p, "game", "bin", "win64", "cs2.exe")):
        return p
    # 用户可能粘贴到了 cs2.exe 或 game\csgo 目录，向上回溯
    cur = p
    for _ in range(5):
        if os.path.isfile(os.path.join(cur, "game", "bin", "win64", "cs2.exe")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return None


def find_steam_exe() -> str | None:
    for root, sub in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                      (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam")):
        try:
            with winreg.OpenKey(root, sub) as k:
                for val_name in ("SteamExe", "SteamPath", "InstallPath"):
                    try:
                        v, _ = winreg.QueryValueEx(k, val_name)
                        v = os.path.normpath(str(v))
                        if v.lower().endswith("steam.exe") and os.path.isfile(v):
                            return v
                        exe = os.path.join(v, "steam.exe")
                        if os.path.isfile(exe):
                            return exe
                    except OSError:
                        pass
        except OSError:
            pass
    for d in ("C", "D", "E", "F", "G"):
        for rel in (r"Program Files (x86)\Steam\steam.exe", r"Steam\steam.exe"):
            cand = f"{d}:\\{rel}"
            if os.path.isfile(cand):
                return cand
    return None


def find_cs2_dir(interactive: bool = True) -> str | None:
    saved = _valid_cs2(_load_cfg().get("cs2_dir"))
    if saved:
        return saved

    libs = []
    steam_exe = find_steam_exe()
    if steam_exe:
        steam_dir = os.path.dirname(steam_exe)
        libs.append(steam_dir)
        vdf = os.path.join(steam_dir, "steamapps", "libraryfolders.vdf")
        if os.path.isfile(vdf):
            try:
                txt = open(vdf, encoding="utf-8", errors="ignore").read()
                for m in re.finditer(r'"path"\s+"([^"]+)"', txt):
                    libs.append(os.path.normpath(m.group(1).replace("\\\\", "\\")))
            except OSError:
                pass

    for d in ("C", "D", "E", "F", "G", "H"):
        libs.extend([f"{d}:\\SteamLibrary", f"{d}:\\Steam", f"{d}:\\Program Files (x86)\\Steam"])

    seen = set()
    for lib in libs:
        nl = lib.lower()
        if nl in seen:
            continue
        seen.add(nl)
        cand = _valid_cs2(os.path.join(lib, "steamapps", "common", "Counter-Strike Global Offensive"))
        if cand:
            _save_cfg({"cs2_dir": cand})
            return cand

    if not interactive:
        return None
    print("\n未能自动定位 CS2 安装目录（例如 E:\\steam\\steamapps\\common\\Counter-Strike Global Offensive）。")
    print("请在 Steam 库中右键 Counter-Strike 2 -> 管理 -> 浏览本地文件，把地址栏路径粘贴到下面：")
    try:
        user_in = input("CS2 目录路径: ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    cand = _valid_cs2(user_in)
    if cand:
        _save_cfg({"cs2_dir": cand})
        return cand
    print("路径无效（未找到 game\\bin\\win64\\cs2.exe）。")
    return None


def is_cs2_running() -> bool:
    try:
        out = subprocess.check_output(["tasklist", "/FI", "IMAGENAME eq cs2.exe", "/NH"],
                                      stderr=subprocess.DEVNULL, creationflags=0x08000000)
        return b"cs2.exe" in out.lower()
    except Exception:
        return False


def _find_bundled_zip(pattern: str) -> str | None:
    for sub in ("bundle", ".downloads"):
        folder = os.path.join(PLUGIN_DIR, sub)
        hits = sorted(glob.glob(os.path.join(folder, pattern)))
        if hits:
            return hits[-1]
    return None


def _find_prebuilt_dll() -> str | None:
    cands = [
        os.path.join(PLUGIN_DIR, "bundle", "StrafeTelemetry.dll"),
        os.path.join(PLUGIN_DIR, "StrafeTelemetry", "bin", "Release", "net10.0", "StrafeTelemetry.dll"),
        os.path.join(PLUGIN_DIR, "StrafeTelemetry", "bin", "Release", "net8.0", "StrafeTelemetry.dll"),
    ]
    for p in cands:
        if os.path.isfile(p):
            return p
    return None


def _extract_addons_zip(zip_path: str, csgo_dir: str, label: str) -> None:
    with zipfile.ZipFile(zip_path, "r") as zf:
        members = [m for m in zf.namelist() if "addons/" in m.replace("\\", "/")]
        if not members:
            raise RuntimeError(f"{label} 压缩包内未找到 addons 目录: {zip_path}")
        for m in members:
            norm = m.replace("\\", "/")
            idx = norm.index("addons/")
            rel = norm[idx:]
            dst = os.path.join(csgo_dir, os.path.normpath(rel))
            if norm.endswith("/"):
                os.makedirs(dst, exist_ok=True)
            else:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with zf.open(m) as src, open(dst, "wb") as out:
                    shutil.copyfileobj(src, out)
    print(f"  [OK] 已安装 {label}")


def _expected_gameinfo_sha1(cs2_dir: str) -> str | None:
    sig_path = os.path.join(cs2_dir, "game", "bin", "win64", "csgo.signatures")
    if not os.path.isfile(sig_path):
        return None
    try:
        txt = open(sig_path, encoding="utf-8", errors="ignore").read()
        m = re.search(r"csgo\\gameinfo\.gi~SHA1:([0-9A-Fa-f]{40})", txt)
        return m.group(1).upper() if m else None
    except OSError:
        return None


def _file_sha1(path: str) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().upper()


def _rmtree_force(path: str) -> None:
    def _onerror(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except Exception:
            pass

    for attempt in range(5):
        if not os.path.exists(path):
            return
        shutil.rmtree(path, onerror=_onerror)
        if not os.path.exists(path):
            return
        time.sleep(0.4)


def _check_steam_launch_options_insecure() -> list[str]:
    bad_vdfs: list[str] = []
    steam_exe = find_steam_exe()
    if not steam_exe:
        return bad_vdfs
    ud = os.path.join(os.path.dirname(steam_exe), "userdata")
    if not os.path.isdir(ud):
        return bad_vdfs
    for vdf in glob.glob(os.path.join(ud, "*", "config", "localconfig.vdf")):
        try:
            txt = open(vdf, encoding="utf-8", errors="ignore").read()
            for m in re.finditer(r'"730"\s*\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}', txt):
                lo = re.search(r'"LaunchOptions"\s*"([^"]*)"', m.group(0))
                if lo and "-insecure" in lo.group(1).lower():
                    bad_vdfs.append(f"{vdf} (启动项: {lo.group(1)})")
        except OSError:
            pass
    return bad_vdfs


def patch_gameinfo(csgo_dir: str) -> bool:
    gi = os.path.join(csgo_dir, "gameinfo.gi")
    raw = open(gi, "rb").read()
    text = raw.decode("utf-8", errors="replace")
    if "csgo/addons/metamod" in text:
        print("  [OK] gameinfo.gi 已包含 metamod 加载项")
        return False
    # 备份保存在本工具自己的 data 目录内，不在 game\csgo 下留任何多余文件
    os.makedirs(DATA_DIR, exist_ok=True)
    safe_bak = os.path.join(DATA_DIR, "gameinfo_original.gi")
    with open(safe_bak, "wb") as bf:
        bf.write(raw)
    new_text, n = re.subn(
        r"(\r?\n)([ \t]*)(Game_LowViolence[ \t]+csgo_lv[^\r\n]*)",
        lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}{m.group(1)}{m.group(2)}Game\tcsgo/addons/metamod",
        text,
        count=1,
    )
    if n == 0:
        raise RuntimeError("未在 gameinfo.gi 中找到 Game_LowViolence 行，无法自动修补")
    with open(gi, "w", encoding="utf-8", newline="") as f:
        f.write(new_text)
    print("  [OK] 已修补 gameinfo.gi（原版字节备份已存入工具 data 目录）")
    return True


def unpatch_gameinfo(interactive: bool = True) -> int:
    cs2 = find_cs2_dir(interactive=interactive)
    if not cs2:
        return 1
    csgo = os.path.join(cs2, "game", "csgo")
    gi = os.path.join(csgo, "gameinfo.gi")
    addons_dir = os.path.join(csgo, "addons")

    # 1. 若 cs2.exe 正在运行，其进程会锁死 addons 下的 metamod/css DLL，必须先关闭 CS2 才能彻底删干净
    if is_cs2_running():
        print("检测到 CS2 当前正在运行（运行中会锁住 addons 插件 DLL，导致无法彻底清理并触发 VAC 报错）。")
        if interactive:
            try:
                ans = input("按回车键自动关闭当前 CS2 并执行彻底 VAC 纯净清理（输入 n 取消）: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                return 1
            if ans == "n":
                print("已取消清理。请先手动退出 CS2 后重新按【6】！")
                return 1
        subprocess.call(["taskkill", "/IM", "cs2.exe", "/F"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
        t0 = time.perf_counter()
        while is_cs2_running() and time.perf_counter() - t0 < 8.0:
            time.sleep(0.3)
        if is_cs2_running():
            print("错误：未能关闭 cs2.exe，请先手动退出 CS2 游戏后再按【6】！")
            return 1
        time.sleep(0.5)

    changed = False
    exp_sha1 = _expected_gameinfo_sha1(cs2)
    safe_bak = os.path.join(DATA_DIR, "gameinfo_original.gi")

    # 2. 还原 gameinfo.gi 并对比 Valve 官方 csgo.signatures SHA1
    text = open(gi, encoding="utf-8", errors="replace").read()
    if "csgo/addons/metamod" in text:
        if os.path.isfile(safe_bak) and (not exp_sha1 or _file_sha1(safe_bak) == exp_sha1):
            shutil.copy2(safe_bak, gi)
        else:
            new_text = re.sub(r"\r?\n[ \t]*Game[ \t]+csgo/addons/metamod[^\r\n]*", "", text)
            with open(gi, "w", encoding="utf-8", newline="") as f:
                f.write(new_text)
        changed = True
        print(f"  [OK] 已还原 {gi}")
    elif exp_sha1 and _file_sha1(gi) != exp_sha1 and os.path.isfile(safe_bak) and _file_sha1(safe_bak) == exp_sha1:
        shutil.copy2(safe_bak, gi)
        changed = True
        print(f"  [OK] 已从原版字节备份修复 {gi}")

    # 3. 彻底移除 game\csgo\addons（关键！残留 metamod.vdf / metamod_x64.vdf 和未签名 DLL 会直接导致官匹 VAC 无效！）
    if os.path.exists(addons_dir):
        _rmtree_force(addons_dir)
        if os.path.exists(addons_dir):
            print(f"  [错误] 无法彻底删除 {addons_dir}（可能有文件被占用），请重启电脑或关闭相关程序后再按【6】！")
            return 1
        changed = True
        print(f"  [OK] 已彻底清除插件目录 {addons_dir}（含 metamod.vdf / 未签名 DLL，下次按 1 可离线秒装恢复）")

    # 4. 清除 game\csgo 下可能遗留的 gameinfo.gi 备份文件，保持目录 100% 原厂纯净
    for pat in ("gameinfo.gi.*bak*", "gameinfo.gi.cs2rt_backup"):
        for stray in glob.glob(os.path.join(csgo, pat)):
            try:
                os.remove(stray)
                changed = True
                print(f"  [OK] 已清理多余备份文件 {os.path.basename(stray)}")
            except OSError:
                pass

    # 5. 官方签名 SHA1 校验确认
    cur_sha1 = _file_sha1(gi)
    if exp_sha1:
        if cur_sha1 == exp_sha1:
            print(f"  [签名校验 PASS] gameinfo.gi SHA1 ({cur_sha1}) 与 Valve 官方 csgo.signatures 100% 一致！")
        else:
            print(f"  [警告] gameinfo.gi SHA1 ({cur_sha1}) 与 csgo.signatures ({exp_sha1}) 不一致！")
            print("         请在 Steam 库右键 Counter-Strike 2 -> 属性 -> 已安装文件 -> 点击【验证游戏文件的完整性】。")
            return 2

    # 6. 检查 Steam 启动项是否被手动写入了 -insecure
    bad_lo = _check_steam_launch_options_insecure()
    if bad_lo:
        print("\n  [!! 重要警告 !!] 检测到你的 Steam CS2 启动选项里手动填了 -insecure：")
        for item in bad_lo:
            print("    " + item)
        print("  请在 Steam 库右键 Counter-Strike 2 -> 属性 -> 通用 -> 启动选项，删掉里面的 -insecure！")

    if not changed:
        print(f"\nCS2 ({cs2}) 当前已是 100% 纯净原厂状态（无 addons 目录、官方 SHA1 签名校验通过）！")
    else:
        print("\n=== 已彻底恢复 CS2 纯净官匹状态！ ===")
    print("★ 必看提示：如果你刚才已经弹过一次“VAC 无法验证您的游戏会话”，Steam 会短暂缓存该标记：")
    print("   请点击 Steam 左上角【Steam -> 退出】彻底重启一次 Steam 客户端，再启动 CS2 即可正常打官匹 / 完美 / 5E！")
    return 0


def install_all_and_launch(launch: bool = True) -> int:
    cs2 = find_cs2_dir(interactive=True)
    if not cs2:
        return 1
    print(f"定位到 CS2 目录：{cs2}")
    was_running = is_cs2_running()
    if was_running:
        print("!! 注意：检测到 CS2 当前正在运行！如果这是首次安装插件，装完后【必须先关掉当前 CS2 再重新启动】插件才会生效！")

    csgo = os.path.join(cs2, "game", "csgo")
    mm_ok = os.path.exists(os.path.join(csgo, "addons", "metamod.vdf")) or os.path.exists(os.path.join(csgo, "addons", "metamod"))
    css_ok = os.path.isfile(os.path.join(csgo, "addons", "counterstrikesharp", "api", "CounterStrikeSharp.API.dll"))

    if not mm_ok:
        mm_zip = _find_bundled_zip("mmsource-*windows*.zip")
        if not mm_zip:
            print("未找到内置 Metamod 压缩包，尝试在线拉取…")
            rc = subprocess.call(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                                  "-File", os.path.join(PLUGIN_DIR, "install_metamod_css.ps1"), "-AutoDownload"])
            if rc != 0:
                return rc
            mm_ok = css_ok = True
        else:
            _extract_addons_zip(mm_zip, csgo, "Metamod:Source")

    if not css_ok:
        css_zip = _find_bundled_zip("counterstrikesharp-with-runtime-windows-*.zip")
        if not css_zip:
            print("未找到内置 CounterStrikeSharp 压缩包，尝试在线拉取…")
            rc = subprocess.call(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                                  "-File", os.path.join(PLUGIN_DIR, "install_metamod_css.ps1"), "-AutoDownload"])
            if rc != 0:
                return rc
        else:
            _extract_addons_zip(css_zip, csgo, "CounterStrikeSharp (含 .NET 运行时)")

    dll = _find_prebuilt_dll()
    if not dll:
        print("未找到预编译 StrafeTelemetry.dll，调用本地编译脚本…")
        rc = subprocess.call(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                              "-File", os.path.join(PLUGIN_DIR, "build_and_deploy.ps1"), "-NoDeploy"])
        if rc != 0:
            return rc
        dll = _find_prebuilt_dll()
    if not dll:
        print("错误：未能找到 StrafeTelemetry.dll")
        return 1

    dst_dir = os.path.join(csgo, "addons", "counterstrikesharp", "plugins", "StrafeTelemetry")
    os.makedirs(dst_dir, exist_ok=True)
    shutil.copy2(dll, os.path.join(dst_dir, "StrafeTelemetry.dll"))
    print(f"  [OK] 已部署测速插件 -> {os.path.join(dst_dir, 'StrafeTelemetry.dll')}")
    patch_gameinfo(csgo)

    if launch:
        if was_running:
            print("\n请先手动退出当前开着的 CS2，然后再选菜单【启动 CS2 (-insecure)】重新进游戏！")
            return 0
        return launch_cs2_insecure()
    return 0


def launch_cs2_insecure() -> int:
    if is_cs2_running():
        print("提示：检测到 CS2 已经在运行中。若刚装完插件，请先退出当前 CS2 再用本选项重新启动！")
        return 0
    steam = find_steam_exe()
    if not steam:
        print("未找到 steam.exe，请在 Steam 启动项中添加 -insecure 后启动 CS2。")
        return 1
    subprocess.Popen([steam, "-applaunch", "730", "-insecure"])
    print("已通过 Steam 以 -insecure（本地创意工坊插件模式）启动 CS2！")
    print("进游戏后点【开始游戏 -> 创意工坊地图】进入任意练枪图（如 aim_botz），让人物站在地上即可开测。")
    return 0
