# Windows 指南：雷电连接与商品采集

[返回总说明](../../README.md) · [AI 安装提示词](ai-setup.md) · [平台选择](README.md)

`platform/windows-ldplayer` 已在 Windows 11、雷电 9、Android 9 上完成原生商品列表小样本验收：关键词“笔记本支架”、`list_only`、目标 2 件，任务与分片均为 `completed`，2 件商品和 2 份响应证据入库，代理和反向端口恢复。该结论只覆盖商品列表路线；默认 `identity_only` 的卖家身份补全仍可能返回 `SELLER_ID_INCOMPLETE`。

Windows 路线在 `platform/windows-ldplayer` 分支维护；`platform/mac` 保留当前 Mac + MuMu 路线。两条分支从同一发布基线建立。跨平台业务修改应分别验证后再同步，设备路径、锁、进程与抓包依赖按平台实现。

## 先看你属于哪一种情况

| 目标 | 现在怎么做 | 当前边界 |
|---|---|---|
| 浏览已有Web、添加监控、收藏和筛选 | 浏览器访问已部署地址 | 不需要安装模拟器或本地Python |
| 自己长期运行Web监控 | 推荐独立Linux服务端，Windows用于访问/管理 | 按部署指南重新配置与验收 |
| 准备手机商品采集 | 雷电本地64位版、独立抓包环境和本机采集代理 | 商品列表 `list_only` 已验收；卖家身份补全仍需按页面核验 |
| 准备千帆榜单采集 | 在雷电准备千帆、小红书与本人登录 | 千帆MuMu适配器尚未替换成雷电 |
| 希望所有组件都在Windows本机 | 本机 PostgreSQL、API、采集代理和雷电 | 已完成上述小样本；安装和凭据仍需按本机配置 |

## 与 Mac 路线的差异

本分支对商品采集所需的文件锁、子进程、抓包控制通道、证据路径和页面识别做了 Windows 适配。其他设备路线的状态如下：

| 限制 | 相关位置 | 影响 |
|---|---|---|
| 文件锁与设备子进程 | core/filelock.py、mobile/device/session.py | 商品采集已用雷电实例实测 |
| 抓包依赖与控制通道 | mobile/capture/runtime-requirements-windows.lock、mobile/capture/ipc.py | 使用独立 Windows 抓包环境和本机认证控制通道 |
| MuMu工具路径固定 | mobile/rankings/device.py | 千帆榜单尚未完成雷电端到端验收 |
| macOS服务管理 | scripts/dev | Windows 上按本机服务方式运行 API 和数据库 |

`monitor_ua_platform=Windows`只是浏览器请求平台配置，不是设备适配开关。Mac 与 Windows 分支分别验证，再同步跨平台业务修改。

## 第一步：让 AI 检测 Windows 工具

先检测系统版本、CPU架构、硬件虚拟化、已有工具和正在运行的模拟器。不要直接关闭Hyper-V、系统安全或其他软件来尝试“提速”。

需要Git或uv时，AI可在确认WinGet可用后按官方来源安装缺失工具：

```powershell
winget install --id Git.Git --exact
winget install --id astral-sh.uv --exact
uv python install 3.12
```

这一步只是工具准备，不要接着把Mac抓包依赖锁安装失败当作可忽略项。仅做雷电准备也不必先装前端、数据库和Docker。

## 第二步：从官方渠道安装雷电

- 推荐雷电官方本地64位版，单实例起步，记录实际版本和安装目录。
- 可以参考官方雷电9和当前版本的开发者说明；不同版本目录、界面和工具名可能不同。
- 在设置中按实际界面启用本地ADB调试连接；需要本人确认的设置由AI明确说明。
- 在该实例中由本人登录小红书；使用千帆榜单时再安装并登录千帆。

