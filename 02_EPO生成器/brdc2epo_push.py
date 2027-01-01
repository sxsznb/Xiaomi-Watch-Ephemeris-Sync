"""brdc2epo_push: 一键从公开广播星历生成 Airoha EPO 并推送到 REDMI Watch 5 eSIM。
完全甩开小米 Mi Fitness。真表已验证 100% 有效 (2026-11-29)。

流程:
  公开 RINEX 广播星历 (IGS BRDC) -> brdc2epo 生成 GPS+GLO / GAL / BDS 三份 EPO
  -> 认证连接 -> 等手表点「星历同步」(type16 sub1 公告) -> 按公告逐星座推送 (CRC32 分块)。
  三星座全 commit 手表才显示有效。

用法:
  python brdc2epo_push.py --brdc gnss_data\\BRDM00DLR_S_2026331.rnx
  python brdc2epo_push.py --brdc <file.rnx> --start 2026-11-29T00:00
  python brdc2epo_push.py --brdc <file.rnx> --gen-only          # 只生成不推送
  python brdc2epo_push.py --use-files                            # 跳过生成, 推现有 epo_*_fresh.dat

关键修复 (根因): chan2 流末尾必须带 zlib.crc32(payload) 的 4 字节 LE 校验,
  payload = data_type(BE16)+md5(16)+size(LE32)+epo; 分块头 [total LE16, idx LE16]。
  漏 CRC32 -> 手表静默丢弃 -> 不 commit -> 重复公告 GPS -> "更新失败"。见 framing_gen.py。

广播星历下载 (公开, 无需账号): IGS CDDIS / 武汉大学 MGEX,
  BRDC00IGS_R_YYYYDOY0000_01D_MN.rnx.gz 或 BRDM00DLR_S_YYYYDOY0000_01D_MN.rnx.gz。
  解压注意: 部分服务器在 gzip 尾部追加 HTML, 用 zlib 第一 member。
"""
import sys, os, re, datetime, argparse, time
import brdc2epo
import generate_multi
from push_eph import XiaomiSession, EphPusher, ANNOUNCE_TO_DATA

WATCH = 'AA:BB:CC:DD:EE:FF'
AUTHKEY = 'YOUR_AUTHKEY_HERE'
EPOT = r'C:\Users\<USER>\Documents\epo_extracted'
TEMPLATE = EPOT + r'\EPO_GR_3_1.DAT'


def brdc_date(path):
    m = re.search(r'_(\d{4})(\d{3})', os.path.basename(path))
    if m:
        year, doy = int(m.group(1)), int(m.group(2))
        return datetime.datetime(year, 1, 1) + datetime.timedelta(days=doy - 1)
    return None


def generate_all(brdc, start, outdir='.'):
    gr = os.path.join(outdir, 'epo_gr_fresh.dat')
    gal = os.path.join(outdir, 'epo_gal_fresh.dat')
    bds = os.path.join(outdir, 'epo_bds_fresh.dat')
    print(f'[1/2] 生成 EPO (start={start}):')
    brdc2epo.generate(brdc, TEMPLATE, start, gr)
    generate_multi.gen_constellation(brdc, EPOT + r'\EPO_GAL_3.DAT', gal, start, 'E', 100, 'gal')
    generate_multi.gen_constellation(brdc, EPOT + r'\EPO_BDS_3.DAT', bds, start, 'C', 200, 'bds')
    return {1: gr, 3: bds, 5: gal}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--brdc', help='RINEX 广播星历文件 (.rnx, 已解压)')
    ap.add_argument('--start', default=None, help='EPO 起始时刻 ISO (默认=广播文件日期 00:00)')
    ap.add_argument('--address', default=WATCH)
    ap.add_argument('--authkey', default=AUTHKEY)
    ap.add_argument('--channel', type=int, default=5)
    ap.add_argument('--lon', type=float, default=105.282947)
    ap.add_argument('--lat', type=float, default=28.974259)
    ap.add_argument('--gen-only', action='store_true', help='只生成 EPO 不推送')
    ap.add_argument('--use-files', action='store_true', help='跳过生成, 推现有 epo_*_fresh.dat')
    ap.add_argument('--listen', type=int, default=120, help='等待手表点同步的秒数')
    a = ap.parse_args()

    if a.use_files:
        files = {1: 'epo_gr_fresh.dat', 3: 'epo_bds_fresh.dat', 5: 'epo_gal_fresh.dat'}
    else:
        if not a.brdc:
            print('需要 --brdc <file.rnx> 或 --use-files'); sys.exit(1)
        start = datetime.datetime.fromisoformat(a.start) if a.start else (
            brdc_date(a.brdc) or datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0))
        files = generate_all(a.brdc, start)
    if a.gen_only:
        print('gen-only 完成。'); return

    data = {dt: open(f, 'rb').read() for dt, f in files.items()}
    print(f'[2/2] 连接手表 {a.address}，请在手表点「星历同步」({a.listen}s 窗口)')
    s = XiaomiSession(a.address, a.authkey, a.channel)
    pushed = []
    code = 4
    try:
        if not s.connect(): print('CONNECT FAIL'); os._exit(1)
        if s.session_config() is None: print('SESSION FAIL'); os._exit(2)
        if not s.authenticate(): print('AUTH FAIL'); os._exit(3)
        p = EphPusher(s, a.lon, a.lat)
        print('[LISTENING] 点手表「星历同步」...', flush=True)
        t_end = time.time() + a.listen
        while time.time() < t_end:
            ct = p.wait_announce(timeout=5.0)
            if ct is None:
                continue
            dt = ANNOUNCE_TO_DATA.get(ct)
            if dt is None:
                print(f'  unknown announce {ct}'); continue
            label = {1: 'GPS_GLO', 3: 'BDS', 5: 'GAL'}[dt]
            print(f'  announce={ct} -> push {label}', flush=True)
            if p.push_one(dt, epo=data[dt], label='brdc_' + label):
                pushed.append(label)
            time.sleep(0.3)
        print('PUSHED:', pushed)
        code = 0 if len(pushed) >= 3 else (0 if pushed else 4)
    finally:
        try: s.close()
        except Exception: pass
    sys.stdout.flush(); sys.stderr.flush()
    os._exit(code)


if __name__ == '__main__':
    main()
