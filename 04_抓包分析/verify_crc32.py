"""Verify Claude/Gemini CRC32 framing model against frames.jsonl capture."""
import sys, os, struct, zlib, hashlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from analyze_capture import load
frames=load()
# group chan2 dtype1 dir0 (phone->watch) ephemeris bodies by session, in order
sessions={}
for r in frames:
    if r.get('chan')==2 and r.get('dtype')==1 and r.get('dir')==0 and r.get('type')==3:
        sessions.setdefault(r.get('session','?'),[]).append(r)
for sess,fr in sessions.items():
    fr.sort(key=lambda r:r['n'])
    # split into transfers by header idx reset (idx==1 starts new transfer)
    transfers=[]; cur=[]
    for r in fr:
        body=bytes.fromhex(r['payload'])[2:]  # strip chan/op
        hdr=body[:4]; total,idx=struct.unpack('<HH',hdr)
        if idx==1 and cur: transfers.append(cur); cur=[]
        cur.append((total,idx,body[4:]))
    if cur: transfers.append(cur)
    print(f'SESSION {sess}: {len(transfers)} transfers')
    for ti,tr in enumerate(transfers):
        total=tr[0][0]
        stream=b''.join(d for _,_,d in tr)
        dt=struct.unpack('>H',stream[:2])[0]
        md5=stream[2:18]; size=struct.unpack('<I',stream[18:22])[0]
        epo=stream[22:22+size]; crc=stream[22+size:22+size+4]
        payload=stream[:22+size]
        calc=struct.pack('<I',zlib.crc32(payload)&0xffffffff)
        md5ok=hashlib.md5(epo).digest()==md5
        print(f'  transfer{ti}: dt={dt} chunks={len(tr)}/{total} size={size} epo={len(epo)} '
              f'crc={crc.hex()} calc={calc.hex()} CRC_OK={crc==calc} MD5_OK={md5ok} '
              f'chunk_lens={[len(d)+4 for _,_,d in tr]}')
