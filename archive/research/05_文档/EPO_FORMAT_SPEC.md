# Airoha AG3335 EPO 格式完整规格 + brdc2epo 工具

> 2026-11-29 破解完成。**brdc2epo 已端到端打通：公开广播星历 → EPO → 真表 ACCEPTED，完全甩开小米。**
> 关键突破来自 Gemini 提示的 XOR 掩码（赫尔辛基大学 "Partial Decryption of the GPS Extended Prediction Orbit File"）。

## 1. 文件结构
- **GPS+GLO (EPO_GR_3_1.DAT)**: 48384 B，无文件头。12 历元 × 56 槽 × 72 B。槽 0-31 = GPS PRN 1-32；槽 32-55 = GLO PRN 65-88。
- **GAL (EPO_GAL_3.DAT) / BDS (EPO_BDS_3.DAT)**: 24264 B。每历元 72 B 头 + 28 星 × 72 B。头 W0 = `fe000000`(GAL) / `ff000003`(BDS)。GAL SVID 102-136，BDS 207-242。
- 每历元 6 小时，12 历元 = 72 h（3 天）预报。
- 空闲/非运行卫星槽填固定模式 `0x070e61c6`（注意与掩码 `0x070e31c6` 略不同）。

## 2. 72 字节记录 = 18 个小端 u32 字 W[0..17]
- **W[0] = (SVID << 24) | GPS_Hour**。GPS_Hour = 自 1980-01-06 00:00 UTC 起的小时数（低 24 位）。
- **W[2..13] ^= 0x070E31C6**（固定 XOR 掩码，小端字节 C6 31 0E 07）。**W[14] 不做掩码。**
- **W[17] = W[0] ^ W[1] ^ ... ^ W[16]**（32 位异或校验，非 CRC）。
- W[15] = 0x2000001c（状态），W[16] = 0x00040015（health）。

## 3. 主元素字段（解掩码后，跨 30 活跃星拟合 R²≈1 验证）
| 字段 | 字 | 类型/缩放 | 备注 |
|---|---|---|---|
| M0 平近点角 | W[9] | s32 × π × 2^-31 | 每历元传播 |
| e 偏心率 | W[10] | u32 × 2^-33 | |
| sqrtA | W[11] | u32 × 2^-19 | m^½ |
| Omega0 升交点赤经 | W[12] | s32 × π × 2^-31 | |
| i0 倾角 | W[13] | s32 × π × 2^-31 | |
| omega 近地点幅角 | W[14] | s32 × π × 2^-31 | **不掩码** |
| toc/16 | W[2] hi16 | u16 × 16 | = toe |
| toe/16 | W[5] hi16 | u16 × 16 | |

掩码最高 5 位全 0（占满量程 ~2.7%），故满量程角 M0/Omega0 不解掩码也只偏几度（线性相关仍高）；但 sqrtA 高位恒 0xA10Dxxxx、e 很小，异或后有效位翻转 → 不解掩码跨星拟合 R² 归零。**这是之前"证伪"的真相。**

## 4. 修正项（W[1], W[2]lo, W[3], W[4], W[5]lo, W[6], W[7], W[8]）
Crs/Crc/Cuc/Cus/Cic/Cis/deltaN/OmegaDot/IDOT/af0/af1/af2/TGD/IODE/IODC 等。
**已精确定位（解掩码后，官方 EPO PRN1 对广播逐位验证）**：
- **af1 = W[2] low12（bit64, s12 ×2^-43）**：PRN1 = -73 → -8.299139e-12，精确等于广播。W[2]=[toc/16:16][?:4][af1:12]。
- **OmegaDot = W[8] low24（bit256, s24 ×π×2^-43）**：字段位置确认（官方值 -18727 是预报值，≠广播 -22864，但量纲/位置对）。
- brdc2epo.py 已把 af1/OmegaDot 改为从广播取新鲜值编码（真表复测 ACCEPTED）。
**未定位**：af0（钟差偏置，快变，最影响 TTFF）任何缩放 2^-28..2^-36 都搜不到 → 预报值/差值存储，仍用模板。谐波 Crs/Crc/Cuc/Cus/Cic/Cis/deltaN/IDOT 跨星拟合被预报污染，暂用模板（小量慢变，对冷启动搜星影响小）。
**brdc2epo 策略**：主元素 + af1 + OmegaDot 从广播取新鲜值；af0/谐波从官方 EPO 模板按 PRN 抄。真表验证 ACCEPTED。
ICD 缩放参考：Crs/Crc s16×2^-5，Cuc/Cus/Cic/Cis s16×2^-29，deltaN×π×2^-43，OmegaDot×π×2^-51，IDOT×π×2^-45，af0×2^-33，af1×2^-43。

