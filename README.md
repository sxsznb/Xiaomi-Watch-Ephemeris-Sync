# Xiaomi Watch Ephemeris Sync

**绕过小米运动健康，从 PC 直接给 REDMI Watch 5 eSIM 推送 EPO 星历。**

[![Platform](https://img.shields.io/badge/platform-Windows-blue)](https://github.com/sxsznb/Xiaomi-Watch-Time-Sync)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB)](https://www.python.org/)
[![AstroBox](https://img.shields.io/badge/AstroBox-2.2.6%2B-ff6b35)](https://abox.run/)
[![License](https://img.shields.io/badge/license-MIT-green)](#许可证)

手表靠 EPO（扩展预报轨道）加速 GPS 冷启动。EPO 一旦过期，户外跑步就得重新搜星，慢则几分钟。

**问题在于：只有连上「小米运动健康」App，手表才会更新星历。**

本项目重新实现了整条链路——认证、传输、格式、数据源——做到不依赖任何小米服务器，从 PC 一键把新鲜星历推给手表。

---

## 下载

| 文件 | 说明 | 链接 |
|---|---|---|
| `install_eph_launcher.ps1` | 一键安装器（自动装 Python + 依赖、注册协议） | [download.sxsznb.cn](https://download.sxsznb.cn/install_eph_launcher.ps1) |
| `epo_sync.py` | 单文件推送工具（内联全部依赖） | [download.sxsznb.cn](https://download.sxsznb.cn/ephemeris/epo_sync.py) |

> **更新注意**：`.ps1` 里写死了 `epo_sync.py` 的 SHA-256，两个文件必须**同批更新**。旧启动器会把新工具判为被篡改而拒绝运行。

---

## 目录

- [为什么做这个](#为什么做这个)
- [能做什么](#能做什么)
- [快速开始](#快速开始)
- [原理](#原理)
  - [协议栈](#协议栈)
  - [EPO 文件格式](#epo-文件格式)
  - [推送流程](#推送流程)
  - [那个藏了最久的坑：CRC32](#那个藏了最久的坑crc32)
- [AstroBox 插件路线](#astrobox-插件路线)
- [命令行参考](#命令行参考)
- [常见问题](#常见问题)
- [致谢与教训](#致谢与教训)
- [许可证](#许可证)

---

## 为什么做这个

**REDMI Watch 5 eSIM**（固件 3.110.078，Airoha AG3335 GNSS 芯片，Vela RTOS）的 GPS 需要卫星轨道预报才能快速定位。

官方做法是让手机 App 把 EPO 文件通过蓝牙传给手表，手表存成本地文件，有效期 3 天。

**痛点：**

- 不装 App / 不想装 App → 星历永远过期
- App 连不上表（AstroBox 占用通道、系统蓝牙栈抽风）→ 推不进去
- 出国、换机、重装系统 → 还得重新配对一次
- 官方 EPO 只有 3 天预报，且必须走小米的服务器链路

**本项目把这条链路完整接管：**

| 环节 | 官方 | 本项目 |
|---|---|---|
| 认证 | 小米运动健康 App | 本地复刻，用设备 secretKey |
| 传输 | 蓝牙 SPP | 蓝牙 SPP（RFCOMM channel 5） |
| 星历格式 | 小米下发的 `.dat` | 兼容官方格式，可自行生成 |
| 数据源 | 小米 AGPS 服务器 | BKG 实时广播星历（RINEX NAV） |

## 能做什么

- ✅ **推星历**：从 PC 推送 EPO 到手表，GPS 秒定
- ✅ **云端直取**：服务端已生成好三个 `.dat`，客户端下载即用，不需要本地生成
- ✅ **本地生成**：也可以从公开广播星历自己生成 EPO，完全不依赖本项目服务端
- ✅ **批量**：一次推多块表
- ✅ **常驻守护**：断线重连，抓到手表自动同步
- ⚠️ **仅 Windows**：依赖 `socket.AF_BLUETOOTH` + `BTPROTO_RFCOMM`
- ❌ **不改固件**：全程走官方公开的蓝牙通道

## 快速开始

**前置条件：** Windows 10/11、手表已与手机配对过一次（secretKey 存在 AstroBox 里）。

### 方式一：AstroBox 插件（一键）

1. 把 `AstroBox插件/` 放进插件目录：
   `%APPDATA%\moe.astralsight.astrobox\plugins\Xiaomi Watch Ephemeris Sync\`
2. 跑一次前置安装脚本：
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install_eph_launcher.ps1
   ```
   它会自动检测 Python（没有就按 CPU 架构静默安装）、装 `pycryptodome`、注册 `astrobox-eph://` 协议。
3. **完全重启 AstroBox**，在插件页点「推送星历」。

### 方式二：命令行

```powershell
pip install pycryptodome

# 从云端拿最新 EPO 推送（推荐）
python epo_sync.py --cloud https://download.sxsznb.cn/api/Ephemeris

# 从本地广播星历生成再推
python epo_sync.py --brdc BRDC00IGS_R_20263330000_01D_MN.rnx.gz

# 只生成不推（想先检查文件是否正确）
python epo_sync.py --gen-only --brdc latest.rnx

# 常驻守护
python epo_sync.py --daemon
```

**验证成功：** 手表「设置 → 星历更新」显示「星历数据有效期 2 天 23 小时」，而不是「已过期」。

---

## 原理

### 协议栈

```
┌─────────────────────────────────────────────┐
│  应用层: Command (protobuf)                  │
│    type=16 GNSS  /  type=22 Mass(文件传输)   │
├─────────────────────────────────────────────┤
│  帧层: A5A5 帧(V2)                           │
│    A5 A5 | type | seq | len(LE16) | CRC16   │
├─────────────────────────────────────────────┤
│  会话层: SessionConfig 协商 + go-back-N ARQ  │
├─────────────────────────────────────────────┤
│  安全层: HMAC-SHA256 派生 + AES-128-CTR      │
├─────────────────────────────────────────────┤
│  传输层: RFCOMM / SPP (channel 5)            │
└─────────────────────────────────────────────┘
```

**关键点：**

- **认证**：第一次官方配对时，小米服务器给手机下发 16 字节 `secretKey`。这个 key 也明文存在 AstroBox 前端的 localStorage（leveldb）里，本项目直接读，不需要抓包、不需要 root。
- **密钥派生**：`HMAC-SHA256(key=phoneNonce||watchNonce, msg=authkey)` → 计数器模式展开 64 字节 → `[decKey:16][encKey:16][decNonce:4][encNonce:4]`
- **业务加密**：V2 用 **AES-128-CTR，且 key==IV**，没有独立的 counter 字段。（曾误以为密文前 2 字节是 counter，其实那就是密文。）
- **通道复用**：`chan 1` 走加密的业务命令，`chan 2` 走明文大文件（星历）。

**踩过的坑：**

| 坑 | 真相 |
|---|---|
| 手表 ACK 每个帧，但认证服务不响应 | protobuf tag 多字节 varint：field≥16 时 tag≥128 要两字节，当单字节写 → 手表当未知字段忽略 |
| RFCOMM 连上但手表不说话 | 不是信用流控 bug，是要发正确的 A5A5 协议帧；应用层信用节流是双重计算，交给 OS socket 即可 |
| DATA 帧序号 | 从 0 起，SessionConfig 不占 DATA 序号 |
| 双接收线程抢帧 | 幂等化接收线程 |
| 加密通道 counter | V2 业务是 AES-CTR key=IV，无独立 counter |

### EPO 文件格式

每条卫星记录 **72 字节 = 18 个小端 u32 字 `W[0..17]`**：

| 字 | 含义 | 缩放 |
|---|---|---|
| `W[0]` | `(SVID << 24) \| GPS_Hour` | — |
| `W[1]` hi16 | 日期计数器（per-file 常数） | — |
| `W[2]` hi16 | `toc/16`（周秒） | — |
| `W[2]` lo12 | `af1`（钟漂） | ×2^-43 |
| `W[5]` hi16 | `toe/16`（周秒） | — |
| `W[8]` lo24 | `OmegaDot`（升交点赤经率） | ×π×2^-43 |
| `W[9]` | `M0`（平近点角） | ×π×2^-31 |
| `W[10]` | `e`（偏心率） | ×2^-33 |
| `W[11]` | `sqrtA`（√半长轴） | ×2^-19 |
| `W[12]` | `Omega0`（升交点赤经） | ×π×2^-31 |
| `W[13]` | `i0`（轨道倾角） | ×π×2^-31 |
| `W[14]` | `omega`（近地点幅角） | ×π×2^-31 |
| `W[15]`/`W[16]` | 状态 / 健康标志 | — |
| `W[17]` | **`W[0]^W[1]^...^W[16]`** | 32 位异或校验 |

**两个最容易踩的细节：**

**1. XOR 掩码 `0x070E31C6`**

`W[2]~W[13]` 存储时都异或了固定掩码（小端字节 `C6 31 0E 07`），`W[14]` 不掩码。

来源是赫尔辛基大学论文《Partial Decryption of the GPS Extended Prediction Orbit File》Table VI——非运行卫星的空记录里 `W[2..13]` 清一色填 `0x070E31C6`。

由于掩码最高 5 位全 0，满量程的角度（M0/Omega0）不解掩码也只偏几度，线性相关仍然很高；但 `sqrtA` 高位恒定、`e` 很小，异或后有效位全翻，跨星拟合 R² 直接归零。**这正是当初「brdc2epo 不可行」误判的原因。**

**2. 日期计数器公式**

```
W1hi = (GPS_Hour//6 + 5*(GPS_Hour//168) + 50493) & 0xffff
```

per-file 常数，12 个历元全部相同。用 Nov2 / Nov3 / Nov29 三个官方文件拟合验证全过。

**文件排布：**

| 文件 | 大小 | 结构 |
|---|---|---|
| `EPO_GR_3_1.DAT` | 48,384 B | 无头，12 历元 × 56 槽（GPS 1-32 + GLO 65-88） |
| `EPO_GAL_3.DAT` | 24,264 B | 72 字节头（`W0=fe000000`）+ 12 历元 × 28 槽 |
| `EPO_BDS_3.DAT` | 24,264 B | 72 字节头（`W0=ff000003`）+ 12 历元 × 28 槽 |

> 卫星编号：GPS 1-32，GLONASS 65-88，Galileo 101-136，BeiDou 201-254。

### 推送流程

```
RFCOMM connect (channel 5)
  → SessionConfig 协商
  → 认证握手 (CMD_NONCE → 派生密钥 → CMD_AUTH → DeviceConfirm)
  → 等手表公告 type16 sub1 ("airoha_elpo", 星座 1/2/3)
  → DataUpload prepare (type22 sub0: md5 + size)
  → 手表 ack (errno=0, chunkSize=16384)
  → chan2 明文分块发 EPO（带 CRC32）
  → type16 sub2 (GnssSetTimeLocation: unix 时间 + 经纬度)
  → 手表 type17 sub7 块确认 → 公告下一星座
  → 三星座 (GPS+GLO / BDS / GAL) 全部 commit → 手表显示"星历更新完成"
```

**几个行为细节：**

- 手表主动公告要哪个星座，手机再推。星历旧时，连上约 6 秒自动公告。
- 星历已经新鲜时手表不再公告，工具等 20 秒无公告就 `--force` 强制推。
- 手表界面显示的是 `f(手表时钟, 活跃EPO到期时间)`，上限 3 天，最高显示「2 天 23 小时」。

### 那个藏了最久的坑：CRC32

**症状：** prepare 回 `errno=0`，三块数据全发完，脚本以为成功——但手表 UI 一直显示「已过期」，只重复公告 GPS，不推进下一星座。换成官方 EPO 文件也一样失败。

**根因：** chan2 数据流末尾那 4 字节标准 CRC32，被当成「私有 padding」扔了。手表收完算 CRC32 不通过 → **静默丢弃整个文件** → 不 commit。

而 prepare 的 `errno=0` 是在发数据**之前**就回了的，所以脚本一直误判成功。

**真实 chan2 格式**（对抓包 33 次传输逐字节验证全过）：

```
payload = data_type(BE16) + md5(16B) + size(LE32) + epo
stream  = payload + crc32(payload)          ← 末尾 4 字节 (LE32) 是关键
分块     = stream 按 (chunk_size-4)=16380 切片
           每片前加 4 字节头 struct.pack('<HH', 总块数, 序号_1起)
```

GPS（data_type=1）3 块 `[16384, 16384, 15654]`，BDS/GAL 各 2 块。

**教训：`ACCEPTED` ≠ `commit`。传输层的校验字节，别当垃圾扔。**

---

## AstroBox 插件路线

命令行工具要手动跑，不利于分发。所以还做了一个 **AstroBox 插件市场的薄启动器插件**。

### 插件能力的边界（实测）

AstroBox 插件是 WASM（componentize-py），宿主提供的 API：

| API | 能否发星历 |
|---|---|
| `transport.from_json/send` | ❌ 只能发 protobuf 命令（SARv2 信封），发不了原始 mass 字节 |
| `queue.add-resource-to-queue` | ❌ 只排安装队列（表盘/固件/快应用），无星历类型 |
| WASM 沙箱 socket | ❌ 没有蓝牙 API |
| `device.disconnect-device` | ⚠️ 有 bug，见下 |
| `register-transport-recv` / `dialog.open-url` | ✅ 可用 |

**结论：插件自己发不了星历数据。但它可以当薄启动器——按钮 → 唤起外部 Python 工具干活。**

### AstroBox 2.2.6 的 disconnect bug

插件调用 `disconnect_device` 时，宿主 eval 的是 `miwear_disconnect`，而前端注册的命令名是 `device_disconnect` → **断开静默失败**，外部工具抢不到 channel 5（`WinError 10048`）。

这是 AstroBox 自身的问题。两个命令名同为 17 字符，理论上可以二进制补丁，但市场版不能改宿主 exe。

### 市场版的干净路子

1. 插件按钮 → `dialog.open_url("astrobox-eph://push?addr=MAC&cloud=URL")` 唤起外部 Python（走注册的自定义协议）。
2. **Python 先把自己重新拉起为完全独立进程**（`CREATE_BREAKAWAY_FROM_JOB` + 新控制台，URL 走环境变量传，避免 `&` 被 cmd 截断），原进程退出。否则 Python 挂在 AstroBox 的进程树/job 里，会被连带杀掉。
3. 独立 Python `taskkill /F /IM AstroBox-ng.exe`（不带 `/T`）让出通道 → 推星历 → `os.startfile` 重启 AstroBox。
4. 推送控制台保留，全程写 `eph_push.log`。

**体感：** AstroBox 会闪关再开（kill → 重启，正常），Python 控制台留着跑完。

---

## 命令行参考

```
--cloud URL          云端 EPO 基址（默认 https://download.sxsznb.cn/api/Ephemeris）
--brdc FILE          用本地广播星历生成 EPO
--gen-only           只生成不推送
--daemon             常驻守护：断线重连 + 自动同步 + 每日重生成
--force              不等手表公告，强制推三星座
--address MAC[,MAC]  目标手表 MAC（默认从 AstroBox 自动读）
--authkey HEX        手动指定 secretKey（默认从 AstroBox 自动读）
--channel N          RFCOMM 通道（默认 5）
--region NAME        定位预设城市（--list-regions 查看全部 36 个）
--region LON,LAT     手动指定经纬度
--lon / --lat        分别指定
--listen SEC         等待手表公告的秒数（默认 120）
--kill-astrobox      推送前杀掉 AstroBox
--url URL            处理 astrobox-eph:// 协议调用
```

**环境变量：** `WATCH_MAC` / `WATCH_AUTHKEY` / `EPO_LON` / `EPO_LAT` / `EPO_DIR`

**定位说明：** `type16 sub2` 会带经纬度，定位不准会让手表首次定位（TTFF）变慢。默认走 IP 自动检测（多源兜底：`sxsznb.cn/ip` → `ipinfo.io` → `ipwho.is`），也可手动指定。注意自动检测到的是**调用方出口 IP**的位置——在服务器或代理上跑的话，得手动 `--region`。

---

## 常见问题

**Q：提示 `WinError 10048`？**
AstroBox 占着 channel 5。加 `--kill-astrobox`，或手动关掉 AstroBox。

**Q：手表显示「已过期」，但脚本说成功了？**
看是不是走的老版本。CRC32 那 4 字节丢了就会这样——见[那个藏了最久的坑](#那个藏了最久的坑crc32)。

**Q：能推但星历还是不变？**
先确认三个星座都推了。手表要求 GPS+GLO / BDS / GAL **全部** commit 才生效，只推 GPS 一定失败。

**Q：authkey 从哪来？**
AstroBox 前端 localStorage（`CONNECTED_DEVICE` 键）里有明文，工具自动提取。也可以用 `--authkey` 手动给。

**Q：支持别的表吗？**
只验证过 REDMI Watch 5 eSIM（固件 3.110.078）。其它用 Airoha AG3335 + Vela 的小米表理论上适用，但没测。

**Q：Mac / Linux 能用吗？**
非 Windows 平台不支持——`socket.AF_BLUETOOTH` + `BTPROTO_RFCOMM` 是 Windows 特有的。

**Q：星历多久更新一次？**
服务端每天生成一次（依赖上游广播星历的更新节奏），客户端随时可以拿最新的。EPO 本身是 3 天预报，即使拿到当天早上的数据也完全够用。

---

## 致谢与教训

**跨模型接力：** 这个项目卡住时多次靠外部模型破局。

- **Gemini** — EPO 整体结构、XOR 掩码 `0x070E31C6`（赫尔辛基论文）、MediaTek EPO 规格
- **Claude Opus** — 定位 CRC32 根因（chan2 流末尾 4 字节）
- **DeepSeek** — 实测确认插件 mass 死路，省去重复试错

**教训：**

1. **`ACCEPTED` ≠ `commit`** — prepare ack 在发数据之前回，要看手表有没有推进下一星座。
2. **传输层校验字节别当 padding 扔** — CRC32 那 4 字节是整个推送的成败。
3. **样本猜缩放到极限就该停** — `sqrtA`/`e` 扫不出是因为 XOR 掩码，不是方法不够努力；外部领域知识一举破局。
4. **ground truth 用干净官方文件** — 旧抓包 dump 可能损坏。
5. **插件市场版不能改宿主 exe** — 外部进程 kill + 自分离 + 重启是干净可分发路。
6. **Windows 进程树/job** — 协议唤起的子进程默认挂在父进程 job 里，要 `CREATE_BREAKAWAY_FROM_JOB` 才不会被连带 kill。

---

## 安全说明

- **无个人数据**：工具内不含任何 MAC / authkey / 经纬度 / 本机路径硬编码，全部走环境变量或从 AstroBox 本地存储自动读取。
- **协议参数白名单**：`install_eph_launcher.ps1` 对 `-Url` 做严格校验（`^astrobox-eph://(push|daemon|stop)(\?...)?$`），非法输入直接拒绝。
- **参数走环境变量**：URL 不拼进命令行，杜绝引号逃逸。
- **下载校验**：Python 安装包比对官方 SHA-256 与字节数，再向 `sxsznb.cn/python/check` 用服务端基准复核；`epo_sync.py` 本身也做 SHA-256 校验，不符即拒绝运行。
- **cloud 域名双白名单**：PowerShell 侧逐项校验（action / 查询键 / addr 格式 / cloud 的 scheme+主机名），Python 侧 `check_cloud_url()` 再校验一次（https + 主机名白名单 + 拒绝 userinfo 混淆与后缀伪装）。恶意网页无法通过 `astrobox-eph://` 把 EPO 来源指向别人的服务器。

---

## 许可证

MIT

---

*设备：REDMI Watch 5 eSIM · 固件 3.110.078 · Airoha AG3335 · Vela RTOS*
*协议：蓝牙 RFCOMM/SPP channel 5 · 小米 Vela V2 (A5A5) · AES-128-CTR*
