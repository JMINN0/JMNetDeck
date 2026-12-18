# JM NetDeck

Windows 局域网网络诊断与运维工具箱（AGPL-3.0）。

A Windows LAN diagnostics and operations toolbox with a local web UI, native taskbar hardware monitor, and hot-updatable static resources.

## 主要功能

- **网络诊断**：网关/本机地址、DHCP/DNS、路由追踪、IPv6、局域网设备、广播风暴与网关漂移提示。
- **文件传输与预览**：本机/局域网文件传输、文本/图片/音视频/压缩包只读预览、视频雪碧图。
- **下载器与影院**：HTTP 下载任务、P2P 影院房间与开播审批。
- **远程服务器面板**：SSH 状态、服务、日志、配置、封禁、订阅与线路池（需要本机配置服务器，不在仓库内）。
- **MCP 接入**：只读/读写/完全三档钥匙、次数与时长限制、调用日志、AI 互聊与唤醒。
- **原生硬件监控**：任务栏/全屏监控条（`JmStrip`）+ 传感器服务（`JmSensorHub`），支持尖峰归因与卡片内“卡顿检测”。
- **Android 客户端**：`android-client/`（远程网页壳）与 `android-native/`（原生客户端源码）。
- **自更新**：静态网页资源支持热更新；Python 与原生组件在下次重启/启动时切换，详情见 `app/plates/self_update.py`。

## 目录结构

```text
JMNetDeck.exe / README.txt / LICENSE / NOTICE   发布入口与许可（源码仓库不附带 release 二进制）
app/                 程序本体：launcher.py、plates/、static/、shell/、android-*/
tools/               构建、结构校验、发布证书与干净导出脚本
tests/               纯逻辑与自更新/MCP/PawnIO 防误装等测试
docs/                设计与故障记录（内部敏感文档不随公开导出）
```

## 运行与发布

- 面向最终用户的发布包以根目录 `JMNetDeck.exe` 为唯一入口，`app/` 为程序本体（发布包内附带 `python/` 运行时与依赖）；双击后访问 `https://127.0.0.1:2356/`。
- 本源码仓库不包含 `python/` 运行时、编译后的原生 exe、用户数据或发布证书。源码运行需要 Windows 10/11、Python 3.12 及 `app/requirements.txt` 中的依赖。
- 首次使用按界面提示设置访问密码；服务器支持局域网访问与自签证书，请只在可信局域网使用，不要直接暴露到公网。

## 安全与隐私

- `data/`、`config.json`、`update_source.json`、`.taskbar.json`、`logs/`、`_AI协作/`、上传目录、数据库与备份**不会**进入仓库（见 `.gitignore` 与 `tools/export_clean.py`）。
- 按现行安全策略：后端重启或关闭后会清空访问密码与 MCP 钥匙，MCP 钥匙的新增/修改/删除/启停只接受本机回环操作。
- 不要提交真实服务器地址、SSH 密钥、访问令牌、内网 IP/MAC 或个人目录；公开导出前运行：

```bat
python tools\export_clean.py <空目录>
```

脚本会按白名单导出源码、静态资源、测试和公开文档，并扫描私钥、令牌、个人目录与疑似真实内网地址。

## 最近更新（2026-12-19）

- 右上角版本徽章默认绑定 GitHub 公开仓库 `JMINN0/JMNetDeck` 的 Release：检测到新版本时直接显示「v当前版本可更新至 v最新版本」并高亮，点击可查看发布信息和导入更新包；也可以在更新面板改仓库。
- 硬件监控行自适应收紧：卡片较窄时隐藏标题文字只留芯片图标并收紧按钮内边距，不再出现文字压到开关上。
- 卡片大小拖动换行恢复完整平滑动画：跨行大位移也播放完整轨迹，不再瞬移；同列/短距仍用 WAAPI 衔接。
- 启动与运行提速：首屏后按需加载非核心脚本，核心数据下一帧加载、次级数据空闲加载；原生外壳并行初始化 WebView2 与快速探活，启动预检端口/依赖缓存/旧实例清理/托盘探活去重；暂停常驻装饰动画与重复轮询，空闲请求和主线程任务下降。

## 最近更新（2026-12-18）

- 首页卡片大小平滑动画、统一滑动开关与卡片拖动修复。
- 硬件信息卡：关闭硬件监控时不显示“设置”按钮；无论开关都提供一键“卡顿检测”（复用 JmSensorHub 尖峰检测 + 现场 4.2 秒采样）。
- 监控条开关提速（配置文件变更即时生效）与首页轮询去重、隐藏暂停、离屏卡片摘要暂停。

## 许可证与第三方组件

- 本项目以 **GNU Affero General Public License v3.0** 发布，详见 `LICENSE`。
- 第三方组件、FFmpeg/PawnIO 等许可证与源码获取说明见 `NOTICE`；发布安装包时请保留 `NOTICE`。
- 本项目按现状提供，不附带任何明示或暗示担保；涉及系统安全项（防火墙、UAC、驱动等）的操作请自行确认风险。
