# 先选安装路线

[返回总说明](../../README.md) · [AI 安装提示词](ai-setup.md)

仓库为私有资料。请先按老师公布的方式提交学员身份和 GitHub 用户名（无需邮箱），收到邀请后用同一账号接受，再安装。认证方法见 [AI 指南](ai-setup.md#先完成私有仓库授权)。

## 1. 只装自己要用的部分

| 目标 | 数据库 / API | 前端 | 模拟器 / 抓包 | 看哪份指南 |
|---|---|---|---|---|
| 使用老师已部署的 Web | 不需要 | 浏览器即可 | 不需要 | 向部署者要网址和账号 |
| 只跑千帆榜单 | 不需要 | 不需要 | 需要 | [千帆手册](../features/qianfan-ranking.md) |
| 手机商品 / 笔记采集 | 需要 | 可选 | 需要 | [Mac](macos.md) / [Windows](windows.md) |
| 本机 Web 工作台 | 需要 | 需要 | 不需要 | [Mac](macos.md) / [Windows](windows.md) |
| 长期运行的 Web 监控服务 | 需要 | 需要 | 不需要 | [Linux 部署](../deployment.md) |

## 2. Mac 和 Windows 的区别

同一份代码，程序运行时自动识别系统。需要你区分的只有这些：

| | Mac | Windows |
|---|---|---|
| 模拟器 | MuMu | 雷电 9 本地 64 位版 |
| 安装脚本 | `./scripts/mac/setup.sh` | `scripts\windows\setup.ps1` |
| 启动 / 停止 | `./scripts/mac/dev start\|status\|stop`（launchd 后台） | `scripts\windows\dev.ps1 start\|status\|stop`（后台进程） |
| 抓包依赖锁 | `runtime-requirements.lock` | `runtime-requirements-windows.lock`（安装脚本自动选） |
| 虚拟环境路径 | `.venv/bin/…` | `.venv\Scripts\…` |
| 设置环境变量 | `XHS_API_PORT=18001 uv run …` | `$env:XHS_API_PORT='18001'; uv run …` |
| `.env` 中的 UA 平台 | `XHS_MONITOR_UA_PLATFORM=macOS` | `XHS_MONITOR_UA_PLATFORM=Windows`（安装脚本自动填） |

两个平台都可以随时运行 `uv run python scripts/doctor.py` 做环境自检。

**Linux** 用于长期运行的 Web / Worker 服务端。**WSL2 / Docker Desktop** 可作为服务端环境，但不要用 WSL 里的 Python 去驱动 Windows 的雷电 adb。

目前没有 `.exe`、`.msi`、`.dmg` 安装包，都是源码安装。

## 3. 工具版本

| 工具 | 版本 | 什么时候需要 |
|---|---|---|
| Git | 任意较新版本 | 下载和更新源码 |
| uv | 官方最新版 | 管理 Python 3.12 与依赖（安装脚本会自动装 Python 3.12） |
| Node.js | 20.19+ 或 22.12+（推荐 24 LTS） | 前端 |
| pnpm | 11.2.2 | 前端依赖 |
| PostgreSQL | 16 | 手机采集、Web 工作台 |
| MuMu / 雷电 | 官方最新版 | 手机采集、千帆 |
| Chromium | 由 Playwright 安装（`--with-browser`） | Web 每日监控 |

来源：[uv 安装](https://docs.astral.sh/uv/getting-started/installation/)、[Node 下载](https://nodejs.org/en/download)、[PostgreSQL 下载](https://www.postgresql.org/download/)。

## 4. 安装顺序

1. 确定目标：只看 Web、只跑千帆、手机采集，还是本机 Web 工作台。
2. 装基础工具 → 下载源码 → 运行安装脚本。
3. 需要数据库时，建一个新的专用库和账号，填写 `.env`，运行 `uv run alembic upgrade head`。
4. 运行 `scripts/doctor.py`，全部必需项 ✅ 后启动服务。
5. 手机采集：准备模拟器、登录 App、安装证书，先用 1 个关键词做小样本验证，再扩大规模。

## 5. 更新到新版本

```sh
./scripts/mac/dev stop          # Windows: powershell -ExecutionPolicy Bypass -File scripts\windows\dev.ps1 stop
git pull
./scripts/mac/setup.sh          # Windows: powershell -ExecutionPolicy Bypass -File scripts\windows\setup.ps1
uv run alembic upgrade head     # 已有数据时请先备份数据库
./scripts/mac/dev start         # Windows: … scripts\windows\dev.ps1 start
```

`.env` 和 `data/` 不会被更新覆盖。

下一步：[Mac 安装](macos.md) / [Windows 安装](windows.md) / [Linux 部署](../deployment.md)。
