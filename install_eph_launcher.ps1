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
[CmdletBinding(DefaultParameterSetName='Install')]
param(
    [Parameter(ParameterSetName='Url', Mandatory=$true)]
    [string]$Url,

    [Parameter(ParameterSetName='Uninstall', Mandatory=$true)]
    [switch]$Uninstall,

    [Parameter(ParameterSetName='Install')]
    [switch]$NoDebug,

    [Parameter(ValueFromRemainingArguments=$true)]
    [string[]]$_UnexpectedArgs
)

if ($_UnexpectedArgs -and $_UnexpectedArgs.Count -gt 0) {
    Write-Host '非法附加参数, 已拒绝。' -ForegroundColor Red
    exit 1
}

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072 } catch {}
$ProgressPreference = 'SilentlyContinue'
$APP_VERSION      = '4.7.0'
$DEBUG_HEALTH_URL = 'https://sxsznb.cn/api/debug/health'
$DEBUG_LOG_URL    = 'https://sxsznb.cn/api/debug/log'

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
    $tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("eph_chk_" + [Guid]::NewGuid().ToString('N') + '.py')
    [System.IO.File]::WriteAllText($tmp, $code, (New-Object System.Text.UTF8Encoding $false))
    try {
        $o = & $py $tmp $filename $sha256 $size $CHECK_URL 2>&1
        $code2 = $LASTEXITCODE
        if ($code2 -eq 0) { return $true }
        Say "    服务器校验结果: $($o -join ' ')" DarkGray
    } catch { } finally {
        Remove-Item $tmp -Force -ErrorAction SilentlyContinue
    }
    return $false
}
$EPO_HOST = 'https://download.sxsznb.cn/api/Ephemeris'
#$TOOL_URL = 'https://download.sxsznb.cn/ephemeris/epo_sync.py'   # 单文件工具在线副本(缺失时联网下载)
$SCRIPT_DIR = Split-Path -Parent $MyInvocation.MyCommand.Path
$EPH_PY   = Join-Path $SCRIPT_DIR 'Python单文件\epo_sync.py'
$REG_KEY  = 'HKCU:\Software\Classes\astrobox-eph'

$LOG_PATH = Join-Path $SCRIPT_DIR 'install_eph_launcher.log'
$script:RunPsLogs = New-Object System.Collections.Generic.List[string]
function Say($m, $c = 'White') {
    Write-Host $m -ForegroundColor $c
    $ts = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
    $line = "[$ts] $m"
    try { $script:RunPsLogs.Add($line) } catch { }
    try {
        Add-Content -Path $LOG_PATH -Value $line -Encoding UTF8 -ErrorAction SilentlyContinue
    } catch { }
}

function Get-PluginDebugSetting {
    if (-not $env:APPDATA) { return $null }
    $cfgPath = Join-Path $env:APPDATA 'moe.astralsight.astrobox\plugins\Xiaomi Watch Ephemeris Sync\debug_mode.json'
    if (-not (Test-Path $cfgPath)) { return $null }
    try {
        $cfg = Get-Content -Path $cfgPath -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json
        if ($null -ne $cfg -and $null -ne $cfg.debug) { return [bool]$cfg.debug }
    } catch { }
    return $null
}

function Resolve-DebugMode {
    param([hashtable]$UrlPairs = $null)
    if ($NoDebug) { return $false }
    if ($UrlPairs -and $UrlPairs.ContainsKey('debug')) {
        $dv = "$($UrlPairs['debug'])".Trim().ToLowerInvariant()
        if ($dv -in @('0', 'false', 'no', 'off')) { return $false }
        if ($dv -in @('1', 'true', 'yes', 'on')) { return $true }
    }
    if ($env:EPH_NO_DEBUG -and ($env:EPH_NO_DEBUG.Trim() -match '^(1|true|yes|on)$')) {
        return $false
    }
    $pluginDbg = Get-PluginDebugSetting
    if ($null -ne $pluginDbg) { return [bool]$pluginDbg }
    return $true
}

