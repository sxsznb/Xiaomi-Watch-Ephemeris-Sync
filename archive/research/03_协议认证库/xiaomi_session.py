#!/usr/bin/env python3
"""
xiaomi_session.py - Live Xiaomi Watch V2 session: RFCOMM -> SessionConfig -> Auth handshake.

Usage:
  python xiaomi_session.py AA:BB:CC:DD:EE:FF --authkey YOUR_AUTHKEY_HERE
"""
import sys, os, time, struct, hmac, hashlib, argparse, threading, queue
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rfcomm_client import RFCOMMClient
from xiaomi_auth import XiaomiAuth
from xiaomi_spp import (V2Frame, V2PacketType, V2SessionOpCode,
    make_session_config, make_v2_data_frame, make_v2_ack,
    parse_session_config, parse_v2_data_frame, FrameParser)
from analyze_capture import pb_decode

# ---------- minimal protobuf encoder ----------
def _varint(n):
    out=bytearray()
    while True:
        b=n&0x7f; n>>=7
        out.append(b|(0x80 if n else 0))
        if not n: return bytes(out)
def pb_varint(field,val): return _varint((field<<3)|0)+_varint(val)
def pb_bytes(field,data): return _varint((field<<3)|2)+_varint(len(data))+data
def pb_float(field,f): return _varint((field<<3)|5)+struct.pack('<f',f)

def build_nonce_cmd(phone_nonce, device_id=None):
    av=pb_bytes(1,phone_nonce)
    if device_id: av+=pb_bytes(2,device_id.encode())
    acct=pb_bytes(30,av)
    return pb_varint(1,1)+pb_varint(2,26)+pb_bytes(3,acct)

def build_confirm_cmd(auth, phone_nonce, watch_nonce,
                      phone_name='2602BRT18C', api=36.0, unk3=28778238, region='CN'):
    companion=(pb_varint(1,0)+pb_float(2,api)+pb_bytes(3,phone_name.encode())
               +pb_varint(4,unk3)+pb_bytes(5,region.encode()))
    enc_dev=auth.encrypt_v1(companion,counter=0)
    enc_nonces=hmac.new(auth.encryption_key,phone_nonce+watch_nonce,hashlib.sha256).digest()
    ac=pb_bytes(1,enc_nonces)+pb_bytes(2,enc_dev)
    acct=pb_bytes(32,ac)
    return pb_varint(1,1)+pb_varint(2,27)+pb_bytes(3,acct)

def decode_account(data):
    """data = protobuf Command body. Return dict of Account subfields."""
    cmd={fn:(wt,v) for fn,wt,v in pb_decode(data)}
    acct=cmd.get(3)
    if not acct or acct[0]!=2: return None,cmd
    af={fn:(wt,v) for fn,wt,v in pb_decode(acct[1])}
    return af,cmd

