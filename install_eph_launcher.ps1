# ============================================================
#  install_eph_launcher.ps1
#  REDMI Watch 5 eSIM 星历推送 - 一体化引导脚本 (纯 PowerShell, 不依赖 Python)
#
#  用法:
#    首次安装 (只需一次, 不需要先有 Python):
#      powershell -ExecutionPolicy Bypass -File .\install_eph_launcher.ps1
#    协议唤起 (由 AstroBox 插件调用, 注册后自动生效):
#      powershell -ExecutionPolicy Bypass -File .\install_eph_launcher.ps1 -Url "astrobox-eph://push?addr=..."
#    卸载:
#      powershell -ExecutionPolicy Bypass -File .\install_eph_launcher.ps1 -Uninstall
#
#  流程:
#    1. 检测 Python (>=3.10); 没有 -> 按 CPU 架构从 HTTPS 镜像下载并静默安装(纯 IP:18080 兜底)
#    2. 检测 pycryptodome; 没有 -> pip 安装 (默认源失败自动换清华镜像)
#    3. 注册 astrobox-eph:// 协议 -> 指向本脚本 -Url "%1"  (纯 PS, 无需 Python 即可唤起)
#    4. 被唤起时: 先确保 Python/依赖就绪, 再调 epo_sync.py 执行推送
# ============================================================
param(
    [string]$Url,
    [switch]$Uninstall
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$ProgressPreference = 'SilentlyContinue'

# ---- 配置 ----
$PY_BASES = @('https://download.sxsznb.cn/python', 'https://www.python.org/ftp/python', 'http://8.156.42.220:18080/python')
$PYVER    = '3.14.10'
# python.org 官方公布的 SHA-256 (Python 3.14.10 发布页) — 下载后必须匹配, 否则拒绝安装
$PY_SHA256 = @{
    'python-3.14.10-amd64.exe' = '92480239264744fe0386a1bd8275786fefa126e3129e56a68e22b52c73329965'
    'python-3.14.10-arm64.exe' = '5b9547e4edae2f6fb2fbfec5e26cf91b4ea191e3b07f7727d5a2c5c2cca93ed3'
    'python-3.14.10.exe'      = 'c8f1a16db9afd76ca74b5f8e28eeaad408bca10894c9d080443bde83def3ed09'
}
$PY_SIZE = @{
    'python-3.14.10-amd64.exe' = 33498520
    'python-3.14.10-arm64.exe' = 32777016
    'python-3.14.10.exe'      = 31966704
}
# 服务器基准校验接口 (服务端持有 python.org 官方基准)
$CHECK_URL = 'https://sxsznb.cn/python/check'

# ---------- 调用服务器基准校验接口 ----------
# sxsznb.cn 的 TLS 握手对 PowerShell 不友好 -> 用 Python urllib 调 (Python 已装好时可用)
function Invoke-RemoteCheck {
    param([string]$filename, [string]$sha256, [long]$size)
    $py = (Find-Python)
    if (-not $py) { return $false }
    $code = @'
import json, sys, urllib.request
fn, sha, size, url = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
body = json.dumps({"filename": fn, "sha256": sha, "size": size}).encode()
req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"})
r = json.loads(urllib.request.urlopen(req, timeout=30).read().decode())
print(json.dumps(r))
sys.exit(0 if r.get("valid") is True else 3)
'@
    $tmp = [System.IO.Path]::GetTempFileName() + '.py'
    [System.IO.File]::WriteAllText($tmp, $code, (New-Object System.Text.UTF8Encoding $false))
    try {
        $o = & $py $tmp $filename $sha256 $size $CHECK_URL 2>&1
        $code2 = $LASTEXITCODE
        if ($code2 -eq 0) { return $true }
        Say "    服务器校验结果: $($o -join ' ')" DarkGray
    } catch { }
    Remove-Item $tmp -Force -ErrorAction SilentlyContinue
    return $false
}
$EPO_HOST = 'https://download.sxsznb.cn/api/Ephemeris'
#$TOOL_URL = 'https://download.sxsznb.cn/ephemeris/epo_sync.py'   # 单文件工具在线副本(缺失时联网下载)
$SCRIPT_DIR = Split-Path -Parent $MyInvocation.MyCommand.Path
$EPH_PY   = Join-Path $SCRIPT_DIR 'Python单文件\epo_sync.py'
$REG_KEY  = 'HKCU:\Software\Classes\astrobox-eph'

$LOG_PATH = Join-Path $SCRIPT_DIR 'install_eph_launcher.log'
function Say($m, $c = 'White') {
    Write-Host $m -ForegroundColor $c
    try {
        $ts = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
        Add-Content -Path $LOG_PATH -Value ("[$ts] $m") -Encoding UTF8 -ErrorAction SilentlyContinue
    } catch { }
}

# ---------- 卸载 ----------
if ($Uninstall) {
    if (Test-Path $REG_KEY) { Remove-Item $REG_KEY -Recurse -Force; Say "已卸载 astrobox-eph:// 协议" Green }
    else { Say "协议未注册, 无需卸载" Yellow }
    exit 0
}

# ---------- Python 探测 ----------
function Test-PyExe($exe) {
    if (-not $exe -or -not (Test-Path $exe)) { return $false }
    try {
        $ok = & $exe -c 'import sys; print(1 if sys.version_info >= (3,10) else 0)' 2>$null
        return ($ok -eq '1')
    } catch { return $false }
}

function Find-Python {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        try {
            $exe = (& py -3 -c 'import sys; print(sys.executable)' 2>$null)
            if (Test-PyExe $exe) { return $exe }
        } catch {}
    }
    foreach ($n in 'python', 'python3') {
        $c = Get-Command $n -ErrorAction SilentlyContinue
        if ($c -and $c.Source -notmatch 'WindowsApps' -and (Test-PyExe $c.Source)) { return $c.Source }
    }
    $globs = @(
        "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python3*\python3.exe",
        "$env:ProgramFiles\Python3*\python.exe",
        "$env:ProgramFiles\Python3*\python3.exe",
        "${env:ProgramFiles(x86)}\Python3*\python.exe",
        "C:\Python3*\python.exe",
        "C:\Python3*\python3.exe"
    )
    $found = @()
    foreach ($g in $globs) { $found += Get-Item $g -ErrorAction SilentlyContinue }
    foreach ($f in ($found | Sort-Object FullName -Descending)) {
        if (Test-PyExe $f.FullName) { return $f.FullName }
    }
    return $null
}

