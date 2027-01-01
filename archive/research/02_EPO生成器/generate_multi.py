"""generate_multi: generate fresh Galileo and BeiDou Airoha EPO files from RINEX NAV.

Verified directly against AG3335M firmware (gnss_demo.bin AidEPO_E / AidEPO_C) & Dec 2026 captures:
  - GAL: header svid=0xfe + 12 epochs x 28 slots (24264B); W2hi=W5hi=week_sec//16 (NO +96s offset);
         af0 (31b * 2^-34) in W7[30:0], af1 (21b * 2^-46) in W15[28:8], W1hi=batch6<<2.
  - BDS: header svid=0xff (with W1/W4 slot bitmask, W5=gen hour) + 12 epochs x 32 slots (27720B);
         AidEPO_C 16/18/22/24-bit packing in W1..W7, W7[30:14]=W16[30:14]=week_sec//8, W1hi=bds_iod<<8,
         Om0 includes +OMEGA_E*14 rad to convert BDT reference to GPST reference evaluated by firmware.

Python 3.6+ compatible.
"""
import datetime
import struct
import sys
import rinex_nav
from brdc2epo import (
    GPS_EPOCH, MU_GAL, MU_BDS, gps_hour, encode_words, decode_words,
    tk_of, w1hi_counter, bds_iod_counter, is_healthy_kepler, propagate_kepler,
    build_gal_record, build_bds_record, build_empty_gr_gal, build_empty_bds, _parse_iso,
)

STEP_H = 6
EPOCHS = 12


def _make_header(tmpl_hdr_rec, mode, gh_gen):
    """Build 72-byte 0xfe (GAL) or 0xff (BDS) header from template, updating W5 generation hour & W17 XOR."""
    w = decode_words(tmpl_hdr_rec)
    if mode == 'bds':
        w[5] = gh_gen & 0xffffff
    return encode_words(w)


def gen_constellation(brdc_path, template_path, out_path, start_dt, prefix, svid_off, mode):
    bcast = rinex_nav.parse_rinex_nav(brdc_path)
    tmpl = open(template_path, 'rb').read()
    nrec = len(tmpl) // 72
    nslot = (nrec - 1) // EPOCHS
    svids = [struct.unpack_from('<I', tmpl, (1 + s) * 72)[0] >> 24 for s in range(nslot)]

    gh0 = gps_hour(start_dt)
    now_gh = gps_hour(datetime.datetime.utcnow())
    gh_gen = now_gh if gh0 <= now_gh < gh0 + EPOCHS * STEP_H else gh0
    header = _make_header(tmpl[0:72], mode, gh_gen)

    w1hi_gal = w1hi_counter(gh0)
    bds_iod = bds_iod_counter(gh0)
    mu = MU_BDS if mode == 'bds' else MU_GAL
    is_bds = (mode == 'bds')

    out = bytearray(header)
    used = 0
    for ep in range(EPOCHS):
        gh = gh0 + ep * STEP_H
        dt = start_dt + datetime.timedelta(hours=ep * STEP_H)
        gps_sec = (dt - GPS_EPOCH).total_seconds()
        tow = gps_sec % 604800.0
        week_sec = int(gps_sec) % 604800
        tow_cmp = (tow - 14.0) % 604800.0 if is_bds else tow

        for s in range(nslot):
            svid = svids[s]
            prn_b = svid - svid_off
            recs = [r for r in bcast.get('%s%02d' % (prefix, prn_b), []) if is_healthy_kepler(r)]
            if recs:
                b = min(recs, key=lambda r: abs(tk_of(r['toe'], tow_cmp)))
                k = propagate_kepler(b, tow, mu, is_bds=is_bds)
                if is_bds:
                    w = build_bds_record(svid, gh, ep, k, week_sec, bds_iod)
                else:
                    w = build_gal_record(svid, gh, ep, k, week_sec, w1hi_gal)
                used += 1
            else:
                if is_bds:
                    w = build_empty_bds(svid, gh, ep, bds_iod)
                else:
                    w = build_empty_gr_gal(svid, gh, ep, w1hi_gal)
            out += encode_words(w)

    with open(out_path, 'wb') as f:
        f.write(out)

    ok = 0
    total = len(out) // 72
    for i in range(total):
        w = struct.unpack_from('<18I', out, i * 72)
        x = 0
        for v in w[:17]:
            x ^= v
        if x == w[17]:
            ok += 1
    print('%s: %dB %drec nslot=%d refreshed=%d XOR=%d/%d mode=%s'
          % (out_path, len(out), total, nslot, used, ok, total, mode))
    return out_path


if __name__ == '__main__':
    brdc = sys.argv[1]
    start = _parse_iso(sys.argv[2])
    tmpl_gal = sys.argv[3]
    tmpl_bds = sys.argv[4]
    gen_constellation(brdc, tmpl_gal, 'epo_gal_fresh.dat', start, 'E', 100, 'gal')
    gen_constellation(brdc, tmpl_bds, 'epo_bds_fresh.dat', start, 'C', 200, 'bds')
