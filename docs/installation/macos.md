# Mac 安装指南：MuMu、本地采集与 Web

[返回总说明](../../README.md) · [AI 安装提示词](ai-setup.md) · [手机采集手册](../features/mobile-collection.md)

适用：在 Mac 上运行当前源码的手机采集或千帆榜单。只访问现有 Web 网站时不需要本页安装。MuMu 是否支持你的芯片和 macOS 版本，以[官方说明](https://www.mumuplayer.com/help/mac/developer-support-function.html)及实际检测为准。

## 只安装千帆榜单

如果你只想得到千帆报告，可以跳过数据库、Web 和普通采集API，直接完成：

1. 安装Git、uv与Python3.12，获取源码。
2. 准备MuMu第一台运行实例，登录千帆和小红书，并完成本人抓包证书信任。
3. 按[千帆手册](../features/qianfan-ranking.md)创建`.venv-ranking`并检查命令。

不要为了跑千帆先安装全部组件。以下完整步骤适用于手机中心和本地Web。

## 第一步：让 AI 检测并安装工具

先检查已有版本，再安装缺失项。已有兼容工具可以直接复用。

| 工具 | 检查命令/方法 | 说明 |
|---|---|---|
| Git | `git --version` | 获取源码 |
| uv | `uv --version` | Python环境管理 |
| Python | `uv python find 3.12` | 项目要求3.12 |
| Node | `node --version` | 构建前端；推荐维护中的24LTS |
| pnpm | `pnpm --version` | 根package.json固定11.2.2 |
| PostgreSQL | `psql --version`、实际服务与端口 | 16；不要覆盖已有数据库 |
| MuMu | 官方命令行工具与运行实例 | 账号、证书和设备状态另核 |

已有Homebrew时，新环境可由AI按需安装：

```sh
brew install git uv node@24 postgresql@16
uv python install 3.12
```

`node@24`可能没有自动加入当前PATH；让AI按`brew info node@24`提示配置对应终端，确认`node --version`后再安装pnpm：

```sh
npm install --global pnpm@11.2.2
```

未安装Homebrew时，采用[其官方安装方式](https://brew.sh/)或对应工具官方安装包。系统授权由本人完成。不要为了本项目替换整个系统Python或强制降级其他项目使用的Node。

## 第二步：获取源码并按锁安装

仓库现为私有。先向老师申请并完成身份核验，接受访问邀请，再在本机配置本人GitHub账号的Git凭据。使用GitHub CLI时按[认证步骤](ai-setup.md#先完成私有仓库授权)操作；也可以沿已有SSH或HTTPS凭据。未授权时clone报404/Repository not found属于访问问题，不能靠重装依赖解决。

```sh
git clone https://github.com/yinsheng508-byte/xhs-selection-platform.git
cd xhs-selection-platform
git log -1 --oneline
uv sync --locked --group mobile --group browser --group datasets
pnpm install --frozen-lockfile
pnpm --dir apps/web build
```

如果不使用Web，前端的pnpm步骤可以跳过。`uv.lock`和`pnpm-lock.yaml`安装失败时先看实际版本/平台错误，不随意重新生成锁文件。

普通手机采集的抓包环境独立安装：

```sh
uv venv --python 3.12 data/capture-runtime
uv pip install --python data/capture-runtime/bin/python -r src/xhs_platform/mobile/capture/runtime-requirements.lock
uv pip install --python data/capture-runtime/bin/python --no-deps -e .
```

这份抓包锁包含Mac平台依赖，不能当作Windows通用安装清单。千帆使用自己的独立环境，见其手册。

## 第三步：准备自己的 PostgreSQL 和私有配置

让AI先核对现有数据库服务。只有全新安装时，才按Homebrew说明启动自己的PG16；已有5432服务不能直接停止或替换。

为本项目建立专用非超级用户角色（例如`xhs_app`）和新数据库（例如`xhs_selection`）。密码只写本机私有文件，或由本人在交互提示中输入；不要在聊天、公开命令记录或Git中保存。

```sh
cp .env.example .env
chmod 600 .env
```

仅在`.env`不存在时复制。请AI根据实际数据库连接修改下列值；`REPLACE_ME`必须在本机替换：

```dotenv
XHS_DATABASE_URL=postgresql+psycopg://xhs_app:REPLACE_ME@127.0.0.1:5432/xhs_selection
XHS_EXPECTED_DATABASE=xhs_selection
XHS_API_PORT=18000
XHS_WEB_PORT=15173
XHS_WORKBENCH_ENABLED=true
XHS_WORKBENCH_DATABASE_MODE=single
XHS_WORKBENCH_ORIGIN=http://127.0.0.1:15173
XHS_WORKBENCH_SECURE_COOKIE=false
XHS_MONITOR_DATA_ROOT=data
XHS_MONITOR_TRANSPORT=browser_page
XHS_MONITOR_BROWSER_FALLBACK=false
XHS_MONITOR_IDENTITY_ENABLED=true
XHS_MONITOR_UA_PLATFORM=macOS
```

这份配置以本地Web为主；下一步启动手机内部API时会显式覆盖权限模式和端口。新库初始化：

```sh
uv run alembic heads
uv run alembic upgrade head
uv run alembic current
```

当前单head应为`0019_monitor_policy_context`。`upgrade`会修改指定数据库，执行前必须核对连接库名；已有业务库的升级需要先备份。

## 第四步：准备 MuMu 与 App

1. 从MuMu官方渠道安装适合本机的版本，先只启动一个实例。
2. 在MuMu开发者菜单开启ADB支持，使用官方命令行工具查看实例。
3. 在实例内安装并由本人登录小红书；需要千帆时再登录千帆。
4. 由本人确认抓包证书的来源和信任；AI检查证书路径与实际目标响应是否可用。

当前代码使用的默认位置为：

```text
/Applications/MuMuPlayer.app/Contents/MacOS/mumutool
/Applications/MuMuPlayer.app/Contents/MacOS/MuMuEmulator.app/Contents/MacOS/tools/adb
```

让AI读实际信息，不假设端口永远不变：

```sh
"/Applications/MuMuPlayer.app/Contents/MacOS/mumutool" info all
"/Applications/MuMuPlayer.app/Contents/MacOS/MuMuEmulator.app/Contents/MacOS/tools/adb" devices -l
```

普通手机采集配置允许显式提供ADB路径；千帆当前还固定上述MuMu工具位置，并要求第一台（index0）。路径不符时先记录适配问题，不能把普通采集的配置能力套到千帆。

证书文件存在不证明App已信任；`adb devices`显示device也不证明能正常采集。若登录、信任或网络仍未准备好，先完成该步骤再运行任务。不要把账号限制通过换账号、重置设备标识或关闭验证来掩盖。

## 第五步：分别启动 Web API 和内部采集 API

使用不同终端；以下端口是新安装约定，已有环境先检测再决定。

**终端A：Web API**

```sh
uv run uvicorn xhs_platform.core.api:create_app --factory --host 127.0.0.1 --port 18000
```

**终端B：内部采集API（仅需要手机采集时）**

```sh
XHS_API_PORT=18001 XHS_WORKBENCH_ENABLED=false uv run uvicorn xhs_platform.core.api:create_app --factory --host 127.0.0.1 --port 18001
```

**终端C：开发前端（需要Web时）**

```sh
pnpm --dir apps/web dev
```

前端使用根`.env`中的`XHS_API_PORT=18000`代理到Web API。浏览器访问`http://127.0.0.1:15173`；端口更改时同时核对代理和origin，避免把`localhost`与`127.0.0.1`混成不同入口。

本地先用运营登录验证：

```sh
uv run python -m xhs_platform.workbench.cli invite my-operator --role operator
```

在本机交互输入口令，然后到登录页切换“运营登录”。学员入口另需自己的`XHS_WORKBENCH_ENTRY_PASSWORD_HASH`，让AI用`workbench.auth.password_hash`生成并仅保存在私有配置；姓名不是可找回账号的凭证。

## 第六步：离线检查和下一步

```sh
uv run xhs --help
uv run xhs ranking --help
uv run xhs health --api-url http://127.0.0.1:18000
uv run xhs health --api-url http://127.0.0.1:18001
```

只启动了一个API时，只检查对应端口。健康响应应同时确认API与数据库身份。CLI帮助成功不代表设备、登录和平台响应已验收。

- 手机任务：[创建有限任务并核入库](../features/mobile-collection.md)。
- 千帆：[按固定流程生成报告](../features/qianfan-ranking.md)。
- Web监控：[浏览器、Worker、计算与数据发布](../features/web-workbench.md)。

停止这些前台服务用各自终端的`Ctrl+C`。采集进程还须核对缓冲、代理和设备资源是否收尾；不删除data或数据库来“恢复干净”。Linux常驻部署见[部署指南](../deployment.md)。

官方来源：[uv安装](https://docs.astral.sh/uv/getting-started/installation/)、[MuMu开发者功能](https://www.mumuplayer.com/help/mac/developer-support-function.html)、[Node下载](https://nodejs.org/en/download)。
