# 光猫只读识别（P2.1 / P2.2）

这个目录做 P2.1 + P2.2：局域网设备分类、默认网关的一次性只读 HTTP 指纹、「功能」按钮和小弹窗、手动添加光猫、安全自查、只读配置导出和迁移向导。

## 边界

- 只对默认网关做一次自动指纹；失败不重试。其他设备必须由用户手动添加。
- HTTP 只读 GET，固定路径，3 秒超时，最多 64 KB，不跟随跨主机重定向，不带 Cookie。
- 不登录光猫，不读取宽带账号/WiFi 密码，不写设备配置。
- 不做 `telnet.gch`、`sidbg`、`kill httpd`、`/etc/shadow`、默认口令在线尝试、验证码绕过。
- 安全自查只检查 LAN 侧，只做 TCP connect 23/7547，不扫端口段、不做 WAN 侧探测。
- 安全自查先做同网段随机地址/随机高位端口的 TCP 对照组；如果也“秒开”，判定本机代理/TUN 干扰，23/7547 标记为未确认，不写成开放。
- 导出只含公开设备字段、安全自查和探测时间；不含宽带账号、宽带密码、WiFi 密码或任何凭据，不落服务端磁盘。
- 迁移向导只做提示、核对清单和本机 `.txt` 导出；不自动写新路由器，不代填账号/密码。
- 手动添加的设备只存在浏览器 localStorage，不参与 10 秒轮询；后端只在用户点开时读取一次。

## 文件

- `oui.py`：人工核对过的 OUI 厂商表；OUI 只定厂商，不定类型。
- `classify.py`：零流量分类；只有页面标题/正文的 PON 关键词或 TR-064 的 PON 信息/型号模式才算光猫硬证据。
- `probe.py`：受限 HTTP/TCP 探测、网关一次性指纹、进程内缓存。
- `store.py`：`data/ont/settings.json` 和 `data/ont/overrides.json` 的原子读写。
- `api.py`：挂在 `/net_diag/ont` 下的只读接口。

## 协议参考

- Broadband Forum TR-064：`InternetGatewayDevice`、`DeviceInfo`、`WANPPPConnection`、`WLANConfiguration`。
- TR-069/CWMP：7547 是 CPE 连接请求端口。
- UPnP IGD：`rootDesc.xml` / `tr64desc.xml` 描述。
- 设计稿：`_AI协作/光猫功能-设计-20261120.md`。

## 明确不做

P2.2 的导出/迁移、登录读取、凭据导出、DPAPI 容器不在这个目录里实现。
