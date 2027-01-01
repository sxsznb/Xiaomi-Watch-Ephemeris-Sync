# AstroBox 插件 API + 星历推送插件设计

> 2026-11-29。从用户已装的 "Xiaomi Watch Time Sync" 插件（作者 Azusa/sxsznb，componentize-py）的
> plugin.wasm 里提取出宿主 API（`astrobox:psys-host-v4/*`）。**用户的「借连接」计划完全可行——API 里就有 disconnect-device。**

## 0. Authkey 获取（已完成）

`astrobox_authkey.py`：从 AstroBox 前端 localStorage leveldb 提取明文 authkey。
- 路径 `%LOCALAPPDATA%\moe.astralsight.astrobox\EBWebView\Default\Local Storage\leveldb\*.ldb`
- 键 `CONNECTED_DEVICE`，设备 JSON 含 `addr`/`authkey`(32hex)/`connectType:SPP`/`sarVersion:2`/`model`。
- leveldb 有 Snappy/块结构会截断 JSON → 用正则按 addr→authkey 配对提取（最稳）。
- 用法：`python astrobox_authkey.py`（列全部）/ `--mac AA:BB:CC:DD:EE:FF`（取单个）。
- 实测：AA:BB:CC:DD:EE:FF → YOUR_AUTHKEY_HERE ✓

## 1. 宿主 API（astrobox:psys-host-v4，从 WASM 提取）

### device（设备）
- `device-id` / `device-info`
- `get-device-list` / `get-connected-device-list`
- **`disconnect-device`** ← 用户计划第 2 步「断开 AstroBox 连接」就是它！

### transport（传输）
- `send`：参数 `protocol`（枚举含 **XIAOMI-VELA-V5-PROTOBUF**）、`device-addrs`、`request`、`to-json`/`from-json`。
  → 发 protobuf 命令到手表（prepare / gnss_set 等）。
- 收包经 register 接口（见下）。

### register（注册接收）
- **`register-transport-recv`**：参数 `xiaomi-vela-v5-channel-id`、`xiaomi-vela-v5-protobuf-type`、`transport-recv-filter`（CUSTOM）、`addrs`、`pkg-names`。
  → **按通道+protobuf类型注册接收手表命令**（收 type16 announce！）。
- `register-interconnect-recv` / `register-deeplink-action` / `register-provider` / `register-card`

