# 编译 StrafeTelemetry 插件并部署到 CS2 的 CounterStrikeSharp 插件目录
# 用法：
#   powershell -ExecutionPolicy Bypass -File build_and_deploy.ps1            编译 + 部署
#   powershell -ExecutionPolicy Bypass -File build_and_deploy.ps1 -NoDeploy  只编译
#   ... -Cs2Dir "E:\steam\steamapps\common\Counter-Strike Global Offensive"  手动指定目录
#   ... -Launch                                                               部署后以 -insecure 启动 CS2
param([string]$Cs2Dir, [switch]$NoDeploy, [switch]$Launch)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'cs2path.ps1')

$proj = Join-Path $PSScriptRoot 'StrafeTelemetry\StrafeTelemetry.csproj'
$localDotnet = Join-Path $PSScriptRoot '.dotnet\dotnet.exe'

function Test-Sdk([string]$exe) {
    if (-not $exe -or -not (Test-Path $exe)) { return $false }
    $sdks = & $exe --list-sdks 2>$null
    return [bool]($sdks | Where-Object { $_ -match '^(10|11)\.' })
}

$dotnet = $null
$sys = (Get-Command dotnet -ErrorAction SilentlyContinue).Source
if (Test-Sdk $sys) { $dotnet = $sys }
elseif (Test-Sdk $localDotnet) { $dotnet = $localDotnet }
else {
    Write-Host '[1/3] 未检测到 .NET 10 SDK，安装到 plugin\.dotnet（仅本目录，不改系统）...'
    $installer = Join-Path $PSScriptRoot 'dotnet-install.ps1'
    Invoke-WebRequest 'https://dot.net/v1/dotnet-install.ps1' -OutFile $installer -UseBasicParsing
    & powershell -NoProfile -ExecutionPolicy Bypass -File $installer -Channel 10.0 -InstallDir (Join-Path $PSScriptRoot '.dotnet') -NoPath
    if (-not (Test-Sdk $localDotnet)) { throw '.NET SDK 安装失败' }
    $dotnet = $localDotnet
}
$env:DOTNET_CLI_TELEMETRY_OPTOUT = '1'
$env:DOTNET_NOLOGO = '1'
Write-Host "[2/3] 编译（$dotnet）..."
& $dotnet build $proj -c Release --nologo
if ($LASTEXITCODE -ne 0) { throw "编译失败 exit=$LASTEXITCODE" }
$dll = Join-Path $PSScriptRoot 'StrafeTelemetry\bin\Release\net10.0\StrafeTelemetry.dll'
if (-not (Test-Path $dll)) { throw "未找到输出 $dll" }
Write-Host "    输出：$dll"
if ($NoDeploy) { return }

$cs2 = Find-Cs2Dir $Cs2Dir
$css = Join-Path $cs2 'game\csgo\addons\counterstrikesharp'
if (-not (Test-Path (Join-Path $css 'api\CounterStrikeSharp.API.dll'))) {
    throw "CS2 中未安装 CounterStrikeSharp（$css）。先运行 install_metamod_css.ps1"
}
$dst = Join-Path $css 'plugins\StrafeTelemetry'
New-Item -ItemType Directory -Force $dst | Out-Null
Copy-Item $dll $dst -Force
Write-Host "[3/3] 已部署：$dst\StrafeTelemetry.dll"
Write-Host '    游戏内控制台验证：meta list  /  css_plugins list   （应看到 StrafeTelemetry）'

if ($Launch) {
    $steam = Get-SteamExe
    if (-not $steam) { throw '未找到 steam.exe' }
    Start-Process $steam -ArgumentList '-applaunch', '730', '-insecure'
    Write-Host '    已通过 Steam 以 -insecure 启动 CS2'
}
