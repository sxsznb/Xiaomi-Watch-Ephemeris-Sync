"""星历同步器 - AstroBox Level 4 薄启动器插件

AstroBox 的 WASM 沙箱发不了 mass 数据字节 (transport.send 只收 protobuf),
所以本插件只做「连接调度」: 断开 AstroBox 让出 SPP 通道 -> 经自定义协议
astrobox-eph:// 唤起外部 Python 工具 (brdc2epo_push.py) 抢占通道推送 ->
推完守护常驻, 手表点「星历同步」即自动更新。停止守护则归还 AstroBox。

外部工具与协议注册见 install_eph_launcher.ps1 (Windows 一键安装)。
日志一律英文 (AstroBox 按 GBK 解码插件 stdout), UI 文案才用中文。
"""
import json
import os
import time
import wit_world
from wit_world import exports
from wit_world import imports
import cities_db

LOG = []
MAX_LOG = 20
STATUS = "就绪"
RENDER_TARGET = "main"
BUSY = False
SUPPRESS_TIMER = None
SUPPRESS_COUNT = 0
SUPPRESS_ADDR = None
READY_FLAG = "launcher_ready.flag"
CITY_FILE = "weather_city.json"
DEBUG_FILE = "debug_mode.json"
NOTICE_URL = "https://sxsznb.cn/notice"
NOTICE_WAIT_SECONDS = 10
NOTICE_FILE = "privacy_notice.json"
NOTICE_VERSION = "2027-01-01"
NOTICE_TIMER = None
NOTICE_OPENED_AT = 0.0
NOTICE_AUTO_STARTED = False

VIEW = "main"
SEARCH_QUERY = ""
SEARCH_RESULTS = []
INPUT_KEY = 0

QUICK_CITIES = [
    ("weathercn:101010100", "北京", "北京市", "北京市", 39.9050, 116.4053),
    ("weathercn:101020100", "上海", "上海市", "上海市", 31.2317, 121.4726),
    ("weathercn:101280101", "广州", "广州市", "广东省", 23.1252, 113.2806),
    ("weathercn:101280601", "深圳", "深圳市", "广东省", 22.5470, 114.0859),
    ("weathercn:101270101", "成都", "成都市", "四川省", 30.5730, 104.0663),
    ("weathercn:101040100", "重庆", "重庆市", "重庆市", 29.5332, 106.5050),
    ("weathercn:101210101", "杭州", "杭州市", "浙江省", 30.2875, 120.1536),
    ("weathercn:101200101", "武汉", "武汉市", "湖北省", 30.5844, 114.2986),
    ("weathercn:101110101", "西安", "西安市", "陕西省", 34.2632, 108.9480),
]

