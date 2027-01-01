# REDMI Watch 5 eSIM 星历与系统天气自主推送

**不用小米运动健康，从公开广播星历生成 EPO 并对接双源气象数据，经蓝牙直接推送到手表，实现 GPS 秒定与原生系统天气同步。**

一套完整的逆向 + 生成 + 推送工具链，含一个可上架 AstroBox 插件市场的薄启动器插件（内置 3,577 个国内站点地区选择），和一个零散依赖（仅需 `pycryptodome`）的 Python 单文件工具。

## 下载

- **一键安装器** `install_eph_launcher.ps1`（约 40 KB，自动装 Python + 依赖、注册协议与 Win10 私有链）→ [download.sxsznb.cn/install_eph_launcher.ps1](https://download.sxsznb.cn/install_eph_launcher.ps1)
- **单文件工具** `epo_sync.py`（约 194 KB，内联全部依赖，支持星历 + 系统天气推送）→ [download.sxsznb.cn/ephemeris/epo_sync.py](https://download.sxsznb.cn/ephemeris/epo_sync.py)

SHA-256：安装器 `05091b9035e78db1…` / 工具 `e5c1fe13727c7cb5…`。安装器内置工具 hash 校验（`e5c1fe13727c7cb5adc39c9e5eb908240868f941cf10e411de86e9fda917d2c6`），下到篡改版会直接拒绝运行。

---

## 目录

- [下载](#下载)
- [一、这个项目在干什么](#一这个项目在干什么)
- [二、起点：一块手表和一个念想](#二起点一块手表和一个念想)
- [三、逆向之路](#三逆向之路)
- [四、EPO 文件格式](#四epo-文件格式)
- [五、brdc2epo：从广播星历造 EPO](#五brdc2epo从广播星历造-epo)
- [六、推送协议](#六推送协议)
- [七、那个藏了最久的坑：CRC32](#七那个藏了最久的坑crc32)
- [八、系统天气协议与地区同步（WearPacket type=10）](#八系统天气协议与地区同步wearpacket-type10)
- [九、AstroBox 插件路线](#九astrobox-插件路线)
- [十、怎么用](#十怎么用)
- [十一、文件清单](#十一文件清单)
- [十二、教训](#十二教训)

---

## 一、这个项目在干什么

REDMI Watch 5 eSIM（固件 3.110.078，Airoha AG3335 GNSS 芯片，Vela RTOS）靠 **EPO（Extended Prediction Orbit，扩展预报轨道）** 文件加速 GPS 定位。EPO 是 3 天有效的卫星轨道预报，手表平时由「小米运动健康」App 同步下发。

EPO 一旦过期，手表户外跑步就要冷启动搜星，慢则几分钟。本项目的目标：

> **绕开小米运动健康，自己给手表喂新鲜 EPO 与系统天气。**

最终做到两条完整业务能力：
1. **EPO 星历推送**：云端拉取服务端每小时生成的三个 `.dat`（`--cloud`），也可从公开广播星历（RINEX）本地自建 `brdc2epo`。
2. **原生系统天气推送（`WearPacket type=10`）**：经同一条 AES-128-CTR 加密蓝牙信道推送实况、7 日预报（含日出日落）、23 小时预报、AQI 与海平面气压校准，支持插件内 **3,577 个国内站点自选地区**。

推送载体也有两种：命令行 Python 工具，或 AstroBox 插件市场里的一键插件。

---

## 二、起点：一块手表和一个念想

最初只有一句「继续推星历进度」和两个文件夹：抓包数据（`星历数据包/`）和一堆逆向脚本（`cl/`）。

已知线索：
- 手表与手机走 **蓝牙经典 RFCOMM/SPP**，私有 **A5A5 帧**协议。
- 抓包里有 48,404 字节的星历数据包（subtype 03），144 字节步长。
- 卡点一堆：AstroBox 的 API 只能发 protobuf、Windows 原生 RFCOMM 连上但手表不说话、Termux 没有 `AF_BLUETOOTH`……

第一个真正的突破是发现 **Windows 的 `socket.AF_BLUETOOTH` 能连上手表的 RFCOMM channel 5**。路通了，剩下的是把协议一字一字啃出来。

---

## 三、逆向之路

### 3.1 帧与协议（V2）

对照 Gadgetbridge 源码 + 蓝牙 HCI 抓包，还原出 V2 协议：

- **帧格式**：`A5 A5` 前导 + grp/cmd + 长度(LE16) + payload + **CRC-16/ARC** 校验。
- **会话协商**：`SessionConfig` TLV（START_REQUEST/RESPONSE），协商版本、最大包、发送窗口。
- **通道复用**：chan 1 = 业务命令（加密），chan 2 = 大数据（星历，明文）。
- **ARQ**：go-back-N 滑动窗口，ACK/NACK。

### 3.2 认证与加密

- **authkey**：16 字节密钥，首次官方配对时由小米服务器生成，存在手机 App 里。
  - 后来发现 **AstroBox 前端 localStorage（leveldb）的 `CONNECTED_DEVICE` 里就有明文**，`astrobox_authkey.py` 直接提取，不用抓包不用 root。
- **密钥派生**：`HMAC-SHA256(key=phoneNonce+watchNonce, msg=authkey)` → counter-mode 展开 64 字节 → `[decKey:16][encKey:16][decNonce:4][encNonce:4]`。
- **握手**：`CMD_NONCE`(type1,sub26) 交换 nonce → 派生 → 验手表 HMAC → `CMD_AUTH`(sub27) 发 `encryptedNonces=HMAC(encKey, pn+wn)` + `encryptedDeviceInfo` → 手表 `DeviceConfirm{status=1}`。
- **业务加密**：V2 = **AES-128-CTR，key=IV=encKey**，没有独立 counter 字段（曾误以为密文前 2 字节是 counter，其实那就是密文）。

### 3.3 踩过的坑（每一个都卡了很久）

| 坑 | 真相 |
|---|---|
| 手表 ACK 每个帧但认证服务不响应 | **protobuf tag 多字节 varint**：field≥16 时 tag≥128 要两字节，原来当单字节写 → 手表解析成未知字段忽略 |
| RFCOMM 连上但手表不说话 | 不是信用流控 bug，是要发正确的 A5A5 协议帧；后来发现应用层信用节流是双重计算，交给 OS socket 即可 |
| DATA 帧序号 | 从 0 起，SessionConfig 不占 DATA 序号 |
| 双接收线程抢帧 | 幂等化接收线程 |
| 加密通道 counter | V2 业务是 AES-CTR key=IV，无独立 counter |

---

## 四、EPO 文件格式

Airoha AG3335 用的是 **MediaTek 标准 EPO 格式**。每条卫星记录 **72 字节 = 18 个小端 u32 字 `W[0..17]`**：

| 字 | 含义 |
|---|---|
| `W[0]` | `(SVID << 24) \| GPS_Hour`（GPS_Hour = 自 1980-01-06 起的小时数，低 24 位）|
| `W[1]` hi16 | **per-file 日期计数器**（见下）；lo16 = 修正项 |
| `W[2]` hi16 | `toc/16`（周秒）；lo12 = **af1**（钟漂，×2^-43）|
| `W[5]` hi16 | `toe/16`（周秒）|
| `W[8]` lo24 | **OmegaDot**（升交点赤经率，×pi×2^-43）|
| `W[9]` | **M0**（平近点角，×pi×2^-31）|
| `W[10]` | **e**（偏心率，×2^-33）|
| `W[11]` | **sqrtA**（半长轴平方根，×2^-19）|
| `W[12]` | **Omega0**（升交点赤经，×pi×2^-31）|
| `W[13]` | **i0**（轨道倾角，×pi×2^-31）|
| `W[14]` | **omega**（近地点幅角，×pi×2^-31，**不做 XOR 掩码**）|
| `W[15]/W[16]` | 状态/健康标志 |
| `W[17]` | **`W[0]^W[1]^...^W[16]`（32 位异或校验，不是 CRC32！）** |

**关键编码细节（已对照固件 `gnss_demo.bin` 与真机抓包修正）：**

1. **动态 XOR 掩码（`0x080d72e0`）**：`W[2]~W[13]` 存储时并非固定掩码 `0x070E31C6`，而是按 `SVID`（`W[0]>>24`）与 `b15 = W[15] & 0xff` 动态异或：
   ```python
   b15 = W[15] & 0xff
   inv = (~b15) & 0xff
   mask = 0 if b15 == 0 else ((b15 << 22) | ((inv ^ svid) << 12) | (inv << 1))
   ```
   固定掩码 `0x070E31C6` 仅对应 `b15=0x1c, svid=0` 的空记录特例；所有带卫星号的实星记录都要按 `SVID` 参与计算，且 `W[17]` 在施加动态掩码**之后**对 `W[0..16]` 异或校验。

2. **四星座独立编码与批次计数（`AidEPO_G / R / C / E`）**：
   - **GPS + GLO（`AidEPO_G`）**：`W[1]` hi16 为非零 6-bit 批次号 `(batch6 << 2)`；GLONASS 由 PZ-90 状态矢量拟合平均开普勒轨道生成。
   - **Galileo（`AidEPO_E`）**：`af0`（31-bit）存 `W[7]`，`af1`（21-bit）存 `W[15]`。
   - **BeiDou（`AidEPO_C`）**：独立位域打包，包含 BDT/GPST 14s 时差与 `OMEGA_E * 14` 修正、`t8 = tow//8`、`W[1][31:24]` 8-bit `bds_iod` 批次号，不与 GPS 共用模板。
   - `W[2]hi=W[5]hi=周秒//16` 逐历元 +6h 递增。

**文件排布：**
- GPS+GLONASS（`EPO_GR_3_1.DAT`）：`48,384 B`，**无头**，12 历元 × 56 槽（GPS 1-32 + GLO 65-88）。
- BeiDou（`EPO_BDS_3.DAT`）：`27,720 B`，**72 字节头**（`W0=ff000003`）+ 12 历元 × 32 槽（共 385 条记录）。
- Galileo（`EPO_GAL_3.DAT`）：`24,264 B`，**72 字节头**（`W0=fe000000`）+ 12 历元 × 28 槽（共 337 条记录）。
- 推送时外面再包一层容器：`md5(16) + size(LE32) + EPO`（见第七节）。

> 卫星编号：GPS 1-32，GLONASS 65-88，Galileo 101-136，BeiDou 201-254。

---

## 五、brdc2epo：从广播星历造 EPO

有了格式，就能从公开广播星历（RINEX NAV）自己造 EPO——这也是服务端每小时在做的事：

1. **解析 RINEX**（`rinex_nav.py`）：GPS/GAL/BDS 8 行/记录（开普勒根数），GLONASS 4 行/记录（XYZ 位置速度）。支持 `.gz` 直读（zlib 第一 member，容忍服务器尾部追加的 HTML）。
2. **轨道预报与编码**（`brdc2epo.py` / `generate_multi.py`）：按各星座真实重力常数（`MU_GPS` / `MU_GAL` / `MU_BDS` / `MU_GLO`）将元素传播至对齐 UTC 6 小时边界的 12 个历元；GLONASS 经 RK4 / PZ-90 平均开普勒拟合；BDS/GAL 分别按 `AidEPO_C` / `AidEPO_E` 独立封包。
3. **动态 XOR 掩码 + W17 异或校验**，自检 GPS+GLO 672/672、BDS 385/385、GAL 337/337 全过。

**数据源（推荐，已实际跑通）**：服务端每小时从实时滚动广播（备选武大 IGS FTP）抓取，生成对齐最新 UTC 6 小时历元的 EPO 并刷新阿里云 CDN，分发到：
https://download.sxsznb.cn/api/Ephemeris/{gps,bds,gal}

`epo_sync.py --cloud <URL>` 直接拉取成品即可，**使用者侧不需要联网取 RINEX，也不需要本地生成**。

> 数据链路：BKG 源站 → 定时抓取 → 生成三个 .dat + manifest（含 md5）
> → `download.sxsznb.cn` 分发 → `epo_sync.py` 下载后做 XOR 自检 → 推手表。

**备用路径（可离线自建）**：若你的网络环境能直接访问 IGS，且希望完全不依赖本项目服务端，
可以用本地 RINEX 自己造 EPO：

1. 取一份 IGS 混合广播 `BRDC00IGS_R_YYYYDDD0000_01D_MN.rnx.gz`（`igs.gnsswhu.cn` /
   `data.bdsmart.cn` / `cddis.nasa.gov` 任选可访问的一家），或 BKG 的 `_15M_` 短文件。
2. 用 `--brdc <file>` 或 `--use-files`：

```bash
python epo_sync.py --brdc BRDC00IGS_R_20263330000_01D_MN.rnx.gz
```

工具会用 rinex_nav 解析、brdc2epo 生成三星座 EPO，校验通过后直接推送。
两条路径产出的 EPO 格式完全一致（同一套 72 字节记录 + XOR 掩码 + W17 校验）， 区别只在于「谁去取广播星历」。主路径省事，备用路径自持。

> 一度以为 brdc2epo 不可行（sqrtA/e 怎么扫都扫不出），是 XOR 掩码的发现让它起死回生。**真表验证：自生成 EPO 推送后手表显示「100% 有效」。**

---

## 六、推送协议

完整链路（`epo_sync.py` / `push_eph.py`）：

```
RFCOMM connect (channel 5)
  → SessionConfig 协商
  → 认证握手 (CMD_NONCE → 派生 → CMD_AUTH → DeviceConfirm)
  → type16 sub2 (GnssSetTimeLocation: 会话首个 prepare 前注入一次 UTC 时间 + 经纬度)
  → 等手表 type16 sub1 公告 (announce, "airoha_elpo", 星座 1/2/3)
  → DataUpload prepare (type22 sub0: md5 + size)
  → 手表 ack (errno=0, chunkSize=16384)
  → chan2 明文分块发 EPO (带 CRC32, 见第七节)
  → 缓存交错到达的下一星座公告并连续推送，并对未公告星座立即补齐
  → 三星座 (GPS+GLO / BDS / GAL) 全部 commit → 统一短驻留落盘确认 → 手表「星历更新完成」
```

- **announce 驱动 + 缺漏自动补齐**：手表主动公告要哪个星座，工具跟推并实时缓存等待期间收到的 `type16 sub1` 公告（`wait_cmd` 不再丢弃，`drain_watch_cmds` 收到公告即刻退出而非死等 12s）；若手表未全部公告（如仅公告 0/1/2 个星座），短窗口后立即强制补推缺失星座，仅当 3 星座全部完成时才返回成功。
- **显示机制**：手表星历页显示 `f(手表时钟, 活跃EPO到期时间)`，上限 3 天（最高显示「2天23小时」）。

---

## 七、那个藏了最久的坑：CRC32

**症状**：prepare 回 `errno=0`、三块全发完、脚本以为成功，但手表 UI 一直「已过期」，只重复公告 GPS，不推进下一星座。官方 EPO 走同样流程也失败。

**根因**：`framing_gen.py` 把 chan2 数据流**末尾 4 字节标准 CRC32** 当成「私有 padding」扔了（`pad=b''`）。手表收完算 CRC32 不通过 → **静默丢弃整个文件** → 不 commit。而 prepare 的 `errno=0` 是在发数据**之前**回的，所以脚本一直误判成功。

**真实 chan2 格式**（对抓包 33/33 次传输逐字节验证全过）：

```
payload = data_type(BE16, 2B) + md5(16B) + size(LE32, 4B) + epo(size B)
stream  = payload + crc32(payload)        ← 末尾这 4 字节是关键 (LE32)
分块    : stream 按 (chunk_size-4)=16380 切片,
          每片前加 4 字节头 struct.pack('<HH', 总块数, 序号_1起)
```

- GPS（data_type=1）头 `03 00 01 00`（total=3, idx=1），3 块 `[16384, 16384, 15654]`。
- BDS（data_type=3）头 `02 00 01 00`，2 块 `[16384, 11370]`；GAL（data_type=5）头 `02 00 01 00`，2 块 `[16384, 7914]`。

修好 CRC32 后，官方 EPO 和自生成 EPO 推送都「100% 有效」。**教训：ACCEPTED ≠ commit；传输层的校验字节别当垃圾扔。**

---

## 八、系统天气协议与地区同步（WearPacket type=10）

手表原生「天气」应用和表盘组件复用与星历完全相同的 `RFCOMM ch=5 -> A5A5(V2) -> AES-128-CTR` 加密会话（`chan 1`），通过 `WearPacket`（`type = 10`）完成城市表同步和三段天气推送（`weather_push.py`）。

### 8.1 子指令与推送流程

| 子指令 (`field 2`) | 含义 | 说明 |
|---|---|---|
| `sub=5` | 查询手表城市列表 | 读取手表已绑定的 `[(locationKey, cityName), ...]` |
| `sub=8` | 覆盖更新城市列表 (`UPDATE_CITY_KEYS`) | 手动选择地区且首城市不一致时调用，`ack f100=0` |
| `sub=6` | 添加/绑定城市 (`ADD_CITY_KEY`) | 常规新增或 `sub=8` 未通过时的兜底写入 |
| `sub=0` | 推送实时天气 (`LATEST_WEATHER`) | 天气码(`sint32`)、温度(`℃`)、湿度(`%`)、风向/风级、UV(`SPF0~50`)、AQI、海平面气压(Pa) |
| `sub=1` | 推送未来 7 日预报 (`DAILY_FORECAST`) | 每日 AQI、早晚天气码(`w_from`/`w_to`)、高低温、日出日落 ISO 时间 |
| `sub=2` | 推送未来 23 小时预报 (`HOURLY_FORECAST`) | 逐小时天气码、温度、风向风级、AQI |

### 8.2 编码细节与固件对齐

- **ZigZag `sint32` 编码**：温度、天气码、湿度、风力等级、UV、AQI 数值均为 Protobuf `sint32`；海平面气压（`pressure_pa`）以 `float` 写入 `field 9`，供手表同步 `persist.sea_level_pressure` 校准气压计/高度计。
- **`WeatherID` 元信息**：含本地时区 ISO-8601 `pub_time`、地级市短名 `city`（解析 `affiliation` 并剥离末尾「市」字）、区县名 `district`、`location_key`（如 `weathercn:101010100`）与版本标记 `1`。
- **物理量换算**：风速（km/h）按蒲福风力表转换为 `0..12` 级；UV 映射为 `SPF0/15/30/50`；AQI 映射为「优 / 良 / 轻度污染 / 中度污染 / 重度污染 / 严重污染」。

### 8.3 双气象数据源与防代理请求链路

1. **主数据源（Xiaomi `wtr-v3`）**：调用 `weatherapi.market.xiaomi.com/wtr-v3/location/city/{search,geo}` 与 `/v3/weather/all`，直接获取官方天气码、23 小时、日出日落、AQI 与实况气压。
2. **全球兜底（Open-Meteo）**：`wtr-v3` 异常或海外区域时并发拉取 `api.open-meteo.com/v1/forecast` 与 `air-quality-api.open-meteo.com/v1/air-quality`，并通过 `_WMO_TO_MI` 将 WMO 天气码对齐手表固件天气码表。
3. **三段式网络请求**：优先跳过系统代理直连（规避 Windows 无效 `socks5://` 环境变量报错），再回退系统代理，最后调用支持 SOCKS5 的 `curl.exe`。

### 8.4 自选地区与同城防重复（v4.4）

- 插件内置 `cities_db.py`（zlib 压缩 **3,577 个**国内气象站点表，支持中英文/拼音/ID 搜索）、9 个快捷城市与关键词联网识别，选中结果保存为插件目录 `weather_city.json`。
- 推送优先级：`--city` 命令行 > 插件 `weather_city.json`（`city_forced=True` 触发 `sub=8` 替换首城市） > 自动定位模式（若系统定位漂移到同一地级市相邻区县，自动沿用手表原有首城市刷新天气，避免额外新增重复区县）。

---

## 九、AstroBox 插件路线

命令行工具要手动跑，不利于大规模。用户想上架 **AstroBox 插件市场**（用户本人就是 AstroBox 插件作者，代表作 Xiaomi Watch Time Sync）。

### 9.1 插件能力的边界（实测）

AstroBox 插件是 WASM（componentize-py，Python→WASM），宿主 API：
- `transport.from_json/send`：**只能发 protobuf 命令**（SARv2 信封），发不了原始 mass 字节。
- `queue.add-resource-to-queue`：只排安装队列（表盘/固件/快应用），**无星历类型**，插件插不进 prepare/分片。
- WASM 沙箱**无蓝牙 socket API**。
- `device.disconnect-device`、`register-transport-recv`、`dialog.open-url` 可用。

**结论：插件自己发不了星历数据。** 但它可以当**薄启动器**：按钮 → 唤起外部 Python 工具干推送。

### 9.2 AstroBox 2.2.6 的 disconnect bug

插件 `disconnect_device` 宿主 eval 的是 `miwear_disconnect`，但前端注册的命令名是 `device_disconnect` → **断开静默失败**，外部工具抢不到 channel 5（`WinError 10048`）。这是 AstroBox 自身的 bug（两命令名同长 17 字符，可二进制补丁，但市场版不能改宿主 exe）。

### 9.3 市场版方案：外部 Python kill + 自分离 + Win10 协议自引导 + 融合推送 / 隐私门禁（v4.7.0）

不打补丁的干净路（可上架）：

1. **使用前隐私须知门禁（v4.6 新增）**：插件首次运行第一步必须打开 [https://sxsznb.cn/notice](https://sxsznb.cn/notice) 并等待满 **10 秒**后才能运行（插件面板内置实时 10 秒倒计时，未满 10 秒时禁用运行按钮并在回调层强制拦截，满 10 秒后写入插件目录 `privacy_notice.json` 解锁）。网页与面板明确告知默认 DEBUG 异常采集、不承诺绝对不会泄露及处理后删除、BKG 未修改星历来源、Python 等自动安装与 SHA-256 校验。
2. **首次使用私有协议自引导（v4.6.1 外层 SHA-256 锁定）**：插件内置「注册私有协议 / Win10修复」与首次启动拦截检查（`launcher_ready.flag`）。未初始化时点「星历数据推送(*>ω<*)」或「气象卫星数据推送₍^. .^₎⟆」不再盲调系统 URL 打开器，而是通过 `dialog.show_dialog` 导出全英文 `register_astrobox_protocol.cmd`，**外层仅走 HTTPS（含 `--resolve` 源站 TLS）并校验 `install_eph_launcher.ps1` 的 SHA-256**，同时在 Windows 10 上补齐 `astrobox://` 协议与 `.abp` 文件关联。
3. **协议唤起与融合推送（v4.7.0）**：插件「星历数据推送(*>ω<*)」唤起 `astrobox-eph://push?addr=MAC&cloud=URL`，「气象卫星数据推送₍^. .^₎⟆」唤起 `astrobox-eph://sync?addr=MAC&cloud=URL`（同会话融合推送星历与天气），并已精简删除「停止守护 / 归还 AstroBox」按钮；`install_eph_launcher.ps1` 使用 `ParameterSetName` 隔离 `-Url` / `-Uninstall` / `-NoDebug`、拒绝附加参数与空白引号并移除 `astrobox-eph` 的 `EditFlags` 静默放行，白名单校验 `addr` / `cloud` / `debug`。
4. **天气地区选择器（v4.4 新增）**：插件面板内置「选择天气地区」，内嵌 3,577 个国内气象站点检索（支持区县/城市/拼音/弹窗搜索）、常用城市快捷切换及任意关键词联网识别，选中后保存至插件目录 `weather_city.json`，外部工具自动读取并通过 `sub=8`（`UPDATE_CITY_KEYS`）覆盖手表城市列表，避免 PC 定位偏差导致推送错区县。
5. **默认 DEBUG 异常上报与「不以DEBUG模式运行」（v4.5 / v4.6.1）**：默认 DEBUG 模式仅在**异常或失败（非零退出）时**检查 `GET https://sxsznb.cn/api/debug/health` 并上传脱敏日志至 `https://sxsznb.cn/api/debug/log`（`<= 512 KiB`，自动屏蔽密钥、用户名、蓝牙 MAC、经纬度与城市区县名；正常成功不上报）；面板展示当前模式并提供**「不以DEBUG模式运行」**开关（`debug_mode.json`），亦可由 `--no-debug` / `-NoDebug` / `EPH_NO_DEBUG=1` 关闭。
6. **Python 先把自己重新拉起为完全独立进程**（`CREATE_NO_WINDOW | CREATE_BREAKAWAY_FROM_JOB`，URL 走 `EPH_URL` 环境变量传避免 `&` 截断及黑框闪屏），原进程退出；分离后再做本地定位，避免重复探测和 `stop` 误联网。
7. **抢回通道与断后重启**：独立 Python `taskkill /F /IM AstroBox-ng.exe`（不带 `/T`）让出通道 → 星历模式并发拉取云端三星座（死 CDN 节点 2 秒探活切 TLS 验证源站）推齐 GPS+GLO / BDS / GAL；天气模式走同一条加密 `WearPacket type=10` 通道先查/更新城市列表（`sub=5/6/8`）再发 `sub=0/1/2` 更新手表原生「天气」应用（实况/7日/23小时/AQI/气压）→ 完事 `os.startfile` 重启 AstroBox；如遇通道卡死自动复位蓝牙设备节点兜底。
8. **本地日志**：全程强制 UTF-8 写入 `eph_push.log`。

AstroBox 会**闪关再开**（kill→重启，正常），后台自动推完并恢复 AstroBox，插件 wasm 不碰宿主，可分发。

---

## 十、怎么用

### 10.1 Python 单文件（推荐，零散依赖）

根目录 `epo_sync.py`（或与之一致的 `Python单文件/epo_sync.py`）已内联全部模块，只需 Python 3.10+ 和 `pycryptodome`：

```bash
pip install pycryptodome

# 云端 EPO（默认，每小时对齐更新）
python epo_sync.py --cloud https://download.sxsznb.cn/api/Ephemeris

# 例：本地生成路径（需要先自行下载广播文件）
python epo_sync.py --brdc BRDC00IGS_R_20263330000_01D_MN.rnx.gz

# 只生成不推
python epo_sync.py --gen-only --brdc latest.rnx

# 常驻守护（断线重连 + 抓手表自动同步 + 按 UTC 6 小时边界刷新）
python epo_sync.py --daemon

# 多表批量
python epo_sync.py --address MAC1,MAC2 --cloud https://download.sxsznb.cn/api/Ephemeris

# 强制推（不等手表公告）
python epo_sync.py --force --cloud https://download.sxsznb.cn/api/Ephemeris

# 只推送手表系统天气（实况 + 7日 + 23小时 + AQI + 气压）
python epo_sync.py --weather

# 星历 + 天气一起推送（可用 --city 指定城市）
python epo_sync.py --with-weather --city 成都 --cloud https://download.sxsznb.cn/api/Ephemeris

# 不以 DEBUG 模式运行（仅本地简洁日志，不上传调试日志）
python epo_sync.py --no-debug --cloud https://download.sxsznb.cn/api/Ephemeris

# DEBUG 服务健康检查 / 手动上传本地脱敏日志
python epo_sync.py --debug-health
python epo_sync.py --upload-debug-log
```

authkey 与手表 MAC 默认自动从 AstroBox 本地存储提取（也可用 `--authkey` / `--address` 手动指定）。

### 10.2 AstroBox 插件（一键）

1. 从 [GitHub Releases](https://github.com/sxsznb/Xiaomi-Watch-Ephemeris-Sync/releases/latest) 下载并导入最新版 `.abp`（当前 v4.7.0；或把 `AstroBox插件/` 放进 AstroBox 插件目录 `%APPDATA%\moe.astralsight.astrobox\plugins\Xiaomi Watch Ephemeris Sync\`，含 `manifest.json` + `plugin.wasm` + `icon.png`）。
2. **使用前隐私声明（10 秒门禁）**：首次打开插件界面时，第一步会自动打开 [https://sxsznb.cn/notice](https://sxsznb.cn/notice) 并开始 10 秒倒计时；满 10 秒后自动解锁插件运行权限。
3. **首次注册私有协议（二选一）**：
   - **插件内直接导出**：打开插件点「星历数据推送(*>ω<*)」「气象卫星数据推送₍^. .^₎⟆」或「注册私有协议 / Win10修复」，按提示点「保存注册脚本 (.cmd)」保存 `register_astrobox_protocol.cmd` 后双击运行；脚本会自动拉取 `install_eph_launcher.ps1` 并完成全部注册。
   - **命令行安装**：也可直接运行一次 `install_eph_launcher.ps1`（自动检测 Python，没有就按 CPU 架构下载 `python-3.14.10` 并静默安装；再装 `pycryptodome`；注册 `astrobox-eph://` 协议，并在 Windows 10 上自动修复默认缺失的 `astrobox://` 私有协议与 `.abp` 文件关联，同时写入就绪标记）：
     ```powershell
     powershell -ExecutionPolicy Bypass -File .\install_eph_launcher.ps1
     # 如明确不以 DEBUG 模式运行（不上传安装日志）：
     powershell -ExecutionPolicy Bypass -File .\install_eph_launcher.ps1 -NoDebug
     ```
   Python 下载源（按架构自动选，校验官方 SHA-256 与字节数，并在需要时经 `sxsznb.cn/python/check` 复核）：
   - `https://download.sxsznb.cn/python/`
   - `https://www.python.org/ftp/python/`
   - 兜底：`https://python.xn--i0vn2h5xj.cn/` / `http://8.156.42.220:18080/python/`
   `epo_sync.py` 工具下载同样先做 SHA-256 校验，并对 `download.sxsznb.cn` 不可达 CDN 节点做 3 秒快速切换。
4. 在「Xiaomi Watch Ephemeris Sync」插件中可先点「选择天气地区」搜选具体区县，再点**「星历数据推送(*>ω<*)」**（推星历）或**「气象卫星数据推送₍^. .^₎⟆」**（同会话融合推送星历与天气）（若之前已手动运行过老版脚本，首次提示时点「已注册，直接启动」即可）。插件默认处于 DEBUG 模式（仅异常/失败时上报脱敏日志至 `sxsznb.cn`），需关闭时可直接点面板中的**「不以DEBUG模式运行」**。
5. 工具自动 kill AstroBox → 推齐三星座 → 重启 AstroBox，手表星历即更新。

卸载协议：`install_eph_launcher.ps1 -Uninstall`；非 DEBUG 模式运行安装器：`install_eph_launcher.ps1 -NoDebug`。

### 10.3 自己重建插件 wasm（可选）

```bash
pip install componentize-py
cd AstroBox插件
componentize-py -d wit -w psys-world-v4 componentize app -p src -o plugin.wasm
```

---

## 十一、文件清单

```
仓库根目录/
├─ README.md                  # 项目总说明
├─ epo_sync.py                # 命令行主入口 (内联全部依赖, 约 194 KB, 含星历+天气+DEBUG异常上报)
├─ install_eph_launcher.ps1   # 前置安装: 检测/装Python+pycryptodome, 注册协议与Win10私有链
├─ Python单文件/
│  └─ epo_sync.py             # 与根目录一致的安装器工作镜像
├─ AstroBox插件/
│  ├─ manifest.json           # 插件清单 (v4.7.0, api_level 4, wasi 3, permissions[device])
│  ├─ plugin.wasm             # 编译好的插件
│  ├─ icon.png
│  ├─ README.md               # 插件说明
│  ├─ src/
│  │  ├─ app.py               # 插件源码 (componentize-py)
│  │  └─ cities_db.py         # 国内 3,577 个气象站点压缩检索库
│  └─ wit/                    # WIT 接口定义 (宿主/插件)
├─ docs/                      # 排障记录与发布归档说明
└─ archive/research/          # 01_推送工具～07_固件: 研发过程归档
```

`epo_sync.py` 内联的模块：`xiaomi_auth`（加密）、`xiaomi_spp`（帧）、`rfcomm_client`（RFCOMM）、`xiaomi_session`（会话/认证）、`push_eph`（推送编排）、`framing_gen`（CRC32 分块）、`brdc2epo`/`generate_multi`（四星座 EPO 生成）、`rinex_nav`（RINEX 解析）、`analyze_capture`（protobuf 解码）、`astrobox_authkey`（authkey 提取）、`geo_lookup`（Windows 系统定位与代理防护）、`weather_push`（系统天气拉取与 `type=10` 推送）。

---

## 十二、教训

EPO 结构与 XOR 掩码来自固件逆向及公开论文，CRC32 与 2026-12-30 四星座动态掩码/推送竞态的根因均是逐字节对照真机抓包与反汇编定位的，插件路线的边界靠实测确认。

**教训**：
1. **ACCEPTED ≠ commit**：prepare ack 在发数据之前回，要看手表是否推进下一星座/显示是否有效。
2. **传输层校验字节别当 padding 扔**：CRC32 那 4 字节是整个推送成败的关键。
3. **样本猜缩放/盲反汇编到极限就该停**：`sqrtA`/`e` 扫不出、后续实星被芯片拒收，核心都在动态 XOR 掩码而非单一常数。
4. **ground truth 用干净官方文件**：旧抓包 dump 可能损坏（`ephem_A_old.dump` 后半是垃圾内存）。
5. **插件市场版不能改宿主 exe**：外部进程 kill + 自分离 + 重启是干净可分发路。
6. **Windows 进程树/job**：协议唤起的子进程默认挂在父进程 job 里，要 `CREATE_BREAKAWAY_FROM_JOB` 自分离才不会被连带 kill。

---

*设备：REDMI Watch 5 eSIM · 固件 3.110.078 · Airoha AG3335 · Vela RTOS*
*协议：蓝牙 RFCOMM/SPP channel 5 · 小米 Vela V2 (A5A5) · AES-128-CTR*

## v2 安全加固 (2026-12-01 / 12-30 更新)

- **外层引导校验与协议防护（v4.6.1）**: 插件导出的 `register_astrobox_protocol.cmd` 取消明文 HTTP 回退，对下载/缓存/同目录 `install_eph_launcher.ps1` 强制校验 SHA-256；`install_eph_launcher.ps1` 通过 `ParameterSetName` 隔离 `-Url` / `-Uninstall` / `-NoDebug`、拒绝附加参数注入及引号空白，并移除 `astrobox-eph` 的 `EditFlags` 静默放行，且所有临时下载/校验脚本改用 `try/finally` 自动清理。
- **下载校验**: Python 安装包比对 python.org 官方 SHA-256 + 字节数, 再向
  https://sxsznb.cn/python/check 用服务端基准复核; epo_sync.py 本身也做 SHA-256 校验
  (当前 `e5c1fe13727c7cb5adc39c9e5eb908240868f941cf10e411de86e9fda917d2c6`), 不符即拒绝运行。
- **cloud 域名双白名单**: PowerShell 侧逐项校验协议参数 (action / 查询键 / addr 格式 /
  cloud 的 scheme+主机名 / debug 开关), Python 侧 `check_cloud_url()` 再校验一次 (https + 主机名白名单 +
  拒绝 userinfo 混淆与后缀伪装)。恶意网页无法通过 `astrobox-eph://` 把 EPO 来源指向
  别人的服务器。
- **无个人数据与 DEBUG 脱敏上传**: 工具内不含任何 MAC / authkey / 经纬度 / 本机路径硬编码, 全部走
  WATCH_MAC / WATCH_AUTHKEY / EPO_LON / EPO_LAT / EPO_DIR / EPH_NO_DEBUG 环境变量,
  默认从 AstroBox 本地存储自动读取设备信息。默认 DEBUG 模式仅在**异常或失败时**向 `https://sxsznb.cn/api/debug/log`
  自动上传（正常成功不上报），上传前自动剥离 NUL 字节、屏蔽 32 位 hex `authkey` / 凭据参数 / `Authorization` /
  `C:\Users\<USER>` 用户名、蓝牙 MAC、经纬度坐标与城市/区县名并截断至 `<= 512 KiB`；用户亦可点插件「不以DEBUG模式运行」或加 `--no-debug` / `-NoDebug` / `EPH_NO_DEBUG=1` 彻底禁用上传。

**更新注意**: .ps1 内写死了 epo_sync.py 的 SHA-256。更新 epo_sync.py 时必须同步发布
新版 .ps1, 否则旧启动器会把新工具判为被篡改而拒绝运行。

## 定位 (经纬度) — v2.1 / v2.2

星历推送里 `type16 sub2` 会带经纬度, 定位不准会偏移可见星与多普勒初值, 让手表首次定位 (TTFF) 变慢, 所以定位优先级为:

- **手动参数**: `--region <预设名>` (36 城预设, 见 `--list-regions`) 或 `--region <lon,lat>` 或 `--lon/--lat`
- **环境变量**: `EPO_LON` / `EPO_LAT`
- **Windows 系统定位 (WinRT Geolocator)**: 优先读取本机 Wi-Fi/系统坐标, 不受代理或 VPN 出口影响, 成功后缓存至 `~/.epo_location.json`
- **同区 IP 检测兜底**: `https://sxsznb.cn/ip -> https://ipinfo.io/json -> https://ipwho.is/`; 若系统为东八区而出口 IP 在海外(疑似代理出口)则自动跳过并用本地缓存

常用: `--region chengdu / --region beijing / --region 104.06,30.66`

## 2026-12-30 更新记录（v2.2 / 启动器联动修复）

1. **修复星历格式与 BDS 槽位数**：对齐 `gnss_demo.bin` 固件动态 XOR 掩码（`0x080d72e0`，按 `SVID` 与 `W[15] & 0xff` 计算）、四星座独立编码（`AidEPO_G/R/C/E`）及 BDS 32 槽位（`27,720 B`），服务端 `refresh_epo.py` 对齐当前/已过 UTC 6 小时历元并每小时刷新 CDN。
2. **修复推送缺漏 `GAL` 与空等耗时**：去除每星座 `12s` 阻塞，会话初发一次 `type16 sub2`，等待期间实时缓存交错 `type16 sub1` 公告，并在短窗口后补齐任意未公告星座，仅在三星座全完成时返回 `0`。
3. **并发下载与死节点切源**：3 线程并发下载云端 EPO，遇到代理 DNS 解析到不可达 CDN IP 时 2–3 秒快速探活并切换到带完整域名 TLS 校验的源站直连。
4. **修复代理误定东京坐标与 URL 兼容**：优先 Windows WinRT 定位并拦截东八区海外 IP；`install_eph_launcher.ps1` 容忍 `astrobox-eph://push/?addr=...` 尾斜杠且先分离后台再定位。
5. **插件内置私有协议注册与 Win10 关联修复（v4.2）**：插件新增首启协议拦截与「注册私有协议 / Win10修复」入口，可导出 `register_astrobox_protocol.cmd` 自动配置环境并注册 `astrobox-eph://`；`install_eph_launcher.ps1` 与脚本同步补齐 Windows 10 默认缺失的 `astrobox://` 协议与 `.abp` 文件关联，同时启用 TLS 1.2 并写入就绪标记。
6. **手表原生系统天气推送（v4.3 / v4.4）**：逆向还原手表 `WearPacket type=10` 天气协议（`sub=5` 查城市列表、`sub=6` 添加城市 `ADD_CITY_KEY`、`sub=8` 覆盖城市列表 `UPDATE_CITY_KEYS`、`sub=0` 实况+气压、`sub=1` 7日预报、`sub=2` 23小时预报，ZigZag `sint32` 编码与固件天候码表对齐），并在启动器插件新增「选择天气地区」（内置 3,577 站点检索与持久化）及「推送天气」按钮、命令行新增 `--weather` / `--with-weather` / `--city`。
7. **默认 DEBUG 模式与诊断日志上传（v4.5）**：`epo_sync.py`、`install_eph_launcher.ps1` 与插件默认开启 DEBUG 模式，运行先检查 `GET https://sxsznb.cn/api/debug/health`，结束或异常时脱敏（去除 NUL、隐藏 `authkey` / token / 本机用户名并裁剪 `<= 512 KiB`）后通过 `POST https://sxsznb.cn/api/debug/log` 上传；同时在插件提供明确的「不以DEBUG模式运行」开关（写入 `debug_mode.json`），安装器与工具支持 `-NoDebug` / `--no-debug` / `EPH_NO_DEBUG=1` / `&debug=0` 彻底禁用上报，且支持 `--debug-health` 与 `--upload-debug-log` 独立检查。
8. **使用前隐私须知网站与 10 秒门禁（v4.6）**：在个人站点上线 `https://sxsznb.cn/notice` 隐私声明页面（明确告知默认 DEBUG 异常采集、不承诺绝对不会泄露及处理后删除、BKG 未修改星历来源、Python 等组件自动安装与 SHA-256 校验）；AstroBox 插件运行第一步强制打开该网页并等待 10 秒后才能运行。
9. **安全审计闭环加固（v4.6.1）**：插件导出 `.cmd` 移除 HTTP 回退并强制锁定 `install_eph_launcher.ps1` 的 SHA-256；收敛默认 DEBUG 上传为仅异常/失败触发（正常安装/推送成功不再上报），脱敏器扩展屏蔽手表蓝牙 MAC、经纬度与城市区县名；`install_eph_launcher.ps1` 通过 `ParameterSetName` 隔离与附加参数检查防御协议参数注入并移除 `EditFlags` 静默放行，修复临时 `.py` 泄漏并统一三端版本为 `4.6.1`。
10. **面板交互精简与融合推送（v4.7.0）**：星历与天气融合为**「气象卫星数据推送₍^. .^₎⟆」**（新增 `astrobox-eph://sync` 同会话推送星历+天气），「启动星历守护」更名为**「星历数据推送(*>ω<*)」**，并移除「停止守护 / 归还 AstroBox」按钮。
