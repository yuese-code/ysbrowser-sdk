# 用两个浏览器查看 BrowserScan

两个 YSbrowser 进程分别使用日本和新加坡的 SOCKS5 出口。日本实例配置为 8 核、8 GB、日语和东京时区，新加坡实例配置为 12 核、32 GB、英语和新加坡时区。两者都使用 RTX 2060 SUPER 配置，并将 WebRTC 设置为仅走代理。示例以 Windows 154 为演示平台。

先安装配套浏览器和 SDK。

```powershell
python -m pip install ysbrowser-sdk==0.11.17
python -m ysbrowser_sdk install
```

将下面两个示例地址换成你自己的本地 SOCKS5 入口。每个入口应固定到对应地区并支持 UDP 转发。

```powershell
$env:DEMO_PROXY_JP = "socks5://127.0.0.1:1081"
$env:DEMO_PROXY_SG = "socks5://127.0.0.1:1082"
python demo.py
```

默认每次为每个实例生成独立的随机 seed。可通过 `DEMO_SEED_JP` 和 `DEMO_SEED_SG` 复用指定值。使用本地浏览器时可设置 `YSBROWSER_EXECUTABLE` 为其可执行文件路径。回到终端按 Enter 关闭两个实例。

### 复现录制用的两个环境

在运行 `python demo.py` 前设置这两个变量。

```powershell
$env:DEMO_SEED_JP = "ba28f7ff2a57ef2c8cec06c9"
$env:DEMO_SEED_SG = "8fa3896485d88c898760ee19"
```

向下滚动首页并展开“字体列表”。然后从实用工具进入 [BrowserScan 的 Canvas 检测页](https://www.browserscan.net/zh/canvas)，对照“图像详情”里第一个 IDAT 数据块的 CRC。这次 Windows 154 录制环境中，日本实例检出 130 个字体，CRC 为 `F59C4B83`；新加坡实例检出 129 个字体，CRC 为 `B0367D20`。两边首页的 Canvas 摘要都是 `08F7825A`。字体安装情况、渲染环境和检测页版本都可能影响复测结果。