## 5. 工具链（工作区）
- **brdc2epo.py** — 广播 RINEX → EPO。`generate(brdc, template, start_dt, out)`。主元素编码 + 掩码 + XOR + 每历元选最近广播记录传播 M0。
- **brdc2epo_push.py** — 一键生成 + 推送。`python brdc2epo_push.py --brdc <file.rnx> [--start ISO] [--gen-only]`。
- **rinex_nav.py** — RINEX3 NAV 解析（GPS/GAL/BDS 8 行，GLO 4 行）。
- **push_eph.py** — 手表推送（认证 + prepare + 分块 + GNSS set）。`EphPusher.push_one(type, epo=bytes)`。
- **framing_gen.py** — 通用分块 framing（任意 EPO）。
- **epo_phone_push.py** — 手机 Mi Fitness 缓存 → 手表（备选路径）。

## 6. 推送协议（详见 EPH_PUSH_PROTOCOL.md / Gemini/SOLUTION.md）
RFCOMM ch5 → SessionConfig → 认证握手（authkey=YOUR_AUTHKEY_HERE）→ **announce 驱动**：手表点「星历同步」→ watch type16 sub1 公告星座 → phone DataUpload type22 prepare（md5+size）→ ack errno0 chunkSize16384 → chan2 明文分块 → type16 sub2（时间+经纬度）→ watch 公告下一星座。**三星座（GPS/BDS/GAL）全 commit 手表才显示有效**。

**chan2 分块格式（🔑 根因修复，对抓包 33/33 逐字节匹配）**：
```
payload = data_type(BE16,2B) + md5(16B) + size(LE32,4B) + epo
crc32   = zlib.crc32(payload) LE32(4B)
stream  = payload + crc32
```
按 (chunk_size-4)=16380 切片，每片前加 4 字节头 `struct.pack('<HH', total_chunks, idx_1based)`。GPS 头 03 00 01 00，BDS/GAL 头 02 00 01 00。
**⚠️ 末尾 4 字节 CRC32 绝不能漏**（旧 framing_gen 当 padding 扔了 → 手表静默丢弃 → 不 commit → 重复公告 GPS → "更新失败"）。md5 = MD5(裸 EPO)。

## 7. 新鲜广播星历来源（公开，无需账号）
IGS CDDIS / 武汉大学 MGEX：`BRDC00IGS_R_YYYYDOY0000_01D_MN.rnx.gz` 或 `BRDM00DLR_S_YYYYDOY0000_01D_MN.rnx.gz`。
解压坑：部分服务器 gzip 尾部追加 HTML，用 `zlib.decompressobj(16+MAX_WBITS)` 只解第一 member。

## 8. 状态 / 局限
- **GPS+GLO (type1) / GAL (type5) / BDS (type3) 三星座全部完成**，真表 100% 有效（2026-11-29，CRC32 修复后）。generate_multi.py 生成 GAL/BDS。
- **W1hi 时间字段**：per-FILE 6h 历元计数器 `(gh0//6 + 5*(gh0//168) + 50493)&0xffff`（全 12 历元同，+4/天）；W2hi/W5hi=week_sec//16 per-epoch。GAL 周秒+96(GST)，BDS W1hi=day<<8。
- 修正项用官方模板（by PRN），主元素新鲜广播。要全新鲜修正项需破私有打包或 Airoha NDA 文档（修正项小，不阻冷启动）。
- 3 天预报：超过 BRDC 覆盖的历元用最近记录传播，精度随时间降。
- 「星历有效期」显示 = f(手表时钟, 活跃 EPO 到期)，上限 3 天（最高 2 天 23 小时），只认未来星历。