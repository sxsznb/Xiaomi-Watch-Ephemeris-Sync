# Xiaomi Watch Ephemeris Sync

**绕过小米运动健康，从 PC 直接给 REDMI Watch 5 eSIM 推送 EPO 星历与原生系统天气。**

[![Platform](https://img.shields.io/badge/platform-Windows-blue)](https://github.com/sxsznb/Xiaomi-Watch-Ephemeris-Sync)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB)](https://www.python.org/)
[![AstroBox](https://img.shields.io/badge/AstroBox-2.2.6%2B-ff6b35)](https://abox.run/)

手表靠 EPO（扩展预报轨道）加速 GPS 冷启动，靠系统天气协议维持表盘/天气应用与气压计海平面参考值。两者在官方链路上都强依赖「小米运动健康」App 后台同步；一旦不装 App 或蓝牙通道被桌面工具占用，星历和天气都会长期停摆。

本项目重新实现了这两条独立业务链路——认证、传输、格式编码、双源数据拉取与 AstroBox 启动器联动——做到不依赖小米运动健康或小米账号云服务，从 PC 一键把新鲜星历与本地实况/预报天气推给手表。

---

## 下载

| 文件 | 说明 | 链接 |
|---|---|---|
| **AstroBox 插件安装包** | 最新版 `.abp`，当前 v4.7.0；历史版本见 Releases | [GitHub Releases](https://github.com/sxsznb/Xiaomi-Watch-Ephemeris-Sync/releases) |
| `install_eph_launcher.ps1` | 一键安装器（自动装 Python + 依赖、注册协议与 Win10 私有链，含 `-NoDebug`） | [download.sxsznb.cn](https://download.sxsznb.cn/install_eph_launcher.ps1) |
| `epo_sync.py` | 单文件推送工具（内联全部依赖，约 193 KB，含星历 + 天气 + DEBUG 异常上报） | [download.sxsznb.cn](https://download.sxsznb.cn/ephemeris/epo_sync.py) |

> 安装包已从仓库目录移至 GitHub Releases，仓库只保留源码与文档；全部版本的校验和与归档说明见 [docs/RELEASES.md](docs/RELEASES.md)。
> **SHA-256**：安装器 `05091b9035e78db1…` / 工具 `e5c1fe13727c7cb5…`。
> **更新注意**：`.ps1` 里写死了 `epo_sync.py` 的 SHA-256（`e5c1fe13727c7cb5adc39c9e5eb908240868f941cf10e411de86e9fda917d2c6`），插件导出的 `.cmd` 同样写死了 `.ps1` 的 SHA-256，须**同批更新**。

---

## 项目结构

```text
.
├─ epo_sync.py                    # 命令行主入口（单文件实现）
├─ install_eph_launcher.ps1       # 一键安装器；被插件 SHA-256 锁定，请勿直接改动
├─ AstroBox插件/                  # 插件源码、清单、图标与已构建 plugin.wasm
├─ Python单文件/                  # 安装器工作目录：epo_sync.py 镜像与样例 EPO
├─ docs/                          # CRC32 排障记录与发布归档说明
└─ archive/research/              # 01_推送工具～07_固件：实验脚本、抓包分析、文档、样本、固件
```

- **主线代码**：根目录 `epo_sync.py`、`install_eph_launcher.ps1` 与 `AstroBox插件/`。
- `Python单文件/epo_sync.py` 与根目录版本内容一致，保留该路径是为了兼容安装器的哈希校验和下载流程。
- `archive/research/` 是研发过程归档，不是最新版入口；复现历史实验时再进入查看。

## 版本发布与归档

- 最新安装包：[GitHub Releases](https://github.com/sxsznb/Xiaomi-Watch-Ephemeris-Sync/releases/latest)
- 历史版本：v4.0.0、v4.1.0、v4.4.0、v4.5.0、v4.6.0、v4.6.1、v4.7.0，均以 `.abp` 资产提供；`v4.6.0` 原始文件后缀为 `.ab.zip`，发布时仅规范文件名，字节未改。
- 每个版本的文件名、SHA-256 与归档说明见 [docs/RELEASES.md](docs/RELEASES.md)。
- 历史 tag 目前指向同一份清理后的提交，仅用于标识构建产物发布；仓库未保留各历史版本对应的独立源码快照。

---

## 目录

- [项目结构](#项目结构)
- [版本发布与归档](#版本发布与归档)
- [为什么做这个](#为什么做这个)
- [能做什么](#能做什么)
- [快速开始](#快速开始)
- [原理](#原理)
  - [协议栈](#协议栈)
  - [EPO 文件格式](#epo-文件格式)
  - [推送流程](#推送流程)
  - [那个藏了最久的坑：CRC32](#那个藏了最久的坑crc32)
  - [系统天气协议与自选地区（WearPacket type=10）](#系统天气协议与自选地区wearpacket-type10)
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
| 星历数据源 | 小米 AGPS 服务器 | 服务端每小时滚动刷新（实时 RINEX NAV → EPO） |
| 系统天气 | 小米运动健康定期下发 | 经同条加密通道推送 `WearPacket type=10`（实况/7日/23小时/气压） |
| 天气数据源 | 小米运动健康定位 + 云端 | 站点自选(3,577站)/WinRT 定位；小米 `wtr-v3` 主源 + Open-Meteo 兜底 |

## 能做什么

- ✅ **推星历**：从 PC 推送三星座 EPO（GPS+GLO / BDS / GAL）到手表，GPS 秒定
- ✅ **推系统天气**：直推手表原生「天气」应用与表盘组件（实况、7 日含日出日落、23 小时、AQI、风力、UV、海平面气压 `persist.sea_level_pressure`），并支持插件内 **3,577 个国内站点检索自选地区**
- ✅ **云端直取**：服务端已生成好三个 `.dat`，客户端并发下载即用，不需要本地生成
- ✅ **本地生成**：也可以从公开广播星历自己生成 EPO，完全不依赖本项目服务端
- ✅ **批量与守护**：支持多块表推送及常驻守护（断线重连 + 按 UTC 6 小时边界自动同步）
- ⚠️ **仅 Windows**：依赖 `socket.AF_BLUETOOTH` + `BTPROTO_RFCOMM`
- ❌ **不改固件**：全程走官方公开的蓝牙通道

## 快速开始

**前置条件：** Windows 10/11、手表已与手机配对过一次（secretKey 存在 AstroBox 里）。

### 方式一：AstroBox 插件（一键）

1. 从 [Releases](https://github.com/sxsznb/Xiaomi-Watch-Ephemeris-Sync/releases/latest) 下载并导入最新版 `.abp`（当前 v4.7.0；或将 `AstroBox插件/` 放进 `%APPDATA%\moe.astralsight.astrobox\plugins\Xiaomi Watch Ephemeris Sync\`）。
2. 首次打开插件时，第一步会**自动打开使用前隐私声明 [sxsznb.cn/notice](https://sxsznb.cn/notice) 并倒计时 10 秒**，需阅读满 10 秒解锁后方可运行插件操作。
3. 打开插件后，若尚未注册协议：
   - **插件内一键导出（推荐）**：直接点「星历数据推送(*>ω<*)」「气象卫星数据推送₍^. .^₎⟆」或「注册私有协议 / Win10修复」，按弹窗点「保存注册脚本 (.cmd)」保存 `register_astrobox_protocol.cmd` 后双击运行一次，自动联网拉取安装器完成配置。
   - **命令行安装**：也可直接运行一次前置安装脚本：
     ```powershell
     powershell -ExecutionPolicy Bypass -File .\install_eph_launcher.ps1
     # 若明确不以 DEBUG 模式运行（关闭诊断日志上传）：
     powershell -ExecutionPolicy Bypass -File .\install_eph_launcher.ps1 -NoDebug
     ```
   它会自动检测 Python（没有就按 CPU 架构静默安装）、装 `pycryptodome`、注册 `astrobox-eph://` 协议，并在 Windows 10 上自动补齐默认缺失的 `astrobox://` 私有协议与 `.abp` 文件关联，同时写入插件就绪标记（如之前已跑过老版脚本，首点启动选「已注册，直接启动」即可）。
4. 完成后在插件页可点「选择天气地区」自选区县（内置 3,577 个国内站点与联网搜索），再点**「星历数据推送(*>ω<*)」**（仅推星历）或**「气象卫星数据推送₍^. .^₎⟆」**（星历 + 手表原生实时/7日/23小时天气融合一次推送）。插件及工具默认开启 DEBUG 模式（仅异常/失败时自动上传脱敏诊断日志）；若需关闭，点面板中的**「不以DEBUG模式运行」**即可切换。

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

# 仅推送手表原生系统天气（实况 / 7日 / 23小时 / AQI / 气压）
python epo_sync.py --weather

# 星历 + 天气同会话一起推送（或指定城市）
python epo_sync.py --with-weather --city 成都

# 明确不以 DEBUG 模式运行（关闭详细日志与上报）
python epo_sync.py --no-debug --cloud https://download.sxsznb.cn/api/Ephemeris

# 测试 DEBUG 日志接口健康检查
python epo_sync.py --debug-health
```

**验证成功：** 手表「设置 → 星历更新」显示「星历数据有效期 2 天 23 小时」，而不是「已过期」。

---

## 原理

### 协议栈

```
┌──────────────────────────────────────────────────────────┐
│  应用层: Command / WearPacket (protobuf)                  │
│    type=16 GNSS  /  type=22 Mass(星历文件传输)            │
│    type=10 Weather(系统实况/7日/23小时天气与城市表)        │
├──────────────────────────────────────────────────────────┤
│  帧层: A5A5 帧(V2)                                        │
│    A5 A5 | type | seq | len(LE16) | CRC16                │
├──────────────────────────────────────────────────────────┤
│  会话层: SessionConfig 协商 + go-back-N ARQ               │
├──────────────────────────────────────────────────────────┤
│  安全层: HMAC-SHA256 派生 + AES-128-CTR                   │
├──────────────────────────────────────────────────────────┤
│  传输层: RFCOMM / SPP (channel 5)                         │
└──────────────────────────────────────────────────────────┘
```

**关键点：**

- **认证**：第一次官方配对时，小米服务器给手机下发 16 字节 `secretKey`。这个 key 也明文存在 AstroBox 前端的 localStorage（leveldb）里，本项目直接读，不需要抓包、不需要 root。
- **密钥派生**：`HMAC-SHA256(key=phoneNonce||watchNonce, msg=authkey)` → 计数器模式展开 64 字节 → `[decKey:16][encKey:16][decNonce:4][encNonce:4]`
- **业务加密**：V2 用 **AES-128-CTR，且 key==IV**，没有独立的 counter 字段。（曾误以为密文前 2 字节是 counter，其实那就是密文。）
- **通道复用**：`chan 1` 走加密的业务信令与控制数据（包含星历握手 `type=16/22` 与系统天气 `type=10`），`chan 2` 走明文大文件分块（星历 `.dat`）。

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

**几个最关键的逆向细节（已对照固件 `gnss_demo.bin` 与真机抓包修正）：**

**1. 动态 XOR 掩码（`0x080d72e0`）**

`W[2]~W[13]` 存储时并非固定掩码 `0x070E31C6`，而是按 `SVID`（`W[0]>>24`）与 `b15 = W[15] & 0xff` 动态异或：

```python
b15 = W[15] & 0xff
inv = (~b15) & 0xff
mask = 0 if b15 == 0 else ((b15 << 22) | ((inv ^ svid) << 12) | (inv << 1))
```

固定掩码 `0x070E31C6` 仅对应 `b15=0x1c, svid=0` 的空记录特例；实星记录都需要按自身 `SVID` 参与掩码计算，`W[17]` 在施加掩码**之后**对 `W[0..16]` 做异或校验。

**2. 批次计数器与四星座独立打包（`AidEPO_G / R / C / E`）**

- `AidEPO_G`（GPS 1–32 + GLONASS 65–88）：`W[1]` hi16 为 `(batch6 << 2)` 非零 6-bit 批次号；GLONASS 由广播 PZ-90 状态矢量拟合平均开普勒轨道生成。
- `AidEPO_E`（Galileo 101–136）：`af0`（31-bit）存 `W[7]`，`af1`（21-bit）存 `W[15]`。
- `AidEPO_C`（BeiDou 201–254）：独立位域打包（`W[1][31:24]` 为 8-bit `bds_iod`、`t8 = tow//8`、`BDT = GPST - 14s` 时差与 `OMEGA_E * 14` 修正），不与 GPS 模板通用。

**文件排布：**

| 文件 | 大小 | 结构 |
|---|---|---|
| `EPO_GR_3_1.DAT` | 48,384 B | 无头，12 历元 × 56 槽（GPS 1-32 + GLO 65-88） |
| `EPO_BDS_3.DAT` | 27,720 B | 72 字节头（`W0=ff000003`）+ 12 历元 × 32 槽（385 条记录） |
| `EPO_GAL_3.DAT` | 24,264 B | 72 字节头（`W0=fe000000`）+ 12 历元 × 28 槽（337 条记录） |

> 卫星编号：GPS 1-32，GLONASS 65-88，Galileo 101-136，BeiDou 201-254。

### 推送流程

```
RFCOMM connect (channel 5)
  → SessionConfig 协商
  → 认证握手 (CMD_NONCE → 派生密钥 → CMD_AUTH → DeviceConfirm)
  → type16 sub2 (GnssSetTimeLocation: 会话首个 prepare 前注入一次 UTC 时间 + 经纬度)
  → 监听手表 type16 sub1 公告 ("airoha_elpo", 星座 1/2/3)
  → DataUpload prepare (type22 sub0: md5 + size)
  → 手表 ack (errno=0, chunkSize=16384)
  → chan2 明文分块发 EPO（带 CRC32）
  → 缓存交错到达的下一星座公告并连续推送，并对未公告星座立即补齐
  → 三星座 (GPS+GLO / BDS / GAL) 全部 commit → 统一短驻留确认 → 手表显示"星历更新完成"
```

**几个行为细节：**

- 手表主动公告要哪个星座，工具跟推并实时缓存交错到达的 `type16 sub1` 公告；即使手表只公告了部分星座或未主动公告，短窗口后仍会强制补推所有缺失星座，保证三份 `elpo_*.arh` 同步落盘。
- 仅当 `GPS_GLO` / `BDS` / `GAL` 全部成功时返回退出码 `0`。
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

GPS（data_type=1）3 块 `[16384, 16384, 15654]`，BDS（data_type=3）2 块 `[16384, 11370]`，GAL（data_type=5）2 块 `[16384, 7914]`。

**教训：`ACCEPTED` ≠ `commit`。传输层的校验字节，别当垃圾扔。**

---

### 系统天气协议与自选地区（WearPacket type=10）

手表原生「天气」应用和表盘天气组件依赖蓝牙 `chan 1` 上加密传输的 `WearPacket`（`type = 10`）。本项目完整还原了城市同步与三段天气下发格式（见 `weather_push.py` / `epo_sync.py`）。

#### 1. 子指令与推送序列

| 子指令 (`field 2`) | 含义 | 说明 |
|---|---|---|
| `sub=5` | 查询手表城市列表 | 获取手表已绑定城市 `[(locationKey, cityName), ...]` |
| `sub=8` | 覆盖更新城市列表 (`UPDATE_CITY_KEYS`) | 当用户手动选定地区且与手表首城市不一致时调用，`ack f100=0` |
| `sub=6` | 添加/绑定城市 (`ADD_CITY_KEY`) | 缺省或 `sub=8` 不支持时补齐城市键值 |
| `sub=0` | 推送实时天气 (`LATEST_WEATHER`) | 天气码、温度(`℃`)、湿度(`%`)、风向/风级、UV(`SPF0~50`)、AQI、海平面气压(Pa) |
| `sub=1` | 推送未来 7 日预报 (`DAILY_FORECAST`) | 每日 AQI、早晚天气码(`w_from`/`w_to`)、高低温、日出日落 ISO 时间 |
| `sub=2` | 推送未来 23 小时预报 (`HOURLY_FORECAST`) | 逐小时天气码、温度、风向风级、AQI |

#### 2. 线协议与固件映射细节

- **ZigZag `sint32` 编码**：温度、天气码、湿度、风力等级、UV、AQI 数值全部按 Protobuf `sint32`（ZigZag）写入；实时海平面气压（`pressure_pa`，单位 Pa）作为 `field 9` float 写入，供手表更新 `persist.sea_level_pressure` 校准高度与气压计。
- **`WeatherID` 元信息**：包含带本地时区偏移的 ISO-8601 `pub_time`、地级市短名 `city`（自动解析 `affiliation` 末级行政区并剥离末尾「市」字）、区县显示名 `district`、`location_key`（如 `weathercn:101010100`）与版本号 `1`。
- **物理量换算**：风速（km/h）按蒲福风力表转换为 `0..12` 级（大于 `0` 最低记 `1` 级）；紫外线指数映射为 `SPF0` / `SPF15` / `SPF30` / `SPF50`；AQI 按国标/美标分段生成「优 / 良 / 轻度污染 / 中度污染 / 重度污染 / 严重污染」。

#### 3. 双数据源与三段式网络抗代理兜底

- **主数据源（Xiaomi `wtr-v3`）**：调用 `weatherapi.market.xiaomi.com/wtr-v3/location/city/{search,geo}` 与 `/v3/weather/all`（`days=7`、`locale=zh_cn`），直出原生地级市/区县 `weathercn:*` 键值、官方天气码、日出日落、AQI 与实况气压。
- **全局零密钥兜底（Open-Meteo）**：当 `wtr-v3` 不可用或境外城市时，并发请求 `api.open-meteo.com/v1/forecast`（7 日 + 逐小时 + `pressure_msl`）与 `air-quality-api.open-meteo.com/v1/air-quality`（US AQI），并经 `_WMO_TO_MI` 映射表将 WMO 天气码对齐手表固件天气码。
- **网络请求回退**：先尝试跳过代理直连（规避 Windows 系统残留 `socks5://` 代理导致 Python `urllib` 报错），再试默认系统代理，最后兜底调用支持 SOCKS5 的 `curl.exe`。

#### 4. 自选地区与防城市列表污染机制（v4.4）

- **插件站点库与检索**：`AstroBox插件/src/cities_db.py` 内置 zlib 压缩的 **3,577 个**国内气象站点（覆盖区县、地级市、省份、全拼与站点 ID），配合 9 个常用城市快捷按钮及「任意关键词联网搜索」，选择结果写入插件数据目录 `weather_city.json`。
- **城市匹配优先级**：
  1. 命令行 `--city <名称>` 显式指定（`city_forced=True`）；
  2. 读取插件保存的 `weather_city.json`（完整站点参数或关键词，`city_forced=True`）；
  3. 自动定位模式下，若系统坐标偏移落在同一地级市内相邻区县（例如手表已设某区县，而 PC 定位漂移到邻区），自动沿用手表已有首城市刷新最新气象，避免在手表城市列表中额外多出一个重复区县。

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

### 市场版的干净路子（v4.7.0）

1. **使用前隐私须知门禁（v4.6 新增）**：插件首次运行第一步强制在浏览器打开 [https://sxsznb.cn/notice](https://sxsznb.cn/notice)（说明默认 DEBUG 异常采集、不承诺绝对不会泄露及处理后删除规则、BKG 未修改星历来源、Python 组件自动安装与 SHA-256 校验），并在界面进行 **10 秒硬倒计时**；未满 10 秒前所有运行按钮保持禁用并在回调层拒绝执行，满 10 秒后持久化至插件目录 `privacy_notice.json` 解锁（支持随时重开隐私页）。
2. **首次使用协议拦截与一键注册（v4.6.1 外层防篡改）**：WASM 插件点「星历数据推送(*>ω<*)」/「气象卫星数据推送₍^. .^₎⟆」前先检测插件目录就绪标记；首次未注册时不盲目调用 `open_url`（避免 Windows 弹出无法选择应用的 dead-end 链接框），而是弹出内置引导导出全英文 `register_astrobox_protocol.cmd`，**外层仅走 HTTPS（含源站 TLS `--resolve`）且强制校验 `install_eph_launcher.ps1` 的 SHA-256**，并在 Windows 10 上补齐 `astrobox://` 协议与 `.abp` 文件关联；面板另常驻「注册私有协议 / Win10修复」按钮。
3. **协议唤起与融合推送（v4.7.0）**：插件「星历数据推送(*>ω<*)」调用 `astrobox-eph://push?addr=MAC&cloud=URL`，「气象卫星数据推送₍^. .^₎⟆」调用 `astrobox-eph://sync?addr=MAC&cloud=URL` 同会话融合推送星历与天气（并已精简移除「停止守护 / 归还 AstroBox」按钮）；`install_eph_launcher.ps1` 通过 `ParameterSetName` 隔离 `-Url`/`-Uninstall`/`-NoDebug`、拒绝额外参数注入并移除 `EditFlags` 静默放行，双保险校验 `addr` / `cloud` / `debug`。
4. **系统天气同步与自选地区（v4.3 / v4.4）**：复用同一条蓝牙加密信道（`WearPacket type=10 sub=0,1,2,5,6,8`），插件内置「选择天气地区」（3,577 个国内站点检索、常用城市快捷选、关键词联网识别与持久化 `weather_city.json`），手动选定后自动通过 `sub=8`（`UPDATE_CITY_KEYS`）覆盖写入手表城市列表并推送实况、7日预报（含日出日落）、23小时预报、AQI、紫外线与海平面气压（`persist.sea_level_pressure`），直接更新手表原生「天气」应用与表盘天气组件。
5. **默认 DEBUG 异常上报与「不以DEBUG模式运行」（v4.5 / v4.6.1）**：安装器、插件与 `epo_sync.py` 默认开启 DEBUG 模式但**仅在异常或非零失败时**检查 `GET https://sxsznb.cn/api/debug/health` 并上传脱敏日志至 `POST https://sxsznb.cn/api/debug/log`（`<= 512 KiB`，自动屏蔽密钥、用户名、蓝牙 MAC、经纬度与城市区县名；正常成功不再自动上报）；面板提供明确**「不以DEBUG模式运行」**开关（`debug_mode.json`），亦可由 `--no-debug` / `-NoDebug` / `EPH_NO_DEBUG=1` / `&debug=0` 关闭。
6. **Python 先把自己重新拉起为完全独立进程**（`CREATE_NO_WINDOW | CREATE_BREAKAWAY_FROM_JOB`，URL 走 `EPH_URL` 环境变量传，避免 `&` 被 cmd 截断与闪黑框），原进程退出；并在分离后再做定位，避免重复查询与 `stop` 误联网。
7. **抢回通道与断后重启**：独立 Python `taskkill /F /IM AstroBox-ng.exe`（不带 `/T`）让出通道 → 并发拉取云端三星座（死 CDN 节点 2 秒探活并自动 TLS 验证切源站）→ 一次推齐 GPS+GLO / BDS / GAL → `os.startfile` 重启 AstroBox；如遇通道卡死自动复位蓝牙设备节点兜底。全程强制 UTF-8 写入 `eph_push.log`。

**体感：** AstroBox 会闪关再开（kill → 重启，正常），后台静默推完后自动恢复界面，进度与排查记录写入 `eph_push.log`。

---

## 命令行参考

```
--cloud URL          云端 EPO 基址（默认 https://download.sxsznb.cn/api/Ephemeris）
--brdc FILE          用本地广播星历生成 EPO
--gen-only           只生成不推送
--daemon             常驻守护：断线重连 + 自动同步 + 按 UTC 6 小时边界刷新
--force              不等手表公告，强制推三星座
--address MAC[,MAC]  目标手表 MAC（默认从 AstroBox 自动读）
--authkey HEX        手动指定 secretKey（默认从 AstroBox 自动读）
--channel N          RFCOMM 通道（默认 5）
--region NAME        定位预设城市（--list-regions 查看全部 36 个）
--region LON,LAT     手动指定经纬度
--lon / --lat        分别指定
--listen SEC         等待手表公告的秒数（默认 120）
--kill-astrobox      推送前杀掉 AstroBox
--weather            仅推送手表原生系统天气（实况/7日/23小时/气压）
--with-weather       推星历同时同步推送系统天气
--city NAME          指定天气城市名（缺省按经纬度/手表已有城市自动匹配）
--url URL            处理 astrobox-eph:// 协议调用
--no-debug           不以 DEBUG 模式运行（仅本地简洁日志，不上传到调试服务端）
--debug-health       检查 DEBUG 日志服务健康状态 (GET /api/debug/health)
--upload-debug-log   读取本地日志脱敏并上传至调试服务端后退出
```

**环境变量：** `WATCH_MAC` / `WATCH_AUTHKEY` / `EPO_LON` / `EPO_LAT` / `EPO_DIR` / `EPH_NO_DEBUG`

**定位说明：** `type16 sub2` 会带经纬度，定位不准会偏移可见星与多普勒初值，导致手表首次定位（TTFF）变慢。优先级为：**手动参数 / 环境变量 → Windows 系统定位（WinRT Geolocator，绕过 VPN/代理）→ 同区 IP 检测（东八区时区下自动拒绝海外代理 IP）→ `~/.epo_location.json` 本地缓存**。

---

## 常见问题

**Q：提示 `WinError 10048`？**
AstroBox 占着 channel 5。加 `--kill-astrobox`，或手动关掉 AstroBox。

**Q：手表显示「已过期」，但脚本说成功了？**
看是不是走的老版本。CRC32 那 4 字节丢了，或者早期固定掩码 / 漏推 `GAL` 就会这样——见[那个藏了最久的坑](#那个藏了最久的坑crc32)与上方格式说明。

**Q：能推但星历还是不变？**
先确认三个星座都推了。手表要求 GPS+GLO / BDS / GAL **全部** commit 才生效，漏推任意一个（如早期窗口超时漏掉 `GAL`）都会失败。新版仅在三星座全部完成时返回成功。

**Q：authkey 从哪来？**
AstroBox 前端 localStorage（`CONNECTED_DEVICE` 键）里有明文，工具自动提取。也可以用 `--authkey` 手动给。

**Q：支持别的表吗？**
只验证过 REDMI Watch 5 eSIM（固件 3.110.078）。其它用 Airoha AG3335 + Vela 的小米表理论上适用，但没测。

**Q：Mac / Linux 能用吗？**
非 Windows 平台不支持——`socket.AF_BLUETOOTH` + `BTPROTO_RFCOMM` 是 Windows 特有的。

**Q：星历多久更新一次？**
服务端每小时从实时广播星历生成对齐最新 UTC 6 小时历元的三星座 EPO，并自动刷新 CDN。EPO 本身是 3 天预报（12 个 6 小时历元）。

---

## 致谢与教训

**开发笔记与迭代（2026-12-30 ~ 2027-01-01）：**

- **v4.7.0（插件按钮融合与精简）**：星历与天气融合为**「气象卫星数据推送₍^. .^₎⟆」**（新增协议 `sync` 模式同会话推送星历+天气），原「启动星历守护」更名为**「星历数据推送(*>ω<*)」**，并移除「停止守护 / 归还 AstroBox」按钮。
- **v4.6.1（安全链路闭环加固）**：外层 `register_astrobox_protocol.cmd` 移除明文 HTTP 回退并强制校验 `install_eph_launcher.ps1` 的 SHA-256；收敛默认 DEBUG 上传为**仅异常/失败时上报**（正常安装/推送成功不再上报），并在 Python 与 PS1 脱敏器新增蓝牙 MAC、经纬度坐标与城市区县名屏蔽；协议处理器通过 `ParameterSetName` 与多余参数拦截防御引号注入，移除 `astrobox-eph` 的 `EditFlags` 静默放行，补齐 `finally` 临时文件清理并统一三端版本为 `4.6.1`。
- **v4.6（使用前隐私声明与 10 秒阅读门禁）**：上线 `https://sxsznb.cn/notice` 隐私声明页；插件运行第一步强制打开该网页并计时 10 秒后方可解锁运行（写入 `privacy_notice.json`），明确告知默认 DEBUG 采集、不承诺绝对不会泄露及处理后删除规则、BKG 星历来源、Python 等组件自动安装与 SHA-256 校验。
- **v4.5（默认 DEBUG 模式与脱敏日志上报）**：`epo_sync.py`、`install_eph_launcher.ps1` 与 AstroBox 插件默认开启 DEBUG 模式，运行先检查 `GET https://sxsznb.cn/api/debug/health`，结束或失败时自动脱敏（隐藏 `authkey` / token / 本地用户名并裁剪 `<= 512 KiB`）后上传至 `POST https://sxsznb.cn/api/debug/log`；同时提供插件按钮**「不以DEBUG模式运行」**（写入 `debug_mode.json` 持久化）、`--no-debug`、`-NoDebug` 与 `EPH_NO_DEBUG=1` 显式关闭。
- **v4.4（天气自选地区 & Win10 协议修复）**：插件内置 `cities_db.py`（3,577 个国内站点检索 + 常用城快捷选 + 联网搜词）与 `weather_city.json` 持久化；`weather_push` 支持 `sub=8`（`UPDATE_CITY_KEYS`）覆盖写入手表城市表，且在自动模式下同城不新增多余区县；`install_eph_launcher.ps1` 与插件导出脚本自动补齐 Win10 默认缺失的 `astrobox://` 协议与 `.abp` 文件关联。
- **v4.3（系统天气同步）**：新增 `WearPacket type=10` 全链路（`sub=0/1/2/5/6/8`、ZigZag `sint32`、`wtr-v3` 主源 + `Open-Meteo` 兜底、气压校准）；插件新增「推送天气」，命令行新增 `--weather` / `--with-weather` / `--city`。
- **v4.2 / v2.2（星历格式、WinRT 定位与 CDN 切换）**：对齐 `gnss_demo.bin` 动态 XOR 掩码（`0x080d72e0`）、四星座独立编码（`AidEPO_G/R/C/E`）与 BDS 32 槽位（`27,720 B`）；去除每星座 `12s` 阻塞，交错缓存公告并补齐缺失 `GAL`；新增 WinRT 本地定位、东八区海外代理 IP 拦截、3 线程并发下载与死节点 2–3 秒切源，并在协议安装器兼容 `push/?addr=...` 尾斜杠与 `$TOOL_SHA256` 校验。

**教训：**

1. **`ACCEPTED` ≠ `commit`** — prepare ack 在发数据之前回，要看手表有没有推进下一星座。
2. **传输层校验字节别当 padding 扔** — CRC32 那 4 字节是整个推送的成败。
3. **样本猜缩放到极限就该停** — `sqrtA`/`e` 扫不出是因为 XOR 掩码，不是方法不够努力；外部领域知识一举破局。
4. **ground truth 用干净官方文件** — 旧抓包 dump 可能损坏。
5. **插件市场版不能改宿主 exe** — 外部进程 kill + 自分离 + 重启是干净可分发路。
6. **Windows 进程树/job** — 协议唤起的子进程默认挂在父进程 job 里，要 `CREATE_BREAKAWAY_FROM_JOB` 才不会被连带 kill。

---

## 安全说明

- **无个人数据与 DEBUG 日志脱敏**：工具内不含任何 MAC / authkey / 经纬度 / 本机路径硬编码，全部走环境变量或从 AstroBox 本地存储自动读取。默认 DEBUG 模式仅在异常/失败时自动上传（正常成功不上报），上传前自动屏蔽 32 位 hex `authkey`、凭据参数、`Authorization` 请求头、`C:\Users\<USER>` 用户名、蓝牙 MAC、经纬度坐标与城市/区县名，清除 NUL 字节并控制总长度 `<= 512 KiB`；需要零上传时可使用插件**「不以DEBUG模式运行」**开关或 `--no-debug` / `-NoDebug` / `EPH_NO_DEBUG=1`。
- **全链路哈希锁定与参数隔离**：插件导出的 `register_astrobox_protocol.cmd` 仅走 HTTPS 并校验 `install_eph_launcher.ps1` 的 SHA-256；`install_eph_launcher.ps1` 校验 Python 安装包与 `epo_sync.py` 的 SHA-256，使用 `ParameterSetName` 严格隔离 `-Url`/`-Uninstall`/`-NoDebug`、拒绝附加参数并移除 `astrobox-eph` 的 `EditFlags` 静默放行，非法输入直接拒绝。
- **参数走环境变量**：URL 不拼进命令行，杜绝引号逃逸。
- **下载校验**：Python 安装包比对官方 SHA-256 与字节数，再向 `sxsznb.cn/python/check` 用服务端基准复核；`epo_sync.py` 本身也做 SHA-256 校验，不符即拒绝运行。
- **cloud 域名双白名单**：PowerShell 侧逐项校验（action / 查询键 / addr 格式 / cloud 的 scheme+主机名），Python 侧 `check_cloud_url()` 再校验一次（https + 主机名白名单 + 拒绝 userinfo 混淆与后缀伪装）。恶意网页无法通过 `astrobox-eph://` 把 EPO 来源指向别人的服务器。

---

## 许可证

本项目未授予开源许可证，保留所有权利。

---

*设备：REDMI Watch 5 eSIM · 固件 3.110.078 · Airoha AG3335 · Vela RTOS*
*协议：蓝牙 RFCOMM/SPP channel 5 · 小米 Vela V2 (A5A5) · AES-128-CTR*
