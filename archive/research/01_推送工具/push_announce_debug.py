"""Debug announce responder: push GPS on watch announce, then log EVERY watch command
fully decoded for 40s, to see why watch doesn't advance to BDS / what completion needs."""
import sys, time, os, queue
from xiaomi_session import XiaomiSession
from push_eph import EphPusher, ANNOUNCE_TO_DATA
from analyze_capture import pb_decode, pb_show

ADDR='AA:BB:CC:DD:EE:FF'; KEY='YOUR_AUTHKEY_HERE'
data=open('epo_fresh_official/airoha_elpo1_offline.dat','rb').read()  # official GPS
s=XiaomiSession(ADDR,KEY,5)
def watch_dump(p, secs, tag):
    end=time.time()+secs
    while time.time()<end:
        try: item=p.s._inbox.get(timeout=max(0.05,end-time.time()))
        except queue.Empty: break
        ch,op,d,seq=item
        if ch==1 and op==2:
            pt=p.s.auth.decrypt_v2(d)
            try:
                cmd={fn:v for fn,wt,v in pb_decode(pt)}
                print(f'[{tag}] WATCH cmd seq={seq} type={cmd.get(1)} sub={cmd.get(2)}',flush=True)
                pb_show(pt,2)
            except Exception as e:
                print(f'[{tag}] WATCH seq={seq} raw={pt.hex()} ({e})',flush=True)
        else:
            print(f'[{tag}] WATCH ch={ch} op={op} seq={seq} len={len(d)} {d[:24].hex()}',flush=True)
try:
    if not s.connect(): print('[X] connect'); os._exit(1)
    if s.session_config() is None: print('[X] cfg'); os._exit(2)
    if not s.authenticate(): print('[X] auth'); os._exit(3)
    p=EphPusher(s)
    print('[LISTENING] click 星历同步 on watch... (120s)',flush=True)
    t_end=time.time()+120
    pushed=0
    while time.time()<t_end:
        ct=p.wait_announce(timeout=5.0)
        if ct is None: continue
        print(f'\n===== ANNOUNCE type={ct} =====',flush=True)
        dt=ANNOUNCE_TO_DATA.get(ct,1)
        # watch said something right before announce? dump pending
        ok=p.push_one(dt,epo=data,label='dbg_GPS')
        print(f'===== pushed={ok}, now watching watch responses 40s =====',flush=True)
        watch_dump(p,40,'postGPS')
        pushed+=1
        if pushed>=1: 
            print('===== done one cycle, exiting =====',flush=True); break
finally:
    try: s.close()
    except Exception: pass
os._exit(0)