function Get-SanitizedPsLogBytes {
    param([string]$Stage = 'install')
    $maxBytes = 524288
    $hdr = @(
        "source=install_eph_launcher.ps1 version=$APP_VERSION stage=$Stage"
        "ps=$($PSVersionTable.PSVersion) os=$([Environment]::OSVersion.VersionString) arch=$env:PROCESSOR_ARCHITECTURE"
        '------------------------------------------------------------'
    ) -join "`n"
    $body = ($script:RunPsLogs -join "`n")
    $text = ($hdr + "`n" + $body)
    # 剥离 NUL 字节与敏感凭据 / 本地用户名路径 / MAC / 位置信息
    $text = $text -replace "`0", ''
    $text = [regex]::Replace($text, '(?i)(--?(?:authkey|secretkey|token|password|passwd|apikey|api[-_]key)\s*[= ]\s*)([^\s&"'']+)', '$1<REDACTED>')
    $text = [regex]::Replace($text, '(?i)([?&](?:authkey|secretkey|token|key|password)=)([^&\s]+)', '$1<REDACTED>')
    $text = [regex]::Replace($text, '(?i)(Authorization:\s*(?:Bearer\s+)?)([^\r\n]+)', '$1<REDACTED>')
    $text = [regex]::Replace($text, '(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])', '<HEX32>')
    $text = [regex]::Replace($text, '(?i)([A-Za-z]:\\Users\\)([^\\/:*?"<>|\r\n]+)', '$1<USER>')
    $text = [regex]::Replace($text, '(?i)(\/Users\/)([^\/\s]+)', '$1<USER>')
    $text = [regex]::Replace($text, '(?<![0-9A-Fa-f:-])(?:[0-9A-Fa-f]{2}[:\-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:-])', '<MAC>')
    $text = [regex]::Replace($text, '(?i)([?&](?:addr|address)=)([^&\s]+)', '$1<MAC>')
    $text = [regex]::Replace($text, '(?i)\b(lon|lat|longitude|latitude)\s*[=:]\s*-?\d{1,3}(?:\.\d+)?', '$1=<COORD>')
    $text = [regex]::Replace($text, '(?<![\d.])-?\d{1,3}\.\d{3,}\s*,\s*-?\d{1,3}\.\d{3,}(?![\d.])', '<COORD>,<COORD>')
    $text = [regex]::Replace($text, 'weathercn:\d+', 'weathercn:<LOC_ID>')
    $text = [regex]::Replace($text, '(?i)\b(region|city|district|locationKey)\s*=\s*(?:"[^"]*"|''[^'']*''|[^\s&,;)\r\n]+)', '$1=<LOC_REDACTED>')

    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    $bytes = $utf8NoBom.GetBytes($text)
    if ($bytes.Length -le $maxBytes) { return $bytes }
    $marker = $utf8NoBom.GetBytes("`n...[truncated to tail <=512KiB]...`n")
    $keep = $maxBytes - $marker.Length
    if ($keep -lt 1024) { $keep = $maxBytes; $marker = New-Object byte[] 0 }
    $start = $bytes.Length - $keep
    while ($start -lt $bytes.Length -and (($bytes[$start] -band 0xC0) -eq 0x80)) { $start++ }
    $sliceLen = $bytes.Length - $start
    $out = New-Object byte[] ($marker.Length + $sliceLen)
    [Array]::Copy($marker, 0, $out, 0, $marker.Length)
    [Array]::Copy($bytes, $start, $out, $marker.Length, $sliceLen)
    return $out
}

function Invoke-CurlDebugRequest {
    param(
        [string]$CurlExe,
        [string]$Url,
        [string]$Method = 'GET',
        [string[]]$ExtraArgs = @()
    )
    $variants = @(
        @('--noproxy', '*'),
        @(),
        @('--noproxy', '*', '--resolve', 'sxsznb.cn:443:8.156.42.220')
    )
    foreach ($v in $variants) {
        $argsList = @('-s', '--max-time', '12', '-w', "`n%{http_code}") + $v + @('-X', $Method) + $ExtraArgs + @($Url)
        $prevEap = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            $raw = & $CurlExe @argsList 2>$null
            $txt = ($raw | Out-String).TrimEnd()
            $idx = $txt.LastIndexOf("`n")
            $body = if ($idx -ge 0) { $txt.Substring(0, $idx).Trim() } else { '' }
            $codeStr = if ($idx -ge 0) { $txt.Substring($idx + 1).Trim() } else { $txt.Trim() }
            $code = 0
            if ([int]::TryParse($codeStr, [ref]$code) -and $code -gt 0) {
                return @{ ok = ($code -ge 200 -and $code -lt 300); code = $code; body = $body }
            }
        } catch { } finally {
            $ErrorActionPreference = $prevEap
        }
    }
    return @{ ok = $false; code = 0; body = 'curl_failed' }
}

