# 安装 Metamod:Source(CS2) + CounterStrikeSharp(with-runtime) 到 CS2，并修补/还原 gameinfo.gi
#
# 方式 A —— 自动下载并安装（需本机网络/代理能访问 sourcemm.net 与 github.com）：
#   powershell -ExecutionPolicy Bypass -File install_metamod_css.ps1 -AutoDownload
#
# 方式 B —— 本地已下载两个 zip 后离线安装：
#   Metamod:Source 2.x Windows 版:  https://www.sourcemm.net/downloads.php?branch=dev   (mmsource-2.0.0-git????-windows.zip)
#   CounterStrikeSharp with-runtime: https://github.com/roflmuffin/CounterStrikeSharp/releases
#                                    (counterstrikesharp-with-runtime-windows-<ver>.zip)
#   powershell -ExecutionPolicy Bypass -File install_metamod_css.ps1 -MetamodZip <mm.zip> -CssZip <css.zip>
#
# 只修补/检查 gameinfo.gi（CS2 更新覆盖 gameinfo.gi 后重跑即可）：
#   powershell -ExecutionPolicy Bypass -File install_metamod_css.ps1 -PatchOnly
#
# 还原 gameinfo.gi（打官匹/完美/5E 前恢复原版 VAC 校验状态）：
#   powershell -ExecutionPolicy Bypass -File install_metamod_css.ps1 -Unpatch
param(
    [string]$MetamodZip,
    [string]$CssZip,
    [string]$Cs2Dir,
    [switch]$PatchOnly,
    [switch]$AutoDownload,
    [switch]$Unpatch
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'cs2path.ps1')
$cs2 = Find-Cs2Dir $Cs2Dir
$csgo = Join-Path $cs2 'game\csgo'
$gi = Join-Path $csgo 'gameinfo.gi'
Write-Host "CS2: $cs2"

if ($Unpatch) {
    $procs = @(Get-Process cs2 -ErrorAction SilentlyContinue)
    if ($procs.Count -gt 0) {
        throw '请先关闭正在运行的 CS2 (cs2.exe)，否则无法彻底删除 addons 插件 DLL（会导致官匹 VAC 无效）！'
    }
    $text = Get-Content $gi -Raw
    if ($text -match 'csgo/addons/metamod') {
        $new = [regex]::Replace($text, '\r?\n[ \t]*Game[ \t]+csgo/addons/metamod[^\r\n]*', '')
        [IO.File]::WriteAllText($gi, $new, (New-Object Text.UTF8Encoding($false)))
        Write-Host '已从 gameinfo.gi 移除 metamod 加载项'
    }
    $addonsDir = Join-Path $csgo 'addons'
    if (Test-Path $addonsDir) {
        Remove-Item -LiteralPath $addonsDir -Recurse -Force
        Write-Host "已彻底清除 $addonsDir（含 metamod.vdf 与未签名 DLL）"
    }
    Get-ChildItem $csgo -Filter 'gameinfo.gi.*bak*' -Force -ErrorAction SilentlyContinue | Remove-Item -Force
    Get-ChildItem $csgo -Filter 'gameinfo.gi.cs2rt_backup' -Force -ErrorAction SilentlyContinue | Remove-Item -Force
    Write-Host '已恢复 CS2 100% 纯净原版状态（若之前弹过 VAC 提示，请先退出并重启一次 Steam 客户端后再进官匹）'
    return
}

function Expand-ToCsgo([string]$zip, [string]$label) {
    if (-not (Test-Path $zip)) { throw "$label 文件不存在：$zip" }
    $tmp = Join-Path $env:TEMP ("cs2rt_" + [guid]::NewGuid().ToString('N'))
    Expand-Archive -LiteralPath $zip -DestinationPath $tmp -Force
    $addons = Get-ChildItem $tmp -Directory -Recurse -Filter addons | Select-Object -First 1
    if (-not $addons) { Remove-Item $tmp -Recurse -Force; throw "$label 压缩包里没有 addons 目录" }
    Copy-Item (Join-Path $addons.FullName '*') (Join-Path $csgo 'addons') -Recurse -Force
    Remove-Item $tmp -Recurse -Force
    Write-Host "已安装 $label"
}

