# Windows 指南：雷电连接与手机采集

[返回总说明](../../README.md) · [AI 安装提示词](ai-setup.md) · [平台选择](README.md)

`platform/windows-ldplayer` 已在 Windows 11、雷电 9、Android 9 上完成商品列表、笔记、指定笔记评论、卖家身份补全及店铺商品的小样本验收。核对了任务/分片状态、数据库、证据、代理及反向端口归还。千帆 App 已从小红书官方旧版下载中心安装在第一台，尚待本人确认隐私协议并登录；第二台小红书已升级到官网安装包 8.84.5.5，尚待本人登录。因此千帆榜单和双设备同时采集还没有端到端通过。

Windows 路线在 `platform/windows-ldplayer` 分支维护；`platform/mac` 保留当前 Mac + MuMu 路线。两条分支从同一发布基线建立。跨平台业务修改应分别验证后再同步，设备路径、锁、进程与抓包依赖按平台实现。

## 先看你属于哪一种情况

| 目标 | 现在怎么做 | 当前边界 |
|---|---|---|
| 浏览已有Web、添加监控、收藏和筛选 | 浏览器访问已部署地址 | 不需要安装模拟器或本地Python |
| 自己长期运行Web监控 | 推荐独立Linux服务端，Windows用于访问/管理 | 按部署指南重新配置与验收 |
| 准备手机采集 | 雷电本地64位版、独立抓包环境和本机采集代理 | 商品、笔记、评论、卖家身份和店铺商品已有小样本验收 |
| 准备千帆榜单采集 | 在雷电准备千帆、小红书与本人登录 | 雷电设备与进程适配已运行；千帆旧版已安装但未登录，榜单未端到端验收 |
| 希望所有组件都在Windows本机 | 本机 PostgreSQL、API、采集代理和雷电 | 已完成上述小样本；安装和凭据仍需按本机配置 |

## 与 Mac 路线的差异

本分支对手机采集所需的文件锁、子进程、抓包控制通道、证据路径和页面识别做了 Windows 适配。其他设备路线的状态如下：

| 限制 | 相关位置 | 影响 |
|---|---|---|
| 文件锁与设备子进程 | core/filelock.py、mobile/device/session.py | 商品、笔记、评论采集已用雷电实例实测 |
| 抓包依赖与控制通道 | mobile/capture/runtime-requirements-windows.lock、mobile/capture/ipc.py | 使用独立 Windows 抓包环境和本机认证控制通道 |
| 千帆设备、进程和抓包运行时 | mobile/rankings/device.py、process.py、capture.py | 雷电实例发现与缺装退出已验证；榜单与店铺前三仍待登录后验收 |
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

完成采集时，以任务和分片均为 `completed`、服务端收据和数据库记录、证据路径、模拟器回到首页、ADB 代理及 reverse 恢复为空作为验收项。卖家身份补全从已打开商品的 `detail/primary` 响应核实 SKU 与 seller_id；缺失时仍会保留商品并标为部分完成。千帆榜单仍需单独验收。

### 本机小样本验收记录（2026-12-07 至 2026-12-08）

使用已登录的小红书、雷电 9 的 Android 9 实例、Windows 原生 Python/API/PostgreSQL 和独立抓包环境。关键词样本为“笔记本支架”及“笔记本电脑支架”。这些结果说明下表中的**具体路线**可运行，不代表长时间采集或其他账号、App 版本已通过。

| 路线 | 结果 | 核对依据 |
|---|---|---|
| `collect_goods`，`list_only`，目标 2 | 通过 | 任务 `cbd24d9c-6817-4967-ab12-9d82255a554f` 完成；2 件商品、2 份响应证据、服务端收据；代理与 reverse 已归还 |
| `collect_notes`，列表目标 1 | 通过 | 任务 `23fbac07-7cdb-4464-8561-2924d868cfa8` 完成；1 条笔记、1 条新命中及响应证据；覆盖当前 `edith.xiaohongshu.com` 搜索域名 |
| `collect_notes`，列表目标 1、`detail_top=1` | 通过 | 任务 `69a250e7-d784-4827-8740-ecdd062eb917` 完成；1 条详情成功，3 份证据，详情级别为 `detail` |
| `collect_note_comments`，指定 1 条笔记 | 通过 | 任务 `38fa8393-df46-4316-b579-75e4cae631ff` 完成；11 条根评论、16 条回复，覆盖 1 条笔记；代理与 reverse 已归还 |
| `collect_goods`，默认 `identity_only` | 通过 | 任务 `dbbd72a5-a918-40ef-8720-78a2e88f282e` 完成；2 件商品均由详情响应核实 seller_id，代理与 reverse 已归还 |
| `collect_shop_goods`，从商品进入店铺 | 通过 | `0e1b15f8-ef18-4a9c-b8ef-997af0ff5b8b` 的列表策略及 `6df92124-a257-452f-a519-461e978031b3` 的默认身份策略均完成 |
| `collect_shop_goods`，只给已知 seller_id | 通过 | `52461252-e7d1-45cd-a5fb-55073a311143` 自动关联库内商品，完成 1 件达标商品和证据入库；使用双槽执行器的单槽配置 |
| 千帆雷电预检与缺装恢复 | 通过前置验证 | 安装千帆前能发现指定实例；缺少 `com.xingin.eva` 时返回 `APP_NOT_INSTALLED`，生成报告并归还锁，未冒充榜单成功。随后从官方旧版下载中心安装 4.8.1，待本人确认隐私协议、升级并登录 |
| 双槽独立启动与隔离 | 通过小样本 | 小红书 9.33.4 两台均登录后并行运行；商品任务 `de832ab9-91e4-4432-bfad-99650c15b187` 完成，2 条新命中、1 件达标；笔记任务 `f2d1cfe3-398f-473c-9c92-6aa4db703989` 完成，1 条确认命中；两台均回首页，代理及 reverse 已归还 |
| 千帆成交榜与店铺前三、长期排期 | 未验收 | 需要千帆 App 升级登录及真实榜单响应；不能以缺装恢复替代业务验收 |

