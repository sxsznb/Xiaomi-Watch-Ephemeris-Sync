"""brdc2epo_push: 一键从公开广播星历生成 Airoha EPO 并推送到 REDMI Watch 5 eSIM。
完全甩开小米 Mi Fitness。真表已验证 100% 有效 (2026-11-29)。

流程:
  公开 RINEX 广播星历 (IGS BRDC) -> brdc2epo 生成 GPS+GLO / GAL / BDS 三份 EPO
  -> 认证连接 -> 等手表「星历同步」公告 (type16 sub1) -> 按公告逐星座推送 (CRC32 分块)。
  三星座全 commit 手表才显示有效。

用法:
  python brdc2epo_push.py                          # 自动选最新广播 + 自动从 AstroBox 取 authkey + 推送
  python brdc2epo_push.py --brdc <file.rnx>        # 指定广播文件
  python brdc2epo_push.py --start 2026-11-29T06:00 # 指定 EPO 起始时刻
  python brdc2epo_push.py --gen-only               # 只生成不推送
  python brdc2epo_push.py --use-files              # 跳过生成, 推现有 epo_*_fresh.dat
  python brdc2epo_push.py --daemon                 # 常驻: 自动重连 + 抓手表自动同步公告, 免点击
  python brdc2epo_push.py --address MAC1,MAC2      # 多表批量

大规模要点:
  - authkey 自动从 AstroBox localStorage 提取 (astrobox_authkey.py), 免手填。
  - 广播文件自动选 gnss_data/ 里 DOY 最新的 .rnx。
  - --daemon 常驻监听: 手表 resume/周期自动同步时自动推, 断线自动重连 (AstroBox 占用时退避重试)。

关键修复 (根因): chan2 流末尾必须带 zlib.crc32(payload) 的 4 字节 LE 校验,
  payload = data_type(BE16)+md5(16)+size(LE32)+epo; 分块头 [total LE16, idx LE16]。
  漏 CRC32 -> 手表静默丢弃 -> 不 commit -> 重复公告 GPS -> "更新失败"。见 framing_gen.py。

广播星历下载 (公开, 无需账号): IGS CDDIS / 武汉大学 MGEX,
  BRDC00IGS_R_YYYYDOY0000_01D_MN.rnx.gz 或 BRDM00DLR_S_YYYYDOY0000_01D_MN.rnx.gz。
  解压注意: 部分服务器在 gzip 尾部追加 HTML, 用 zlib 第一 member。
"""
import sys, os, re, glob, datetime, argparse, time
import brdc2epo
import generate_multi
from push_eph import XiaomiSession, EphPusher, ANNOUNCE_TO_DATA
from xiaomi_session import pb_varint, pb_bytes

WATCH = 'AA:BB:CC:DD:EE:FF'
AUTHKEY = 'YOUR_AUTHKEY_HERE'
EPOT = r'C:\Users\<USER>\Documents\epo_extracted'
TEMPLATE = EPOT + r'\EPO_GR_3_1.DAT'
GNSS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'gnss_data')
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
BRDC_URL = 'https://sxsznb.github.io/gnss/brdc/latest.rnx'   # 用户托管最新广播 (本地生成兜底)
LABEL = {1: 'GPS_GLO', 3: 'BDS', 5: 'GAL'}
CLOUD_FILES = {1: 'epo_gr_fresh.dat', 3: 'epo_bds_fresh.dat', 5: 'epo_gal_fresh.dat'}
# AstroBox 薄启动器经自定义协议 astrobox-eph:// 唤起本工具; stop 经此旗标通知守护退出。
STOP_FLAG = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'eph_daemon.stop')
LOG_FILE = os.path.join(SCRIPT_DIR, 'eph_push.log')


