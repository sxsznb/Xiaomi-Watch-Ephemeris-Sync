"""On first watch announce, push ALL 3 constellations (official fresh) sequentially."""
import sys, time, os
from xiaomi_session import XiaomiSession
from push_eph import EphPusher
ADDR='AA:BB:CC:DD:EE:FF'; KEY='YOUR_AUTHKEY_HERE'
files={1:'epo_fresh_official/airoha_elpo1_offline.dat',
       3:'epo_fresh_official/airoha_elpo2_offline.dat',
       5:'epo_fresh_official/airoha_elpo3_offline.dat'}
data={dt:open(f,'rb').read() for dt,f in files.items()}
s=XiaomiSession(ADDR,KEY,5)
try:
    if not s.connect(): print('[X] connect'); os._exit(1)
    if s.session_config() is None: print('[X] cfg'); os._exit(2)
    if not s.authenticate(): print('[X] auth'); os._exit(3)
    p=EphPusher(s)
    print('[WAIT-FIRST-ANNOUNCE] click 星历同步 on watch (90s)', flush=True)
    ct=p.wait_announce(timeout=90.0)
    print(f'first announce={ct}', flush=True)
    if ct is not None:
        for dt,label in [(1,'GPS_GLO'),(3,'BDS'),(5,'GAL')]:
            print(f'--- push {label} ---', flush=True)
            p.push_one(dt,epo=data[dt],label='off_'+label)
            time.sleep(0.5)
        print('ALL 3 PUSHED', flush=True)
        p.drain_watch_cmds(timeout=8.0)
finally:
    try: s.close()
    except Exception: pass
os._exit(0)