上述已通过任务的分片也均完成，收件箱无待发记录；每次收尾均核对模拟器回到小红书首页、ADB 代理为空、reverse 列表为空。评论数量为接口实际返回页的记录数，任务上限 `root_limit=1` 不等于数据库只写入 1 条评论。

更新模拟器中的小红书后，若抓包激活超时，先逐台核对系统证书。2026-12-08 第一台更新后丢失了本机抓包 CA，重新运行 `ldplayer-install-ca.ps1 -Index 0` 后恢复；第二台证书仍在。商品销量排序入口在 9.33.4 中曾出现一次临时找不到，以上并行验收采用默认综合排序；销量排序仍需单独复验。

## Windows 用户怎样使用 Web

### 直接访问已有站点

由部署者提供网站地址、学员入口密码或运营账号。使用[Web工作台手册](../features/web-workbench.md)，不需要把Linux后端安装在Windows上。

### 自己部署

推荐让AI在本人指定的Linux服务器按[部署指南](../deployment.md)配置，再从Windows浏览器访问。服务端的抓取、计算与每日排期均在该Linux环境运行。

若选择WSL2/Docker Desktop，先按[Docker官方Windows安装文档](https://docs.docker.com/desktop/setup/install/windows-install/)核对系统要求与后端设置；Linux命令在对应Linux环境执行，PowerShell检测雷电仍在Windows执行。项目现有compose服务为Linux镜像，不能切成Windows容器理解为已完成适配。虚拟化兼容性、浏览器、文件权限、网络和采样都需单独验证。

## 剩余验收顺序

先在第二台雷电实例登录小红书，分别指定独立的 `serial`、`device_id` 和 `capture_port`，再用两个明确的小任务验证同时采集。第一台千帆安装包来自[小红书官方旧版下载中心](https://ironman.xiaohongshu.com/mobile/app/thor)，当前停在隐私协议页；本人同意协议、升级和登录后再验证实际榜单、账号绑定、店铺前三和报告。[千帆官网入口](https://ark.xiaohongshu.com/merchant/login?from=xhsweb)的下载二维码指向应用宝，可用于取得新版本。长期排期、断点、停止及重启恢复还需要各自留下任务和资源归还记录。

### 双模拟器配置

`collector.json` 使用 `devices` 数组声明两个槽位。以下仅展示结构；路径、serial 和端口须以预检结果填写。第二台未登录时，`SECURITY_CHALLENGE` 只暂停该槽位。

```json
{
  "api_url": "http://127.0.0.1:18001",
  "adb_path": "<雷电安装目录>\\adb.exe",
  "capture_python": "<独立抓包环境>\\Scripts\\python.exe",
  "confdir": "<本机私有 CA 目录>",
  "outbox_path": "data/collector-agent.db",
  "evidence_root": "data/evidence/mobile-windows",
  "status_path": "data/runtime/mobile-status.json",
  "instance_key": "windows-ldplayer-dual",
  "allow_temporary_proxy": true,
  "devices": [
    {"device_id": "ldplayer-0", "serial": "127.0.0.1:5555", "capture_port": 18889, "task_types": ["collect_goods"]},
    {"device_id": "ldplayer-1", "serial": "127.0.0.1:5557", "capture_port": 18891, "task_types": ["collect_goods"]}
  ]
}
```

运行 `python -m xhs_platform.mobile.multidevice.runtime --config collector.json`。首次测试加 `"drain": true` 和 `"once": true`，只领取显式启用的任务类型。实例重启后重新运行 CA 挂载脚本；两台都要各自安装证书。

### 千帆雷电环境

在独立榜单 Python 环境中安装项目和 `requirements-ranking.txt`，再设置：

```powershell
$env:XHS_RANK_LDPLAYER_DIR = '<雷电安装目录>'
$env:XHS_RANK_LDPLAYER_INDEX = '0'
$env:XHS_RANK_CAPTURE_PYTHON = '<独立抓包环境>\Scripts\python.exe'
$env:XHS_RANK_CONFDIR = '<本机私有 CA 目录>'
.\.venv-ranking\Scripts\xhs.exe ranking collect
```

缺少千帆 App 时执行器返回 `APP_NOT_INSTALLED` 并生成失败报告，不会把前置检查当作榜单采集成功。当前小红书版本的店铺入口可能打开用户主页，千帆账号到店铺前三的整条业务链仍要在登录后核验。