SETUP_CMD_TEXT = (
    "@echo off\r\n"
    "setlocal\r\n"
    "title AstroBox Protocol & Environment Setup\r\n"
    "set \"DEST=%LOCALAPPDATA%\\AstroBoxEphemeris\"\r\n"
    "set \"SRC=%~dp0\"\r\n"
    "if not exist \"%DEST%\" mkdir \"%DEST%\"\r\n"
    "echo [AstroBox Ephemeris] Registering astrobox://, .abp, and astrobox-eph:// ...\r\n"
    "powershell -NoProfile -ExecutionPolicy Bypass -Command \""
    "$ErrorActionPreference='Continue';"
    "try{[Console]::OutputEncoding=[Text.Encoding]::UTF8}catch{};"
    "try{[Net.ServicePointManager]::SecurityProtocol=[Net.ServicePointManager]::SecurityProtocol -bor 3072}catch{};"
    "$q=[char]34; $pct=[char]37; $dest=$env:DEST; $src=$env:SRC;"
    "$ps1=Join-Path $dest 'install_eph_launcher.ps1';"
    "$exp='05091b9035e78db154f74a5ced0460ee8c428a356a3bc38872f5f95df662583d';"
    "$uMain='https://download.sxsznb.cn/install_eph_launcher.ps1';"
    "$steps=@("
    "@($uMain,'curl',''),"
    "@($uMain,'curl','download.sxsznb.cn:443:8.156.42.220'),"
    "@('https://raw.githubusercontent.com/sxsznb/Xiaomi-Watch-Time-Sync/main/install_eph_launcher.ps1','curl','')"
    ");"
    "$ok=$false;"
    "foreach($st in $steps){"
    "$u=$st[0]; $r=$st[2]; $tmp=$ps1+'.tmp';"
    "Write-Host ('Trying HTTPS: '+$u+(if($r){' (origin TLS)'}else{''}));"
    "if(Get-Command curl.exe -ErrorAction SilentlyContinue){"
    "try{if($r){& curl.exe -fsSL --connect-timeout 5 --max-time 15 --resolve $r -o $tmp $u 2>$null}else{& curl.exe -fsSL --connect-timeout 5 --max-time 15 -o $tmp $u 2>$null}}catch{}"
    "}elseif(-not $r){try{Invoke-WebRequest -Uri $u -OutFile $tmp -UseBasicParsing -TimeoutSec 8 -ErrorAction Stop}catch{}};"
    "if(Test-Path $tmp){"
    "$gh=(Get-FileHash -Path $tmp -Algorithm SHA256).Hash.ToLower();"
    "if($gh -eq $exp){Move-Item -Force $tmp $ps1;$ok=$true;break}"
    "else{Write-Host ('Rejected SHA-256 mismatch: '+$gh) -ForegroundColor Red}"
    "};"
    "Remove-Item $tmp -Force -ErrorAction SilentlyContinue"
    "};"
    "if(-not $ok -and $src){"
    "$loc=Join-Path $src 'install_eph_launcher.ps1';"
    "if(Test-Path $loc){"
    "$lh=(Get-FileHash -Path $loc -Algorithm SHA256).Hash.ToLower();"
    "if($lh -eq $exp){Copy-Item $loc $ps1 -Force;$ok=$true;Write-Host 'Using verified local install_eph_launcher.ps1'}"
    "else{Write-Host ('Ignored local install_eph_launcher.ps1 (SHA-256 mismatch: '+$lh+')') -ForegroundColor Yellow}"
    "}};"
    "if(-not $ok -and (Test-Path $ps1)){"
    "$ch=(Get-FileHash -Path $ps1 -Algorithm SHA256).Hash.ToLower();"
    "if($ch -eq $exp){$ok=$true;Write-Host 'Using verified cached install_eph_launcher.ps1'}"
    "else{Write-Host 'Removed stale/mismatched cached install_eph_launcher.ps1' -ForegroundColor Yellow;Remove-Item $ps1 -Force -ErrorAction SilentlyContinue}"
    "};"
    "if($ok -and (Test-Path $ps1) -and ((Get-FileHash -Path $ps1 -Algorithm SHA256).Hash.ToLower() -eq $exp)){& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $ps1; exit $LASTEXITCODE};"
    "$ab=$null;"
    "try{$p=Get-Process -Name 'AstroBox*' -ErrorAction SilentlyContinue|Select-Object -First 1;if($p -and $p.Path -and (Test-Path $p.Path)){$ab=$p.Path}}catch{};"
    "if(-not $ab){foreach($c in @($env:ProgramFiles+'\\AstroBox\\AstroBox-ng.exe',$env:ProgramFiles+'\\AstroBox\\AstroBox.exe',${env:ProgramFiles(x86)}+'\\AstroBox\\AstroBox-ng.exe',$env:LOCALAPPDATA+'\\Programs\\AstroBox\\AstroBox-ng.exe',$env:LOCALAPPDATA+'\\AstroBox\\AstroBox-ng.exe')){if($c -and (Test-Path $c)){$ab=$c;break}}};"
    "if($ab){"
    "$cmd=$q+$ab+$q+' '+$q+$pct+'1'+$q;"
    "New-Item -Path 'HKCU:\\Software\\Classes\\astrobox\\shell\\open\\command' -Force|Out-Null;"
    "Set-ItemProperty -LiteralPath 'HKCU:\\Software\\Classes\\astrobox' -Name '(default)' -Value 'URL:AstroBox Protocol';"
    "New-ItemProperty -LiteralPath 'HKCU:\\Software\\Classes\\astrobox' -Name 'URL Protocol' -Value '' -PropertyType String -Force|Out-Null;"
    "Set-ItemProperty -LiteralPath 'HKCU:\\Software\\Classes\\astrobox\\shell\\open\\command' -Name '(default)' -Value $cmd;"
    "New-Item -Path 'HKCU:\\Software\\Classes\\.abp' -Force|Out-Null;"
    "Set-ItemProperty -LiteralPath 'HKCU:\\Software\\Classes\\.abp' -Name '(default)' -Value 'AstroBox.abp';"
    "New-Item -Path 'HKCU:\\Software\\Classes\\AstroBox.abp\\shell\\open\\command' -Force|Out-Null;"
    "Set-ItemProperty -LiteralPath 'HKCU:\\Software\\Classes\\AstroBox.abp\\shell\\open\\command' -Name '(default)' -Value $cmd;"
    "Write-Host ('[Offline fallback] Fixed astrobox:// & .abp -> '+$ab) -ForegroundColor Yellow"
    "};"
    "Write-Host 'ERROR: Verified HTTPS download or local SHA-256-matched install_eph_launcher.ps1 required.' -ForegroundColor Red;"
    "exit 2\"\r\n"
    "set \"RC=%ERRORLEVEL%\"\r\n"
    "echo.\r\n"
    "if \"%RC%\"==\"0\" (\r\n"
    "  echo [OK] Setup complete. Return to AstroBox and click Start.\r\n"
    ") else (\r\n"
    "  echo [FAIL] Setup exited with code %RC%. See log in \"%DEST%\\install_eph_launcher.log\".\r\n"
    ")\r\n"
    "pause\r\n"
    "exit /b %RC%\r\n"
)

# 云端 EPO 基址 (用户博客/服务器)。留空=外部工具本地从广播生成。
# API 风格 (含 Ephemeris): 工具下 {base}/gps {base}/bds {base}/gal 原始 EPO 字节。
# 文件风格: 工具下 {base}/epo_gr_fresh.dat 等 (+manifest.json 校验)。
CLOUD_BASE = "https://download.sxsznb.cn/api/Ephemeris"


