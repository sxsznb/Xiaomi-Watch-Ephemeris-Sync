# 星历项目最终状态 (2026-11-29 凌晨)

## ✅ 核心目标已完成: 不用小米App推星历 (真表验证)
REDMI Watch 5 eSIM (MAC AA:BB:CC:DD:EE:FF, RFCOMM ch5)。完整链路打通并真表多次验证:
- **push_eph.py**: 认证握手 → SessionConfig → prepare(type22) → 明明星历分块(chan2) → 确认。三个星座 GPS+GLO/BDS/GAL 全推成功 (watch ack errno=0 + type17sub7)。
- **framing_gen.py**: 通用分片 framing 生成器, 任意同结构 EPO 都能推 (不依赖抓包 replay)。
- **epo_phone_push.py**: 手机 Mi Fitness 缓存 (amap/airoha_elpoN_offline) → adb pull → PC → 手表。
- 认证/加密: xiaomi_auth.py (AES-CCM V1 / AES-CTR V2, SP800-108 KDF), xiaomi_session.py。authkey=YOUR_AUTHKEY_HERE。
- 关键修复: protobuf tag 多字节 varint (field>=16); RFCOMM 信用流控交给 OS (去掉应用层节流); DATA seq 从0起。

## 🔬 brdc2epo (完全自主造星历) — 大幅推进, 差最后一步
目标: 公开广播星历(BRDC) → 自造 Airoha EPO → 推送, 彻底甩开小米。

**已破解 (官方文件验证, round-trip 逐字节一致)**:
- EPO = 18 个小端 u32 字 W[0..17]。W[0]=(SVID<<24)|GPS_Hour(自1980-01-06小时数)。W[17]=W[0]^...^W[16] (异或校验, 非CRC32)。
- 文件: GPS+GLO 48384B=12历元×56槽无头; BDS/GAL 24264B=72B头+12×28。空闲槽填 0x070e61c6。
- 已确认字段: omega=W14(b56:60), M0=W9(b36), Omega0=W12(b48), 均 s32 LE ×pi×2^-31; toe=bit504 u16×16(恒86528); i0=bit43 ×pi×2^-32; af1=bit415 ×2^-43; Cis=bit514 ×2^-29; Crs=bit506 ×2^-5; deltaN=bit452 ×pi×2^-43。
- 配套: rinex_nav.py (BRDC解析), gps_prop.py (GPS-ICD轨道预报), epo_encode.py (编码骨架, round-trip全过), epo_packing.py (字段读写)。

**未破解 (最后卡点)**: sqrtA / e / 部分谐波(Crc/Cuc/Cus/Cic) / OmegaDot/IDOT / af0/af2/TGD/IODE 的精确位打包。
- 穷举证明 sqrtA 非标准 2^-19、非 float32、非半长轴A整数缩放 → 自定义表示(差值/非2幂缩放)。
- 固件里真正吃72B裸文件的解码器深埋 cache 填充管线 (file72B→cache100B, 0x80662a4 只是 cache fetch), indirect call + 多级变换, capstone 线性/递归反汇编到极限。
- 需要 Ghidra/IDA 级递归反汇编; 本机网络受限 (GitHub 超时) 装不了 Ghidra。

## 🚀 收尾路径 (给用户)
⚠️ 更正: DeepSeek **没有** W[1..16] 打包表 (m03198)。它的"重打包逐字节一致"只是外壳层(把W[1..16]当不透明块原样读写), 不涉及内部位拆分。别找它要表。

**样本法已彻底穷尽 (含 DeepSeek 建议的跨历元/跨星对比, m03198)**:
- epo_sqrtA_fit.py: 跨32星×12历元, 找稳定bit窗+与广播sqrtA线性拟合 → 仅14个稳定窗, 最高R²=0.043 (无相关)。
- 结论: **sqrtA 在文件里不是跨历元稳定字段** → EPO 存的是逐历元预报后的状态(每历元重拟合/传播), 非静态根数。定点+偏移/分段/截断尾数都可能, 但样本无法唯一确定。
- 真正出路 = **固件 Ghidra/IDA 级递归反汇编**, 找 file72B→cache100B 的填充解码器 (0x80662a4 只是 cache fetch 读侧; 要找写侧)。
- 网络受限装不了 Ghidra (GitHub 超时, ghidra-sre.org 403, 清华镜像无 Ghidra)。**用户可在自己网络下载 Ghidra 提供给我**, 或换个能跑 Ghidra 的环境。
- 固件已提取: fw_gps/gnss_demo.bin (base 0x08013000, ARM Thumb-2)。详见 EPO_PACKING_SPEC.md / FW_RE_PROGRESS.md。

## 工具清单 (工作区)
推送(可用): push_eph.py, epo_phone_push.py, framing_gen.py, xiaomi_auth.py, xiaomi_session.py, rfcomm_client.py, xiaomi_spp.py。
brdc2epo(骨架): rinex_nav.py, gps_prop.py, epo_encode.py, epo_packing.py。
文档: EPH_PUSH_PROTOCOL.md, EPO_PACKING_SPEC.md, FW_RE_PROGRESS.md, EPO_FORMAT_ANALYSIS.md, FRESH_EPO_FINDINGS.md, BREAKTHROUGH.md。
固件: F:\rw5E (用户固件修改目录), fw_gps/ (提取的GNSS固件)。

## 新鲜度说明
抓包/缓存 EPO 是3天预报, 会过期。过期数据仍能推成功(传输与新鲜度无关), 但定位精度下降。新鲜 EPO 来源: 手机Mi Fitness同步一次(缓存刷新)→epo_phone_push; 或完成brdc2epo自主造。