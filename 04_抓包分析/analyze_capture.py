#!/usr/bin/env python3
"""
analyze_capture.py — 用 authkey 解密抓包，验证 key 正确性 + 还原星历命令结构。

思路: frames.jsonl 里认证握手(n=2-9)的 phone/watch nonce 是明文。
用 authkey + 这两个 nonce 派生密钥，若 watch hmac 校验通过 => key 正确。
然后解密所有加密业务帧(chan=1/2 dtype=2)，还原星历 prepare/confirm 命令。
"""
import json, sys, struct, hmac, hashlib
from xiaomi_auth import XiaomiAuth

AUTHKEY = "YOUR_AUTHKEY_HERE"
FRAMES = r"C:\Users\<USER>\Desktop\cl\frames.jsonl"

def load():
    return [json.loads(l) for l in open(FRAMES, encoding="utf-8")]

# ---- minimal protobuf wire decoder ----
def pb_decode(data):
    """Yield (field_number, wire_type, value_bytes_or_int)."""
    i = 0; out = []
    while i < len(data):
        # read varint tag
        tag = 0; shift = 0
        while True:
            b = data[i]; i += 1
            tag |= (b & 0x7f) << shift; shift += 7
            if not (b & 0x80): break
        fn, wt = tag >> 3, tag & 7
        if wt == 0:
            v = 0; shift = 0
            while True:
                b = data[i]; i += 1
                v |= (b & 0x7f) << shift; shift += 7
                if not (b & 0x80): break
            out.append((fn, wt, v))
        elif wt == 2:
            ln = 0; shift = 0
            while True:
                b = data[i]; i += 1
                ln |= (b & 0x7f) << shift; shift += 7
                if not (b & 0x80): break
            out.append((fn, wt, data[i:i+ln])); i += ln
        elif wt == 5:
            out.append((fn, wt, data[i:i+4])); i += 4
        elif wt == 1:
            out.append((fn, wt, data[i:i+8])); i += 8
        else:
            raise ValueError(f"bad wire type {wt} at {i}")
    return out

def pb_show(data, indent=0):
    try:
        fields = pb_decode(data)
    except Exception as e:
        print("  "*indent + f"<raw {len(data)}B: {data.hex()}>")
        return
    for fn, wt, v in fields:
        if wt == 2:
            # try nested
            printable = all(32 <= c < 127 for c in v) and len(v) > 0
            if printable:
                print("  "*indent + f"f{fn} str: {v.decode()!r}")
            else:
                print("  "*indent + f"f{fn} bytes({len(v)}): {v.hex()}")
        else:
            print("  "*indent + f"f{fn} varint/fixed: {v if wt==0 else v.hex()}")

def main():
    rows = load()
    # group by session
    sessions = {}
    for r in rows:
        sessions.setdefault(r.get("session","?"), []).append(r)
    print(f"total frames={len(rows)}, sessions={len(sessions)}")

    auth = XiaomiAuth(AUTHKEY)
    matched = []
    for sess, frames in sessions.items():
        frames.sort(key=lambda r: r["n"])
        # find auth handshake: type=3 chan=1 dt=1, subtype 26 (nonce)
        phone_nonce = watch_nonce = watch_hmac = None
        for r in frames:
            if r["type"] != 3 or r["chan"] != 1 or r["dtype"] != 1:
                continue
            p = bytes.fromhex(r["payload"])
            body = p[2:]  # strip chan,dtype
            try:
                fields = pb_decode(body)
            except Exception:
                continue
            d = {fn: v for fn, wt, v in fields}
            subtype = d.get(2)
            authmsg = d.get(3)
            if not isinstance(authmsg, bytes): continue
            try:
                af = {fn: v for fn, wt, v in pb_decode(authmsg)}
            except Exception:
                continue
            if subtype == 26 and 30 in af:  # AppVerify
                av = {fn: v for fn, wt, v in pb_decode(af[30])}
                phone_nonce = av.get(1)
            elif subtype == 26 and 31 in af:  # DeviceVerify
                dv = {fn: v for fn, wt, v in pb_decode(af[31])}
                watch_nonce = dv.get(1); watch_hmac = dv.get(2)
        if phone_nonce and watch_nonce and watch_hmac:
            auth.derive_keys(phone_nonce, watch_nonce)
            expect = hmac.new(auth.decryption_key, watch_nonce + phone_nonce, hashlib.sha256).digest()
            ok = hmac.compare_digest(expect, watch_hmac)
            print(f"\n[session {sess}] phone_nonce={phone_nonce.hex()} watch_nonce={watch_nonce.hex()}")
            print(f"  watch_hmac match: {ok}")
            if ok:
                matched.append((sess, frames, phone_nonce, watch_nonce))

    if not matched:
        print("\n[X] 没有任何 session 的 watch hmac 校验通过 => authkey 与抓包不匹配")
        print("    (可能抓包用的是旧 key, 或 key 抄错)")
        return

    # decrypt business frames of matched session(s)
    for sess, frames, pn, wn in matched:
        auth.derive_keys(pn, wn)
        print(f"\n=== 解密 session {sess} 的加密业务帧 (chan=1/2 dt=2) ===")
        for r in frames:
            if r["type"] != 3 or r["dtype"] != 2: continue
            p = bytes.fromhex(r["payload"])
            chan = p[0]; body = p[2:]
            # body: [2B counter][ciphertext]  (try CCM with counter)
            if len(body) < 3: continue
            ctr_le = struct.unpack('<H', body[:2])[0]
            ct = body[2:]
            print(f"\n n={r['n']} dir={r['dir']} ch={chan} len={r['len']} ctr=0x{ctr_le:04x} ct={len(ct)}B")
            # try AES-CCM decrypt with counter (mac_len=4)
            for ctr in (ctr_le, 0):
                try:
                    nonce = auth.decryption_nonce + b'\x00\x00\x00\x00' + struct.pack('<I', ctr)
                    from Crypto.Cipher import AES
                    c = AES.new(auth.decryption_key, AES.MODE_CCM, nonce=nonce, mac_len=4)
                    pt = c.decrypt_and_verify(ct[:-4], ct[-4:])
                    print(f"  [CCM ctr={ctr} OK] plaintext {len(pt)}B:")
                    pb_show(pt, indent=2)
                    break
                except Exception:
                    continue
            else:
                print(f"  [CCM failed] raw ct: {ct[:40].hex()}")

if __name__ == "__main__":
    main()