# ---------- 按架构下载安装 Python ----------
function Install-Python {
    $cpu = $env:PROCESSOR_ARCHITEW6432
    if (-not $cpu) { $cpu = $env:PROCESSOR_ARCHITECTURE }
    switch ($cpu) {
        'AMD64' { $arch = 'amd64' }
        'ARM64' { $arch = 'arm64' }
        'x86'   { $arch = 'x86' }
        default { $arch = 'amd64' }
    }
    $dst = Join-Path $env:TEMP "python-$PYVER-$arch.exe"
    Say "  架构: $cpu -> $arch" Cyan

    #    HTTPS 优先(可走 CDN, 不硬编码 IP); 纯 IP:18080 仅兜底; python.org 官方保底
    $fname = if ($arch -eq 'amd64') { "python-$PYVER-amd64.exe" }
             elseif ($arch -eq 'arm64') { "python-$PYVER-arm64.exe" }
             else { "python-$PYVER.exe" }
    $cands = @(
        @("https://python.xn--i0vn2h5xj.cn/$fname", $fname),
        @("https://download.sxsznb.cn/python/$fname", $fname),
        @("http://8.156.42.220:18080/python/$fname", $fname)
    )

    $ok = $false
    foreach ($pair in $cands) {
        $u = $pair[0]; $fn = $pair[1]
        $expect = $PY_SHA256[$fn]
        $expectSize = $PY_SIZE[$fn]
        Say "  下载: $u" Cyan
        try {
            # 单源超时 90s: 某些源 TLS 握手会挂死, 不能让用户对着黑屏等 15 分钟。
            # 连不上就换下一个源 (IP 兜底一般秒通)。
            Invoke-WebRequest -Uri $u -OutFile $dst -UseBasicParsing -TimeoutSec 90
            if ((Test-Path $dst) -and (Get-Item $dst).Length -gt 1000000) {
                # 校验 1: 与本地写死的 python.org 官方 SHA-256/大小比对
                $got = (Get-FileHash $dst -Algorithm SHA256).Hash.ToLower()
                $gotSize = (Get-Item $dst).Length
                $localOk = $true
                if ($expect) {
                    if ($got -ne $expect) {
                        Say "  SHA-256 与官方值不符, 拒绝安装: 期望 $expect / 实得 $got" Red
                        Remove-Item $dst -Force -ErrorAction SilentlyContinue
                        continue
                    }
                    Say '  SHA-256 与官方值一致' Green
                }
                if ($expectSize -and $gotSize -ne $expectSize) {
                    Say "  文件大小不符: 期望 $expectSize / 实得 $gotSize" Red
                    Remove-Item $dst -Force -ErrorAction SilentlyContinue
                    continue
                }
                # 校验 2: 向服务器基准接口核对 (sxsznb.cn/python/check, 服务端持有官方基准)
                if (Invoke-RemoteCheck -filename $fn -sha256 $got -size $gotSize) {
                    Say '  服务器基准校验通过' Green
                } else {
                    Say '  服务器基准校验未通过 (可能无法联网或服务不可用), 继续使用已通过官方哈希校验的文件' Yellow
                }
                $fs = [System.IO.File]::OpenRead($dst)
                $b = New-Object byte[] 2
                $fs.Read($b, 0, 2) | Out-Null
                $fs.Close()
                if ($b[0] -eq 0x4D -and $b[1] -eq 0x5A) { $ok = $true; break }
                Say '  下载内容不是 exe, 换下一个源...' Yellow
            } else { Say '  文件过小, 换下一个源...' Yellow }
        } catch { Say "  此源失败: $($_.Exception.Message)" Yellow }
        Remove-Item $dst -Force -ErrorAction SilentlyContinue
    }
    if (-not $ok) {
        Say '  所有源下载失败。请确认源站可用, 或手动安装 Python 3.10+ 后重跑本脚本。' Red
        return $null
    }
    Say '  静默安装 (per-user, 加入 PATH, 含 py 启动器)...' Cyan
    $p = Start-Process -FilePath $dst -ArgumentList '/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_launcher=1', 'Include_test=0' -Wait -PassThru
    Remove-Item $dst -Force -ErrorAction SilentlyContinue
    if ($p.ExitCode -ne 0) { Say "  安装器退出码 $($p.ExitCode)" Red; return $null }
    Say '  安装器已退出, 等待 python.exe 就位...' Cyan
    # msiexec 可能在 Start-Process -Wait 返回后才真正落盘 python.exe,
    # 这里轮询最多 90s, 避免"装完却找不到 python"直接失败。
    for ($i = 0; $i -lt 30; $i++) {
        $py = Find-Python
        if ($py) { Say '  安装完成' Green; return $py }
        Start-Sleep -Seconds 3
    }
    Say '  安装完成但仍找不到可用的 python.exe' Red
    return $null
}

