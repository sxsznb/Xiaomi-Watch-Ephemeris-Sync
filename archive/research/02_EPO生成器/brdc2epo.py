"""brdc2epo: generate Airoha AG3335 EPO from broadcast RINEX navigation.

Verified directly against AG3335M firmware (gnss_demo.bin) & Dec 2026 official EPOs:
  72-byte record = 18 LE u32 words W[0..17].
  W[0] = (SVID<<24) | GPS_Hour  (hours since 1980-01-06 00:00 UTC)
  Dynamic XOR mask on W[2..13] (sub_080d72e0):
    b15 = W[15] & 0xff
    mask = 0 if b15 == 0 else ((b15 << 22) | (((~b15 & 0xff) ^ svid) << 12) | ((~b15 & 0xff) << 1))
  W[17] = XOR(W[0..16]) AFTER applying mask to W[2..13].
  W[1..8], W[15], W[16] pack exact ICD parameters for GPS/GLO (AidEPO_G), GAL (AidEPO_E), BDS (AidEPO_C).

Python 3.6+ compatible.
"""
import argparse
import datetime
import math
import struct
import rinex_nav

PI = math.pi
GPS_EPOCH = datetime.datetime(1980, 1, 6)
OMEGA_E = 7.2921151467e-5
MU_GPS = 3.986005e14
MU_GAL = 3.986004418e14
MU_BDS = 3.986004418e14
MU_GLO = 3.9860044e14
MU = MU_GPS

SLOTS = 56          # GPS 1-32 (slots 0-31) + GLO 65-88 (slots 32-55)
EPOCHS = 12
STEP_H = 6

_S31_MAX = (1 << 30) - 1