def log(msg):
    line = time.strftime('[%H:%M:%S] ') + str(msg)
    print(line, flush=True)
    try:
        with open(LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(time.strftime('%Y-%m-%d ') + line + '\n')
    except OSError:
        pass


def parse_eph_url(url):
    """astrobox-eph://<mode>?addr=<MAC>&cloud=<URL>  ->  (mode, addr, cloud)。
    mode: daemon(常驻守护) / push(单次) / stop(停守护)。cloud 可选(云端 EPO 基址)。"""
    from urllib.parse import urlparse, parse_qs, unquote
    m = re.match(r'astrobox-eph://([a-zA-Z]+)', url or '')
    mode = m.group(1).lower() if m else 'push'
    q = parse_qs(urlparse(url or '').query)
    addr = (q.get('addr', [WATCH])[0]).upper()
    cloud = unquote(q.get('cloud', [''])[0]) or None
    return mode, addr, cloud


def brdc_date(path):
    m = re.search(r'_(\d{4})(\d{3})', os.path.basename(path))
    if m:
        year, doy = int(m.group(1)), int(m.group(2))
        return datetime.datetime(year, 1, 1) + datetime.timedelta(days=doy - 1)
    return None


def find_latest_brdc(directory=GNSS_DIR):
    """选 DOY 最新的 .rnx / .rnx.gz (优先 DLR/IGS 混合 MGEX)。"""
    cands = []
    for pat in ('*.rnx', '*.rnx.gz'):
        for f in glob.glob(os.path.join(directory, pat)):
            d = brdc_date(f)
            if d:
                cands.append((d, f))
    if not cands:
        return None
    cands.sort(key=lambda x: x[0], reverse=True)
    return cands[0][1]


def resolve_brdc(explicit=None):
    """显式文件 > 本地最新 .rnx/.gz > 下载用户托管 latest.rnx 兜底。"""
    b = explicit or find_latest_brdc()
    if b:
        return b
    try:
        os.makedirs(GNSS_DIR, exist_ok=True)
        dst = os.path.join(GNSS_DIR, 'latest.rnx')
        log(f'本地无广播, 下载托管最新: {BRDC_URL}')
        blob = _http_get(BRDC_URL, retries=3)
        with open(dst, 'wb') as f:
            f.write(blob)
        log(f'  latest.rnx {len(blob)}B')
        return dst
    except Exception as e:
        log(f'下载广播失败: {e}')
        return None


def resolve_authkey(address, explicit=None):
    if explicit:
        return explicit
    try:
        import astrobox_authkey
        k = astrobox_authkey.get_authkey(address)
        if k:
            log(f'authkey 从 AstroBox 自动提取 {address} -> {k[:8]}...')
            return k
    except Exception as e:
        log(f'authkey AstroBox 提取失败: {e}')
    log('authkey 用内置默认 key')
    return AUTHKEY


def generate_all(brdc, start, outdir=SCRIPT_DIR):
    gr = os.path.join(outdir, 'epo_gr_fresh.dat')
    gal = os.path.join(outdir, 'epo_gal_fresh.dat')
    bds = os.path.join(outdir, 'epo_bds_fresh.dat')
    log(f'[1/2] 生成 EPO (start={start}):')
    brdc2epo.generate(brdc, TEMPLATE, start, gr)
    generate_multi.gen_constellation(brdc, EPOT + r'\EPO_GAL_3.DAT', gal, start, 'E', 100, 'gal')
    generate_multi.gen_constellation(brdc, EPOT + r'\EPO_BDS_3.DAT', bds, start, 'C', 200, 'bds')
    return {1: gr, 3: bds, 5: gal}


CLOUD_API_NAMES = {1: 'gps', 3: 'bds', 5: 'gal'}   # sxsznb /api/Ephemeris/{gps,bds,gal}


def _http_get(url, retries=5, timeout=60):
    """GET 带 429/5xx 退避重试 (尊重 Retry-After)。云端 API 有限流。"""
    import urllib.request, urllib.error
    delay = 2.0
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'brdc2epo-push/1.0'})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and i < retries - 1:
                ra = e.headers.get('Retry-After')
                wait = float(ra) if (ra and ra.isdigit()) else delay
                log(f'  HTTP {e.code} 限流, {wait:.0f}s 后重试 ({i + 1}/{retries})')
                time.sleep(wait); delay = min(delay * 2, 30)
                continue
            raise
        except Exception as e:
            if i < retries - 1:
                log(f'  下载异常 {e}, {delay:.0f}s 后重试'); time.sleep(delay); delay = min(delay * 2, 30)
                continue
            raise
    raise RuntimeError(f'下载失败 (重试耗尽): {url}')