下载与说明：[雷电官网](https://www.ldmnq.com/)、[官方ADB教程](https://help.ldmnq.com/docs/LD9adbserver)、[官方命令行说明](https://www.ldplayer.net/support/introduction-to-ldplayer-command-line-interface.html)。模拟器支持ADB不代表本项目已适配。

## 第三步：让 AI 找出真实实例与 serial

在PowerShell运行以下只读检测；AI也可以自动发现目录，不能硬猜`C:\LDPlayer`或固定端口。

```powershell
$LdInstallDir = Read-Host '请输入雷电实际安装目录'
$LdConsole = Join-Path $LdInstallDir 'ldconsole.exe'
if (-not (Test-Path $LdConsole)) {
    $LdConsole = Join-Path $LdInstallDir 'dnconsole.exe'
}
$LdAdb = Join-Path $LdInstallDir 'adb.exe'
if (-not (Test-Path $LdConsole) -or -not (Test-Path $LdAdb)) {
    throw '未找到雷电命令行工具和ADB，请核对安装目录'
}
& $LdConsole list2
& $LdAdb devices -l
```

从实际输出选择目标设备，不自动取第一条记录。再检查：

```powershell
$LdSerial = Read-Host '请输入刚才确认的设备serial'
& $LdAdb -s $LdSerial shell getprop ro.build.version.release
& $LdAdb -s $LdSerial shell pm path com.xingin.xhs
& $LdAdb -s $LdSerial shell pm path com.xingin.eva
```

最后一条只在需要千帆时检查。`list2`用于实例索引等信息，`adb devices`用于设备连接；二者需要对应核实。不同官方教程可能给出设备号或端口公式，实际输出才是本机依据。不要把`emulator-5554`和TCP端口5555当成同一个值。

如果已有其他设备或工具使用ADB，不直接执行`adb kill-server`、`quitall`或结束全机模拟器。先记录冲突和实际所属进程，处理指定实例。

### 本分支的重复预检

在 PowerShell 中指定本机真实安装目录和实例索引：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ldplayer-preflight.ps1 `
  -InstallDir 'D:\leidian\LDPlayer9' -Index 0 -Launch
```

脚本先核对 `list2` 中的实例与虚拟机进程，再找该进程实际监听的 ADB 端口；只连接该端口，并验证 Android 已启动和小红书包是否存在。它不会清空 App、重置设备、关闭其他模拟器或全局重启 ADB。`-OpenXhs` 可在预检通过后打开已安装的小红书，供本人登录。示例目录仅用于展示，其他电脑要换成真实路径。

`adb devices` 可能同时显示 `emulator-5554` 与 `127.0.0.1:5555`。这两个 serial 在某些雷电版本中指向同一个实例；请用 Android `boot_id` 核对，不要把它们当作两台设备。运行任务时始终明确指定一个 serial。

主 Python 3.12 环境安装项目和 `src/xhs_platform/mobile/device/requirements.txt`；另建独立抓包环境，安装 `src/xhs_platform/mobile/capture/runtime-requirements-windows.lock`。不能把 Mac 专用锁文件用于 Windows。预检只验证设备连接，完整采集还需要 API、数据库、登录状态和抓包 CA。

### 抓包 CA 与重启后的恢复

首次使用时，为该雷电实例启用 root 并重启；用独立抓包环境的 mitmproxy 在私有目录生成 CA，确认 CA 来源是本机当前抓包环境。随后运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ldplayer-install-ca.ps1 `
  -InstallDir '<雷电安装目录>' -Index 0 `
  -CaCertPath '<私有抓包目录>\mitmproxy-ca-cert.pem' `
  -CapturePython '<独立抓包环境>\Scripts\python.exe'
```

脚本只操作指定实例，核对 root、从证书计算 Android 文件名，将当前系统证书和这张 CA 复制到私有暂存目录，再把目录运行时挂载到 Android 系统信任目录。**模拟器重启后挂载会消失，需重新运行脚本。** 它不会清空 App 数据或替换系统镜像。验收时还要实际确认代理下 HTTPS 与小红书目标响应可用，不能只检查证书文件存在。

## 第四步：保存环境准备结果

让AI在本机私有目录记录：

- Windows版本与架构；雷电版本和实际工具路径。
- 目标实例索引、实际serial及Android版本。
- 小红书/千帆是否安装、本人是否完成登录。
- ADB是否正常；证书/抓包是否已经在本人环境完成验证。
- 本项目的文件锁、进程、依赖和千帆设备适配尚缺什么。

完成商品采集时，以任务和分片均为 `completed`、服务端收据和数据库商品记录、证据路径、模拟器回到首页、ADB 代理及 reverse 恢复为空作为验收项。当前 `identity_only` 缺卖家身份时会保留已采商品并标为部分完成；不要将其误报为完整成功。千帆榜单仍需单独验收。

## Windows 用户怎样使用 Web

### 直接访问已有站点

由部署者提供网站地址、学员入口密码或运营账号。使用[Web工作台手册](../features/web-workbench.md)，不需要把Linux后端安装在Windows上。

### 自己部署

推荐让AI在本人指定的Linux服务器按[部署指南](../deployment.md)配置，再从Windows浏览器访问。服务端的抓取、计算与每日排期均在该Linux环境运行。

若选择WSL2/Docker Desktop，先按[Docker官方Windows安装文档](https://docs.docker.com/desktop/setup/install/windows-install/)核对系统要求与后端设置；Linux命令在对应Linux环境执行，PowerShell检测雷电仍在Windows执行。项目现有compose服务为Linux镜像，不能切成Windows容器理解为已完成适配。虚拟化兼容性、浏览器、文件权限、网络和采样都需单独验证。

## 什么时候才能称为 Windows 雷电版可用

需要正式完成设备发现、锁/进程控制、平台依赖、代理归还、未知动作停止等适配，并至少验证：单设备有限商品入库、千帆固定流程、断点恢复、停止清理、账号限制、重启连接与数据正确性。现在的环境准备文档不替代这些验收。

本轮文档不会交付或暗示这些能力已经完成。后续适配应在独立任务中开发，并在真实Windows雷电环境留下验证结果。
