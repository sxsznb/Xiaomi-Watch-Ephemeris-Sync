"""RINEX 3.04 mixed NAV parser -> per-satellite broadcast ephemeris (Keplerian for GPS/GAL/BDS, XYZ for GLO)."""
import re, datetime

def _f(s):
    s = s.strip().replace('D', 'E').replace('d', 'e')
    if not s:
        return 0.0
    return float(s)

_NUM = re.compile(r'[-+]?\d*\.?\d+(?:[EeDd][-+]?\d+)?')
def _row4(row):
    nums = _NUM.findall(row.replace('D', 'E').replace('d', 'e'))
    vals = [float(x) for x in nums]
    while len(vals) < 4:
        vals.append(0.0)
    return vals[:4]

def _read_rinex(path):
    """读 RINEX 文本; .gz 自动解压 (zlib 第一 member, 容忍尾部被服务器追加的 HTML)。"""
    if str(path).endswith('.gz'):
        import zlib
        raw = open(path, 'rb').read()
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            txt = d.decompress(raw)
        except zlib.error:
            txt = d.decompress(raw)  # 第一 member 已解出, 尾部垃圾忽略
        return txt.decode('latin1')
    return open(path, encoding='latin1').read()

def parse_rinex_nav(path):
    lines = _read_rinex(path).splitlines()
    # find END OF HEADER
    start = 0
    for i, ln in enumerate(lines):
        if 'END OF HEADER' in ln:
            start = i + 1
            break
    recs = {}   # sat -> list of dict
    i = start
    while i < len(lines):
        ln = lines[i]
        if len(ln) < 4:
            i += 1; continue
        m = re.match(r'^([GRECJSI])(\d{2})\s+(\d{4})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,2}(?:\.\d+)?)', ln)
        if not m:
            i += 1; continue
        sys, prn = m.group(1), int(m.group(2))
        yr, mo, dy, hh, mm = (int(v) for v in m.groups()[2:7])
        ss = int(float(m.group(8)))
        epoch = datetime.datetime(yr, mo, dy, hh, mm, ss)
        # clock: af0 af1 af2 from rest of line 1 (cols 23+)
        rest = ln[23:]
        clk = [_f(rest[j*19:(j+1)*19]) for j in range(3)]
        sat = f'{sys}{prn:02d}'
        if sys == 'R':
            # GLONASS: 4 lines total, 3 more lines of 4 values
            vals = []
            for k in range(1, 4):
                row = lines[i+k] if i+k < len(lines) else ''
                vals += _row4(row)
            d = dict(epoch=epoch, af0=clk[0], af1=clk[1], af2=clk[2],
                     X=vals[0], Xdot=vals[1], Xacc=vals[2], health=vals[3],
                     Y=vals[4], Ydot=vals[5], Yacc=vals[6], freq=vals[7],
                     Z=vals[8], Zdot=vals[9], Zacc=vals[10], age=vals[11])
            i += 4
        else:
            # GPS/GAL/BDS: 8 lines total, 7 more lines of 4 values
            vals = []
            for k in range(1, 8):
                row = lines[i+k] if i+k < len(lines) else ''
                vals += _row4(row)
            d = dict(epoch=epoch, af0=clk[0], af1=clk[1], af2=clk[2],
                     IODE=vals[0], Crs=vals[1], deltaN=vals[2], M0=vals[3],
                     Cuc=vals[4], e=vals[5], Cus=vals[6], sqrtA=vals[7],
                     toe=vals[8], Cic=vals[9], Omega0=vals[10], Cis=vals[11],
                     i0=vals[12], Crc=vals[13], omega=vals[14], OmegaDot=vals[15],
                     IDOT=vals[16], L2codes=vals[17], week=vals[18], L2Pflag=vals[19],
                     SVacc=vals[20], SVhealth=vals[21], TGD=vals[22], IODC=vals[23],
                     transTime=vals[24], fit=vals[25] if len(vals) > 25 else 0)
            i += 8
        recs.setdefault(sat, []).append(d)
    return recs

if __name__ == '__main__':
    import sys
    p = sys.argv[1] if len(sys.argv) > 1 else r'gnss_data\BRDC00IGS_R_2026318.rnx'
    r = parse_rinex_nav(p)
    print('satellites:', len(r))
    for sys in 'GREC':
        sats = sorted(s for s in r if s[0] == sys)
        print(f'  {sys}: {len(sats)} sats, e.g. {sats[:5]}')
    g = r.get('G01', [])
    print('G01 records:', len(g))
    if g:
        d = g[0]
        print('G01 first epoch', d['epoch'], 'sqrtA', d['sqrtA'], 'e', d['e'], 'i0', d['i0'], 'toe', d['toe'])