def fetch_cloud(base, outdir=SCRIPT_DIR):
    """从云端下载最新 EPO。支持两种 base:
      ① API 风格 (含 'Ephemeris'): {base}/gps {base}/bds {base}/gal 各返回原始 EPO 字节。
         例 https://download.sxsznb.cn/api/Ephemeris
      ② 文件风格: {base}/epo_gr_fresh.dat 等 (+可选 manifest.json 校验 md5)。
    下载后统一存为 SCRIPT_DIR/epo_*_fresh.dat, 做 XOR 自检, 返回 {1:gr,3:bds,5:gal}。"""
    import urllib.request, hashlib, struct
    api_style = 'ephemeris' in base.lower()
    base = base.rstrip('/')
    log(f'[1/2] 云端下载 EPO: {base} ({"API" if api_style else "文件"}风格)')
    manifest = None
    if not api_style:
        try:
            import json
            with urllib.request.urlopen(base + '/manifest.json', timeout=30) as r:
                manifest = json.loads(r.read().decode('utf-8'))
        except Exception as e:
            log(f'  无 manifest.json ({e})')
    files = {}
    for dt, fname in CLOUD_FILES.items():
        url = base + '/' + (CLOUD_API_NAMES[dt] if api_style else fname)
        dst = os.path.join(outdir, fname)
        blob = _http_get(url, retries=5)
        got = hashlib.md5(blob).hexdigest()
        if manifest and fname in manifest:
            want = manifest[fname].get('md5') if isinstance(manifest[fname], dict) else manifest[fname]
            if want and want.lower() != got.lower():
                raise RuntimeError(f'{fname} md5 不符: 期望 {want} 实得 {got}')
        # XOR 自检 (18×u32, W17=W0^..^W16)
        n = len(blob) // 72
        ok = 0
        for k in range(n):
            w = struct.unpack('<18I', blob[k * 72:k * 72 + 72])
            x = 0
            for v in w[:17]:
                x ^= v
            if x == w[17]:
                ok += 1
        if n == 0 or ok != n:
            raise RuntimeError(f'{fname} XOR 自检失败 {ok}/{n} (云端文件损坏?)')
        with open(dst, 'wb') as f:
            f.write(blob)
        log(f'  {CLOUD_API_NAMES[dt]}: {len(blob)}B {n}rec XOR={ok}/{n} md5={got[:12]}')
        files[dt] = dst
        time.sleep(1.0)   # 轻微间隔, 避免触发云端限流
    return files


ASTROBOX_EXE = r'C:\Program Files\AstroBox\AstroBox-ng.exe'
ASTROBOX_NAMES = ['AstroBox-ng.exe', 'AstroBox.exe']


def kill_astrobox():
    """kill AstroBox 主进程让出 SPP 通道 (外部 Python 是独立进程, 不受影响)。"""
    import subprocess
    for name in ASTROBOX_NAMES:
        try:
            r = subprocess.run(['taskkill', '/F', '/IM', name],
                               capture_output=True, timeout=15)
            if r.returncode == 0:
                log(f'已 kill {name}')
        except Exception:
            pass
    time.sleep(3.0)   # 等 OS 释放 RFCOMM 端口


