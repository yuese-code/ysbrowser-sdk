<div align="center">

<h1>YSbrowser Python SDK</h1>
<p>用 Python 启动 YSbrowser、管理浏览器上下文和保存登录状态。支持同步与异步调用。</p>

[![PyPI](https://img.shields.io/pypi/v/ysbrowser-sdk?label=PyPI&style=flat-square)](https://pypi.org/project/ysbrowser-sdk/)
[![下载量](https://img.shields.io/pepy/dt/ysbrowser-sdk?label=Downloads&style=flat-square)](https://pepy.tech/projects/ysbrowser-sdk)
[![MIT](https://img.shields.io/badge/license-MIT-blue?style=flat-square)](LICENSE)

[快速开始](#快速开始) · [完整手册](https://yuese-code.github.io/YSbrowser/sdk/0.11.18/README.html) · [浏览器发行包](https://github.com/yuese-code/YSbrowser/releases/tag/6.16) · [问题反馈](https://github.com/yuese-code/ysbrowser-sdk/issues)

</div>

## 快速开始

SDK **0.11.18** 配套浏览器 **6.16**，需要 Python **3.10+**。在同一个 Python 环境和工作目录中依次运行以下命令。第一条安装 SDK，第二条下载浏览器并校验 SHA-256。

```shell
python -m pip install ysbrowser-sdk==0.11.18
python -m ysbrowser_sdk install
```

运行以下脚本，终端应输出 `浏览器已启动`。

```python
from ysbrowser_sdk.sync_api import YSBrowser

with YSBrowser(headless=True) as browser:
    page = browser.new_context().new_page()
    page.set_content("<h1>浏览器已启动</h1>")
    print(page.get_by_role("heading").inner_text())
```

| 使用场景 | 文档 |
| --- | --- |
| 在 Windows 或 Linux 上安装，使用已有浏览器 | [平台与安装说明](#安装) |
| 用 `async with` 启动浏览器 | [异步示例](https://yuese-code.github.io/YSbrowser/sdk/0.11.18/installation.html) |
| 保存账号状态，迁移用户资料 | [便携用户数据](#便携用户数据) |
| 配置广告过滤、订阅列表和上下文 | [广告过滤手册](https://yuese-code.github.io/YSbrowser/sdk/0.11.18/adblock.html) |
| 点击、拖动和读取操作结果 | [鼠标操作](#鼠标操作) · [拖动参数](https://yuese-code.github.io/YSbrowser/sdk/0.11.18/drag-element.html) |

## 安装

Windows 下载 `chrome.7z`，Linux 下载 Ubuntu 24.04 x86_64 AppImage。安装器会检查发行清单中的 SDK 版本，并在下载后校验 SHA-256。

当 GitHub 最新 Release 尚未提供与当前 SDK 配套的浏览器时，安装器会在下载浏览器前报告 `BROWSER_RELEASE_MISMATCH`。本地已编译的浏览器可以直接通过 `YSBrowser(executable_path=...)` 启动。

浏览器默认安装到当前目录的 `./browsers`，下载压缩包在解压完成后删除。随后在同一工作目录运行自动化脚本。需要其他版本时，可通过 `--url` 指定压缩包直链。

Linux 默认下载 AppImage，无需配置下载地址。也可设置 `YSBROWSER_LINUX_BROWSER_URL` 或 `--url` 覆盖。安装器赋予执行权限并记录入口，不会在安装期间执行下载的文件。SDK 与 AppImage 必须在同一个 Linux/WSL 环境运行；当前默认 Linux 包面向 Ubuntu 24.04 x86_64，要求 AVX2、FMA、F16C。Linux GPU 改动尚未覆盖所有路径。不同物理显卡、驱动和图形后端的验证数据仍不足，本次以软件渲染验收为主。 Ubuntu AppArmor 沙箱处理见 [6.16 发布说明](https://github.com/yuese-code/YSbrowser/releases/tag/6.16)。

Python 包不包含浏览器，依赖 Patchright 1.64.2、NumPy 和 ONNX Runtime；鼠标模型推理不需要 PyTorch。请勿单独升级固定版本的 Patchright。

## 同步使用

```python
from ysbrowser_sdk.sync_api import YSBrowser

with YSBrowser(headless=False) as browser:
    context = browser.new_context()
    page = context.new_page()
    page.set_content('<button style="position:absolute;left:700px;top:300px">目标</button>')
    mouse = context.mouse(page)

    # 按模型轨迹从指定起点移动到终点
    result = mouse.move_between(100, 200, 500, 300)

    # 移动到指定元素并点击
    result = mouse.click_element(page.get_by_role("button", name="目标"))
    print(result.plan.model_id, result.plan.data_source)
```

异步代码从 `ysbrowser_sdk.async_api` 导入，使用 `async with`，并在异步操作前加 `await`。完整示例见[使用手册](https://yuese-code.github.io/YSbrowser/sdk/0.11.18/installation.html)。

## Windows 与 Linux 配置

两种系统使用同一个 Python 安装包和同一套同步、异步接口。所有文件路径均相对于运行 Python 的系统解析。

省略 `server_gpu_backend` 时，Windows 默认使用 `warp`，Linux 默认使用 `llvmpipe`。显式指定时会在启动前校验：

| 系统 | 支持的图形后端 |
| --- | --- |
| Windows | `warp`、`swiftshader` |
| Linux | `llvmpipe`、`native`、`software`、`swiftshader` |

已有浏览器时，可以直接传入可执行文件路径：

```python
from ysbrowser_sdk.sync_api import YSBrowser

# Windows 使用 ./browser/chrome.exe；Linux 使用 ./browser/chrome
with YSBrowser(executable_path="./browser/chrome.exe", headless=False) as browser:
    context = browser.new_context()
    page = context.new_page()
    page.set_content("<h1>浏览器已启动</h1>")
```

Linux 需要安装 Chromium 所需的共享库、字体和沙箱运行依赖。配套 Linux 包提供本地语音运行组件；实际播放声音需要可用的音频输出。在 WSL 中显示窗口和播放声音，还需要可用的 WSLg 图形和音频环境。

## 鼠标操作

鼠标轨迹由随包模型生成。`move()`、`move_to()` 使用绝对坐标，`move_by()` 使用相对距离，`move_between()` 指定起点和终点。省略 `duration_s` 时，模型自动预测运动时长。

模型操作通过 `context.mouse(page)` 调用；`page.mouse` 和定位器仍按 Patchright 原生接口使用。

- [鼠标完整接口](https://yuese-code.github.io/YSbrowser/sdk/0.11.18/mouse.html)
- [上下文与代理](https://yuese-code.github.io/YSbrowser/sdk/0.11.18/proxy.html)
- [上下文参数及诊断](https://yuese-code.github.io/YSbrowser/sdk/0.11.18/context-options.html)
- [从 A 点到 B 点的可运行示例](https://yuese-code.github.io/YSbrowser/sdk/0.11.18/examples/mouse_between.py)
- [拖动示例](https://yuese-code.github.io/YSbrowser/sdk/0.11.18/examples/mouse_drag.py)


## 便携用户数据

启动参数 `--portable-user-data` 用于便携用户数据。迁移时完整复制已关闭的用户目录，包括 `Local State`。

同步和异步 SDK 均可设置：

```python
with YSBrowser(portable_user_data=True) as browser:
    context = browser.new_context()
```

该选项仅控制浏览器启动模式，不会将 `new_context()` 改为持久化会话。SDK 的临时用户目录与无痕 Context 不应作为长期登录资料保存方式；Context 登录状态使用 `storage_state` 导出／恢复。需要长期保留完整用户目录时使用浏览器命令行：

```shell
YSbrowser --user-data-dir="./profiles/profile-01" --portable-user-data
```

Linux 将目录替换为本机路径。已有资料需先在原环境完成迁移；此参数不能恢复原本已无法解密的数据。整个目录包含登录凭据，请妥善保管。

## WebRTC 出口策略

为 Context 同时配置 `proxy=ProxyConfig(...)` 和 `fingerprint=FingerprintProfile(web_rtc_ip_policy="proxy")` 后，ICE 仅使用可用代理路径。代理不可用时停止。`"disabled"` 关闭 ICE 联网，保留 `RTCPeerConnection` 和 SDP。省略策略时，WebRTC 可能直连。[SDK 配置与示例](https://yuese-code.github.io/YSbrowser/sdk/0.11.18/proxy.html#webrtc-出口策略)

## 示例与许可

[双节点 Python 示例](examples/browserscan/)

SDK 自研代码采用 [MIT 许可证](LICENSE)。第三方组件遵循各自的许可证，详见[随包许可声明](docs/licenses/)。浏览器发行包的适用条款见[浏览器许可说明](https://github.com/yuese-code/YSbrowser#浏览器许可)。