if ($AutoDownload) {
    $dlDir = Join-Path $PSScriptRoot '.downloads'
    New-Item -ItemType Directory -Force $dlDir | Out-Null
    Write-Host '[1/2] 获取最新 Metamod:Source 2.x (Windows)...'
    $mmResp = Invoke-WebRequest 'https://mms.alliedmods.net/mmsdrop/2.0/mmsource-latest-windows' -UseBasicParsing -TimeoutSec 20
    $latestMmName = if ($mmResp.Content -is [byte[]]) { [Text.Encoding]::UTF8.GetString($mmResp.Content).Trim() } else { "$($mmResp.Content)".Trim() }
    $mmUrl = "https://mms.alliedmods.net/mmsdrop/2.0/$latestMmName"
    $MetamodZip = Join-Path $dlDir $latestMmName
    if (-not (Test-Path $MetamodZip)) {
        Invoke-WebRequest $mmUrl -OutFile $MetamodZip -UseBasicParsing
    }
    Write-Host '[2/2] 获取最新 CounterStrikeSharp (with-runtime Windows)...'
    $rel = Invoke-RestMethod 'https://api.github.com/repos/roflmuffin/CounterStrikeSharp/releases/latest' -Headers @{ 'User-Agent' = 'cs2-rt-tool' } -TimeoutSec 20
    $asset = $rel.assets | Where-Object { $_.name -match '^counterstrikesharp-with-runtime-windows-.*\.zip$' } | Select-Object -First 1
    if (-not $asset) { throw '未在 CounterStrikeSharp 最新 Release 中找到 with-runtime-windows zip' }
    $CssZip = Join-Path $dlDir $asset.name
    if (-not (Test-Path $CssZip)) {
        Invoke-WebRequest $asset.browser_download_url -OutFile $CssZip -UseBasicParsing
    }
}

if (-not $PatchOnly) {
    if (-not $MetamodZip -or -not $CssZip) { throw '需要 -MetamodZip 与 -CssZip（或使用 -AutoDownload / -PatchOnly）' }
    New-Item -ItemType Directory -Force (Join-Path $csgo 'addons') | Out-Null
    Expand-ToCsgo $MetamodZip 'Metamod:Source'
    Expand-ToCsgo $CssZip 'CounterStrikeSharp'
}

$text = Get-Content $gi -Raw
if ($text -match 'csgo/addons/metamod') {
    Write-Host 'gameinfo.gi 已包含 metamod 搜索路径，无需修补'
} else {
    Copy-Item $gi "$gi.bak_$(Get-Date -Format yyyyMMdd_HHmmss)"
    $new = [regex]::Replace($text, '(\r?\n)([ \t]*)(Game_LowViolence[ \t]+csgo_lv[^\r\n]*)',
        { param($m) $m.Groups[1].Value + $m.Groups[2].Value + $m.Groups[3].Value + $m.Groups[1].Value + $m.Groups[2].Value + "Game`tcsgo/addons/metamod" }, 1)
    if ($new -eq $text) { throw 'gameinfo.gi 中未找到 Game_LowViolence 行，无法自动修补，请手动在 SearchPaths 中加入：Game csgo/addons/metamod' }
    [IO.File]::WriteAllText($gi, $new, (New-Object Text.UTF8Encoding($false)))
    Write-Host '已修补 gameinfo.gi（原文件已备份）'
}

$ok = (Test-Path (Join-Path $csgo 'addons\metamod.vdf')) -or (Test-Path (Join-Path $csgo 'addons\metamod'))
$cssOk = Test-Path (Join-Path $csgo 'addons\counterstrikesharp\api\CounterStrikeSharp.API.dll')
Write-Host ("Metamod: " + ($(if ($ok) { 'OK' } else { '缺失' })) + "   CounterStrikeSharp: " + ($(if ($cssOk) { 'OK' } else { '缺失' })))
Write-Host '下一步：运行 build_and_deploy.ps1 部署插件，然后以 -insecure 启动 CS2（VAC 关闭，仅限本地/创意工坊）'
