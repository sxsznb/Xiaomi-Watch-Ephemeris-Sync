import sys, os, hmac, hashlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from analyze_capture import load, pb_decode, pb_show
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
fr=sessions['h50.d10.s1']; fr.sort(key=lambda r:r['n'])
pn,wn,wh=get_nonces(fr)
auth=XiaomiAuth(AUTHKEY); auth.derive_keys(pn,wn)
def dec(body,key):
    ctr=Counter.new(128,initial_value=int.from_bytes(key,'big'))
    return AES.new(key,AES.MODE_CTR,counter=ctr).decrypt(body)
targets=[int(x) for x in sys.argv[1:]] or [95,121,124,106,105]
for r in fr:
    if r['n'] not in targets or r.get('type')!=3: continue
    p=bytes.fromhex(r['payload']); chan=p[0]; op=p[1]; body=p[2:]
    if chan==1 and op==2:
        key=auth.encryption_key if r['dir']==0 else auth.decryption_key
        pt=dec(body,key)
        print(f"\n===== n={r['n']} dir={'PHONE' if r['dir']==0 else 'WATCH'} =====")
        pb_show(pt,0)