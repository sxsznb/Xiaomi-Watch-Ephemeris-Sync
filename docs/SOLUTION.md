# 🎉 破案：星历推送不 commit 的根因 = 漏了末尾 4 字节 CRC32

**2026-11-29，Claude Opus + Gemini 协作破解，真表 100% 验证通过。**

## 症状
- 推送脚本 `prepare` 回 `errno=0`（ACCEPTED），但手表「星历有效期」一直不变 / 显示「已过期」。
- 走 announce 驱动（手表点「星历同步」）会跳出进度条，但到某处弹「星历更新失败，请保持蓝牙连接，确认网络正常后重试」。
- 手表只重复公告 GPS（type16 sub1），不推进到 BDS/GAL。
- **用官方新鲜 EPO 走 announce 流程同样失败** → 问题不在 EPO 内容，在传输封装。

## 根因
`framing_gen.py` 旧版把 chan2 数据流**末尾的 4 字节标准 CRC32** 当成「私有 padding」，推送时用 `pad=b''` 扔掉了。

手表收完所有分片后计算 CRC32，不通过就**静默丢弃整个文件**：既不 commit 成活跃星历，也不推进到下一星座，只会重复公告 GPS 重试，超时后弹通用的「更新失败…确认网络正常」。

`prepare`（type22 sub0）的 `errno=0` 是在发 chan2 数据**之前**回的，所以脚本误以为推送成功。

## 真实 chan2 二进制格式（对 frames.jsonl 33/33 次传输逐字节 100% 匹配）
```
payload = data_type(BE16, 2B) + md5(16B) + size(LE32, 4B) + epo(size B)
crc32   = zlib.crc32(payload) 的小端 4 字节 (LE32)
stream  = payload + crc32
```
分片：把 stream 按 `chunk_size - 4`（=16380）字节切片，每片前加 4 字节头：
```
struct.pack('<HH', total_chunks, chunk_idx_1based)
```
- GPS (dt=1)：头 `03 00 01 00`（total=3, idx=1），3 片 [16384, 16384, 15654]，crc=`ddb377ad`
- BDS (dt=3)：头 `02 00 01 00`，2 片 [16384, 7914]，crc=`5253da61`
- GAL (dt=5)：头 `02 00 01 00`，2 片 [16384, 7914]，crc=`507424c2`

**旧「6 字节 framing + bridge」模型是错的**：真头是 4 字节 `[total, idx]`，所谓 bridge 其实是 `data_type` BE16 前缀 + 数据流本身，末尾 4 字节就是 CRC32。

## 修复（已应用到本包）
`archive/research/02_EPO生成器/framing_gen.py` 的 `gen_bodies` 重写为：
```python
import hashlib, struct, zlib
def gen_bodies(epo: bytes, data_type: int, chunk_size: int = 16384):
    md5 = hashlib.md5(epo).digest()
    payload = struct.pack('>H', data_type) + md5 + struct.pack('<I', len(epo)) + epo
    crc = struct.pack('<I', zlib.crc32(payload) & 0xffffffff)
    stream = payload + crc
    max_data = chunk_size - 4
    slices = [stream[i:i + max_data] for i in range(0, len(stream), max_data)]
    total = len(slices)
    return [struct.pack('<HH', total, idx + 1) + sl for idx, sl in enumerate(slices)]
```
`archive/research/01_推送工具/push_eph.py` 调用改为 `gen_bodies(epo, data_type, chunk_size=chunk_size)`。

## 验证
- `archive/research/04_抓包分析/verify_crc32.py`：对 frames.jsonl 33 次传输 CRC_OK=True / MD5_OK=True。
- `framing_gen.py` 自检：type1/3/5 生成 == 抓包逐字节 True。
- **真表**：announce 驱动 + CRC32，官方新鲜 EPO → GPS→BDS→GAL 全 commit，手表「星历更新完成，有效期 2 天 23 小时，下次同步明天 15:32」。
- **真表**：自己 brdc2epo 生成的 EPO + CRC32 → 同样 **100% 有效**。brdc2epo 完全自主端到端打通。

## 正确推送流程
必须 **announce 驱动**：手表点「星历同步」→ watch type16 sub1 公告 → phone prepare + data(带CRC32) + type16 sub2 → watch 公告下一星座。**三星座全 commit 才成功**（固件看 `elpo_G&R.arh`/`elpo_BD.arh`/`elpo_GAL.arh` 三文件 mtime，超时弹失败）。force-prepare 跳过公告不行。
- type16 sub3 = 手表要参考时间+经纬度，phone 回 sub2（不是 commit 命令）。
- type8 sub1/sub3 = 无关的健康数据同步，不用补。

## 一键工具
`archive/research/02_EPO生成器/brdc2epo_push.py --brdc <file.rnx>`：生成 GPS/BDS/GAL + announce 推送。
`--gen-only` 只生成；`--use-files` 推现有 epo_*_fresh.dat。

## 教训
1. 「ACCEPTED (errno=0)」≠ commit。prepare ack 在数据之前，要看手表是否推进到下一星座。
2. 传输封装里的校验字节（CRC32）别当 padding 扔。
3. 样本猜缩放到极限就停，外部模型的领域知识能一举破局，别死磕。
