"""Announce-driven push using OFFICIAL fresh EPO (known-good) to validate the flow."""
import sys, time, os
from xiaomi_session import XiaomiSession
from push_eph import EphPusher, ANNOUNCE_TO_DATA
ADDR='AA:BB:CC:DD:EE:FF'; KEY='YOUR_AUTHKEY_HERE'
files={1:'epo_fresh_official/airoha_elpo1_offline.dat',
       3:'epo_fresh_official/airoha_elpo2_offline.dat',
       5:'epo_fresh_official/airoha_elpo3_offline.dat'}
data={dt:open(f,'rb').read() for dt,f in files.items()}
s=XiaomiSession(ADDR,KEY,5)
pushed=[]
try:
    if not s.connect(): print('[X] connect'); os._exit(1)
    if s.session_config() is None: print('[X] cfg'); os._exit(2)
    if not s.authenticate(): print('[X] auth'); os._exit(3)
    p=EphPusher(s)
    print('[LISTENING-OFFICIAL] click "星历同步" on watch now (120s)', flush=True)
    t_end=time.time()+120; it=0
    while time.time()<t_end:
        ct=p.wait_announce(timeout=5.0)
        if ct is None: continue
        it+=1
        dt=ANNOUNCE_TO_DATA.get(ct)
        if dt is None:
            print(f'[iter {it}] unknown announce {ct}', flush=True); continue
        label={1:'GPS_GLO',3:'BDS',5:'GAL'}[dt]
        print(f'[iter {it}] announce={ct} -> push OFFICIAL {label}', flush=True)
        ok=p.push_one(dt,epo=data[dt],label='off_'+label)
        if ok: pushed.append(label)
        time.sleep(0.3)
    print('PUSHED:',pushed, flush=True)
finally:
    try: s.close()
    except Exception: pass
os._exit(0)