# ---------- 确保 Python + 依赖就绪 ----------
function Ensure-Env {
    $py = Find-Python
    if (-not $py) {
        Say '  未找到 Python, 联网下载安装中...' Yellow
        $py = Install-Python
        if (-not $py) {
            # 再试一次探测 (安装器刚结束时 PATH 还没刷新)
            $py = Find-Python
        }
        if (-not $py) {
            foreach ($guess in @(
                "$env:LOCALAPPDATA\Programs\Python\Python314\python.exe",
                "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
                "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe")) {
                if (Test-PyExe $guess) { $py = $guess; break }
            }
        }
    }
    if (-not $py) { return $null }
    if (-not ((& $py -c 'import Crypto; print(1)' 2>$null) -eq '1')) {
        Say '  安装 pycryptodome ...' Cyan
        & $py -m pip install --disable-pip-version-check pycryptodome | Out-Null
        if ($LASTEXITCODE -ne 0) {
            & $py -m pip install --disable-pip-version-check -i https://pypi.tuna.tsinghua.edu.cn/simple pycryptodome | Out-Null
        }
        if (-not ((& $py -c 'import Crypto; print(1)' 2>$null) -eq '1')) {
            Say '  pycryptodome 安装失败' Red; return $null
        }
    }
    return $py
}

# ============================================================
#  被协议唤起: 确保环境 -> 调 epo_sync.py
# ============================================================
# ---------- 确保工具单文件存在 (缺失则联网下载) ----------
# 注意: download.sxsznb.cn 对 PowerShell/curl 的 TLS 握手不友好(会断),
#       只有 Python urllib 能稳定连通 -> 下载走 python。
# 安全: 下载后必须通过 SHA-256 校验, 不匹配则拒绝使用。
$TOOL_URLS = @(
    'https://download.sxsznb.cn/ephemeris/epo_sync.py',
    'https://raw.githubusercontent.com/sxsznb/Xiaomi-Watch-Time-Sync/main/epo_sync.py',
    'http://8.156.42.220:18080/ephemeris/epo_sync.py'
)
$TOOL_SHA256 = '49eca06ce83aea1ac32e5c026b7ca82c1207e1c6306aa513f48dd8bbcc7a130e'

function Get-Sha256($path) {
    (Get-FileHash -Path $path -Algorithm SHA256).Hash.ToLower()
}

