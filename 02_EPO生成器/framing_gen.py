#!/usr/bin/env python3
"""framing_gen.py - chan2 framing 生成器 (正确版, 对抓包 33/33 逐字节匹配).

真实协议 (Claude Opus + Gemini 破解, verify_crc32.py 验证):
  payload = data_type(BE16,2B) + md5(16B) + size(LE32,4B) + epo(size B)
  crc32   = zlib.crc32(payload) 小端 LE32 (4B)
  stream  = payload + crc32
  分片: stream 按 (chunk_size-4)=16380 字节切片, 每片前加 4 字节头:
        struct.pack('<HH', total_chunks, chunk_idx_1based)
  => GPS(dt1) 头 03 00 01 00 (total=3,idx=1); BDS/GAL(dt3/5) 头 02 00 01 00.
  手表收完算 CRC32, 不通过就静默丢弃文件 -> 不 commit, 不推进下一星座.
"""
import struct, hashlib, zlib

CHUNK_SIZE = 16384

def gen_bodies(epo, data_type, chunk_size=CHUNK_SIZE, **_kw):
    """epo: 裸 EPO 字节 (不含 md5/size 头). 返回 chan2 body 列表 (含4字节头)."""
    md5 = hashlib.md5(epo).digest()
    payload = struct.pack('>H', data_type) + md5 + struct.pack('<I', len(epo)) + epo
    crc = struct.pack('<I', zlib.crc32(payload) & 0xffffffff)
    stream = payload + crc
    max_data = chunk_size - 4
    slices = [stream[i:i + max_data] for i in range(0, len(stream), max_data)]
    total = len(slices)
    return [struct.pack('<HH', total, idx + 1) + sl for idx, sl in enumerate(slices)]

def reconstruct(bodies):
    """手表侧重建 stream (验证用): 去掉每块4字节头, 拼接."""
    return b''.join(b[4:] for b in bodies)

def parse_stream(stream):
    dt = struct.unpack('>H', stream[:2])[0]
    md5 = stream[2:18]; size = struct.unpack('<I', stream[18:22])[0]
    epo = stream[22:22+size]; crc = stream[22+size:22+size+4]
    calc = struct.pack('<I', zlib.crc32(stream[:22+size]) & 0xffffffff)
    return dt, md5, size, epo, crc == calc

if __name__ == '__main__':
    import sys, os
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from push_eph import bodies_from_capture_by_md5, EPO_DIR, CONSTELLATIONS
    for dt in (1,3,5):
        fname, sub, _ = CONSTELLATIONS[dt]
        epo = open(os.path.join(EPO_DIR, fname), 'rb').read()
        md5 = hashlib.md5(epo).digest()
        cap = bodies_from_capture_by_md5(md5.hex())
        gen = gen_bodies(epo, dt)
        exact = (gen == cap)
        print(f"type{dt}: gen_chunks={len(gen)} lens={[len(b) for b in gen]} ==capture:{exact}")
