#!/usr/bin/env python3
"""
push_eph.py - Push A-GNSS ephemeris (EPO) to REDMI Watch 5 over RFCOMM V2, no Mi Fitness.

Flow (reverse-engineered from Mi Fitness btsnoop capture, see EPH_PUSH_PROTOCOL.md):
  RFCOMM ch5 -> SessionConfig -> auth handshake -> [watch type16 sub1 announce]
  -> type22 sub0 prepare(md5,size) -> watch ack(chunkSize) -> chan2 plaintext dump chunks
  -> type16 sub2 (set GNSS time + lon/lat).

Usage:
  python push_eph.py AA:BB:CC:DD:EE:FF                 # push all 3 constellations
  python push_eph.py AA:BB:CC:DD:EE:FF --only gps      # GPS+GLONASS only
  python push_eph.py AA:BB:CC:DD:EE:FF --force-prepare # don't wait for watch announce
"""
import sys, os, time, struct, json, hashlib, argparse, queue
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from xiaomi_session import XiaomiSession, _varint, pb_varint, pb_bytes
from analyze_capture import pb_decode, load as load_frames
from xiaomi_spp import make_v2_data_frame
from framing_gen import gen_bodies

EPO_DIR = r"C:\Users\<USER>\Documents\epo_extracted"
# data_type -> (epo file, framing subtype, announce constellation type)
CONSTELLATIONS = {
    1: ("EPO_GR_3_1.DAT", 0x03, 1),  # GPS+GLONASS
    3: ("EPO_BDS_3.DAT",  0x02, 2),  # BeiDou
    5: ("EPO_GAL_3.DAT",  0x02, 3),  # Galileo
}
ANNOUNCE_TO_DATA = {1: 1, 2: 3, 3: 5}
DEFAULT_LON = 105.282947
DEFAULT_LAT = 28.974259


def pb_double(field, val):
    return _varint((field << 3) | 1) + struct.pack('<d', val)


def build_prepare(data_type, md5, size):
    inner = pb_varint(1, data_type) + pb_bytes(2, md5) + pb_varint(3, size)
    f24 = pb_bytes(1, inner)
    return pb_varint(1, 22) + pb_varint(2, 0) + pb_bytes(24, f24)


def parse_ack(pt):
    """Return (errno, chunk_size, md5) from a type22 sub0 ack plaintext."""
    cmd = {fn: (wt, v) for fn, wt, v in pb_decode(pt)}
    f24 = cmd.get(24)
    if not f24 or f24[0] != 2:
        return None
    outer = {fn: v for fn, wt, v in pb_decode(f24[1])}
    inner_b = outer.get(2)
    if inner_b is None:
        return None
    inner = {fn: v for fn, wt, v in pb_decode(inner_b)}
    return inner.get(2), inner.get(5), inner.get(1)


def build_gnss_set(ts, lon, lat):
    inner = pb_varint(1, ts) + pb_double(2, lon) + pb_double(3, lat)
    f18 = pb_bytes(3, inner)
    return pb_varint(1, 16) + pb_varint(2, 2) + pb_bytes(18, f18)


def load_framing_table():
    """md5hex -> [8-byte framing per chunk], extracted from capture chan2 frames."""
    table = {}
    sessions = {}
    for r in load_frames():
        sessions.setdefault(r.get('session', '?'), []).append(r)
    for sess, fr in sessions.items():
        fr.sort(key=lambda r: r['n'])
        cur_md5 = None
        for r in fr:
            if r.get('type') != 3:
                continue
            p = bytes.fromhex(r['payload']); chan = p[0]; op = p[1]; body = p[2:]
            if chan == 1 and op == 2 and r['dir'] == 0:
                # prepare? decrypt needs keys; instead detect via chan2 grouping below
                pass
            if chan == 2 and r.get('dtype') == 1 and r['dir'] == 0:
                framing = body[:8]
                # md5 first2 bytes appear in chunk1 framing p[6:8]; group by subtype+seq reset
                if framing[2] == 1:  # new transfer starts
                    cur_md5 = framing[6:8].hex()  # partial key; refine below
                    table.setdefault(cur_md5, [])
                if cur_md5 is not None:
                    table[cur_md5].append(framing)
    return table