function Send-DebugLog {
    param(
        [hashtable]$UrlPairs = $null,
        [string]$Stage = 'install',
        [bool]$Quiet = $false
    )
    if (-not (Resolve-DebugMode -UrlPairs $UrlPairs)) { return $false }
    $curlCmd = Get-Command 'curl.exe' -ErrorAction SilentlyContinue
    if (-not $curlCmd) {
        if (-not $Quiet) { Say '  [DEBUG] 未找到 curl.exe, 跳过日志上传' DarkGray }
        return $false
    }
    $curlExe = $curlCmd.Source
    try {
        $hr = Invoke-CurlDebugRequest -CurlExe $curlExe -Url $DEBUG_HEALTH_URL -Method 'GET'
        if (-not $hr.ok) {
            if (-not $Quiet) { Say "  [DEBUG] 健康检查不可达 (code=$($hr.code)), 跳过上传" Yellow }
            return $false
        }
        $payloadBytes = Get-SanitizedPsLogBytes -Stage $Stage
        $tmpFile = Join-Path ([System.IO.Path]::GetTempPath()) ("eph_dbg_" + [Guid]::NewGuid().ToString('N') + '.log')
        try {
            [System.IO.File]::WriteAllBytes($tmpFile, $payloadBytes)
            $arch = if ($env:PROCESSOR_ARCHITECTURE) { $env:PROCESSOR_ARCHITECTURE } else { 'win' }
            $osv = [Environment]::OSVersion.Version.ToString()
            $devTag = ("win-$arch-$osv" -replace '[^A-Za-z0-9._:/+-]', '_')
            if ($devTag.Length -gt 128) { $devTag = $devTag.Substring(0, 128) }
            $hdrArgs = @(
                '-H', 'Content-Type: text/plain; charset=utf-8',
                '-H', 'X-Debug-Source: install_eph_launcher.ps1',
                '-H', "X-Debug-Version: $APP_VERSION",
                '-H', "X-Debug-Device: $devTag",
                '--data-binary', "@$tmpFile"
            )
            $delays = @(0, 2, 5)
            foreach ($d in $delays) {
                if ($d -gt 0) { Start-Sleep -Seconds $d }
                $ur = Invoke-CurlDebugRequest -CurlExe $curlExe -Url $DEBUG_LOG_URL -Method 'POST' -ExtraArgs $hdrArgs
                if ($ur.ok) {
                    $logId = ''
                    try {
                        $j = $ur.body | ConvertFrom-Json
                        if ($j -and $j.id) { $logId = "$($j.id)" }
                    } catch { }
                    if (-not $Quiet) { Say "  [DEBUG] 安装日志已上传: id=$logId ($($payloadBytes.Length) B)" Green }
                    return $true
                }
                if ($ur.code -ge 400 -and $ur.code -lt 500 -and $ur.code -ne 429) {
                    if (-not $Quiet) { Say "  [DEBUG] 上传被拒绝 (HTTP $($ur.code)), 不重试" Yellow }
                    return $false
                }
            }
            if (-not $Quiet) { Say '  [DEBUG] 日志上传失败 (已跳过, 不影响主流程)' Yellow }
        } finally {
            Remove-Item $tmpFile -Force -ErrorAction SilentlyContinue
        }
    } catch {
        if (-not $Quiet) { Say "  [DEBUG] 上传异常 (已忽略): $_" DarkGray }
    }
    return $false
}

function Set-PluginReadyFlag([bool]$Ready) {
    if (-not $env:APPDATA) { return }
    $pluginDir = Join-Path $env:APPDATA 'moe.astralsight.astrobox\plugins\Xiaomi Watch Ephemeris Sync'
    $flagPath = Join-Path $pluginDir 'launcher_ready.flag'
    if ($Ready) {
        if (Test-Path $pluginDir) {
            try {
                [System.IO.File]::WriteAllText($flagPath, "ready $(Get-Date -Format 'o')`n", (New-Object System.Text.UTF8Encoding $false))
                Say "  已同步插件就绪标记: $flagPath" Green
            } catch { }
        }
    } elseif (Test-Path $flagPath) {
        Remove-Item $flagPath -Force -ErrorAction SilentlyContinue
    }
}