function Invoke-PyDownload {
    param([string]$Url, [string]$Out, [int]$MinBytes = 10000)
    $py = (Find-Python)
    if (-not $py) { return $false }
    $code = @'
import sys, urllib.request
url, out, minb = sys.argv[1], sys.argv[2], int(sys.argv[3])
req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
d = urllib.request.urlopen(req, timeout=120).read()
if len(d) < minb:
    print('too small', len(d)); sys.exit(2)
open(out, 'wb').write(d)
print('ok', len(d))
'@
    $tmp = [System.IO.Path]::GetTempFileName() + '.py'
    [System.IO.File]::WriteAllText($tmp, $code, (New-Object System.Text.UTF8Encoding $false))
    try {
        $o = & $py $tmp $Url $Out $MinBytes 2>&1
        if ($LASTEXITCODE -eq 0 -and (Test-Path $Out)) { return $true }
        Say "    $($o -join ' ')" DarkGray
    } catch { }
    Remove-Item $tmp -Force -ErrorAction SilentlyContinue
    return $false
}

function Ensure-Tool {
    if ((Test-Path $EPH_PY) -and (Get-Item $EPH_PY).Length -gt 10000) {
        $h = Get-Sha256 $EPH_PY
        if ($h -eq $TOOL_SHA256) { return $true }
        Say "  本地 epo_sync.py 哈希不符 (期望 $TOOL_SHA256 / 实得 $h), 重新下载" Yellow
        Remove-Item $EPH_PY -Force -ErrorAction SilentlyContinue
    }
    $dir = Split-Path -Parent $EPH_PY
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    foreach ($u in $TOOL_URLS) {
        Say "  下载工具: $u" Cyan
        if (Invoke-PyDownload -Url $u -Out $EPH_PY) {
            $h = Get-Sha256 $EPH_PY
            if ($h -eq $TOOL_SHA256) { Say '  工具下载完成 (SHA-256 校验通过)' Green; return $true }
            Say "  SHA-256 不匹配, 拒绝使用: 期望 $TOOL_SHA256 / 实得 $h" Red
            Remove-Item $EPH_PY -Force -ErrorAction SilentlyContinue
            continue
        }
        Say '  此源失败, 换下一个...' Yellow
        Remove-Item $EPH_PY -Force -ErrorAction SilentlyContinue
    }
    Say '  所有源均不可用或校验失败' Red
    return $false
}

