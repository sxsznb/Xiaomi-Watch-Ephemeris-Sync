"""星历同步器 - AstroBox Level 4 薄启动器插件

AstroBox 的 WASM 沙箱发不了 mass 数据字节 (transport.send 只收 protobuf),
所以本插件只做「连接调度」: 断开 AstroBox 让出 SPP 通道 -> 经自定义协议
astrobox-eph:// 唤起外部 Python 工具 (brdc2epo_push.py) 抢占通道推送 ->
推完守护常驻, 手表点「星历同步」即自动更新。停止守护则归还 AstroBox。

外部工具与协议注册见 install_eph_launcher.ps1 (Windows 一键安装)。
日志一律英文 (AstroBox 按 GBK 解码插件 stdout), UI 文案才用中文。
"""
import wit_world
from wit_world import exports
from wit_world import imports

LOG = []
MAX_LOG = 20
STATUS = "就绪"
RENDER_TARGET = "main"
BUSY = False
SUPPRESS_TIMER = None
SUPPRESS_COUNT = 0
SUPPRESS_ADDR = None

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


async def open_external(mode, addr):
    url = "astrobox-eph://%s?addr=%s" % (mode, addr)
    if CLOUD_BASE:
        url += "&cloud=" + _quote(CLOUD_BASE)
    try:
        r = imports.dialog.open_url(url)
        if hasattr(r, "__await__"):
            await r
        log("launched %s" % url)
        return True
    except Exception as e:
        log("open_url failed (run install_eph_launcher.ps1?): %s" % e)
        return False


# ---------- UI ----------

def make_ui():
    ui = exports.ui
    root = ui.Element(ui.ElementType.DIV, None)
    root.flex()
    root.flex_direction(ui.FlexDirection.COLUMN)
    root.padding(10)
    root.bg("#1b1b1f")
    root.radius(8)

    title = ui.Element(ui.ElementType.SPAN, "星历同步器")
    title.text_color("#ffffff")
    title.prop("font-size", "13px")
    title.margin(4)
    root.child(title)

    def button(label, eid):
        b = ui.Element(ui.ElementType.BUTTON, label)
        b.margin(3)
        b.child(ui.Element(ui.ElementType.SPAN, label))
        b.on(ui.Event.CLICK, eid)
        root.child(b)

    button("启动星历守护", "btn_start")
    button("停止守护 / 归还 AstroBox", "btn_stop")
    button("检查设备", "btn_check")

    line = ui.Element(ui.ElementType.SPAN, STATUS)
    line.text_color("#9be7a0")
    line.prop("font-size", "10px")
    line.margin(4)
    root.child(line)

    hint = ui.Element(ui.ElementType.SPAN,
                      "启动后在手表点「星历同步」即自动更新；守护期间 AstroBox 断开。")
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


class Event(wit_world.exports.Event):
    async def on_event(self, event_type, event_payload):
        global SUPPRESS_TIMER, SUPPRESS_COUNT
        et = str(event_type).upper()
        ep = str(event_payload)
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
        global RENDER_TARGET
        RENDER_TARGET = element_id
        render()

    async def on_ui_event(self, event_id, event, event_payload):
        global STATUS, BUSY
        try:
            if event_id == "btn_check":
                addr = await connected_addr()
                STATUS = ("已连接 " + addr) if addr else "没有已连接的设备"
            elif event_id == "btn_start":
                if BUSY:
                    STATUS = "正在启动, 稍候"
                else:
                    addr = await connected_addr()
                    if not addr:
                        STATUS = "没有已连接的设备 (先在 AstroBox 连上手表)"
                    else:
                        BUSY = True
                        STATUS = "唤起外部工具 (接管通道->推星历->重启 AstroBox)..."
                        render()
                        # 外部 Python 独立进程: kill AstroBox 让出通道 -> 推送 -> 重启 AstroBox。
                        # 插件无需 disconnect (AstroBox 2.2.6 的 disconnect_device 命令名有 bug)。
                        launched = await open_external("push", addr)
                        STATUS = ("已启动: 工具推完会自动重启 AstroBox"
                                  if launched else "唤起失败, 先跑 install_eph_launcher.ps1")
                        BUSY = False
            elif event_id == "btn_stop":
                addr = await connected_addr() or "00:00:00:00:00:00"
                await open_external("stop", addr)
                STATUS = "已通知守护退出, AstroBox 将自动重连"
            log(STATUS)
        except Exception as e:
            STATUS = "出错 %s" % e
            log("error: %s" % e)
            BUSY = False
        render()
        return ""