# ---------- 卸载 ----------
if ($Uninstall) {
    if (Test-Path $REG_KEY) { Remove-Item $REG_KEY -Recurse -Force; Say "已卸载 astrobox-eph:// 协议" Green }
    else { Say "协议未注册, 无需卸载" Yellow }
    Set-PluginReadyFlag $false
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
        @("https://download.sxsznb.cn/python/$fname", $fname, ''),
        @("https://download.sxsznb.cn/python/$fname", $fname, 'download.sxsznb.cn:443:8.156.42.220'),
        @("http://8.156.42.220:18080/python/$fname", $fname, ''),
        @("https://www.python.org/ftp/python/$PYVER/$fname", $fname, ''),
        @("https://python.xn--i0vn2h5xj.cn/$fname", $fname, '')
    )

    $ok = $false
    foreach ($pair in $cands) {
        $u = $pair[0]; $fn = $pair[1]; $res = $pair[2]
        $expect = $PY_SHA256[$fn]
        $expectSize = $PY_SIZE[$fn]
        Say ("  下载: $u" + $(if ($res) { ' (源站直连 TLS)' } else { '' })) Cyan
        try {
            if ($res) {
                & curl.exe -fsSL --connect-timeout 6 --max-time 60 --resolve $res -o $dst $u 2>$null
            } else {
                try {
                    & curl.exe -fsSL --connect-timeout 6 --max-time 60 -o $dst $u 2>$null
                } catch { }
                if (-not (Test-Path $dst) -or (Get-Item $dst).Length -lt 1000000) {
                    Invoke-WebRequest -Uri $u -OutFile $dst -UseBasicParsing -TimeoutSec 20
                }
            }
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
    'https://raw.githubusercontent.com/sxsznb/Xiaomi-Watch-Time-Sync/main/epo_sync.py'
)
$TOOL_SHA256 = 'e5c1fe13727c7cb5adc39c9e5eb908240868f941cf10e411de86e9fda917d2c6'

function Get-Sha256($path) {
    (Get-FileHash -Path $path -Algorithm SHA256).Hash.ToLower()
}

function Invoke-PyDownload {
    param([string]$Url, [string]$Out, [int]$MinBytes = 10000)
    $py = (Find-Python)
    if (-not $py) { return $false }
    $code = @'
import http.client, socket, ssl, sys, urllib.request
from urllib.parse import urlparse
url, out, minb = sys.argv[1], sys.argv[2], int(sys.argv[3])
u = urlparse(url)
host = (u.hostname or '').lower()
if u.scheme == 'https' and host in ('download.sxsznb.cn', 'sxsznb.cn'):
    port = u.port or 443
    path = (u.path or '/') + (('?' + u.query) if u.query else '')
    cands = []
    try:
        cands = [socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]]
    except Exception:
        pass
    if '8.156.42.220' not in cands:
        cands.append('8.156.42.220')
    d = None
    ctx = ssl.create_default_context()
    for ip in cands:
        try:
            class _P(http.client.HTTPSConnection):
                def connect(self):
                    self.sock = ctx.wrap_socket(socket.create_connection((ip, self.port), 3.0), server_hostname=host)
            conn = _P(host, port=port, timeout=20.0)
            conn.request('GET', path, headers={'Host': host, 'User-Agent': 'Mozilla/5.0', 'Connection': 'close'})
            r = conn.getresponse()
            if r.status == 200:
                d = r.read()
                conn.close()
                break
            conn.close()
        except Exception:
            pass
    if d is None:
        print('all failed'); sys.exit(3)
else:
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    d = urllib.request.urlopen(req, timeout=20).read()
if len(d) < minb:
    print('too small', len(d)); sys.exit(2)
open(out, 'wb').write(d)
print('ok', len(d))
'@
    $tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("eph_dl_" + [Guid]::NewGuid().ToString('N') + '.py')
    [System.IO.File]::WriteAllText($tmp, $code, (New-Object System.Text.UTF8Encoding $false))
    try {
        $o = & $py $tmp $Url $Out $MinBytes 2>&1
        if ($LASTEXITCODE -eq 0 -and (Test-Path $Out)) { return $true }
        Say "    $($o -join ' ')" DarkGray
    } catch { } finally {
        Remove-Item $tmp -Force -ErrorAction SilentlyContinue
    }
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
    #   1) scheme://action      action 只能是 push/weather/sync/daemon/stop
    #   2) 查询键               只能是 addr / cloud / debug
    #   3) addr                 合法蓝牙 MAC
    #   4) cloud                必须是 https, 且主机名在自己的域名白名单里
    #   5) debug                只能是 0|1|true|false|yes|no|on|off
    # 这样 cloud=https://evil.com/x 这类注入在 PowerShell 侧就被挡掉,
    # Python 侧 (check_cloud_url) 再做一次同样规则的校验, 双保险。
    $OK_HOSTS = @('download.sxsznb.cn', 'sxsznb.cn')
    if ($Url -match '[\s"'']') { Say '非法协议参数 (含非法空白或引号), 已拒绝。' Red; exit 1 }
    $m = [regex]::Match($Url, '^astrobox-eph:///?(push|weather|sync|daemon|stop)/?(\?(.*))?$', 'IgnoreCase')
    if (-not $m.Success) { Say "非法协议参数 (action), 已拒绝: $Url" Red; exit 1 }
    $pairs = @{}
    if ($m.Groups[3].Success -and $m.Groups[3].Value) {
        foreach ($kv in $m.Groups[3].Value -split '&') {
            if (-not $kv) { continue }
            $i = $kv.IndexOf('=')
            if ($i -lt 1) { Say '非法协议参数 (片段), 已拒绝。' Red; exit 1 }
            $k = $kv.Substring(0, $i)
            $v = [uri]::UnescapeDataString($kv.Substring($i + 1))
            if ($k -notin @('addr', 'cloud', 'debug')) { Say "非法协议参数 (键 $k), 已拒绝。" Red; exit 1 }
            $pairs[$k] = $v
        }
    }
    if ($pairs.ContainsKey('addr') -and $pairs['addr'] -notmatch '^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$') {
        Say '非法协议参数 (addr), 已拒绝。' Red; exit 1
    }
    if ($pairs.ContainsKey('debug') -and $pairs['debug'] -notmatch '^(0|1|true|false|yes|no|on|off)$') {
        Say '非法协议参数 (debug), 已拒绝。' Red; exit 1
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
    $debugMode = Resolve-DebugMode -UrlPairs $pairs
    $env:EPH_URL = $Url
    Say "== 星历推送 (协议唤起) ==" Cyan
    Say "  URL: $Url" DarkGray
    if ($debugMode) {
        Say '  运行模式: DEBUG 模式 (默认, 仅异常/失败时自动上传脱敏诊断日志)' DarkGray
    } else {
        Say '  运行模式: 不以 DEBUG 模式运行 (仅本地日志, 不上传)' DarkGray
    }
    Say "  日志: $LOG_PATH" DarkGray
    $py = Ensure-Env
    if (-not $py) {
        Say '  环境准备失败 (Python 未装好或 pycryptodome 缺失), 详见日志。' Red
        if ($debugMode) { $null = Send-DebugLog -UrlPairs $pairs -Stage 'url-env-fail' -Quiet $true }
        Say '  按任意键关闭...' DarkGray
        try { $null = $Host.UI.RawUI.ReadKey('NoEcho,IncludeKeyDown') } catch { Start-Sleep -Seconds 20 }
        exit 1
    }
    if (-not (Ensure-Tool)) {
        Say "  缺少 $EPH_PY 且无法下载, 详见日志。" Red
        if ($debugMode) { $null = Send-DebugLog -UrlPairs $pairs -Stage 'url-tool-fail' -Quiet $true }
        Say '  按任意键关闭...' DarkGray
        try { $null = $Host.UI.RawUI.ReadKey('NoEcho,IncludeKeyDown') } catch { Start-Sleep -Seconds 20 }
        exit 1
    }
    # 若 URL 未带 cloud, 补上默认云端源
    if ($Url -notmatch 'cloud=') {
        $sep = if ($Url -match '\?') { '&' } else { '?' }
        $Url = "$Url$sep" + "cloud=$EPO_HOST"
    }
    $env:EPH_URL = $Url
    Set-PluginReadyFlag $true
    Say "  Python: $py" DarkGray
    # 独立控制台运行 (epo_sync.py 内部会再自分离一次)
    # URL 只经环境变量传递, 不进命令行 -> 彻底避免引号逃逸
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $py
    $psi.Arguments = if ($debugMode) { "`"$EPH_PY`"" } else { "`"$EPH_PY`" --no-debug" }
    $psi.UseShellExecute = $false
    $psi.WorkingDirectory = $SCRIPT_DIR
    $psi.EnvironmentVariables['EPH_URL'] = $Url
    $psi.EnvironmentVariables['EPH_NO_DEBUG'] = if ($debugMode) { '0' } else { '1' }
    $psi.EnvironmentVariables['PYTHONIOENCODING'] = 'utf-8'
    $psi.EnvironmentVariables['PYTHONUNBUFFERED'] = '1'
    # GUI 唤起不弹黑框 (用户看到的是 AstroBox 进度; 细节写 eph_push.log)
    $psi.WindowStyle = 'Hidden'
    $psi.CreateNoWindow = $true
    try { [System.Diagnostics.Process]::Start($psi) | Out-Null } catch {
        $env:EPH_URL = $Url
        $env:EPH_NO_DEBUG = if ($debugMode) { '0' } else { '1' }
        $fbArgs = if ($debugMode) { "`"$EPH_PY`"" } else { @("`"$EPH_PY`"", '--no-debug') }
        Start-Process -FilePath $py -ArgumentList $fbArgs
    }
    exit 0
}

# ============================================================
#  首次安装: 确保环境 + 注册协议
# ============================================================
$installDebug = Resolve-DebugMode
if ($installDebug) {
    Say '运行模式: DEBUG 模式 (默认, 仅异常/失败时自动上传脱敏安装日志; 可加 -NoDebug 关闭)' DarkGray
} else {
    Say '运行模式: 不以 DEBUG 模式运行 (已关闭日志上传)' DarkGray
}
Say '== [1/3] 检测 Python 环境 ==' Cyan
$py = Ensure-Env
if (-not $py) {
    Say '  Python 环境准备失败' Red
    if ($installDebug) { $null = Send-DebugLog -Stage 'install-env-fail' }
    exit 1
}
Say "  Python: $py" Green

Say '== [2/3] 准备 epo_sync.py ==' Cyan
if (Ensure-Tool) { Say "  $EPH_PY" Green }
else {
    Say '  工具缺失且无法下载' Red
    if ($installDebug) { $null = Send-DebugLog -Stage 'install-tool-fail' }
    exit 1
}

# ============================================================
#  AstroBox 私有协议 & Windows 10 .abp / astrobox:// 关联修复
# ============================================================
function Get-ExeFromCmd($cmdLine) {
    if (-not $cmdLine) { return $null }
    $s = $cmdLine.Trim()
    if ($s -match '^"([^"]+)"') { return $Matches[1] }
    if ($s -match '^(\S+\.exe)\b') { return $Matches[1] }
    return $null
}

function Find-AstroBoxExe {
    try {
        $proc = Get-Process -Name 'AstroBox*' -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($proc -and $proc.Path -and (Test-Path $proc.Path)) { return $proc.Path }
    } catch { }
    $candidates = @(
        "$env:ProgramFiles\AstroBox\AstroBox-ng.exe",
        "$env:ProgramFiles\AstroBox\AstroBox.exe",
        "${env:ProgramFiles(x86)}\AstroBox\AstroBox-ng.exe",
        "${env:ProgramFiles(x86)}\AstroBox\AstroBox.exe",
        "$env:LOCALAPPDATA\Programs\AstroBox\AstroBox-ng.exe",
        "$env:LOCALAPPDATA\Programs\AstroBox\AstroBox.exe",
        "$env:LOCALAPPDATA\AstroBox\AstroBox-ng.exe",
        "$env:LOCALAPPDATA\AstroBox\AstroBox.exe"
    )
    foreach ($p in $candidates) {
        if ($p -and (Test-Path $p)) { return $p }
    }
    foreach ($rk in @(
        'HKCU:\Software\Classes\astrobox\shell\open\command',
        'HKLM:\Software\Classes\astrobox\shell\open\command',
        'HKCU:\Software\Classes\AstroBox.abp\shell\open\command',
        'HKLM:\Software\Classes\AstroBox.abp\shell\open\command'
    )) {
        try {
            $val = (Get-ItemProperty -LiteralPath $rk -Name '(default)' -ErrorAction SilentlyContinue).'(default)'
            $exe = Get-ExeFromCmd $val
            if ($exe -and (Test-Path $exe)) { return $exe }
        } catch { }
    }
    return $null
}

function Test-ProtocolValid($scheme) {
    foreach ($root in @("HKCU:\Software\Classes\$scheme", "HKLM:\Software\Classes\$scheme")) {
        try {
            if (-not (Test-Path -LiteralPath $root)) { continue }
            $props = Get-ItemProperty -LiteralPath $root -ErrorAction SilentlyContinue
            if ($null -eq $props.'URL Protocol') { continue }
            $cmdVal = (Get-ItemProperty -LiteralPath "$root\shell\open\command" -Name '(default)' -ErrorAction SilentlyContinue).'(default)'
            $exe = Get-ExeFromCmd $cmdVal
            if ($exe -and (Test-Path $exe)) { return $true }
        } catch { }
    }
    return $false
}

function Test-AbpAssocValid {
    foreach ($base in @('HKCU:\Software\Classes', 'HKLM:\Software\Classes')) {
        try {
            $extPath = "$base\.abp"
            if (-not (Test-Path -LiteralPath $extPath)) { continue }
            $progId = (Get-ItemProperty -LiteralPath $extPath -Name '(default)' -ErrorAction SilentlyContinue).'(default)'
            if (-not $progId) { continue }
            foreach ($b2 in @('HKCU:\Software\Classes', 'HKLM:\Software\Classes')) {
                $cmdVal = (Get-ItemProperty -LiteralPath "$b2\$progId\shell\open\command" -Name '(default)' -ErrorAction SilentlyContinue).'(default)'
                $exe = Get-ExeFromCmd $cmdVal
                if ($exe -and (Test-Path $exe)) { return $true }
            }
        } catch { }
    }
    return $false
}

function Invoke-ShellRefresh {
    try {
        $sig = '[DllImport("shell32.dll")] public static extern void SHChangeNotify(int wEventId, int uFlags, System.IntPtr dwItem1, System.IntPtr dwItem2);'
        $t = Add-Type -MemberDefinition $sig -Name 'WinShellNotify' -Namespace 'EpoSync' -PassThru -ErrorAction SilentlyContinue
        if ($t) { $t::SHChangeNotify(0x08000000, 0, [IntPtr]::Zero, [IntPtr]::Zero) }
    } catch { }
}

function Ensure-AstroBoxPrivateLink($abExe) {
    if (-not $abExe -or -not (Test-Path $abExe)) {
        Say '  未检测到 AstroBox 主程序, 跳过 astrobox:// 与 .abp 修复' Yellow
        return
    }
    if (Test-ProtocolValid 'astrobox') {
        Say '  astrobox:// 协议已就绪, 无需覆盖' DarkGray
    } else {
        $abKey = 'HKCU:\Software\Classes\astrobox'
        New-Item -Path $abKey -Force | Out-Null
        Set-ItemProperty -LiteralPath $abKey -Name '(default)' -Value 'URL:AstroBox Protocol'
        New-ItemProperty -LiteralPath $abKey -Name 'URL Protocol' -Value '' -PropertyType String -Force | Out-Null
        New-ItemProperty -LiteralPath $abKey -Name 'EditFlags' -Value 0x00200000 -PropertyType DWord -Force | Out-Null
        New-Item -Path "$abKey\DefaultIcon" -Force | Out-Null
        Set-ItemProperty -LiteralPath "$abKey\DefaultIcon" -Name '(default)' -Value "`"$abExe`",0"
        New-Item -Path "$abKey\shell" -Force | Out-Null
        Set-ItemProperty -LiteralPath "$abKey\shell" -Name '(default)' -Value 'open'
        New-Item -Path "$abKey\shell\open\command" -Force | Out-Null
        Set-ItemProperty -LiteralPath "$abKey\shell\open\command" -Name '(default)' -Value "`"$abExe`" `"%1`""
        Say "  已修复 Win10/用户态 astrobox:// 私有协议 -> $abExe" Green
    }

    if (Test-AbpAssocValid) {
        Say '  .abp 文件关联已就绪, 无需覆盖' DarkGray
    } else {
        $extKey = 'HKCU:\Software\Classes\.abp'
        $progKey = 'HKCU:\Software\Classes\AstroBox.abp'
        New-Item -Path $extKey -Force | Out-Null
        Set-ItemProperty -LiteralPath $extKey -Name '(default)' -Value 'AstroBox.abp'
        New-Item -Path $progKey -Force | Out-Null
        Set-ItemProperty -LiteralPath $progKey -Name '(default)' -Value 'AstroBox Plugin Resource'
        New-Item -Path "$progKey\DefaultIcon" -Force | Out-Null
        $abDir = Split-Path -Parent $abExe
        $abIco = Join-Path $abDir 'file-icons\abp.ico'
        $icoVal = if (Test-Path $abIco) { "`"$abIco`",0" } else { "`"$abExe`",0" }
        Set-ItemProperty -LiteralPath "$progKey\DefaultIcon" -Name '(default)' -Value $icoVal
        New-Item -Path "$progKey\shell" -Force | Out-Null
        Set-ItemProperty -LiteralPath "$progKey\shell" -Name '(default)' -Value 'open'
        New-Item -Path "$progKey\shell\open" -Force | Out-Null
        Set-ItemProperty -LiteralPath "$progKey\shell\open" -Name '(default)' -Value 'Open with AstroBox'
        New-Item -Path "$progKey\shell\open\command" -Force | Out-Null
        Set-ItemProperty -LiteralPath "$progKey\shell\open\command" -Name '(default)' -Value "`"$abExe`" `"%1`""
        Say "  已修复 .abp 文件关联 -> $abExe" Green
    }
}

Say '== [3/3] 注册 astrobox-eph:// 与 AstroBox 私有协议 ==' Cyan
# 协议指向本脚本 (纯 PowerShell) -> 即使系统没 Python, 插件唤起时也能自动下载安装
$psExe = (Get-Process -Id $PID).Path
if (-not $psExe) { $psExe = 'powershell.exe' }
$self = $MyInvocation.MyCommand.Path
$abExe = Find-AstroBoxExe
$cmd = "`"$psExe`" -NoProfile -ExecutionPolicy Bypass -File `"$self`" -Url `"%1`""
try {
    New-Item -Path $REG_KEY -Force | Out-Null
    Set-ItemProperty -LiteralPath $REG_KEY -Name '(default)' -Value 'URL:Ephemeris Sync Protocol'
    New-ItemProperty -LiteralPath $REG_KEY -Name 'URL Protocol' -Value '' -PropertyType String -Force | Out-Null
    Remove-ItemProperty -LiteralPath $REG_KEY -Name 'EditFlags' -ErrorAction SilentlyContinue
    New-Item -Path "$REG_KEY\DefaultIcon" -Force | Out-Null
    $ephIcon = if ($abExe) { "`"$abExe`",0" } else { "`"$psExe`",0" }
    Set-ItemProperty -LiteralPath "$REG_KEY\DefaultIcon" -Name '(default)' -Value $ephIcon
    New-Item -Path "$REG_KEY\shell" -Force | Out-Null
    Set-ItemProperty -LiteralPath "$REG_KEY\shell" -Name '(default)' -Value 'open'
    New-Item -Path "$REG_KEY\shell\open\command" -Force | Out-Null
    Set-ItemProperty -LiteralPath "$REG_KEY\shell\open\command" -Name '(default)' -Value $cmd
    Say "  命令: $cmd" Green
    Ensure-AstroBoxPrivateLink $abExe
    Invoke-ShellRefresh
    Set-PluginReadyFlag $true
} catch {
    Say "  协议注册失败: $_" Red
    if ($installDebug) { $null = Send-DebugLog -Stage 'install-reg-fail' }
    exit 1
}

if ($installDebug) {
    Say '  [DEBUG] 异常自动上报已启用 (本次安装正常, 无需上传)' DarkGray
}

Say ''
Say '完成!' Green
Say '  1) 完全重启 AstroBox, 在「Xiaomi Watch Ephemeris Sync」插件点「星历数据推送(*>ω<*)」或「气象卫星数据推送₍^. .^₎⟆」' White
Say "  2) 或命令行: `"$py`" `"$EPH_PY`" --cloud $EPO_HOST (加 --no-debug 关闭 DEBUG 日志上传)" White
Say '  3) 没装 Python 也没关系: 插件点按钮时本脚本会自动联网下载安装' White
Say '卸载协议: .\install_eph_launcher.ps1 -Uninstall | 非DEBUG安装: .\install_eph_launcher.ps1 -NoDebug' DarkGray