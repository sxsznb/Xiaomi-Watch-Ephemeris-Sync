# brdc2epo 接续手册 (sqrtA/e 位压缩最后一块)

## 已完成 (真表验证 / round-trip 验证)
- **推送主线完成**: push_eph.py (auth+prepare+chan2分块+ack), epo_phone_push.py (手机缓存→PC→手表)。真表 errno=0 + type17sub7。
- **EPO 外壳完全确认**: 72字节=18个小端u32字 W[0..17]。W[0]=(SVID<<24)|GPS_Hour(自1980-01-06小时数)。W[17]=W[0]^...^W[16] (XOR)。epo_encode.py round-trip 三个官方文件逐字节一致 (672/337/337)。
- **干净字段 (跨12历元稳定+广播匹配确认)**:
  - M0 = W9 (byte36:40) LE s32 ×pi×2^-31
  - Omega0 = W12 (byte48:52) LE s32 ×pi×2^-31
  - omega = W14 (byte56:60) LE s32 ×pi×2^-31
  - toe = byte63:65 LE u16 ×16 (恒86528≈Nov2 00:00)
  - i0 = bit43 (LSB-first, big=int.from_bytes(rec,'little')) w31 **unsigned** ×pi×2^-32 = 0.958739 (广播0.95585, relerr0.003, spread0)
  - W15=0x2000001c (状态), W16=0x00040015 (health)
- **ICD 缩放常数 (fw literal pool, base 0x08013000)**: 角pi×2^-31@080ce5c8; deltaN pi×2^-43@c0; OmegaDot pi×2^-51@d0; IDOT pi×2^-45@d8; sqrtA 2^-19; Crs/Crc 2^-5@e4(float); 谐波2^-29@e8(float); af0 2^-33@e8(double)。
- **工具**: rinex_nav.py (BRDC解析), gps_prop.py (GPS-ICD传播器, r≈26511km验证), epo_encode.py (外壳encode/decode), epo_packing.py (干净字段get/set)。

## 未破 (核心阻塞)
**sqrtA / e / 谐波(Cuc/Cus/Crc/Cic/Cis) / deltaN / OmegaDot / IDOT / af0 / af2 / TGD / IODE** 的精确位打包。
- 这些是**非字节对齐位压缩**字段 (干净角字之间的 bytes)。
- 样本法穷尽: LSB/MSB-first 全bit偏移 × ICD缩放 × 跨12历元稳定性 × 跨32星拟合 → sqrtA/e 无稳定匹配 (候选都是W0/W15状态巧合)。sqrtA 跨历元不恒定 → EPO存逐历元传播/重拟合状态。
- byte41:45 BE ×2^-19 在 ep0=5154.5 但与变角重叠 (跨历元spread6752), 非干净字段。
- **24-bit 字假设也证伪 (epo_24bit_crack.py)**: 固件 FUN_0803fad8 把cache字 &0xffffff (24位), 但文件按24×24bit LE/BE字解码, sqrtA 仍无稳定[5140,5170]匹配。角度是32位跨24bit字边界 (omega=W14=b56:60 跨 w24[18]高字节+w24[19])。w24[0]=GPS_Hour, w24[21]=toe/16=5408, w24[20]=0x1c状态。
- **跨32星拟合 R²≈0** => 读出的场与广播sqrtA零相关, 不是sqrtA。sqrtA 编码极不常规或逐历元重拟合。
- **🔒 决定性证伪 (epo_crosssat2.py)**: 对32颗GPS星, 遍历**所有连续bit窗** (offset 0-540, width 16/20/24/28/32, LE+BE, scale 2^-10..2^-39), 与广播 sqrtA / A=sqrtA² / e 做线性相关 → **R²>0.5 一个都没有**。=> sqrtA/e **绝不是连续缩放整数字段**, 必为**位散射(非连续)/非线性/组合编码**。样本法到此彻底穷尽, 只剩固件文件解码器一条路。
- **FindCallers (ghidra_callers.txt)**: FUN_080bb212(cache writer)**无直接调用者**(函数指针间接调用, 隐藏)。FUN_080ce398 调用者只有分发器080cddbc。FUN_080662a4 调用者=0803fad8/08040138(EPO aiding状态管理,读cache &0xffffff)/080c9730/979c/08067c40。**文件INPUT解码器经间接调用, headless脚本难追, 需交互式Ghidra跟函数指针**。