def gps_hour(dt):
    return int((dt - GPS_EPOCH).total_seconds() // 3600)


def u32(v):
    return int(round(v)) & 0xffffffff


def wrap_pi(x):
    return (x + PI) % (2.0 * PI) - PI


def clamp_s(v, bits):
    lo = -(1 << (bits - 1))
    hi = (1 << (bits - 1)) - 1
    iv = int(round(v))
    if iv < lo:
        iv = lo
    elif iv > hi:
        iv = hi
    return iv & ((1 << bits) - 1)


def clamp_u(v, bits):
    hi = (1 << bits) - 1
    iv = int(round(v))
    if iv < 0:
        iv = 0
    elif iv > hi:
        iv = hi
    return iv


def enc_ang(x):
    return clamp_s(wrap_pi(x) / (2.0**-31 * PI), 32)


def enc_sqrtA(x):
    return clamp_u(x * (2**19), 32)


def enc_e(x):
    if not (0.0 <= x < 0.5):
        raise ValueError('eccentricity out of range (need 0<=e<0.5): %r' % (x,))
    return clamp_u(x * (2**33), 32)


def epo_mask(w0, w15):
    """Exact Airoha dynamic per-SVID XOR mask for W[2..13] (gnss_demo.bin 0x080d72e0)."""
    b15 = w15 & 0xff
    if b15 == 0:
        return 0
    svid = (w0 >> 24) & 0xff
    inv = (~b15) & 0xff
    return ((b15 << 22) | ((inv ^ svid) << 12) | (inv << 1)) & 0xffffffff


def decode_words(rec):
    w = list(struct.unpack('<18I', rec))
    m = epo_mask(w[0], w[15])
    return [w[k] ^ m if 2 <= k <= 13 else w[k] for k in range(18)]


def encode_words(w):
    w = [x & 0xffffffff for x in w]
    m = epo_mask(w[0], w[15])
    for k in range(2, 14):
        w[k] ^= m
    x = 0
    for v in w[:17]:
        x ^= v
    w[17] = x
    return struct.pack('<18I', *w)


def mean_motion(b, mu=MU_GPS):
    a = b['sqrtA'] ** 2
    return math.sqrt(mu / (a**3)) + b['deltaN']


def tk_of(toe_sec, tow):
    tk = tow - toe_sec
    if tk > 302400.0:
        tk -= 604800.0
    elif tk < -302400.0:
        tk += 604800.0
    return tk


def w1hi_counter(gh0):
    """6-bit non-zero sequential batch ID placed at W1[23:18] (shifted left 2 into W1[31:16])."""
    batch6 = 1 + ((gh0 // 6) % 63)
    return (batch6 << 2) & 0xffff


def bds_iod_counter(gh0):
    """8-bit non-zero batch ID placed at W1[31:24] for AidEPO_C."""
    return 1 + ((gh0 // 6) % 255)


def is_healthy_kepler(b):
    if b.get('SVhealth', 0) != 0:
        return False
    e = b.get('e', -1.0)
    sqa = b.get('sqrtA', 0.0)
    return (0.0 <= e < 0.5) and (sqa > 1000.0)


def propagate_kepler(b, tow, mu=MU_GPS, is_bds=False):
    """Propagate Keplerian orbital elements & clock from b['toe'] to target week seconds."""
    target_tow = (tow - 14.0) % 604800.0 if is_bds else tow
    tk = tk_of(b['toe'], target_tow)
    a = b['sqrtA'] ** 2
    n = math.sqrt(mu / (a**3)) + b['deltaN']
    m0 = wrap_pi(b['M0'] + n * tk)
    # AidEPO_C evaluates Omega_k in GPST while BDS broadcast Omega0 is referenced to BDT (BDT = GPST - 14s).
    om0 = wrap_pi(b['Omega0'] + b['OmegaDot'] * tk + (OMEGA_E * 14.0 if is_bds else 0.0))
    i0 = b['i0'] + b['IDOT'] * tk
    af0 = b['af0'] + b['af1'] * tk + b['af2'] * tk * tk
    af1 = b['af1'] + 2.0 * b['af2'] * tk
    out = dict(b)
    out['M0'] = m0
    out['Omega0'] = om0
    out['i0'] = i0
    out['af0'] = af0
    out['af1'] = af1
    return out


def _rk4_glo(b, dt_s):
    x, y, z = b['X'] * 1e3, b['Y'] * 1e3, b['Z'] * 1e3
    vx, vy, vz = b['Xdot'] * 1e3, b['Ydot'] * 1e3, b['Zdot'] * 1e3
    ax_ls, ay_ls, az_ls = b['Xacc'] * 1e3, b['Yacc'] * 1e3, b['Zacc'] * 1e3
    we = 7.292115e-5
    ae = 6378136.0
    j20 = 1.0826257e-3

    def deriv(st):
        px, py, pz, ux, uy, uz = st
        r2 = px * px + py * py + pz * pz
        r1 = math.sqrt(r2)
        r3 = r2 * r1
        r5 = r3 * r2
        c = 1.5 * j20 * MU_GLO * ae * ae / r5
        g = -MU_GLO / r3
        f = 5.0 * pz * pz / r2
        ax = g * px + c * px * (1.0 - f) + we * we * px + 2.0 * we * uy + ax_ls
        ay = g * py + c * py * (1.0 - f) + we * we * py - 2.0 * we * ux + ay_ls
        az = g * pz + c * pz * (3.0 - f) + az_ls
        return (ux, uy, uz, ax, ay, az)

    s = [x, y, z, vx, vy, vz]
    if abs(dt_s) < 1e-6:
        return s
    steps = max(1, int(math.ceil(abs(dt_s) / 30.0)))
    h = dt_s / steps
    for _ in range(steps):
        k1 = deriv(s)
        k2 = deriv([s[i] + 0.5 * h * k1[i] for i in range(6)])
        k3 = deriv([s[i] + 0.5 * h * k2[i] for i in range(6)])
        k4 = deriv([s[i] + h * k3[i] for i in range(6)])
        s = [s[i] + h * (k1[i] + 2.0 * k2[i] + 2.0 * k3[i] + k4[i]) / 6.0 for i in range(6)]
    return s


def _glo_state_to_kep(b, gpst_dt, week_sec):
    we = 7.292115e-5
    x, y, z, vx, vy, vz = _rk4_glo(b, 0.0)
    vix = vx - we * y
    viy = vy + we * x
    viz = vz
    r = math.sqrt(x * x + y * y + z * z)
    v2 = vix * vix + viy * viy + viz * viz
    rv = x * vix + y * viy + z * viz
    hx = y * viz - z * viy
    hy = z * vix - x * viz
    hz = x * viy - y * vix
    h = math.sqrt(hx * hx + hy * hy + hz * hz)
    c1 = v2 - MU_GLO / r
    ex = (c1 * x - rv * vix) / MU_GLO
    ey = (c1 * y - rv * viy) / MU_GLO
    ez = (c1 * z - rv * viz) / MU_GLO
    e = math.sqrt(ex * ex + ey * ey + ez * ez)
    if e >= 0.45:
        raise ValueError('GLO eccentricity out of range: %r' % (e,))
    energy = v2 / 2.0 - MU_GLO / r
    a = -MU_GLO / (2.0 * energy)
    sqrt_a = math.sqrt(a)
    i0 = math.acos(max(-1.0, min(1.0, hz / h)))
    nx, ny = -hy, hx
    nmag = math.sqrt(nx * nx + ny * ny)
    om_ecef = math.atan2(ny, nx) if nmag > 1e-12 else 0.0
    om0 = wrap_pi(om_ecef + OMEGA_E * week_sec)
    if nmag > 1e-12 and e > 1e-12:
        w = math.acos(max(-1.0, min(1.0, (nx * ex + ny * ey) / (nmag * e))))
        if ez < 0:
            w = 2.0 * PI - w
        w = wrap_pi(w)
    else:
        w = 0.0
    if e > 1e-12:
        nu = math.acos(max(-1.0, min(1.0, (ex * x + ey * y + ez * z) / (e * r))))
        if rv < 0:
            nu = 2.0 * PI - nu
    else:
        nu = 0.0
    ea = 2.0 * math.atan2(math.sqrt(1.0 - e) * math.sin(nu / 2.0), math.sqrt(1.0 + e) * math.cos(nu / 2.0))
    m0 = wrap_pi(ea - e * math.sin(ea))
    ae = 6378136.0
    j2 = 1.0826257e-3
    n_orb = math.sqrt(MU_GLO / (a**3))
    od = -1.5 * n_orb * j2 * ((ae / a) ** 2) * math.cos(i0) / ((1.0 - e * e) ** 2)
    return dict(sqrtA=sqrt_a, e=e, i0=i0, Omega0=om0, omega=w, M0=m0,
                OmegaDot=od, IDOT=0.0, deltaN=0.0, Crs=0.0, Crc=0.0,
                Cuc=0.0, Cus=0.0, Cic=0.0, Cis=0.0, af0=b['af0'], af1=b['af1'])


def fit_glo_mean(recs):
    """Fit mean Keplerian parameters from recent healthy GLONASS PZ-90 epochs."""
    good = [r for r in recs if r.get('health', 0) == 0 and (r['X']**2 + r['Y']**2 + r['Z']**2) > 1.0]
    if not good:
        return None
    good.sort(key=lambda r: r['epoch'])
    latest = good[-1]['epoch']
    # Two full GLONASS orbits (~22.5h) cancels J2 short-period variation
    win = [r for r in good if (latest - r['epoch']).total_seconds() <= 23.0 * 3600]
    if not win:
        win = good
    t_ref_gpst = win[-1]['epoch'] + datetime.timedelta(seconds=18)
    ts, oms, exs, eys, sqas, i0s, ks = [], [], [], [], [], [], []
    for b in win:
        gpst_dt = b['epoch'] + datetime.timedelta(seconds=18)
        ws_b = (gpst_dt - GPS_EPOCH).total_seconds() % 604800.0
        try:
            k = _glo_state_to_kep(b, gpst_dt, ws_b)
        except Exception:
            continue
        ts.append((gpst_dt - t_ref_gpst).total_seconds())
        sqas.append(k['sqrtA'])
        i0s.append(k['i0'])
        exs.append(k['e'] * math.cos(k['omega']))
        eys.append(k['e'] * math.sin(k['omega']))
        oms.append(k['Omega0'])
        ks.append(k)
    if not ks:
        return None
    sqa_m = sum(sqas) / len(sqas)
    i0_m = sum(i0s) / len(i0s)
    ex_m = sum(exs) / len(exs)
    ey_m = sum(eys) / len(eys)
    e_m = math.hypot(ex_m, ey_m)
    if e_m >= 0.45:
        return None
    w_m = math.atan2(ey_m, ex_m)
    m_vals = []
    for k in ks:
        ek = k['M0']
        for _ in range(6):
            ek = k['M0'] + k['e'] * math.sin(ek)
        nu_k = math.atan2(math.sqrt(max(0.0, 1.0 - k['e']**2)) * math.sin(ek), math.cos(ek) - k['e'])
        nu_m = wrap_pi(nu_k + k['omega'] - w_m)
        ea_m = 2.0 * math.atan2(math.sqrt(max(1e-9, 1.0 - e_m)) * math.sin(nu_m / 2.0),
                                math.sqrt(1.0 + e_m) * math.cos(nu_m / 2.0))
        m_vals.append(wrap_pi(ea_m - e_m * math.sin(ea_m)))
    n_init = math.sqrt(MU_GPS / (sqa_m ** 6))
    span_h = (ts[-1] - ts[0]) / 3600.0 if len(ts) >= 2 else 0.0
    if len(ts) >= 10 and span_h >= 8.0:
        ms_u = [m_vals[0]]
        om_u = [oms[0]]
        for j in range(1, len(ts)):
            dtj = ts[j] - ts[j - 1]
            dm_exp = n_init * dtj
            ms_u.append(ms_u[-1] + wrap_pi(m_vals[j] - m_vals[j - 1] - dm_exp) + dm_exp)
            om_u.append(om_u[-1] + wrap_pi(oms[j] - oms[j - 1]))

        def linreg(xs, ys):
            n_ = len(xs)
            mx = sum(xs) / n_
            my = sum(ys) / n_
            sxx = sum((x - mx) ** 2 for x in xs)
            if sxx < 1e-9:
                return my, None
            sl = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
            return my - sl * mx, sl

        m0_ref, n_eff = linreg(ts, ms_u)
        om0_ref, od_eff = linreg(ts, om_u)
        if n_eff is None or n_eff <= 0:
            n_eff = math.sqrt(MU_GPS / (sqa_m**6))
            od_eff = ks[-1]['OmegaDot']
        else:
            sqa_m = (MU_GPS / (n_eff**2)) ** (1.0 / 6.0)
    else:
        m0_ref = m_vals[-1]
        om0_ref = oms[-1]
        od_eff = ks[-1]['OmegaDot']
    b_last = win[-1]
    return dict(t_ref=t_ref_gpst, sqrtA=sqa_m, e=e_m, i0=i0_m, Omega0=om0_ref,
                omega=w_m, M0=m0_ref, OmegaDot=od_eff, IDOT=0.0, deltaN=0.0,
                Crs=0.0, Crc=0.0, Cuc=0.0, Cus=0.0, Cic=0.0, Cis=0.0,
                af0=b_last['af0'], af1=b_last['af1'])


def propagate_glo_fit(fit, target_dt):
    tk = (target_dt - fit['t_ref']).total_seconds()
    n_eff = math.sqrt(MU_GPS / (fit['sqrtA']**6))
    out = dict(fit)
    out['M0'] = wrap_pi(fit['M0'] + n_eff * tk)
    out['Omega0'] = wrap_pi(fit['Omega0'] + fit['OmegaDot'] * tk)
    out['af0'] = fit['af0'] + fit['af1'] * tk
    return out


def set_time_fields(w, week_sec, w1hi):
    t16 = (int(week_sec) // 16) & 0xffff
    w[1] = (w[1] & 0xffff) | ((w1hi & 0xffff) << 16)
    w[2] = (w[2] & 0xffff) | (t16 << 16)
    w[5] = (w[5] & 0xffff) | (t16 << 16)


def _pack_16_16(hi_val, lo_val):
    return ((hi_val & 0xffff) << 16) | (lo_val & 0xffff)


def _build_gr_or_gal_common(svid, gh, ep_idx, k, week_sec, w1hi, is_gal=False, w16_val=0x00020015):
    t16 = (int(week_sec) // 16) & 0xffff
    w = [0] * 18
    w[0] = u32((svid << 24) | (gh & 0xffffff))
    w[1] = ((w1hi & 0xffff) << 16) | clamp_s(k['IDOT'] / (2.0**-43 * PI), 14)
    w2_lo = 0 if is_gal else clamp_s(k['af1'] / 2.0**-43, 16)
    w[2] = (t16 << 16) | w2_lo
    w[3] = _pack_16_16(clamp_s(k['Crs'] / 2.0**-5, 16), clamp_s(k['deltaN'] / (2.0**-43 * PI), 16))
    w[4] = _pack_16_16(clamp_s(k['Cuc'] / 2.0**-29, 16), clamp_s(k['Cus'] / 2.0**-29, 16))
    w[5] = (t16 << 16) | clamp_s(k['Cic'] / 2.0**-29, 16)
    w[6] = _pack_16_16(clamp_s(k['Cis'] / 2.0**-29, 16), clamp_s(k['Crc'] / 2.0**-5, 16))
    if is_gal:
        w[7] = 0x80000000 | clamp_s(k['af0'] / 2.0**-34, 31)
        w[15] = (clamp_s(k['af1'] / 2.0**-46, 21) << 8) | 0x1c
    else:
        w[7] = 0x80000000 | clamp_s(k['af0'] / 2.0**-31, 22)
        w[15] = 0x0000001c
    w[8] = ((ep_idx & 0xff) << 24) | clamp_s(k['OmegaDot'] / (2.0**-43 * PI), 24)
    w[9] = enc_ang(k['M0'])
    w[10] = enc_e(k['e'])
    w[11] = enc_sqrtA(k['sqrtA'])
    w[12] = enc_ang(k['Omega0'])
    w[13] = enc_ang(k['i0'])
    w[14] = enc_ang(k['omega'])
    w[16] = w16_val
    return w


def build_empty_gr_gal(svid, gh, ep_idx, w1hi):
    w = [0] * 18
    w[0] = u32((svid << 24) | (gh & 0xffffff))
    w[1] = (w1hi & 0xffff) << 16
    w[8] = (ep_idx & 0xff) << 24
    w[15] = 0x4000001c
    w[16] = 0xffff0015
    return w


def build_gr_record(svid, gh, ep_idx, k, week_sec, w1hi, w16_val=0x00020015):
    return _build_gr_or_gal_common(svid, gh, ep_idx, k, week_sec, w1hi, is_gal=False, w16_val=w16_val)


def build_gal_record(svid, gh, ep_idx, k, week_sec, w1hi):
    return _build_gr_or_gal_common(svid, gh, ep_idx, k, week_sec, w1hi, is_gal=True, w16_val=0x00020015)


def build_bds_record(svid, gh, ep_idx, k, week_sec, bds_iod):
    t8 = (int(week_sec) // 8) & 0x1ffff
    dn16 = clamp_s(k['deltaN'] / (2.0**-43 * PI), 16)
    cuc18 = clamp_s(k['Cuc'] / 2.0**-31, 18)
    cus18 = clamp_s(k['Cus'] / 2.0**-31, 18)
    af0_24 = clamp_s(k['af0'] / 2.0**-33, 24)
    af1_22 = clamp_s(k['af1'] / 2.0**-50, 22)
    crs18 = clamp_s(k['Crs'] / 2.0**-6, 18)
    cic18 = clamp_s(k['Cic'] / 2.0**-31, 18)
    cis18 = clamp_s(k['Cis'] / 2.0**-31, 18)
    crc18 = clamp_s(k['Crc'] / 2.0**-6, 18)
    idot14 = clamp_s(k['IDOT'] / (2.0**-43 * PI), 14)

    w = [0] * 18
    w[0] = u32((svid << 24) | (gh & 0xffffff))
    w[1] = ((bds_iod & 0xff) << 24) | (dn16 << 4) | ((cuc18 >> 14) & 0xf)
    w[2] = ((cuc18 & 0x3fff) << 18) | cus18
    w[3] = (af0_24 << 8) | ((af1_22 >> 14) & 0xff)
    w[4] = ((af1_22 & 0x3fff) << 18) | crs18
    w[5] = (cic18 << 4) | ((cis18 >> 14) & 0xf)
    w[6] = ((cis18 & 0x3fff) << 18) | crc18
    w[7] = 0x80000000 | (t8 << 14) | idot14
    w[8] = ((ep_idx & 0xff) << 24) | clamp_s(k['OmegaDot'] / (2.0**-43 * PI), 24)
    w[9] = enc_ang(k['M0'])
    w[10] = enc_e(k['e'])
    w[11] = enc_sqrtA(k['sqrtA'])
    w[12] = enc_ang(k['Omega0'])
    w[13] = enc_ang(k['i0'])
    w[14] = enc_ang(k['omega'])
    w[15] = 0x00015c1c
    w[16] = t8 << 14
    return w


def build_empty_bds(svid, gh, ep_idx, bds_iod):
    w = [0] * 18
    w[0] = u32((svid << 24) | (gh & 0xffffff))
    w[1] = (bds_iod & 0xff) << 24
    w[5] = 0x00400000
    w[8] = (ep_idx & 0xff) << 24
    w[15] = 0xffff5c1c
    return w


def build_gps_record(prn, gh, b, M0, template_words, week_sec, w1hi, ep_idx=0):
    """Legacy-compatible wrapper constructing a full GPS AidEPO_G record."""
    k = dict(b, M0=M0)
    return build_gr_record(prn, gh, ep_idx, k, week_sec, w1hi)


def _parse_iso(s):
    s = s.strip().replace(' ', 'T')[:19]
    if len(s) == 16:
        s += ':00'
    return datetime.datetime.strptime(s, '%Y-%m-%dT%H:%M:%S')


def generate(brdc_path, template_path, start_dt, out_path):
    bcast = rinex_nav.parse_rinex_nav(brdc_path)
    tmpl = open(template_path, 'rb').read()
    tmpl_words = [decode_words(tmpl[s * 72:(s + 1) * 72]) for s in range(SLOTS)]
    glo_fits = {}
    for s in range(32, SLOTS):
        prn = s + 1  # slot 32 -> R01..R24
        recs = bcast.get('R%02d' % (prn - 32,))
        if recs:
            glo_fits[s] = fit_glo_mean(recs)

    gh0 = gps_hour(start_dt)
    w1hi = w1hi_counter(gh0)
    out = bytearray()
    used_g = 0
    used_r = 0
    for ep in range(EPOCHS):
        gh = gh0 + ep * STEP_H
        dt = start_dt + datetime.timedelta(hours=ep * STEP_H)
        gps_sec = (dt - GPS_EPOCH).total_seconds()
        tow = gps_sec % 604800.0
        week_sec = int(gps_sec) % 604800
        for slot in range(SLOTS):
            if slot < 32:
                prn = slot + 1
                g = [r for r in bcast.get('G%02d' % prn, []) if is_healthy_kepler(r)]
                if g:
                    b = min(g, key=lambda r: abs(tk_of(r['toe'], tow)))
                    k = propagate_kepler(b, tow, MU_GPS, is_bds=False)
                    w = build_gr_record(prn, gh, ep, k, week_sec, w1hi, 0x00020015)
                    used_g += 1
                else:
                    w = build_empty_gr_gal(prn, gh, ep, w1hi)
            else:
                svid = slot + 33  # 65..88
                fit = glo_fits.get(slot)
                if fit:
                    k = propagate_glo_fit(fit, dt)
                    tw16 = tmpl_words[slot][16] & 0xffff
                    w16 = 0x00020000 | (tw16 if tw16 else 0x0015)
                    w = build_gr_record(svid, gh, ep, k, week_sec, w1hi, w16)
                    used_r += 1
                else:
                    w = build_empty_gr_gal(svid, gh, ep, w1hi)
            out += encode_words(w)

    with open(out_path, 'wb') as f:
        f.write(out)
    ok = 0
    for i in range(len(out) // 72):
        w = struct.unpack_from('<18I', out, i * 72)
        x = 0
        for v in w[:17]:
            x ^= v
        if x == w[17]:
            ok += 1
    print('wrote %s: %d bytes, %d epochs x %d slots, GPS=%d GLO=%d XOR=%d/%d'
          % (out_path, len(out), EPOCHS, SLOTS, used_g, used_r, ok, len(out) // 72))
    return out_path


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--brdc', required=True)
    ap.add_argument('--template', required=True)
    ap.add_argument('--start', default='2026-12-30T00:00:00')
    ap.add_argument('--out', default='epo_gr_new.dat')
    a = ap.parse_args()
    generate(a.brdc, a.template, _parse_iso(a.start), a.out)
