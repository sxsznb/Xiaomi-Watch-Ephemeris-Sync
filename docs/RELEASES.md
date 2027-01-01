# 版本发布与归档

安装包统一通过 GitHub Releases 分发，仓库树不再追踪 `.abp` / `.ab.zip` 安装包。

## 当前归档

| 版本 | 发布日期 | 安装包 | SHA-256 | 说明 |
|---|---|---|---|---|
| v4.7.0 | 2027-01-02 | [Xiaomi-Watch-Ephemeris-Sync-v4.7.0.abp](https://github.com/sxsznb/Xiaomi-Watch-Ephemeris-Sync/releases/download/v4.7.0/Xiaomi-Watch-Ephemeris-Sync-v4.7.0.abp) | `30f7021b25e6a9392f013748384fcb51186bccd3951d8d0fda50e54f60453177` | 星历与天气同会话融合推送；插件按钮精简 |
| v4.6.1 | 2027-01-02 | [Xiaomi-Watch-Ephemeris-Sync-v4.6.1.abp](https://github.com/sxsznb/Xiaomi-Watch-Ephemeris-Sync/releases/download/v4.6.1/Xiaomi-Watch-Ephemeris-Sync-v4.6.1.abp) | `5315ab52cfa74aeb69e6519ef4f2b2a85bae13d122840a2147f9b4914ca2fb13` | 外层引导仅走 HTTPS 并校验 SHA-256；默认仅在异常/失败时上传脱敏日志 |
| v4.6.0 | 2027-01-02 | [Xiaomi-Watch-Ephemeris-Sync-v4.6.0.abp](https://github.com/sxsznb/Xiaomi-Watch-Ephemeris-Sync/releases/download/v4.6.0/Xiaomi-Watch-Ephemeris-Sync-v4.6.0.abp) | `0f6bc60f6138c3ec2f912312baf7ea69274e3508b6ab48d81ff05fcb79076b1b` | 使用前隐私声明与 10 秒阅读门禁；原始后缀 `.ab.zip` 仅规范化文件名 |
| v4.5.0 | 2027-01-02 | [Xiaomi-Watch-Ephemeris-Sync-v4.5.0.abp](https://github.com/sxsznb/Xiaomi-Watch-Ephemeris-Sync/releases/download/v4.5.0/Xiaomi-Watch-Ephemeris-Sync-v4.5.0.abp) | `a7aff8b287f42882057f32844d94935b4013b0d98de6655f9223baffd65d9394` | 默认 DEBUG 模式与脱敏诊断日志上报，可显式关闭 |
| v4.4.0 | 2027-01-02 | [Xiaomi-Watch-Ephemeris-Sync-v4.4.0.abp](https://github.com/sxsznb/Xiaomi-Watch-Ephemeris-Sync/releases/download/v4.4.0/Xiaomi-Watch-Ephemeris-Sync-v4.4.0.abp) | `7b03de8af0616f2add6907c0e282904f58f432b678287a23afb6264c474c6f18` | 天气自选地区（3,577 个站点）；Win10 私有协议与 `.abp` 关联修复 |
| v4.1.0 | 2027-01-02 | [Xiaomi-Watch-Ephemeris-Sync-v4.1.0.abp](https://github.com/sxsznb/Xiaomi-Watch-Ephemeris-Sync/releases/download/v4.1.0/Xiaomi-Watch-Ephemeris-Sync-v4.1.0.abp) | `9db419f00f7edb1a79c32d3046230605fb73c4a1244c63d0af7b3a825606346a` | 历史构建产物归档 |
| v4.0.0 | 2027-01-02 | [Xiaomi-Watch-Ephemeris-Sync-v4.0.0.abp](https://github.com/sxsznb/Xiaomi-Watch-Ephemeris-Sync/releases/download/v4.0.0/Xiaomi-Watch-Ephemeris-Sync-v4.0.0.abp) | `d30f85cbe0e297ed4b10943a53c4df9adc09a08ea251c363e83bfa4e6d40aace` | 初始构建产物归档 |

## 归档原则

- **产物只进 Releases**：仓库不再提交 `.abp` / `.ab.zip` 安装包，也不保留重复的 `最终交付/` 目录。
- **字节不变**：`v4.6.0` 原始文件名为 `Xiaomi-Watch-Ephemeris-Sync-v4.6.0.ab.zip`，发布资产改名为 `.abp`，未解压、未重打包。
- **tag 语义**：现有历史 tag 指向同一份整理后的提交，仅用于标识和管理构建产物发布；仓库没有保留各历史版本对应的独立源码快照。

## 维护说明

- **发布新版本**：在 GitHub 创建 `vX.Y.Z` tag 与 Release，上传规范化命名的 `Xiaomi-Watch-Ephemeris-Sync-vX.Y.Z.abp`，并把文件名、SHA-256 与说明补进上表。
- **哈希锁定**：`install_eph_launcher.ps1` 被插件导出的 `.cmd` 以 SHA-256 锁定，直接修改安装器会导致旧插件校验失败，需要同步更新插件。
- **双份工具**：根目录 `epo_sync.py` 与 `Python单文件/epo_sync.py` 当前内容一致；保留后者是为了兼容安装器的固定路径与哈希校验，更新工具时需同步两者并验证相关校验值。
