import sys, os, struct, hmac, hashlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from analyze_capture import load, pb_decode
from xiaomi_auth import XiaomiAuth
from Crypto.Cipher import AES
from Crypto.Util import Counter
AUTHKEY="YOUR_AUTHKEY_HERE"
frames=load()
sessions={}
for r in frames: sessions.setdefault(r.get('session','?'),[]).append(r)
def get_nonces(fr):
    pn=wn=wh=None
    for r in fr:
        if r.get('type')!=3 or r.get('chan')!=1 or r.get('dtype')!=1: continue
        p=bytes.fromhex(r['payload']); body=p[2:]
        try: d={fn:v for fn,wt,v in pb_decode(body)}
        except: continue
        if d.get(2)!=26 or not isinstance(d.get(3),bytes): continue
        try: af={fn:v for fn,wt,v in pb_decode(d[3])}
        except: continue
        if 30 in af:
            av={fn:v for fn,wt,v in pb_decode(af[30])}; pn=av.get(1)
        elif 31 in af:
            dv={fn:v for fn,wt,v in pb_decode(af[31])}; wn=dv.get(1); wh=dv.get(2)
    return pn,wn,wh
def cmd_fields(pt):
    try: d={fn:v for fn,wt,v in pb_decode(pt)}
    except: return '?'
    t=d.get(1); s=d.get(2)
    return f'type={t} sub={s} fields={sorted(d.keys())}'
for sess,fr in sessions.items():
    fr.sort(key=lambda r:r['n'])
    pn,wn,wh=get_nonces(fr)
    if not(pn and wn and wh): continue
    auth=XiaomiAuth(AUTHKEY); auth.derive_keys(pn,wn)
    exp=hmac.new(auth.decryption_key,wn+pn,hashlib.sha256).digest()
    if not hmac.compare_digest(exp,wh): continue
    has_eph=any(r.get('chan')==2 and r.get('dtype')==1 for r in fr)
    if not has_eph: continue
    print("SESSION",sess)
    for r in fr:
        if r.get('type')!=3: continue
        p=bytes.fromhex(r['payload']); chan=p[0]; op=p[1]; body=p[2:]
        n=r['n']; dr=r['dir']; tag='PHONE' if dr==0 else 'WATCH'
        if chan==1 and op==2:
            key=auth.encryption_key if dr==0 else auth.decryption_key
            ctr=Counter.new(128,initial_value=int.from_bytes(key,'big'))
            pt=AES.new(key,AES.MODE_CTR,counter=ctr).decrypt(body)
            print(f'n={n:3d} {tag} {cmd_fields(pt)}')
        elif chan==2 and r.get('dtype')==1:
            print(f'n={n:3d} {tag} EPH-DATA len={len(body)} framing={body[:6].hex()}')
        elif chan==1 and op==1:
            print(f'n={n:3d} {tag} AUTH/plain {body[:12].hex()}')
