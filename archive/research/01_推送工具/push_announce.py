"""Announce-driven push: wait for watch type16 sub1 request, then push that constellation.
Mirrors the official Mi Fitness flow (watch requests -> phone sends), unlike force-prepare.
"""
import sys, time, datetime, os
from xiaomi_session import XiaomiSession
from push_eph import EphPusher, ANNOUNCE_TO_DATA

ADDR='AA:BB:CC:DD:EE:FF'; KEY='YOUR_AUTHKEY_HERE'
files={1:'epo_gr_fresh.dat',3:'epo_bds_fresh.dat',5:'epo_gal_fresh.dat'}
data={dt:open(f,'rb').read() for dt,f in files.items()}
s=XiaomiSession(ADDR,KEY,5)
pushed=[]
try:
    if not s.connect(): print('[X] connect'); os._exit(1)
    if s.session_config() is None: print('[X] cfg'); os._exit(2)
    if not s.authenticate(): print('[X] auth'); os._exit(3)
    p=EphPusher(s)
    print('[LISTENING] click "星历同步" on the watch now... (90s window)', flush=True)
    t_end=time.time()+90
    it=0
    while time.time()<t_end:
        ct=p.wait_announce(timeout=5.0)
        if ct is None:
            continue   # keep listening for watch-initiated sync
        it+=1
        dt=ANNOUNCE_TO_DATA.get(ct)
        if dt is None:
            print(f'[iter {it}] unknown announce type {ct}', flush=True); continue
        label={1:'GPS_GLO',3:'BDS',5:'GAL'}[dt]
        print(f'[iter {it}] watch requests announce={ct} -> push {label}', flush=True)
        ok=p.push_one(dt,epo=data[dt],label='ann_'+label)
        if ok: pushed.append(label)
        time.sleep(0.3)
    print('PUSHED:',pushed, flush=True)
finally:
    try: s.close()
    except Exception: pass
os._exit(0)