def bodies_from_capture_by_md5(md5hex):
    """Walk capture: find prepare with this md5 (decrypt), collect following chan2 FULL bodies
    (framing+data, i.e. payload[2:]). Replaying these verbatim reproduces Mi Fitness exactly."""
    from xiaomi_auth import XiaomiAuth
    import hmac
    AUTHKEY = "YOUR_AUTHKEY_HERE"
    sessions = {}
    for r in load_frames():
        sessions.setdefault(r.get('session', '?'), []).append(r)
    for sess, fr in sessions.items():
        fr.sort(key=lambda r: r['n'])
        # derive keys from auth handshake
        pn = wn = wh = None
        for r in fr:
            if r.get('type') != 3 or r.get('chan') != 1 or r.get('dtype') != 1:
                continue
            body = bytes.fromhex(r['payload'])[2:]
            try:
                d = {fn: v for fn, wt, v in pb_decode(body)}
            except Exception:
                continue
            if d.get(2) != 26 or not isinstance(d.get(3), bytes):
                continue
            try:
                af = {fn: v for fn, wt, v in pb_decode(d[3])}
            except Exception:
                continue
            if 30 in af:
                pn = {fn: v for fn, wt, v in pb_decode(af[30])}.get(1)
            elif 31 in af:
                dv = {fn: v for fn, wt, v in pb_decode(af[31])}
                wn = dv.get(1); wh = dv.get(2)
        if not (pn and wn and wh):
            continue
        auth = XiaomiAuth(AUTHKEY); auth.derive_keys(pn, wn)
        if not hmac.compare_digest(hmac.new(auth.decryption_key, wn + pn, hashlib.sha256).digest(), wh):
            continue
        # walk, track current prepare md5, collect chan2 framings
        cur = None; collected = []
        for r in fr:
            if r.get('type') != 3:
                continue
            p = bytes.fromhex(r['payload']); chan = p[0]; op = p[1]; body = p[2:]
            if chan == 1 and op == 2 and r['dir'] == 0:
                from Crypto.Cipher import AES
                from Crypto.Util import Counter
                ctr = Counter.new(128, initial_value=int.from_bytes(auth.encryption_key, 'big'))
                pt = AES.new(auth.encryption_key, AES.MODE_CTR, counter=ctr).decrypt(body)
                try:
                    cmd = {fn: v for fn, wt, v in pb_decode(pt)}
                except Exception:
                    continue
                if cmd.get(1) == 22 and cmd.get(2) == 0 and isinstance(cmd.get(24), bytes):
                    outer = {fn: v for fn, wt, v in pb_decode(cmd[24])}
                    if 1 in outer:
                        inner = {fn: v for fn, wt, v in pb_decode(outer[1])}
                        m = inner.get(2)
                        if isinstance(m, bytes):
                            if cur == md5hex and collected:
                                return collected
                            cur = m.hex(); collected = []
            elif chan == 2 and r.get('dtype') == 1 and r['dir'] == 0 and cur == md5hex:
                collected.append(body)
        if cur == md5hex and collected:
            return collected
    return None


def framing_from_capture_by_md5(md5hex):
    bodies = bodies_from_capture_by_md5(md5hex)
    return [b[:6] for b in bodies] if bodies else None