def restart_astrobox():
    """推送完重启 AstroBox ( detached, 不随本进程退出)。"""
    import subprocess
    if not os.path.exists(ASTROBOX_EXE):
        log(f'AstroBox exe 不存在, 跳过重启: {ASTROBOX_EXE}')
        return
    try:
        os.startfile(ASTROBOX_EXE)   # GUI 程序用 startfile 可靠拉起 (独立于本进程)
        log('已重启 AstroBox')
    except Exception as e:
        log(f'重启 AstroBox 失败: {e}')


def connect_with_retry(address, key, channel, tries=6, backoff=5.0):
    for i in range(tries):
        s = XiaomiSession(address, key, channel)
        try:
            if s.connect() and s.session_config() is not None and s.authenticate():
                return s
            log(f'连接/认证失败 (尝试 {i + 1}/{tries})')
        except Exception as e:
            log(f'连接异常 (尝试 {i + 1}/{tries}): {e}')
        try: s.close()
        except Exception: pass
        if i < tries - 1:
            time.sleep(backoff)
    return None


def push_window(p, data, listen):
    """一个监听窗口: 收公告 -> 推对应星座。返回 pushed 列表。"""
    pushed = []
    t_end = time.time() + listen
    while time.time() < t_end:
        ct = p.wait_announce(timeout=5.0)
        if ct is None:
            continue
        dt = ANNOUNCE_TO_DATA.get(ct)
        if dt is None:
            log(f'  unknown announce {ct}'); continue
        log(f'  announce={ct} -> push {LABEL[dt]}')
        if p.push_one(dt, epo=data[dt], label='brdc_' + LABEL[dt]):
            pushed.append(LABEL[dt])
        time.sleep(0.3)
    return pushed


def run_once(a, data):
    manage = getattr(a, 'manage_astrobox', False)
    if manage:
        kill_astrobox()
    s = connect_with_retry(a.address, a.authkey, a.channel,
                           tries=(20 if manage else 6), backoff=(1.5 if manage else 5.0))
    if not s:
        log('CONNECT FAIL (AstroBox 占用? 关掉 AstroBox 或等它让出通道)')
        if manage:
            restart_astrobox()
        return 1
    try:
        p = EphPusher(s, a.lon, a.lat)
        pushed = []
        if getattr(a, 'force', False):
            log('[2/2] 已连接, 强制推送三星座 (force-prepare + CRC32)')
            for dt in (1, 3, 5):
                if p.push_one(dt, epo=data[dt], label='brdc_' + LABEL[dt]):
                    pushed.append(LABEL[dt])
                time.sleep(0.5)
        else:
            # 混合: 先等手表自动公告 (stale 时会公告, announce 驱动 commit);
            # 短窗口没公告 (星历已新鲜) 则强制推三星座保证送达。
            log(f'[2/2] 已连接 {a.address}，监听手表自动同步公告')
            pushed = push_window(p, data, min(a.listen, 20))
            if not pushed:
                log('  无自动公告 -> 强制推送三星座')
                for dt in (1, 3, 5):
                    if p.push_one(dt, epo=data[dt], label='brdc_' + LABEL[dt]):
                        pushed.append(LABEL[dt])
                    time.sleep(0.5)
        log(f'PUSHED: {pushed}')
        return 0 if len(pushed) >= 3 else (0 if pushed else 4)
    finally:
        try: s.close()
        except Exception: pass
        if manage:
            time.sleep(1.0)
            restart_astrobox()


