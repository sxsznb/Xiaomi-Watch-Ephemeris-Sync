# 新鲜星历下载 — 调研结论 (2026-11-28)

## 核心结论
推送工具已通用化 (framing_gen.py 对任意同结构 EPO 有效, 真表验证通过)。
**唯一缺口 = 拿到新鲜 EPO 字节**。抓包的 EPO 是 3 天预报, 会过期。

## 新鲜 EPO 的官方来源 (反编译 Mi Fitness 确认)
- 端点: `https://hlth.io.mi.com/healthapp/agps/get_online_file` (在线) / `get_offline_file` (离线)
- 请求: 参数 `data` = JSON `AgpsRequestModel{source, days, gps_type, model}`
  - source: 芯片厂 (Airoha 非 "ublox"; ublox 走 70mai 旧URL)
  - days: 天数; gps_type: 星座类型; model: 设备型号
- 响应: `AgpsRes.Result{source, agps_fds_url}` → 再下载 FDS URL (cdn.cnbj1.fds.api.mi-img.com, 公网可达 200)
- 调用链: SyncRequest.performAgpsRequest → AgpsRequest.getAgpsUrl → AgpsService.getOnlineAgps → downloadApgsFile(crd.k 普通下载)

## 阻塞点 (已实测确认)
- AgpsService 标注 `@Secret(pathPrefix="healthapp/")`, 默认 loginPolicy=2(必须登录), encryptResponse=true(响应加密), filterSignatureKeys={"data"}。
- **直接 GET/POST 该端点 → HTTP 401** (未登录/未签名)。
- 即: 下载新鲜 EPO 需要 ① 小米账号登录态(serviceToken/sid) ② Secret 请求签名(appSecretKey+算法) ③ 响应解密。
- Secret 签名实现 = HttpHandlerInterceptor 链上的 HttpBeforeHandler (com.xiaomi.fitness.net.interceptor, classes12.dex), 具体签名 handler 未按名找到, 需进一步反编译。appSecretKey 是字段名(classes13), 值待提取。
- Airoha SDK (com.airoha.location, classes.dex) 无公开 EPO URL; EPO 下载走小米 API。epo.airoha.com DNS 不解析。
- 旧 70mai ublox URL 不适用 AG3335(Airoha)。

## 网络环境
- 公网可达: baidu 200, cdn.cnbj1.fds.api.mi-img.com 200, hlth.io.mi.com 解析正常(401)。
- web_search 无 API key 不可用; web_fetch 可用但 epo.airoha.com 解析失败。

## Airoha 公开 EPO 源 (已探测)
- `epo.airoha.com` CNAME → `d2dj0crwnn6vn3.cloudfront.net` (CloudFront)。
- 但该 CloudFront 分配 **NODATA (无 A 记录, 经 AliDNS DoH 确认)** → 分配疑似已停用/删除, 公开源失效。
- 沙箱 DNS 也解析不了 cloudfront.net (公网 DNS/DoH 可查但无 A)。
- 标准 Airoha EPO 文件名即 EPO_GR_3_1.DAT / EPO_GAL_3.DAT / EPO_BDS_3.DAT (与抓包一致), URL 模式 `https://epo.airoha.com/<file>` 理论上对, 但服务端已死。

## 重要事实
- 过期 EPO 仍能推成功 (真表 errno=0 + type17sub7 ack), 只是预报陈旧影响定位精度。推送链路与数据新鲜度无关。

## 可行路径
A. 用户提供小米账号登录态 → 复刻 Secret 签名+响应解密 → 自动下载新鲜 EPO → push_eph.py 推送。(需账号; 签名/解密复刻工作量大)
B. 公开 Airoha EPO 源 epo.airoha.com 已失效 (CloudFront NODATA)。
C. 让手机 Mi Fitness 同步一次新星历 → 重新抓包 → push_eph.py 推。(刷新务实, 但取字节仍依赖 App)
D. 手表 eSIM 自行下载 AGPS (手表本有此能力, 但非 PC 推送)。

## 🎯 2026-11-29 决定性更新 (Gemini规格 + MediaTek实测)
- **brdc2epo(从广播自造EPO)确认不可行**: Gemini证实 72字节SAT Data的bytes4..67轨道/钟差载荷是 **Airoha/MediaTek私有加密编码, 官方从未公开内部位域**。Quectel/LOCOSYS(用Airoha芯片的模组厂)注入时**按原样32-bit WORD透传**(opaque), 不解码不重编码。业界标准 = **下载现成EPO文件 + 原样注入**, 没人从广播生成。我跨32星拟合sqrtA/e R²>0.5零命中, 与此一致。=> 别再抠sqrtA/e。
- **MediaTek EPO下载服务器(正路, 甩开小米)**: `http://wpepodownload.mediatek.com/<FileName>?vendor=<Vendor_ID>&project=<Project_ID>&device_id=<Device_ID>`
  - 文件名: EPO_GR_3_1.DAT / EPO_GAL_3.DAT / EPO_BDS_3.DAT / EPO_GPS_3_1.DAT (与手里完全一致)。
  - device_id可任意(限流key, 同id每天20次); vendor/project是注册凭证(auth)。
  - 来源: 移远LC26G/LC76G/LC86G AGNSS App Note V1.1, L89R2.0/LC02H AGNSS V1.2.0, LOCOSYS EPO Implement Demo Code(AG33xx SDK)。
  - **实测: 服务器活着但 CloudFront 边缘 "Request blocked" 403**(Server:CloudFront, X-Cache:Error from cloudfront, SFO53节点)。是WAF/IP级拦截(沙箱IP), 非应用auth——**即使有凭证, 沙箱也下不了**。用户自己网络(家庭IP)可能不被挡。
  - 固件(gnss_demo/vela_*)和gps config里**无MediaTek下载URL/凭证**(手表经小米服务器取EPO, 不直连MediaTek)。
- **结论**: 沙箱内无法自主拿新鲜EPO(MediaTek被CloudFront挡, 小米需账号)。务实=手机缓存管线(epo_phone_push.py已通, Mi Fitness同步一次刷新); 或用户在自家网络从MediaTek下(需vendor/project凭证, 见Quectel/LOCOSYS文档)再给我推。

## 关键文件
- jadx_out/sources/com/xiaomi/fitness/sync/net/agps/{AgpsService,AgpsRequest,AgpsRequestModel}.java
- jadx_out/sources/com/xiaomi/fitness/sync/net/SyncRequest.java:849 performAgpsRequest, :270 downloadApgsFile
- jadx_out12/sources/com/xiaomi/fitness/net/url/Secret.java (loginPolicy/encryptResponse 定义)
- jadx_out12/sources/com/xiaomi/fitness/net/interceptor/HttpHandlerInterceptor.java