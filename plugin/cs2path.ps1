# 公共函数：定位 CS2 安装目录（Steam 注册表 + libraryfolders.vdf）
function Find-Cs2Dir {
    param([string]$Override)
    if ($Override) {
        if (Test-Path (Join-Path $Override 'game\bin\win64\cs2.exe')) { return (Resolve-Path $Override).Path }
        throw "指定的 CS2 目录无效：$Override"
    }
    $steam = (Get-ItemProperty 'HKCU:\Software\Valve\Steam' -ErrorAction SilentlyContinue).SteamPath
    if (-not $steam) { throw '未找到 Steam 安装（HKCU\Software\Valve\Steam），请用 -Cs2Dir 指定' }
    $steam = $steam -replace '/', '\'
    $libs = @($steam)
    $vdf = Join-Path $steam 'steamapps\libraryfolders.vdf'
    if (Test-Path $vdf) {
        foreach ($m in [regex]::Matches((Get-Content $vdf -Raw), '"path"\s+"([^"]+)"')) {
            $libs += ($m.Groups[1].Value -replace '\\\\', '\')
        }
    }
    foreach ($lib in ($libs | Select-Object -Unique)) {
        $dir = Join-Path $lib 'steamapps\common\Counter-Strike Global Offensive'
        if (Test-Path (Join-Path $dir 'game\bin\win64\cs2.exe')) { return $dir }
    }
    throw '未在任何 Steam 库中找到 CS2，请用 -Cs2Dir 指定'
}

function Get-SteamExe {
    $steam = (Get-ItemProperty 'HKCU:\Software\Valve\Steam' -ErrorAction SilentlyContinue).SteamExe
    if ($steam -and (Test-Path $steam)) { return $steam }
    $p = (Get-ItemProperty 'HKCU:\Software\Valve\Steam' -ErrorAction SilentlyContinue).SteamPath
    if ($p) { return (Join-Path ($p -replace '/', '\') 'steam.exe') }
    return $null
}