# ============================================================
#  被协议唤起: 确保环境 -> 调 epo_sync.py
# ============================================================
if ($Url) {
    # 严格白名单 (逐项校验, 不靠一个大正则):
    #   1) scheme://action      action 只能是 push/daemon/stop
    #   2) 查询键               只能是 addr / cloud
    #   3) addr                 合法蓝牙 MAC
    #   4) cloud                必须是 https, 且主机名在自己的域名白名单里
    # 这样 cloud=https://evil.com/x 这类注入在 PowerShell 侧就被挡掉,
    # Python 侧 (check_cloud_url) 再做一次同样规则的校验, 双保险。
    $OK_HOSTS = @('download.sxsznb.cn', 'sxsznb.cn')
    $m = [regex]::Match($Url, '^astrobox-eph://(push|daemon|stop)(\?(.*))?$')
    if (-not $m.Success) { Say '非法协议参数 (action), 已拒绝。' Red; exit 1 }
    $pairs = @{}
    if ($m.Groups[3].Success -and $m.Groups[3].Value) {
        foreach ($kv in $m.Groups[3].Value -split '&') {
            if (-not $kv) { continue }
            $i = $kv.IndexOf('=')
            if ($i -lt 1) { Say '非法协议参数 (片段), 已拒绝。' Red; exit 1 }
            $k = $kv.Substring(0, $i)
            $v = [uri]::UnescapeDataString($kv.Substring($i + 1))
            if ($k -notin @('addr', 'cloud')) { Say "非法协议参数 (键 $k), 已拒绝。" Red; exit 1 }
            $pairs[$k] = $v
        }
    }
    if ($pairs.ContainsKey('addr') -and $pairs['addr'] -notmatch '^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$') {
        Say '非法协议参数 (addr), 已拒绝。' Red; exit 1
    }
    if ($pairs.ContainsKey('cloud')) {
        $cu = $null
        if (-not [uri]::TryCreate($pairs['cloud'], [System.UriKind]::Absolute, [ref]$cu)) {
            Say '非法协议参数 (cloud 格式), 已拒绝。' Red; exit 1
        }
        if ($cu.Scheme -ne 'https') { Say '非法协议参数 (cloud 需 https), 已拒绝。' Red; exit 1 }
        if ($cu.UserInfo) { Say '非法协议参数 (cloud 含 userinfo), 已拒绝。' Red; exit 1 }
        if ($cu.Host.ToLower() -notin $OK_HOSTS) { Say "非法协议参数 (cloud 域名 $($cu.Host)), 已拒绝。" Red; exit 1 }
    }
    $env:EPH_URL = $Url
    Say "== 星历推送 (协议唤起) ==" Cyan
    Say "  URL: $Url" DarkGray
    Say "  日志: $LOG_PATH" DarkGray
    $py = Ensure-Env
    if (-not $py) {
        Say '  环境准备失败 (Python 未装好或 pycryptodome 缺失), 详见日志。' Red
        Say '  按任意键关闭...' DarkGray
        try { $null = $Host.UI.RawUI.ReadKey('NoEcho,IncludeKeyDown') } catch { Start-Sleep -Seconds 20 }
        exit 1
    }
    if (-not (Ensure-Tool)) {
        Say "  缺少 $EPH_PY 且无法下载, 详见日志。" Red
        Say '  按任意键关闭...' DarkGray
        try { $null = $Host.UI.RawUI.ReadKey('NoEcho,IncludeKeyDown') } catch { Start-Sleep -Seconds 20 }
        exit 1
    }
    # 若 URL 未带 cloud, 补上默认云端源
    if ($Url -notmatch 'cloud=') { $Url = "$Url&cloud=$EPO_HOST" }
    Say "  Python: $py" DarkGray
    # 独立控制台运行 (epo_sync.py 内部会再自分离一次)
    # URL 只经环境变量传递, 不进命令行 -> 彻底避免引号逃逸
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $py
    $psi.Arguments = "`"$EPH_PY`""
    $psi.UseShellExecute = $false
    $psi.WorkingDirectory = $SCRIPT_DIR
    $psi.EnvironmentVariables['EPH_URL'] = $Url
    $psi.EnvironmentVariables['PYTHONIOENCODING'] = 'utf-8'
    $psi.EnvironmentVariables['PYTHONUNBUFFERED'] = '1'
    # GUI 唤起不弹黑框 (用户看到的是 AstroBox 进度; 细节写 eph_push.log)
    $psi.WindowStyle = 'Hidden'
    $psi.CreateNoWindow = $true
    try { [System.Diagnostics.Process]::Start($psi) | Out-Null } catch {
        $env:EPH_URL = $Url
        Start-Process -FilePath $py -ArgumentList "`"$EPH_PY`""
    }
    exit 0
}

# ============================================================
#  首次安装: 确保环境 + 注册协议
# ============================================================
Say '== [1/3] 检测 Python 环境 ==' Cyan
$py = Ensure-Env
if (-not $py) { Say '  Python 环境准备失败' Red; exit 1 }
Say "  Python: $py" Green

Say '== [2/3] 准备 epo_sync.py ==' Cyan
if (Ensure-Tool) { Say "  $EPH_PY" Green }
else { Say '  工具缺失且无法下载' Red; exit 1 }

Say '== [3/3] 注册 astrobox-eph:// 协议 ==' Cyan
# 协议指向本脚本 (纯 PowerShell) -> 即使系统没 Python, 插件唤起时也能自动下载安装
$psExe = (Get-Process -Id $PID).Path
if (-not $psExe) { $psExe = 'powershell.exe' }
$self = $MyInvocation.MyCommand.Path
$cmd = "`"$psExe`" -NoProfile -ExecutionPolicy Bypass -File `"$self`" -Url `"%1`""
New-Item -Path $REG_KEY -Force | Out-Null
Set-ItemProperty -Path $REG_KEY -Name '(default)' -Value 'URL:Ephemeris Sync Protocol'
New-ItemProperty -Path $REG_KEY -Name 'URL Protocol' -Value '' -PropertyType String -Force | Out-Null
New-Item -Path "$REG_KEY\shell\open\command" -Force | Out-Null
Set-ItemProperty -Path "$REG_KEY\shell\open\command" -Name '(default)' -Value $cmd
Say "  命令: $cmd" Green

Say ''
Say '完成!' Green
Say '  1) 完全重启 AstroBox, 在「Xiaomi Watch Ephemeris Sync」插件点「推送星历」(一键)' White
Say "  2) 或命令行: `"$py`" `"$EPH_PY`" --cloud $EPO_HOST" White
Say '  3) 没装 Python 也没关系: 插件点按钮时本脚本会自动联网下载安装' White
Say '卸载协议: .\install_eph_launcher.ps1 -Uninstall' DarkGray