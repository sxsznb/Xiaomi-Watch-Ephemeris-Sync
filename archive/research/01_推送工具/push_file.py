"""Push a single EPO file (type1 GPS+GLO) to the watch. Usage: python push_file.py <file> [type]"""
import sys, time
from xiaomi_session import XiaomiSession
from push_eph import EphPusher
f=sys.argv[1]; dt=int(sys.argv[2]) if len(sys.argv)>2 else 1
data=open(f,'rb').read()
s=XiaomiSession('AA:BB:CC:DD:EE:FF','YOUR_AUTHKEY_HERE',5)
try:
    s.connect(); s.session_config(); s.authenticate()
    p=EphPusher(s)
    ok=p.push_one(dt, epo=data, label=f)
    print('RESULT', 'ACCEPTED' if ok else 'REJECTED', f, len(data))
finally:
    try: s.close()
    except Exception: pass
import os; os._exit(0)