def _quote(s):
    """沙箱无 urllib, 手写百分号编码 (用于 cloud 查询参数)。"""
    safe = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.~"
    out = []
    for ch in s:
        if ch in safe:
            out.append(ch)
        else:
            for b in ch.encode("utf-8"):
                out.append("%%%02X" % b)
    return "".join(out)


def log(msg):
    s = str(msg)
    if len(s) > 140:
        s = s[:140] + "..."
    LOG.append(s)
    if len(LOG) > MAX_LOG:
        LOG.pop(0)
    print(s, flush=True)


async def connected_addr():
    try:
        devs = await imports.device.get_connected_device_list()
        if devs:
            return devs[0].addr
        all_devs = await imports.device.get_device_list()
        log("no connected device, known=%d" % len(all_devs))
    except Exception as e:
        log("get device failed: %s" % e)
    return None


async def disconnect(addr):
    try:
        r = imports.device.disconnect_device(addr)
        if hasattr(r, "__await__"):
            await r
        log("disconnected %s" % addr)
        return True
    except Exception as e:
        log("disconnect failed: %s" % e)
        return False


async def _open_web_url(url):
    try:
        r = imports.dialog.open_url(url)
        if hasattr(r, "__await__"):
            await r
        return True
    except Exception as e:
        log("open_url failed (%s): %s" % (url, e))
        return False


async def open_external(mode, addr):
    url = "astrobox-eph://%s?addr=%s" % (mode, addr)
    if CLOUD_BASE and mode in ("push", "sync", "daemon"):
        url += "&cloud=" + _quote(CLOUD_BASE)
    if await _open_web_url(url):
        log("launched %s" % url)
        return True
    return False


def is_protocol_ready():
    return os.path.exists(READY_FLAG)