class XiaomiSession:
    def __init__(self, address, authkey, channel=5, verbose=True):
        self.address=address; self.channel=channel; self.verbose=verbose
        self.auth=XiaomiAuth(authkey)
        self.client=RFCOMMClient(address,channel)
        self.parser=FrameParser(); self.parser.set_version(2)
        self._seq=0
        self._inbox=queue.Queue()   # received DATA frames (ch,op,data,seq)
        self._cfg=queue.Queue()
        self._acks=queue.Queue()
        self._lock=threading.Lock()

    def log(self,*a):
        if self.verbose: print(*a,flush=True)

    def connect(self):
        if not self.client.connect():
            self.log("[X] RFCOMM connect failed"); return False
        self.log(f"[OK] connected tx={self.client.tx_credits} rx={self.client.rx_credits}")
        self.client.start_recv_loop(self._on_data)
        return True

    def _on_data(self,data):
        self.log(f"  [raw recv {len(data)}B] {data.hex()}")
        self.parser.feed(data)
        for f in self.parser.try_extract():
            if f is None: continue
            self.log(f"  [frame] type={f.packet_type} seq={f.seq_num} plen={len(f.payload)}")
            if f.packet_type==V2PacketType.ACK:
                self._acks.put(f.seq_num)
            elif f.packet_type==V2PacketType.SESSION_CONFIG:
                self._cfg.put(f)
            elif f.packet_type==V2PacketType.DATA:
                parsed=parse_v2_data_frame(f.payload)
                if parsed:
                    ch,op,d=parsed
                    self._inbox.put((ch,op,d,f.seq_num))
                    # ACK the watch's data frame
                    self.client.send(make_v2_ack(f.seq_num).encode())

    def _next_seq(self):
        with self._lock:
            s=self._seq; self._seq=(self._seq+1)&0xFF; return s

    def send_data(self,ch,op,data):
        seq=self._next_seq()
        frame=make_v2_data_frame(ch,op,data,seq_num=seq)
        wire=frame.encode()
        self.log(f"  -> DATA ch={ch} op={op} seq={seq} len={len(data)}")
        return self.client.send(wire)

    def session_config(self,timeout=10.0):
        f=make_session_config(V2SessionOpCode.START_REQUEST)
        f.seq_num=0  # SessionConfig does NOT consume a DATA seq; DATA starts at 0
        self.log(f"  -> SessionConfig START_REQUEST seq={f.seq_num}")
        self.client.send(f.encode())
        try:
            resp=self._cfg.get(timeout=timeout)
            cfg=parse_session_config(resp.payload)
            self.log(f"[OK] SessionConfig response: {cfg}")
            return cfg
        except queue.Empty:
            self.log("[X] SessionConfig timeout"); return None

    def wait_data(self,ch=None,timeout=10.0):
        end=time.time()+timeout
        while time.time()<end:
            try:
                item=self._inbox.get(timeout=max(0.05,end-time.time()))
            except queue.Empty:
                break
            c,op,d,seq=item
            if ch is None or c==ch:
                return (c,op,d,seq)
            else:
                self.log(f"  (skip DATA ch={c} op={op})")
        return None

    def authenticate(self,device_id=None):
        phone_nonce=os.urandom(16)
        self.log(f"[AUTH] phone_nonce={phone_nonce.hex()}")
        # 1. CMD_NONCE
        self.send_data(1,1,build_nonce_cmd(phone_nonce,device_id))
        # 2. wait DeviceVerify
        item=self.wait_data(ch=1,timeout=20.0)
        if not item:
            self.log("[X] no DeviceVerify response"); return False
        c,op,d,seq=item
        af,cmd=decode_account(d)
        self.log(f"  <- DATA ch={c} op={op} len={len(d)} account_fields={list(af.keys()) if af else None}")
        if not af or 31 not in af:
            # maybe watch replied with status (f8) instead -> deviceId required?
            self.log(f"[X] no DeviceVerify(31). raw={d.hex()}")
            return False
        dv={fn:v for fn,wt,v in pb_decode(af[31][1])}
        watch_nonce=dv.get(1); watch_hmac=dv.get(2)
        self.log(f"[AUTH] watch_nonce={watch_nonce.hex()}")
        # 3. derive + verify
        self.auth.derive_keys(phone_nonce,watch_nonce)
        exp=hmac.new(self.auth.decryption_key,watch_nonce+phone_nonce,hashlib.sha256).digest()
        if not hmac.compare_digest(exp,watch_hmac):
            self.log("[X] watch hmac MISMATCH (authkey wrong?)"); return False
        self.log("[OK] watch hmac verified -> authkey correct, keys derived")
        # 4. CMD_AUTH
        self.send_data(1,1,build_confirm_cmd(self.auth,phone_nonce,watch_nonce))
        # 5. wait DeviceConfirm
        item=self.wait_data(ch=1,timeout=10.0)
        if not item:
            self.log("[X] no DeviceConfirm response"); return False
        c,op,d,seq=item
        af,cmd=decode_account(d)
        self.log(f"  <- DATA ch={c} op={op} account_fields={list(af.keys()) if af else None}")
        if af and 33 in af:
            dc={fn:v for fn,wt,v in pb_decode(af[33][1])}
            ok=dc.get(1)
            self.log(f"[AUTH] DeviceConfirm: {dc}")
            if ok==1:
                self.log("[SUCCESS] AUTH HANDSHAKE COMPLETE - watch accepted us!")
                return True
            else:
                self.log(f"[X] DeviceConfirm status={ok} (rejected)"); return False
        self.log(f"[X] no DeviceConfirm(33). raw={d.hex()}")
        return False

    def stop_session(self):
        try:
            f=make_session_config(V2SessionOpCode.STOP_REQUEST)
            f.seq_num=0
            self.client.send(f.encode())
            time.sleep(0.3)
        except Exception:
            pass

    def close(self):
        try:
            self.stop_session()
            self.client.disconnect()
        except Exception: pass

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('address')
    ap.add_argument('--authkey',default='YOUR_AUTHKEY_HERE')
    ap.add_argument('--channel',type=int,default=5)
    ap.add_argument('--device-id',default=None)
    args=ap.parse_args()
    s=XiaomiSession(args.address,args.authkey,args.channel)
    try:
        if not s.connect(): sys.exit(1)
        cfg=s.session_config()
        if cfg is None: sys.exit(2)
        ok=s.authenticate(device_id=args.device_id)
        sys.exit(0 if ok else 3)
    finally:
        s.close()

if __name__=='__main__':
    main()