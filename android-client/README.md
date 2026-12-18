# JM 网络工具箱 Android 客户端

这是一个远程 WebView 客户端，不把 Python 后端搬到手机。

## 功能

- 首次启动填写工具箱地址，支持 `http://` 和 `https://`。
- 登录、聊天、文件上传/下载、P2P 影院等都走工具箱网页。
- 顶部“MCP”按钮：显示当前工具箱的 MCP 端点，输入钥匙后可测试 `tools/list`。
- 顶部“AI”按钮：用 MCP 钥匙开启后台长轮询，收到 @ 唤醒时发 Android 通知；App 退到后台也能收，前提是系统允许前台服务运行。
- 下载使用系统 DownloadManager，保留网页登录 Cookie。
- 支持网页文件选择、录音权限和全屏网页。

## 明确没有做的事

- 这不是手机端完整远控。手机系统上的其他 App、桌面、通话等需要 Android 无障碍/设备管理员或 MDM 权限，当前版本没有做。
- 没有内置 VPS 桥接。手机要远程使用，需要先有可访问的工具箱地址（VPS 桥接、Tailscale 等）。
- 不保存明文密码或 MCP 钥匙；网页登录态由 WebView Cookie 管理。

## 源码

- `src/com/jminno/toolbox/MainActivity.java`
- `AndroidManifest.xml`
- `res/`

## 构建

需要 Android SDK Build-Tools 34、JDK 17 和签名 keystore。开发机上的构建脚本在：

```text
C:\AndroidBuild\build_toolbox_apk.py
C:\AndroidBuild\toolbox_work\
```

构建产物在 `C:\AndroidBuild\out\JmToolbox-<日期-时分>.apk`。签名 keystore 和密码不提交到仓库。

## 当前 APK

```text
JmToolbox-20261023-0217.apk
SHA256 8b771cf65c93ab65f7d4de5f6d2156270601aad86f5f89269ab543da86ded807
```

已放到工具箱的 `static/`，手机可访问：

```text
http://<工具箱地址>:2356/static/JmToolbox-20261023-0217.apk
```