def is_notice_accepted():
    if not os.path.exists(NOTICE_FILE):
        return False
    try:
        with open(NOTICE_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and d.get("accepted") is True and d.get("version") == NOTICE_VERSION:
            return True
    except Exception as e:
        log("load notice err: %s" % e)
    return False


def save_notice_accepted(opened_at):
    try:
        with open(NOTICE_FILE, "w", encoding="utf-8") as f:
            json.dump({
                "accepted": True,
                "version": NOTICE_VERSION,
                "url": NOTICE_URL,
                "opened_at": float(opened_at),
                "accepted_at": float(time.time()),
            }, f, ensure_ascii=False, indent=2)
        return True
    except Exception as e:
        log("save notice err: %s" % e)
        return False


def notice_remaining_seconds():
    if is_notice_accepted():
        return 0
    if NOTICE_OPENED_AT <= 0.0:
        return NOTICE_WAIT_SECONDS
    rem_f = float(NOTICE_WAIT_SECONDS) - (float(time.time()) - NOTICE_OPENED_AT)
    if rem_f <= 0.0:
        return 0
    return min(NOTICE_WAIT_SECONDS, int(rem_f + 0.999))


async def _stop_notice_timer():
    global NOTICE_TIMER
    if NOTICE_TIMER is None:
        return
    try:
        c = imports.timer.clear_timer(NOTICE_TIMER)
        if hasattr(c, "__await__"):
            await c
    except Exception:
        pass
    NOTICE_TIMER = None


async def start_notice_gate(force_open=False):
    global NOTICE_OPENED_AT, NOTICE_TIMER, STATUS
    if is_notice_accepted():
        return True
    if NOTICE_OPENED_AT > 0.0 and (float(time.time()) - NOTICE_OPENED_AT) >= NOTICE_WAIT_SECONDS:
        save_notice_accepted(NOTICE_OPENED_AT)
        await _stop_notice_timer()
        STATUS = "隐私声明已阅读满 10 秒，已解锁运行权限"
        return True
    if force_open or NOTICE_OPENED_AT <= 0.0:
        opened = await _open_web_url(NOTICE_URL)
        if not opened:
            STATUS = "打开 %s 失败，请点击重试" % NOTICE_URL
            return False
        if NOTICE_OPENED_AT <= 0.0:
            NOTICE_OPENED_AT = float(time.time())
        if NOTICE_TIMER is None:
            try:
                t = imports.timer.set_interval(1000, "notice_tick")
                NOTICE_TIMER = t
            except Exception as e:
                log("notice timer failed: %s" % e)
        rem = notice_remaining_seconds()
        STATUS = "已打开隐私声明网页 (%s)，请等待 %d 秒后运行" % (NOTICE_URL, rem)
    return False


async def ensure_notice_ready():
    global STATUS
    if is_notice_accepted():
        return True
    if NOTICE_OPENED_AT > 0.0 and (float(time.time()) - NOTICE_OPENED_AT) >= NOTICE_WAIT_SECONDS:
        save_notice_accepted(NOTICE_OPENED_AT)
        await _stop_notice_timer()
        STATUS = "隐私声明已阅读满 10 秒，已解锁运行权限"
        return True
    await start_notice_gate(force_open=(NOTICE_OPENED_AT <= 0.0))
    if not is_notice_accepted() and NOTICE_OPENED_AT > 0.0:
        rem = notice_remaining_seconds()
        STATUS = "第一步须先打开 %s 满 10 秒（剩余 %d 秒）" % (NOTICE_URL, rem)
    return is_notice_accepted()


def load_debug_mode():
    if not os.path.exists(DEBUG_FILE):
        return True
    try:
        with open(DEBUG_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and "debug" in d:
            return bool(d["debug"])
    except Exception as e:
        log("load debug_mode err: %s" % e)
    return True


def save_debug_mode(enabled):
    try:
        with open(DEBUG_FILE, "w", encoding="utf-8") as f:
            json.dump({"debug": bool(enabled), "updated_at": int(time.time())}, f, ensure_ascii=False, indent=2)
        return True
    except Exception as e:
        log("save debug_mode err: %s" % e)
        return False


def format_debug_label(enabled):
    if enabled:
        return "当前模式：DEBUG 模式（默认，自动上传脱敏诊断日志）"
    return "当前模式：不以DEBUG模式运行（仅本地日志，不上传）"


def load_saved_city():
    if not os.path.exists(CITY_FILE):
        return None
    try:
        with open(CITY_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and d.get("mode") == "manual":
            return d
    except Exception as e:
        log("load city err: %s" % e)
    return None


def save_city_config(cfg):
    try:
        with open(CITY_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        log("saved weather_city: %s" % cfg.get("location_key", cfg.get("city_query", "?")))
        return True
    except Exception as e:
        log("save city err: %s" % e)
        return False


def clear_saved_city():
    try:
        if os.path.exists(CITY_FILE):
            os.remove(CITY_FILE)
        log("reset weather_city to auto")
        return True
    except Exception as e:
        log("clear city err: %s" % e)
        return False


def format_city_label(cfg):
    if not cfg:
        return "当前天气地区: 自动定位 (可点下方自选)"
    d = cfg.get("district") or cfg.get("city_query") or ""
    adm1 = cfg.get("adm1") or ""
    adm2 = cfg.get("adm2") or cfg.get("city") or ""
    if cfg.get("location_key"):
        sub = " ".join(x for x in (adm1, adm2) if x and x != d)
        return ("当前天气地区: %s (%s)" % (d, sub)) if sub else ("当前天气地区: %s" % d)
    return "当前天气地区: %s (联网识别)" % d


def mark_protocol_ready():
    try:
        with open(READY_FLAG, "w", encoding="utf-8") as f:
            f.write("ready %d\n" % int(time.time()))
        log("marked launcher_ready.flag")
        return True
    except Exception as e:
        log("mark flag failed: %s" % e)
        return False


async def is_windows():
    try:
        p = await imports.os.platform()
        return "win" in str(p).lower()
    except Exception as e:
        log("os.platform failed: %s" % e)
        return True


async def show_website_alert(title, content, buttons):
    dlg = imports.dialog
    info = dlg.DialogInfo(title=title, content=content, buttons=buttons)
    return await dlg.show_dialog(dlg.DialogType.ALERT, dlg.DialogStyle.WEBSITE, info)


async def export_setup_cmd():
    global STATUS
    dlg = imports.dialog
    cfg = dlg.FilterConfig(
        multiple=False,
        extensions=["cmd"],
        default_directory="",
        default_file_name="register_astrobox_protocol.cmd",
    )
    try:
        sess = await dlg.save_file_start(cfg)
    except Exception as e:
        log("save_file_start canceled/err: %s" % e)
        STATUS = "已取消保存注册脚本"
        return False
    try:
        await dlg.save_file_write_chunk(sess.session_id, SETUP_CMD_TEXT.encode("ascii"))
        await dlg.save_file_finish(sess.session_id)
    except Exception as e:
        try:
            await dlg.save_file_abort(sess.session_id)
        except Exception:
            pass
        log("save setup cmd failed: %s" % e)
        STATUS = "保存注册脚本失败"
        return False

    saved_name = sess.name or "register_astrobox_protocol.cmd"
    log("exported setup cmd: %s" % saved_name)
    STATUS = "已保存 %s，双击运行后即可启动" % saved_name
    try:
        await show_website_alert(
            "注册脚本已保存",
            "已保存：%s\n\n请打开保存位置，双击运行 register_astrobox_protocol.cmd。\n"
            "脚本会自动完成：\n"
            "1. 注册 astrobox-eph:// 唤醒协议\n"
            "2. 修复 Windows 10 默认缺失的 astrobox:// 私有协议与 .abp 文件关联\n"
            "3. 配置 Python 与 epo_sync.py 环境\n\n"
            "运行显示 [OK] 后，回到 AstroBox 再点「星历数据推送(*>ω<*)」或「气象卫星数据推送₍^. .^₎⟆」即可。" % saved_name,
            [dlg.DialogButton(id="ok", primary=True, content="我知道了")],
        )
    except Exception as e:
        log("post-save alert failed: %s" % e)
    return True


async def ensure_protocol_ready():
    global STATUS
    if not (await is_windows()) or is_protocol_ready():
        return True
    dlg = imports.dialog
    try:
        res = await show_website_alert(
            "首次使用：注册 AstroBox 私有协议",
            "首次启动需要先在 Windows 注册 astrobox-eph:// 私有协议"
            "（同时自动修复 Windows 10 上缺失的 astrobox:// 与 .abp 关联），"
            "否则直接打开会弹出无法选择应用的系统窗口。\n\n"
            "请先点「保存注册脚本 (.cmd)」并双击运行一次；"
            "若之前已运行过 install_eph_launcher.ps1，可点「已注册，直接启动」。",
            [
                dlg.DialogButton(id="save", primary=True, content="保存注册脚本 (.cmd)"),
                dlg.DialogButton(id="launch", primary=False, content="已注册，直接启动"),
                dlg.DialogButton(id="cancel", primary=False, content="取消"),
            ],
        )
    except Exception as e:
        log("show_dialog failed: %s" % e)
        return True

    cid = str(getattr(res, "clicked_btn_id", "") or "")
    if cid == "launch":
        mark_protocol_ready()
        return True
    if cid == "save":
        await export_setup_cmd()
        return False
    STATUS = "已取消启动（请先注册私有协议）"
    log("protocol setup canceled")
    return False


# ---------- UI ----------

def _make_btn(ui, label, eid, bg=None):
    b = ui.Element(ui.ElementType.BUTTON, label)
    b.margin(3)
    if bg:
        b.bg(bg)
    b.child(ui.Element(ui.ElementType.SPAN, label))
    b.on(ui.Event.CLICK, eid)
    return b


def _make_picker_ui(ui, root, saved_city):
    hdr = ui.Element(ui.ElementType.DIV, None)
    hdr.flex()
    hdr.flex_direction(ui.FlexDirection.ROW)
    hdr.align_center()
    hdr.margin_bottom(6)
    title = ui.Element(ui.ElementType.SPAN, "选择天气地区")
    title.text_color("#ffffff")
    title.prop("font-size", "13px")
    title.flex_grow(1.0)
    hdr.child(title)
    hdr.child(_make_btn(ui, "返回", "btn_picker_back"))
    root.child(hdr)

    cur = ui.Element(ui.ElementType.SPAN, format_city_label(saved_city))
    cur.text_color("#7dd3fc")
    cur.prop("font-size", "10px")
    cur.margin_bottom(6)
    root.child(cur)

    bar = ui.Element(ui.ElementType.DIV, None)
    bar.flex()
    bar.flex_direction(ui.FlexDirection.ROW)
    bar.align_center()
    bar.gap(4)
    bar.margin_bottom(6)

    inp = ui.Element(ui.ElementType.INPUT, None)
    inp.prop("placeholder", "输入城市或区县，如 泸县 / 成都")
    inp.prop("default-value", SEARCH_QUERY)
    inp.prop("key", "city_inp_%d" % INPUT_KEY)
    inp.bg("#25262e")
    inp.text_color("#ffffff")
    inp.padding(6)
    inp.radius(4)
    inp.border(1, "#3f4250")
    inp.flex_grow(1.0)
    inp.on(ui.Event.INPUT, "inp_city_query")
    inp.on(ui.Event.CHANGE, "inp_city_query")
    inp.on(ui.Event.KEY_DOWN, "key_city_query")
    bar.child(inp)
    bar.child(_make_btn(ui, "搜索", "btn_city_search"))
    bar.child(_make_btn(ui, "弹窗输入", "btn_city_prompt"))
    root.child(bar)

    q = SEARCH_QUERY.strip()
    if q:
        if SEARCH_RESULTS:
            lbl = ui.Element(ui.ElementType.SPAN, "搜索结果（点击即选定）：")
            lbl.text_color("#9aa4b2")
            lbl.prop("font-size", "10px")
            lbl.margin(2)
            root.child(lbl)
            for idx, item in enumerate(SEARCH_RESULTS[:8]):
                sub = " ".join(x for x in (item["adm1"], item["adm2"]) if x and x != item["district"])
                cap = ("%s · %s (%s)" % (item["district"], sub, item["id"])) if sub else ("%s (%s)" % (item["district"], item["id"]))
                root.child(_make_btn(ui, cap, "pick_idx_%d" % idx))
        else:
            lbl = ui.Element(ui.ElementType.SPAN, "国内 3,577 站点未直接匹配，可点下方联网按名称识别：")
            lbl.text_color("#fbbf24")
            lbl.prop("font-size", "10px")
            lbl.margin(4)
            root.child(lbl)
        root.child(_make_btn(ui, "按关键词「%s」联网识别并保存" % q, "pick_custom"))

    qlbl = ui.Element(ui.ElementType.SPAN, "常用城市 / 重置：")
    qlbl.text_color("#9aa4b2")
    qlbl.prop("font-size", "10px")
    qlbl.margin_top(6)
    root.child(qlbl)

    grid = ui.Element(ui.ElementType.DIV, None)
    grid.flex()
    grid.flex_direction(ui.FlexDirection.ROW)
    grid.prop("flex-wrap", "wrap")
    grid.gap(4)
    for idx, qc in enumerate(QUICK_CITIES):
        grid.child(_make_btn(ui, qc[1], "pick_quick_%d" % idx))
    root.child(grid)

    root.child(_make_btn(ui, "恢复系统自动定位", "pick_auto"))
    return root


def make_ui():
    ui = exports.ui
    root = ui.Element(ui.ElementType.DIV, None)
    root.flex()
    root.flex_direction(ui.FlexDirection.COLUMN)
    root.padding(10)
    root.bg("#1b1b1f")
    root.radius(8)

    if NOTICE_OPENED_AT > 0.0 and notice_remaining_seconds() == 0 and not is_notice_accepted():
        save_notice_accepted(NOTICE_OPENED_AT)

    if not is_notice_accepted():
        rem = notice_remaining_seconds()
        title = ui.Element(ui.ElementType.SPAN, "星历 & 天气同步器 · 第一步：使用前隐私声明")
        title.text_color("#ffffff")
        title.prop("font-size", "13px")
        title.margin(4)
        root.child(title)

        box = ui.Element(ui.ElementType.DIV, None)
        box.bg("#2d1f1b")
        box.border(1, "#bd684b")
        box.padding(8)
        box.radius(6)
        box.margin(4)

        w_txt = ui.Element(ui.ElementType.SPAN, "*我们默认将采集您的相关信息，这是您使用前必须知晓内容。")
        w_txt.text_color("#fde68a")
        w_txt.prop("font-size", "11px")
        w_txt.margin_bottom(4)
        box.child(w_txt)

        clauses = (
            "1. 默认以 DEBUG 模式运行，异常时自动采集脱敏日志上传至个人服务器。",
            "2. 不承诺绝对不会泄露，采集信息将在处理后删除。",
            "3. 星历数据来源：BKG（未经修改，可自行验证）。",
            "4. 自动安装 Python 等组件并作 SHA-256 校验，保证文件未被篡改。",
        )
        for cl in clauses:
            c_el = ui.Element(ui.ElementType.SPAN, cl)
            c_el.text_color("#e5e7eb")
            c_el.prop("font-size", "10px")
            c_el.margin_bottom(2)
            box.child(c_el)
        root.child(box)

        cnt = ui.Element(
            ui.ElementType.SPAN,
            ("已打开 %s，请阅读等待 %d 秒后自动解锁..." % (NOTICE_URL, rem))
            if NOTICE_OPENED_AT > 0.0
            else ("运行第一步必须打开 %s 并等待 10 秒" % NOTICE_URL),
        )
        cnt.text_color("#7dd3fc")
        cnt.prop("font-size", "11px")
        cnt.margin(4)
        root.child(cnt)

        root.child(_make_btn(
            ui,
            "重新打开隐私须知网站" if NOTICE_OPENED_AT > 0.0 else "打开隐私须知网站并开始 10 秒计时",
            "btn_open_notice",
            bg="#bd684b",
        ))

        b1 = _make_btn(ui, "星历数据推送(*>ω<*)（需先满10秒隐私须知）", "btn_start")
        b1.disabled()
        root.child(b1)
        b2 = _make_btn(ui, "气象卫星数据推送₍^. .^₎⟆（需先满10秒隐私须知）", "btn_sync")
        b2.disabled()
        root.child(b2)

        line = ui.Element(ui.ElementType.SPAN, STATUS)
        line.text_color("#9be7a0")
        line.prop("font-size", "10px")
        line.margin(4)
        root.child(line)
        return root

    saved_city = load_saved_city()
    if VIEW == "picker":
        return _make_picker_ui(ui, root, saved_city)

    title = ui.Element(ui.ElementType.SPAN, "星历 & 天气同步器")
    title.text_color("#ffffff")
    title.prop("font-size", "13px")
    title.margin(4)
    root.child(title)

    loc_box = ui.Element(ui.ElementType.DIV, None)
    loc_box.bg("#25262e")
    loc_box.padding(6)
    loc_box.radius(6)
    loc_box.margin(3)
    loc_txt = ui.Element(ui.ElementType.SPAN, format_city_label(saved_city))
    loc_txt.text_color("#7dd3fc")
    loc_txt.prop("font-size", "11px")
    loc_box.child(loc_txt)
    root.child(loc_box)

    debug_on = load_debug_mode()
    dbg_box = ui.Element(ui.ElementType.DIV, None)
    dbg_box.bg("#2b2418" if debug_on else "#25262e")
    dbg_box.padding(6)
    dbg_box.radius(6)
    dbg_box.margin(3)
    dbg_txt = ui.Element(ui.ElementType.SPAN, format_debug_label(debug_on))
    dbg_txt.text_color("#fde68a" if debug_on else "#cbd5e1")
    dbg_txt.prop("font-size", "10px")
    dbg_box.child(dbg_txt)
    root.child(dbg_box)

    root.child(_make_btn(ui, "星历数据推送(*>ω<*)", "btn_start"))
    root.child(_make_btn(ui, "气象卫星数据推送₍^. .^₎⟆", "btn_sync"))
    root.child(_make_btn(ui, "选择天气地区", "btn_open_picker"))
    root.child(_make_btn(ui, "检查设备", "btn_check"))
    root.child(_make_btn(ui, "不以DEBUG模式运行" if debug_on else "恢复默认DEBUG模式", "btn_toggle_debug"))
    root.child(_make_btn(ui, "注册私有协议 / Win10修复", "btn_setup"))
    root.child(_make_btn(ui, "查看使用前隐私声明 (sxsznb.cn/notice)", "btn_view_notice"))

    line = ui.Element(ui.ElementType.SPAN, STATUS)
    line.text_color("#9be7a0")
    line.prop("font-size", "10px")
    line.margin(4)
    root.child(line)

    hint = ui.Element(ui.ElementType.SPAN,
                      "先点「选择天气地区」设定区县，再点「气象卫星数据推送₍^. .^₎⟆」（星历+天气）或「星历数据推送(*>ω<*)」；推完自动重启 AstroBox。")
    hint.text_color("#9aa4b2")
    hint.prop("font-size", "9px")
    hint.margin(4)
    root.child(hint)

    for entry in LOG[-6:]:
        t = ui.Element(ui.ElementType.SPAN, entry)
        t.text_color("#9aa4b2")
        t.prop("font-size", "10px")
        root.child(t)
    return root


def render():
    exports.ui.render(RENDER_TARGET, make_ui())


# ---------- 回调 ----------

class Lifecycle(wit_world.exports.Lifecycle):
    async def on_load(self):
        log("ephemeris launcher loaded")


async def launch_action(mode, busy_msg, ok_msg):
    global STATUS, BUSY
    if not await ensure_notice_ready():
        return
    if BUSY:
        STATUS = "正在启动, 稍候"
        return
    if not await ensure_protocol_ready():
        return
    addr = await connected_addr()
    if not addr:
        STATUS = "没有已连接的设备 (先在 AstroBox 连上手表)"
        return
    BUSY = True
    STATUS = busy_msg
    render()
    # 外部 Python 独立进程: kill AstroBox 让出通道 -> 推送 -> 重启 AstroBox。
    # 插件无需 disconnect (AstroBox 2.2.6 的 disconnect_device 命令名有 bug)。
    debug_on = load_debug_mode()
    launched = await open_external(mode, addr)
    if launched:
        mode_tag = " [DEBUG日志已启用]" if debug_on else " [不以DEBUG模式运行]"
        STATUS = ok_msg + mode_tag
    else:
        STATUS = "唤起失败, 请点「注册私有协议」修复"
    BUSY = False


class Event(wit_world.exports.Event):
    async def on_event(self, event_type, event_payload):
        global SUPPRESS_TIMER, SUPPRESS_COUNT, STATUS
        et = str(event_type).upper()
        ep = str(event_payload)
        if "TIMER" in et and "notice_tick" in ep:
            rem = notice_remaining_seconds()
            if rem <= 0 and NOTICE_OPENED_AT > 0.0:
                save_notice_accepted(NOTICE_OPENED_AT)
                await _stop_notice_timer()
                STATUS = "隐私声明已打开满 10 秒，已解锁全部运行功能"
                log("privacy notice verified (10s elapsed)")
            if RENDER_TARGET:
                render()
            return ""
        if "TIMER" in et and "redisconnect" in ep:
            SUPPRESS_COUNT += 1
            if SUPPRESS_COUNT >= 8 or SUPPRESS_ADDR is None:
                try:
                    if SUPPRESS_TIMER is not None:
                        c = imports.timer.clear_timer(SUPPRESS_TIMER)
                        if hasattr(c, "__await__"):
                            await c
                except Exception:
                    pass
                SUPPRESS_TIMER = None
                log("suppress done (daemon should hold channel)")
            else:
                await disconnect(SUPPRESS_ADDR)
        return ""

    async def on_card_render(self, card_id):
        pass

    async def on_ui_render(self, element_id):
        global RENDER_TARGET, NOTICE_AUTO_STARTED
        RENDER_TARGET = element_id
        if not is_notice_accepted() and not NOTICE_AUTO_STARTED:
            NOTICE_AUTO_STARTED = True
            await start_notice_gate(force_open=True)
        render()

    async def on_ui_event(self, event_id, event, event_payload):
        global STATUS, BUSY, VIEW, SEARCH_QUERY, SEARCH_RESULTS, INPUT_KEY
        try:
            if event_id == "btn_open_notice":
                await start_notice_gate(force_open=True)
                render()
                return ""
            if event_id == "btn_view_notice":
                await _open_web_url(NOTICE_URL)
                STATUS = "已在浏览器打开隐私声明: %s" % NOTICE_URL
                render()
                return ""
            if not await ensure_notice_ready():
                render()
                return ""
            if event_id == "inp_city_query":
                try:
                    data = json.loads(event_payload) if event_payload else {}
                    if isinstance(data, dict) and "value" in data:
                        SEARCH_QUERY = str(data["value"])
                except Exception:
                    pass
                return ""
            elif event_id == "key_city_query":
                try:
                    data = json.loads(event_payload) if event_payload else {}
                    if isinstance(data, dict) and "value" in data:
                        SEARCH_QUERY = str(data["value"])
                    if not (isinstance(data, dict) and data.get("key") == "Enter"):
                        return ""
                except Exception:
                    return ""
                SEARCH_RESULTS = cities_db.search_cities(SEARCH_QUERY, limit=8)
                render()
                return ""
            elif event_id == "btn_open_picker":
                VIEW = "picker"
                if SEARCH_QUERY.strip():
                    SEARCH_RESULTS = cities_db.search_cities(SEARCH_QUERY, limit=8)
            elif event_id == "btn_picker_back":
                VIEW = "main"
            elif event_id == "btn_city_search":
                if not SEARCH_QUERY.strip():
                    await _prompt_city_dialog()
                else:
                    SEARCH_RESULTS = cities_db.search_cities(SEARCH_QUERY, limit=8)
            elif event_id == "btn_city_prompt":
                await _prompt_city_dialog()
            elif event_id.startswith("pick_idx_"):
                idx = int(event_id.split("_")[-1])
                if 0 <= idx < len(SEARCH_RESULTS):
                    it = SEARCH_RESULTS[idx]
                    save_city_config({
                        "mode": "manual",
                        "location_key": it["location_key"],
                        "city": it["city"],
                        "district": it["district"],
                        "adm2": it["adm2"],
                        "adm1": it["adm1"],
                        "lat": it["lat"],
                        "lon": it["lon"],
                    })
                    STATUS = "已设定地区: %s，点「气象卫星数据推送₍^. .^₎⟆」生效" % it["district"]
                    VIEW = "main"
            elif event_id.startswith("pick_quick_"):
                idx = int(event_id.split("_")[-1])
                if 0 <= idx < len(QUICK_CITIES):
                    lk, nm, adm2, adm1, qlat, qlon = QUICK_CITIES[idx]
                    city_short = adm2[:-1] if (adm2.endswith("市") and len(adm2) > 2) else adm2
                    save_city_config({
                        "mode": "manual",
                        "location_key": lk,
                        "city": city_short,
                        "district": nm,
                        "adm2": adm2,
                        "adm1": adm1,
                        "lat": qlat,
                        "lon": qlon,
                    })
                    STATUS = "已设定地区: %s，点「气象卫星数据推送₍^. .^₎⟆」生效" % nm
                    VIEW = "main"
            elif event_id == "pick_custom":
                q = SEARCH_QUERY.strip()
                if q:
                    save_city_config({"mode": "manual", "city_query": q, "district": q})
                    STATUS = "已设定关键词: %s，点「气象卫星数据推送₍^. .^₎⟆」联网解析" % q
                    VIEW = "main"
            elif event_id == "pick_auto":
                clear_saved_city()
                STATUS = "已恢复按系统定位自动识别地区"
                VIEW = "main"
            elif event_id == "btn_check":
                addr = await connected_addr()
                STATUS = ("已连接 " + addr) if addr else "没有已连接的设备"
                log("device checked: %s" % (addr or "none"))
            elif event_id == "btn_toggle_debug":
                new_state = not load_debug_mode()
                if save_debug_mode(new_state):
                    if new_state:
                        STATUS = "已恢复默认 DEBUG 模式（自动上传脱敏诊断日志）"
                        log("debug_mode=True")
                    else:
                        STATUS = "已切换为：不以DEBUG模式运行（不上传任何日志）"
                        log("debug_mode=False")
                else:
                    STATUS = "保存 DEBUG 模式设置失败"
            elif event_id == "btn_setup":
                await export_setup_cmd()
            elif event_id == "btn_start":
                await launch_action(
                    "push",
                    "唤起外部工具 (接管通道->推星历->重启 AstroBox)...",
                    "已启动星历数据推送(*>ω<*): 推完会自动重启 AstroBox",
                )
            elif event_id == "btn_sync":
                await launch_action(
                    "sync",
                    "唤起外部工具 (接管通道->星历与天气融合推送->重启 AstroBox)...",
                    "已启动气象卫星数据推送₍^. .^₎⟆: 推完会自动重启 AstroBox",
                )
        except Exception as e:
            STATUS = "出错 %s" % e
            log("error: %s" % e)
            BUSY = False
        render()
        return ""


async def _prompt_city_dialog():
    global SEARCH_QUERY, SEARCH_RESULTS, INPUT_KEY
    dlg = imports.dialog
    try:
        res = await dlg.show_dialog(
            dlg.DialogType.INPUT,
            dlg.DialogStyle.WEBSITE,
            dlg.DialogInfo(
                title="搜索天气地区",
                content="输入城市、区县名或拼音，如：泸县、成都市、海淀",
                buttons=[
                    dlg.DialogButton(id="ok", primary=True, content="搜索"),
                    dlg.DialogButton(id="cancel", primary=False, content="取消"),
                ],
            ),
        )
        if str(getattr(res, "clicked_btn_id", "")) == "ok":
            txt = str(getattr(res, "input_result", "") or "").strip()
            if txt:
                SEARCH_QUERY = txt
                INPUT_KEY += 1
                SEARCH_RESULTS = cities_db.search_cities(SEARCH_QUERY, limit=8)
    except Exception as e:
        log("prompt city failed: %s" % e)