## Ghidra 已厘清的函数 (fw_gps/gnss_demo.bin, base 0x08013000, ARM Thumb-2)
- **FUN_080cddbc** (file 0xbadbc): EPOC分发器, 按type路由。type1(GPS)→080c9730, type2(GLO)→080c9754, type3(BDS)→080c9778, type5(GAL)→080c979c。
- **FUN_080c9730/979c**: cache fetch wrapper → FUN_080662a4 (读100B cache [base+0x2c]+prn*100+0x4c50) → memcpy 0x60。**读侧, 非文件解码**。
- **FUN_080bb212** (file 0xa8212): cache writer, NORMAL 3→4展开 (expanded[4k]=file[3k],[4k+1]=file[3k+1],[4k+2]=file[3k+2],[4k+3]=0)。存cache+0x4c54, time+0x4c50, raw72B副本+0x5830+0xc。
- **FUN_080ce398** (file 0xbb398): 展开记录(96B uint32字p[k])→120B core double。sqrtA=(p[0xe]&0xffffff|p[0xd]<<24)×2^-19。**服务inject/广播路, NORMAL展开套文件给sqrtA=590错; REVERSED展开给5154.5但i0读status错** → 不是下载文件解码器。
- **FUN_080c5910** (EPOC main proc): 读已解码结构 iVar26=*(FUN_080656b4()+0x38) 的干净字 (0x20-0x34), 调 FUN_080c53f4→FUN_080b2338。**消费/传播侧**。
- **FUN_080b2338**: Keplerian→ECEF 传播器 (sin/cos迭代+sqrt), 读已解码double根数。
- **FUN_080c50ae**: PMTK命令包构建器 (header 04 24, cmd 0xfa1/fa3/fa5/faa/fab/0x1771, XOR校验, footer aa 44 0d 0a)。**输出侧**。
- **FUN_080c9160**: PRN星座映射 (type2:+0x20, type3:+0x44, type4:+0x83, type5:-0x25)。
- 浮点helper: 080134bc=ui2d, 080134dc=i2d, 08013500=f2d, 080135a8=dmul, 08013244=dadd, 08013240=dsub, 08127c40=dmul?。

## 精确接续点 (下一步)
**找文件 INPUT 解码器**: 把 raw 72B → 已解码double结构 (填充 iVar26=*(FUN_080656b4()+0x38) 指向的数组) 的函数。
- 它读干净角字 file[36]/[48]/[56] (LE ×pi×2^-31) + 位提取 sqrtA/e/i0/谐波。
- 线索: 找 FUN_080bb212 的**调用者** (传入raw文件buffer); 或找校验 record b1==0x43 && b2==0x06 的函数; 或找写 cache+0x4c54 / 结构+0x20 的函数。
- Ghidra headless 可用: $env:JAVA_HOME=C:\Users\<USER>\Documents\tools\jdk25\jdk-25.0.5.1+2; & "G:\xiazai\ghidra_12.2_PUBLIC_20261016\ghidra_12.2_PUBLIC\support\analyzeHeadless.bat" ghidra_proj epo -process gnss_demo.bin -noanalysis -postScript <X.java> -scriptPath ghidra_scripts。项目已分析保留 (ghidra_proj/)。
- 反编译输出: ghidra_clean.txt(8函数)/2.txt(GPS parser+helper)/3.txt(EPOC main+converter,3206行)/4.txt(c50ae/b2338/c9160)。

## 验证样本
- 官方EPO: C:\Users\<USER>\Documents\epo_extracted\EPO_GR_3_1.DAT (48384B, md5 5b7c963d..., XOR672/672)。
- 广播: gnss_data\BRDC00IGS_R_2026306.rnx (Nov2 DOY306, 匹配EPO epoch0)。G01 Nov2 00:00: sqrtA5153.738 e0.0021538 i0.95585 Omega0-1.25015 omega0.14513 M0.52392 toe86400。
- ⚠️别用 星历数据包/raw/ephem_A_old.dump[20:] (损坏旧抓包, XOR449/672)。