class EphPusher:
    def __init__(self, session, lon=DEFAULT_LON, lat=DEFAULT_LAT, verbose=True):
        self.s = session
        self.lon = lon; self.lat = lat; self.verbose = verbose
        self._announces = queue.Queue()  # cached type16 sub1 constellation types

    def log(self, *a):
        if self.verbose:
            print(*a, flush=True)

    def send_cmd(self, plaintext):
        """Encrypt a Command protobuf and send on chan1 op2."""
        ct = self.s.auth.encrypt_v2(plaintext)
        return self.s.send_data(1, 2, ct)

    def wait_cmd(self, type_, subtype, timeout=15.0):
        """Wait for a specific decrypted Command from watch; skip others."""
        end = time.time() + timeout
        while time.time() < end:
            try:
                item = self.s._inbox.get(timeout=max(0.05, end - time.time()))
            except queue.Empty:
                break
            ch, op, d, seq = item
            if ch != 1 or op != 2:
                self.log(f"  (skip ch={ch} op={op} len={len(d)})")
                continue
            pt = self.s.auth.decrypt_v2(d)
            try:
                cmd = {fn: v for fn, wt, v in pb_decode(pt)}
            except Exception:
                self.log(f"  (undecodable cmd {pt[:20].hex()})")
                continue
            t, st = cmd.get(1), cmd.get(2)
            if t == type_ and st == subtype:
                return cmd, pt
            self.log(f"  (other cmd type={t} sub={st})")
        return None, None

    def wait_announce(self, timeout=20.0):
        """Wait for watch type16 sub1 announcement; return constellation type."""
        try:
            ct = self._announces.get_nowait()
            self.log(f"[GNSS] watch announce (cached): type={ct}")
            return ct
        except queue.Empty:
            pass
        cmd, pt = self.wait_cmd(16, 1, timeout)
        if not cmd:
            return None
        ctype = self._parse_announce(cmd)
        self.log(f"[GNSS] watch announce: type={ctype}")
        return ctype

    def drain_watch_cmds(self, timeout=3.0):
        """Decrypt + log any pending watch commands (for diagnostics)."""
        end = time.time() + timeout
        while time.time() < end:
            try:
                item = self.s._inbox.get(timeout=max(0.05, end - time.time()))
            except queue.Empty:
                break
            ch, op, d, seq = item
            if ch == 1 and op == 2:
                pt = self.s.auth.decrypt_v2(d)
                try:
                    cmd = {fn: v for fn, wt, v in pb_decode(pt)}
                    self.log(f"  [watch cmd seq={seq}] type={cmd.get(1)} sub={cmd.get(2)} pt={pt.hex()}")
                    if cmd.get(1) == 16 and cmd.get(2) == 1:
                        ct = self._parse_announce(cmd)
                        if ct is not None:
                            self._announces.put(ct)
                except Exception:
                    self.log(f"  [watch seq={seq}] raw={pt[:30].hex()}")
            else:
                self.log(f"  [watch ch={ch} op={op} seq={seq}] {d[:30].hex()}")

    def _parse_announce(self, cmd):
        f18 = cmd.get(18)
        if isinstance(f18, bytes):
            outer = {fn: v for fn, wt, v in pb_decode(f18)}
            if 2 in outer:
                inner = {fn: v for fn, wt, v in pb_decode(outer[2])}
                return inner.get(1)
        return None

    def push_one(self, data_type, replay=False, epo=None, label=None):
        fname, fsubtype, _ = CONSTELLATIONS[data_type]
        if epo is None:
            epo = open(os.path.join(EPO_DIR, fname), 'rb').read()
        if label:
            fname = label
        md5 = hashlib.md5(epo).digest()
        size = len(epo)
        dump = md5 + struct.pack('<I', size) + epo
        self.log(f"\n[ PUSH {fname} ] type={data_type} size={size} md5={md5.hex()} dump={len(dump)}B")

        # 1. prepare
        self.send_cmd(build_prepare(data_type, md5, size))
        self.log("  -> prepare sent")
        # 2. ack
        cmd, pt = self.wait_cmd(22, 0, timeout=20.0)
        if not cmd:
            self.log("  [X] no prepare ack"); return False
        errno, chunk_size, ack_md5 = parse_ack(pt)
        self.log(f"  <- ack errno={errno} chunkSize={chunk_size} md5={ack_md5.hex() if isinstance(ack_md5,bytes) else ack_md5}")
        if errno != 0:
            self.log(f"  [X] prepare rejected errno={errno}"); return False
        if not chunk_size:
            chunk_size = 16384
        # 3. chunks: generate framing from dump (works for ANY EPO), or replay capture
        bodies = None
        if replay:
            bodies = bodies_from_capture_by_md5(md5.hex())
            if bodies:
                self.log(f"  replaying {len(bodies)} capture bodies: {[len(b) for b in bodies]}B")
        if not bodies:
            bodies = gen_bodies(epo, data_type, chunk_size=chunk_size)
            self.log(f"  generated {len(bodies)} bodies: {[len(b) for b in bodies]}B")
        for i, body in enumerate(bodies):
            self.s.send_data(2, 1, body)
            self.log(f"  -> chunk {i+1}/{len(bodies)} framing={body[:6].hex()} body={len(body)}B")
            time.sleep(0.05)
        # 4. set GNSS time + position
        self.send_cmd(build_gnss_set(int(time.time()), self.lon, self.lat))
        self.log("  -> type16 sub2 (time+lon/lat) sent")
        self.drain_watch_cmds(timeout=4.0)
        self.log(f"[ OK ] {fname} pushed")
        return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('address')
    ap.add_argument('--authkey', default='YOUR_AUTHKEY_HERE')
    ap.add_argument('--channel', type=int, default=5)
    ap.add_argument('--only', choices=['gps', 'bds', 'gal'], default=None)
    ap.add_argument('--force-prepare', action='store_true', help='(deprecated, now default)')
    ap.add_argument('--replay', action='store_true', help='replay capture bodies instead of generating framing')
    ap.add_argument('--lon', type=float, default=DEFAULT_LON)
    ap.add_argument('--lat', type=float, default=DEFAULT_LAT)
    args = ap.parse_args()

    s = XiaomiSession(args.address, args.authkey, args.channel)
    pusher = EphPusher(s, args.lon, args.lat)
    try:
        if not s.connect():
            sys.exit(1)
        if s.session_config() is None:
            sys.exit(2)
        if not s.authenticate():
            sys.exit(3)
        pusher.log("[AUTH OK] starting ephemeris push")

        if args.only:
            dt = {'gps': 1, 'bds': 3, 'gal': 5}[args.only]
            ok = pusher.push_one(dt, replay=args.replay)
            sys.exit(0 if ok else 4)

        # Default: push all 3 constellations in fixed order (proven reliable;
        # watch accepts prepare for each without needing announcements).
        pushed = []
        for dt in (1, 3, 5):
            if pusher.push_one(dt, replay=args.replay):
                pushed.append(dt)
            pusher.drain_watch_cmds(timeout=2.0)
        pusher.log(f"\n[DONE] pushed constellations data_types={pushed}")
        sys.exit(0 if len(pushed) == 3 else 4)
    finally:
        s.close()


if __name__ == '__main__':
    main()