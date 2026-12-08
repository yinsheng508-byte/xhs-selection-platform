# Windows 安装指南：雷电、本地采集与 Web

[返回总说明](../../README.md) · [AI 安装提示词](ai-setup.md) · [平台选择](README.md) · [手机采集手册](../features/mobile-collection.md)

适用：Windows 10/11 64 位，在本机运行手机采集、千帆榜单或 Web 工作台。`platform/windows-ldplayer` 与 Mac 路线共享核心代码，并单独维护雷电适配；程序会自动切换 Windows 下的文件锁、子进程和抓包控制通道。

**只访问老师已部署的 Web 网站时，不需要本页安装。**

## 当前支持情况

| 功能 | 状态 |
|---|---|
| 商品采集（列表、卖家身份补全）、笔记列表与详情、指定笔记评论、店铺商品 | ✅ 已在 Windows 11 + 雷电 9（Android 9）真实小样本验证 |
| 本机 API / Web 工作台 / PostgreSQL | ✅ |
| 千帆榜单 | ⚠️ 雷电实例发现、设备锁、抓包子进程已适配；登录千帆后的完整榜单流程待验收 |
| 两台雷电同时采集 | ✅ 两个槽位并行完成商品与笔记小样本采集，资源均已归还 |

## 第一步：安装基础工具

在 PowerShell 中执行（已装过的可跳过）：

```powershell
winget install --id Git.Git --exact
winget install --id astral-sh.uv --exact
winget install --id OpenJS.NodeJS.LTS --exact
```

**关闭并重新打开 PowerShell**，让新工具生效，然后：

```powershell
npm install --global pnpm@11.2.2
```

