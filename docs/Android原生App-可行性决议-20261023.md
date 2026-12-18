# 原生 Android 全功能可行性决议

日期：2026-10-23。结论：**“功能一条不少、又完全脱离电脑”的 Android 独立 App 做不出来。**
能做到的上限是：功能清单不减，但运行位置分开——手机本地做手机能做的，Windows 专属功能留在电脑，通过加密通道调用。

## 为什么不能完全独立

1. **Windows 专属控制面搬不走**：PowerShell、WMI、注册表、Clash Verge 命名管道、Windows 磁盘，Android 没有对应接口。Chaquopy 只能提供 Python 运行时，变不出 `winreg`、`netsh`、`tracert`。
2. **Android 不让普通 App 碰二层网络**：`/proc/net` 从 Android 10 起受限；VpnService 只有 TUN/IP 层，没有 TAP；ARP、DHCP、广播风暴、IPv6 邻居这些做不了或只能近似。
3. **设备变了，功能含义也变了**：电脑端文件传输是浏览 Windows 盘符，网络诊断是诊断电脑所在网络，Clash 配置是改 Clash Verge；手机只能做手机存储、手机网络、手机 Clash。

## 功能矩阵（摘要）

| 功能 | 手机结论 |
|---|---|
| 网卡/IP/网关/DNS、Ping、TCP 扫描、DNS、NAT、站点矩阵 | 原生可做 |
| Wi-Fi 扫描、信号 | 需运行时/附近设备/定位权限 |
| 局域网设备发现 | 部分可做（mDNS/SSDP/NetBIOS/ICMP/TCP），拿不到 MAC/OUI |
| ARP、DHCP 审计、广播风暴、IPv6 邻居 | 普通 App 不可做；VpnService 也抓不到 L2 |
| 静态 IP/DNS/IPv6 开关 | 普通 App 不可改，只能跳系统设置或 Shizuku/root |
| Clash 配置、代理池 | 只能远程（手机 Clash 是另一套 App） |
| Windows 命令/注册表/WMI | 只能远程 |
| SSH 服务器面板 | 原生可做（JSch/MINA） |
| 文件传输 | 手机存储原生；电脑盘符远程 |
| 下载器、P2P 影院、聊天 | 原生可做，工作量和后台限制较大 |
| MCP 钥匙/审计/AI 互聊 | 原生可做（参考记事本 McpStore） |
| AI 唤醒 | 前台服务可短时；24 小时需 FCM/厂商推送 |
| 手机系统远控 | 普通 App 不可做；需无障碍/设备管理员/root/MDM |

## 推荐路线

**Kotlin 壳 + 本地网关 + 复用现有 `static/` UI + Windows 远程 agent。**

```text
Android App
├─ WebView（assets/www，复用 static/）
├─ Local Gateway 127.0.0.1
│   ├─ 本地原生：诊断、SSH、手机文件、下载、影院、聊天、MCP
│   └─ 远程代理：Windows 专属接口 → 电脑 FastAPI（TLS + 设备令牌）
└─ Room/SQLite：钥匙、审计、消息、任务
```

不要重写 Compose，不要 fork `app.js`；Android 构建时复制 `static/`，差异只放 `android.css` 和 `platform.js`，CI 校验文件哈希。

## 分阶段

- **第 0 周**：真机能力探针（网关/DNS、ping、tracert、Wi-Fi 扫描、`/proc/net/arp`、VpnService、dataSync 存活），产出实测表。
- **第 1～4 周 MVP**：本地网关 + 现有 UI 壳；接口/Ping/TCP/DNS；SSH 只读；手机文件上传下载；MCP 钥匙/审计；电脑远程入口。
- **第 5～8 周**：下载器、聊天/通知、VPN 抓包、设备发现、安全加固。
- **第 9～14 周**：P2P 影院、AI 推送、国产 ROM 测试、全功能对齐。

MVP 约 45～55 人日；全功能混合版约 180～240 人日（2 人 5～6 个月）。完全独立缩减版 120～160 人日，但功能必须砍掉 ARP/DHCP、静态 IP/DNS、Windows 命令/注册表、Clash、电脑磁盘。

## MCP 权限

- 手机非管理员登录网页不能创建/删除 MCP 钥匙；已修。
- full MCP 钥匙可以通过 Bearer 头调用服务器面板 API；普通 guest 403；read 钥匙不行。
- full 钥匙等于服务器 root 级，手机 AI 监听应使用 read 钥匙，不要把 full 钥匙留在手机。
- 全部高风险操作仍保留审计；命令参数和结果后续要脱敏。

## 当前状态

- `JmToolboxNative-20261023-2216.apk` 已经是真正的原生主界面，不是 WebView 壳：原生网络诊断、原生 Ping/DNS/HTTP、本地 MCP `127.0.0.1:2872/mcp`、AI 唤醒通知。
- 可选的无障碍代理已经编译进去：收到唤醒、且目标 App 匹配时，尝试切到目标 App 并粘贴文字；不自动按发送键。系统后台启动限制和不同 AI App 的输入框差异没有真机验证。
- 还没有电脑端全部功能：服务器面板、下载器、P2P 影院、电脑文件盘符、Clash、Windows 命令/注册表仍是远程入口。
- 完整功能仍走混合版：手机原生做本地能力，Windows 专属功能通过远程电脑补齐。要做到“功能一条不少”，只能按这个分工，不是把 Windows 后端硬搬到手机。
- 现有构建仍是 aapt2+javac+d8 自定义脚本，没有 Gradle/Chaquopy；原生 UI 和本地 MCP 已经能独立编译，不依赖 WebView 或 Python。