### queue（资源传输队列）
- `add-resource-to-queue`：`resource-type`（quickapp/watchface/**firmware**）、`res-type`、`file-paths`。
  → mass 文件传输（EPO 文件可走这条，含 CRC32）。

### event / timer / provider-callback
- `send-event`(event-names, payloads)
- `set-timeout`(delay-ms) / `set-interval`(interval-ms) / `clear-timer`(timer-id)
- `resolve-provider-action`(request-ids, responses) / `report-provider-action-progress`(progress, status)

### 其它
- ui（render/text-card）、clipboard、dialog、os（hostname/locale/platform/version/timezone）、i18n、watchface、interconnect（send-qaic-message）。

## 2. 星历推送插件设计（对应用户计划）

用户计划：获取 authkey → 断开 AstroBox → 插件接管 BT → 传输 → 归还 → 重连 AstroBox。

**映射到 API：**
1. **authkey**：`astrobox_authkey.py` 已解决；插件内也可经 `device-info` 拿。
2. **断开**：`device.disconnect-device(addrs)`。
3. **接管+传输**：
   - `register.register-transport-recv(channel=1, protobuf-type=16, filter=CUSTOM)` 收手表 announce（type16 sub1）。
   - 收到 announce → `transport.send(protocol=XIAOMI-VELA-V5-PROTOBUF, prepare命令)`。
   - EPO 文件经 `queue.add-resource-to-queue`（mass，含 CRC32）或 transport.send 分块。
   - `transport.send(gnss_set type16 sub2)`。
4. **归还+重连**：传输完，AstroBox 自动重连（或插件触发）。

**注意**：插件运行在 AstroBox 内。disconnect-device 后插件用 transport.send 是否需自己重连，取决于宿主实现——
需实测（用户有插件经验，可验证）。另一条更稳的路：**不 disconnect，直接复用 AstroBox 现有连接**
（register-transport-recv + transport.send 共享连接），省去断开/重连。

## 3. 我已验证的星历编排逻辑（移植到插件）

完整流程（真表 100% 有效，见 brdc2epo_push.py / push_announce.py）：
- 监听 watch type16 sub1 announce（f18.f2.f1=星座 1/2/3）。
- ANNOUNCE_TO_DATA={1:1(GPS+GLO), 2:3(BDS), 3:5(GAL)}。
- 每星座：prepare(type22 sub0, DataUpload{type,md5,size}) → 等 ack(errno0,chunkSize) →
  chan2 分块发 EPO（**payload=data_type BE16+md5+size LE32+epo+crc32 LE32，头<HH total,idx>，每块16380**）→
  gnss_set(type16 sub2, time+lon/lat)。
- 三星座全 commit 才成功。
- EPO 生成：brdc2epo.py（公开广播→主元素+模板修正项，W1hi=(gh//6+5*(gh//168)+50493)&0xffff）。

## 4. ⛔ 实测结论（DeepSeek 两周前已验证，2026-11-29 确认）：插件发不了 mass 数据

**插件路线对「EPO 数据传输」是死路，别再投入。** 限制点源码 `pluginsystem/src/v4/host/transport.rs`（AstroBox 2.2.6 未改）：

| 步骤 | 可行性 |
|---|---|
| disconnect-device | ✅ |
| register-transport-recv（收 announce） | ✅ |
| transport.send（protobuf 命令：prepare/gnss_set） | ✅（mass.prepareRequest 发出去过，手表回 prepareResponse{READY, expectedSliceLength:16384}） |
| **mass 数据分片（chan2 原始字节）** | ❌ **死在这** |
| 重连 | ✅ |
| 「插件接管蓝牙权限」 | ❌ WASM 沙箱无蓝牙/socket API |

原因：
- **transport.send 在宿主边界先做 protobuf 解码**，只接受 Xiaomi SARv2 设备→客户端信封；非 protobuf 字节直接拒绝。
  日志：`transport.send only supports Xiaomi SARv2 devices for now` / `invalid Xiaomi protobuf packet: failed to decode Protobuf message: invalid tag value: 0`。transport.request 同样。
- **queue.add-resource-to-queue 发不了 mass 帧**：语义是排进安装队列，宿主自己连接+安装；resource-type 只有 quickapp/watchface/firmware；是 func 非 async（无返回/进度）；插件无法介入 prepare/分片。
- 插件权限只有 device/transport/register_*/interconnect/thirdpartyapp，**无 socket 权限**。
- 「复用现有连接」可以，但**仅限 protobuf 命令**，数据字节仍发不出。

## 5. 真正可行的两条路

1. **独立 Rust CLI（公开 Core crate）**：跨平台，最适合大规模。Core 有 MassSystem（含 CRC32）+ auth + V2 协议。
2. **Python 直连（已验证通过）**：靠 disconnect-device 让出通道，外部进程抢占 ch5 推送。**今天星历就是这么推成功的。**

**插件最多做成「薄启动器」**：点按钮 → disconnect-device → 调外部 exe（经 dialog.open-url 自定义协议/deeplink，或 interconnect.send-qaic-message 通知伴侣程序）→ 外部 Python 工具推送 → 重连。
mass 传输必须在外部进程做，插件本身做不了。

## 6. 当前落地

- `astrobox_authkey.py`：外部工具自动从 AstroBox 取 authkey（大规模免手填）。
- `brdc2epo_push.py` / `push_announce.py`：外部 Python 推送（真表 100% 有效）。
- 大规模集成：authkey 自动获取 + 外部推送 + （可选）插件薄启动器协调断开/重连。