PostgreSQL 16 从[官网](https://www.postgresql.org/download/windows/)下载安装，安装时记住超级用户 `postgres` 的密码，端口保持 5432。不要为了提速关闭 Hyper-V、杀毒或其他系统安全功能。

## 第二步：下载源码并运行安装脚本

```powershell
git clone --branch platform/windows-ldplayer https://github.com/yinsheng508-byte/xhs-selection-platform.git
cd xhs-selection-platform
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows\setup.ps1 -WithCapture
```

安装脚本会：检查 git / uv / node / pnpm；按 `uv.lock` 安装 Python 3.12 与依赖；按 `pnpm-lock.yaml` 安装并构建前端；`-WithCapture` 时在 `data\capture-runtime` 建立 Windows 专用抓包环境（`runtime-requirements-windows.lock`）；`.env` 不存在时从模板生成（自动填 `XHS_MONITOR_UA_PLATFORM=Windows`）；最后运行环境自检。

| 参数 | 作用 |
|---|---|
| `-WithCapture` | 另装手机采集抓包环境 |
| `-WithBrowser` | 另装 Web 监控用的 Chromium |
| `-NoWeb` | 不装前端（只做手机采集时） |

> 不要把 Mac 的 `runtime-requirements.lock` 用在 Windows 上；也不要混用 WSL 里的 Python 和 Windows 的 `adb.exe`。

## 第三步：建数据库并填写 `.env`

打开「SQL Shell (psql)」或在 PowerShell 中（路径按实际安装版本调整）：

```powershell
& 'C:\Program Files\PostgreSQL\16\bin\psql.exe' -U postgres
```

在 psql 里执行（把 `你的密码` 换成你为本项目设置的密码）：

```sql
CREATE ROLE xhs_app LOGIN PASSWORD '你的密码';
CREATE DATABASE xhs_selection OWNER xhs_app;
\q
```

用记事本打开项目根目录的 `.env`，把 `REPLACE_ME` 替换为上面的密码。然后初始化数据库并复查：

```powershell
uv run alembic upgrade head
uv run python scripts/doctor.py
```

## 第四步：启动服务

```powershell
powershell -ExecutionPolicy Bypass -File scripts\windows\dev.ps1 start                # API(18000) + Web(15173)
powershell -ExecutionPolicy Bypass -File scripts\windows\dev.ps1 start -WithWorker    # 同时启动 Web 每日监控
powershell -ExecutionPolicy Bypass -File scripts\windows\dev.ps1 status               # 查看状态与健康检查
powershell -ExecutionPolicy Bypass -File scripts\windows\dev.ps1 stop                 # 停止
```

服务在后台运行，关闭 PowerShell 窗口不影响；日志在 `data\logs`。更新代码或修改 `.env` 后先 `stop` 再 `start`（或直接 `restart`）。

浏览器打开 <http://127.0.0.1:15173>。第一次使用先创建运营账号（按提示输入密码），再在登录页切换到「运营登录」：

```powershell
uv run python -m xhs_platform.workbench.cli invite 我的账号 --role operator
```

**只用 Web 工作台的话，到这里就装好了。** 下面是手机采集的准备。

## 第五步：安装雷电并找到设备

1. 从[雷电官网](https://www.ldmnq.com/)安装**雷电 9 本地 64 位版**，先只开一个实例。
2. 在雷电设置中开启「ADB 调试 → 开启本地连接」（参考[官方 ADB 教程](https://help.ldmnq.com/docs/LD9adbserver)）。
3. 在实例里安装小红书，由本人登录。

运行预检脚本（`-InstallDir` 换成你电脑上雷电的实际安装目录，`-Index` 是实例编号，第一台为 0）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows\ldplayer-preflight.ps1 `
  -InstallDir 'D:\leidian\LDPlayer9' -Index 0 -Launch
```

脚本会核对实例与虚拟机进程、找到该实例实际使用的 ADB 端口并连接，验证 Android 已启动、小红书已安装，最后输出该实例的 **serial**（形如 `127.0.0.1:5555`），后面配置要用。加 `-OpenXhs` 可在预检通过后直接打开小红书。脚本只读，不会清空 App、重置设备、关闭其他模拟器或重启全局 ADB。

> `adb devices` 可能同时显示 `emulator-5554` 和 `127.0.0.1:5555`，在部分雷电版本中它们是同一台设备，不要当成两台。任务配置里始终明确写一个 serial。

## 第六步：安装抓包证书

1. 在雷电设置中为该实例开启 **root**，然后重启实例。
2. 用抓包环境生成本机私有 CA（只需一次，存放在你自己的私有目录，例如 `data\mitm-ca`）：

   ```powershell
   New-Item -ItemType Directory -Force data\mitm-ca | Out-Null
   $p = Start-Process -PassThru -WindowStyle Hidden data\capture-runtime\Scripts\mitmdump.exe -ArgumentList '--set','confdir=data\mitm-ca','-p','18999'
   Start-Sleep 5; Stop-Process $p.Id
   ```

3. 把证书装进该实例：

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows\ldplayer-install-ca.ps1 `
     -InstallDir 'D:\leidian\LDPlayer9' -Index 0 `
     -CaCertPath 'data\mitm-ca\mitmproxy-ca-cert.pem' `
     -CapturePython 'data\capture-runtime\Scripts\python.exe'
   ```

**雷电实例每次重启后，证书挂载会消失，需要重新运行第 3 步。** 两台实例要各自安装。证书文件存在不代表 App 已信任，最终以小样本采集能拿到数据为准。

## 第七步：配置并运行手机采集

手机采集用一个单独的「内部采集 API」（端口 18001，关闭工作台权限模式）。新开一个 PowerShell：

```powershell
$env:XHS_API_PORT = '18001'; $env:XHS_WORKBENCH_ENABLED = 'false'; uv run xhs-api
```

在 `data\collector.json` 写入采集配置（单台设备示例，`<...>` 换成你的实际值）：

```json
{
  "api_url": "http://127.0.0.1:18001",
  "adb_path": "D:\\leidian\\LDPlayer9\\adb.exe",
  "capture_python": "data\\capture-runtime\\Scripts\\python.exe",
  "confdir": "data\\mitm-ca",
  "outbox_path": "data/collector-agent.db",
  "evidence_root": "data/evidence/mobile-windows",
  "status_path": "data/runtime/mobile-status.json",
  "instance_key": "windows-ldplayer",
  "allow_temporary_proxy": true,
  "devices": [
    {"device_id": "ldplayer-0", "serial": "<预检输出的 serial>", "capture_port": 18889, "task_types": ["collect_goods"]}
  ]
}
```

两台雷电时在 `devices` 里再加一项，使用不同的 `device_id`、`serial` 和 `capture_port`（例如 18891）。第二台未登录时只会暂停该槽位，不影响第一台。

启动执行器（前台运行，`Ctrl+C` 停止；也可以用 `dev.ps1 start -CollectorConfig data\collector.json` 放到后台）：

```powershell
uv run python -m xhs_platform.mobile.multidevice.runtime --config data\collector.json
```

建任务、查进度、核对入库的方法见[手机采集手册](../features/mobile-collection.md)（命令相同，Windows 下把 `XHS_API_PORT=18001 uv run …` 写成 `$env:XHS_API_PORT='18001'; uv run …`）。第一次建议加 `"once": true`、`"drain": true`，只用 1 个关键词、目标 2 件商品试跑；确认数据库里有结果、模拟器回到首页、代理已归还后再扩大范围。

## 本机小样本验收（2026-12-08）

Windows 11、雷电 9、Android 9、小红书 9.33.4，两台实例均已登录。关键词“笔记本支架”，双槽同时运行：第一台商品任务 `de832ab9-91e4-4432-bfad-99650c15b187` 完成，2 条新命中、1 件达到销量门槛；第二台笔记任务 `f2d1cfe3-398f-473c-9c92-6aa4db703989` 完成，确认 1 条笔记。两个任务及分片均为 `completed`，模拟器回到小红书首页，代理与 ADB reverse 均归还。商品使用默认综合排序；新版 App 的销量排序入口曾临时找不到，仍需单独复验。

第一台在 App 更新后丢失系统抓包证书，重新运行第六步的证书安装脚本才恢复响应采集。换机、重启或更新 App 后出现抓包激活超时，应逐台检查证书安装状态。

此前在同一台 Windows 机器上的单项小样本记录：

| 路线 | 已完成任务与核对结果 |
|---|---|
| 商品列表 `list_only` | `cbd24d9c-6817-4967-ab12-9d82255a554f`：2 件商品、响应证据与服务端收据 |
| 笔记列表与详情 | `23fbac07-7cdb-4464-8561-2924d868cfa8`：1 条笔记；`69a250e7-d784-4827-8740-ecdd062eb917`：1 条详情 |
| 指定笔记评论 | `38fa8393-df46-4316-b579-75e4cae631ff`：11 条根评论、16 条回复 |
| 商品卖家身份补全 | `dbbd72a5-a918-40ef-8720-78a2e88f282e`：2 件商品由详情响应核实 seller_id |
| 店铺商品 | `0e1b15f8-ef18-4a9c-b8ef-997af0ff5b8b` 与 `6df92124-a257-452f-a519-461e978031b3`：分别完成列表与身份策略 |

以上只证明这些小样本路线；千帆实际榜单、长时间运行和销量排序尚未完成相同级别的验收。

## 千帆榜单（待验收）

在独立的 `.venv-ranking` 环境中安装项目和 `requirements-ranking.txt`（见[千帆手册](../features/qianfan-ranking.md)），然后：

```powershell
$env:XHS_RANK_LDPLAYER_DIR = 'D:\leidian\LDPlayer9'
$env:XHS_RANK_LDPLAYER_INDEX = '0'
$env:XHS_RANK_CAPTURE_PYTHON = 'data\capture-runtime\Scripts\python.exe'
$env:XHS_RANK_CONFDIR = 'data\mitm-ca'
.\.venv-ranking\Scripts\xhs.exe ranking collect
```

需要在第一台实例安装并登录千帆 App。缺少 App 时会返回 `APP_NOT_INSTALLED` 并生成失败报告，不会把前置检查当成采集成功。

## 常见问题

| 现象 | 处理 |
|---|---|
| `无法加载文件 …ps1，因为在此系统上禁止运行脚本` | 命令前加 `powershell -ExecutionPolicy Bypass -File`（本页命令已带） |
| 运行脚本提示找不到 uv / node | 安装后要关闭并重新打开 PowerShell |
| `doctor.py` 显示 PostgreSQL 连不上 | 在「服务」里确认 `postgresql-x64-16` 已启动；检查 `.env` 端口 |
| 端口 18000 / 15173 被占用 | 在 `.env` 改 `XHS_API_PORT` / `XHS_WEB_PORT`，同时改 `XHS_WORKBENCH_ORIGIN` |
| 预检找不到雷电工具 | 确认 `-InstallDir` 下有 `ldconsole.exe`（或 `dnconsole.exe`）和 `adb.exe` |
| 采集时没有数据 | 雷电是否重启过（重启后要重装证书）、App 是否登录、是否出现验证码 |

更多见[常见问题](../faq.md)。自建长期运行的 Web 监控推荐 Linux 服务器，见[部署指南](../deployment.md)；WSL2 / Docker Desktop 也可用于服务端，但需要单独验证。