def daemon(a, brdc):
    """常驻: 断线重连 + 抓手表自动同步公告。每天用最新广播重生成 EPO (start=今天)。"""
    log('=== DAEMON 模式: 常驻监听手表自动同步, 断线自动重连 ===')
    manage = getattr(a, 'manage_astrobox', False)
    if manage:
        kill_astrobox()
    cur_day = None
    data = None
    try: os.remove(STOP_FLAG)
    except OSError: pass
    while True:
        if os.path.exists(STOP_FLAG):
            log('收到 stop 旗标, 守护退出 (归还 AstroBox)')
            if manage:
                restart_astrobox()
            break
        today = datetime.date.today()
        if today != cur_day or data is None:
            try:
                if getattr(a, 'cloud', None):
                    files = fetch_cloud(a.cloud)
                else:
                    b = resolve_brdc(brdc)
                    if not b:
                        log('无广播文件, 60s 后重试'); time.sleep(60); continue
                    start = datetime.datetime.now().replace(hour=6, minute=0, second=0, microsecond=0)
                    files = generate_all(b, start)
                data = {dt: open(f, 'rb').read() for dt, f in files.items()}
                cur_day = today
                log(f'已就绪今日 EPO (cloud={getattr(a, "cloud", None) or "本地生成"})')
            except Exception as e:
                log(f'EPO 就绪失败: {e}, 60s 后重试'); time.sleep(60); continue
        s = connect_with_retry(a.address, a.authkey, a.channel, tries=80, backoff=1.5)
        if not s:
            log('连不上 (AstroBox 占用?), 30s 后重试'); time.sleep(30); continue
        try:
            p = EphPusher(s, a.lon, a.lat)
            log('已连接, 监听手表同步公告 (主动探测 + 手表 resume / 周期自动同步)...')
            # 长监听: 收公告就推; 空闲时主动发 GNSS 请求试触发完整公告 (一键)
            idle = 0
            while True:
                if os.path.exists(STOP_FLAG):
                    log('收到 stop 旗标, 断开归还 AstroBox'); break
                ct = p.wait_announce(timeout=10.0)
                if ct is None:
                    if not s.client.connected:
                        log('连接断开, 重连'); break
                    idle += 1
                    if idle % 3 == 0:   # ~30s 主动探一次, 试触发手表完整公告
                        try:
                            probe = (pb_varint(1, 16) + pb_varint(2, 1)
                                     + pb_bytes(18, pb_bytes(2, pb_varint(1, 1)
                                                + pb_bytes(2, b'airoha_elpo') + pb_varint(3, 3))))
                            p.send_cmd(probe)
                        except Exception:
                            pass
                    continue
                idle = 0
                dt = ANNOUNCE_TO_DATA.get(ct)
                if dt is None:
                    continue
                log(f'  announce={ct} -> push {LABEL[dt]}')
                if p.push_one(dt, epo=data[dt], label='brdc_' + LABEL[dt]):
                    log(f'  {LABEL[dt]} 推送成功')
                time.sleep(0.3)
        except Exception as e:
            log(f'会话异常: {e}, 重连')
        finally:
            try: s.close()
            except Exception: pass
        time.sleep(5)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--brdc', help='RINEX 广播星历文件 (.rnx, 已解压)。缺省自动选 gnss_data 最新')
    ap.add_argument('--start', default=None, help='EPO 起始时刻 ISO (默认=今天 06:00)')
    ap.add_argument('--address', default=WATCH, help='手表 MAC, 多表用逗号分隔')
    ap.add_argument('--authkey', default=None, help='手表 authkey (32hex)。缺省自动从 AstroBox 提取')
    ap.add_argument('--channel', type=int, default=5)
    ap.add_argument('--lon', type=float, default=105.282947)
    ap.add_argument('--lat', type=float, default=28.974259)
    ap.add_argument('--gen-only', action='store_true', help='只生成 EPO 不推送')
    ap.add_argument('--use-files', action='store_true', help='跳过生成, 推现有 epo_*_fresh.dat')
    ap.add_argument('--listen', type=int, default=120, help='等待手表点同步的秒数')
    ap.add_argument('--daemon', action='store_true', help='常驻监听模式 (自动重连 + 抓自动同步)')
    ap.add_argument('--cloud', help='云端 EPO 基址 (如 https://host/epo/), 下载预生成 EPO 而非本地生成')
    ap.add_argument('--url', help='AstroBox 协议唤起: astrobox-eph://<daemon|push|stop>?addr=MAC&cloud=URL')
    ap.add_argument('--kill-astrobox', action='store_true',
                    help='推送前 kill AstroBox 让出通道, 推完重启 (插件市场版用, 无需补丁)')
    ap.add_argument('--force', action='store_true', help='强制推三星座 (不等手表公告)')
    a = ap.parse_args()
    a.manage_astrobox = a.kill_astrobox

    # 协议唤起的 URL 经环境变量传递 (避免 & 等字符在命令行被截断)
    if not a.url and os.environ.get('EPH_URL'):
        a.url = os.environ['EPH_URL']
    if a.url:
        # 协议唤起时 Python 可能是 AstroBox 的子进程/job, kill AstroBox 会连带杀掉。
        # 先把自己重新拉起为完全独立进程 (breakaway job + 新控制台), 原进程退出。
        if os.environ.get('EPH_DETACHED') != '1':
            import subprocess
            env = dict(os.environ, EPH_DETACHED='1', EPH_URL=a.url,
                       PYTHONIOENCODING='utf-8')
            flags = 0x00000010 | 0x00000200 | 0x01000000  # NEW_CONSOLE|NEW_PG|BREAKAWAY_JOB
            try:
                subprocess.Popen([sys.executable, os.path.abspath(__file__)],
                                 env=env, creationflags=flags, close_fds=True)
            except Exception:
                subprocess.Popen('cmd /c start "星历推送" /MIN "%s" "%s"'
                                 % (sys.executable, os.path.abspath(__file__)),
                                 env=env, shell=True)
            os._exit(0)
        try: os.system('title 星历推送 Ephemeris Sync')
        except Exception: pass
        mode, addr, cloud = parse_eph_url(a.url)
        log(f'AstroBox 唤起: mode={mode} addr={addr} cloud={cloud}')
        if mode == 'stop':
            open(STOP_FLAG, 'w').write('stop')
            log('已置 stop 旗标, 守护将退出'); os._exit(0)
        a.address = addr
        if cloud:
            a.cloud = cloud
        a.manage_astrobox = True   # 插件唤起: kill AstroBox 抢通道, 推完重启
        if mode == 'daemon':
            a.daemon = True

    a.authkey = resolve_authkey(a.address.split(',')[0], a.authkey)

    brdc = resolve_brdc(a.brdc)
    if not a.use_files and not a.cloud and not brdc:
        log('需要 --brdc <file.rnx> 或 gnss_data/ 里有 .rnx, 或 --use-files / --cloud'); sys.exit(1)
    if brdc and not a.cloud:
        log(f'广播文件: {brdc}')

    if a.daemon:
        daemon(a, brdc); return

    if a.cloud:
        files = fetch_cloud(a.cloud)
    elif a.use_files:
        files = {dt: os.path.join(SCRIPT_DIR, n) for dt, n in CLOUD_FILES.items()}
    else:
        start = datetime.datetime.fromisoformat(a.start) if a.start else (
            datetime.datetime.now().replace(hour=6, minute=0, second=0, microsecond=0))
        files = generate_all(brdc, start)
    if a.gen_only:
        log('gen-only 完成。'); return

    data = {dt: open(f, 'rb').read() for dt, f in files.items()}
    addresses = [x.strip() for x in a.address.split(',') if x.strip()]
    rc = 0
    for addr in addresses:
        a.address = addr
        if len(addresses) > 1:
            a.authkey = resolve_authkey(addr, None)
            log(f'=== 多表: {addr} ===')
        rc |= run_once(a, data)
    sys.stdout.flush(); sys.stderr.flush()
    if getattr(a, 'url', None):
        # 插件唤起: 保留控制台窗口让用户看到结果 (否则一闪而过不知道在运行)
        print('\n' + '=' * 46)
        print('  完成。' + ('AstroBox 已重启。' if getattr(a, 'manage_astrobox', False) else ''))
        print('  手表星历页应显示「有效 / 2天23小时」。')
        print('=' * 46)
        try:
            input('按回车关闭此窗口...')
        except EOFError:
            time.sleep(10)
    os._exit(rc)


if __name__ == '__main__':
    main()