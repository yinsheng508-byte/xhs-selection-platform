# 小红书采集与选品监控平台

把「发现商品 → 筛选店铺 → 持续跟踪销量变化」串起来，供个人研究和团队选品使用。

- **手机模拟器采集**：按关键词采集商品、笔记、店铺商品和评论。
- **千帆榜单采集**：从成交榜前 200 名中找出粉丝少于 2,000 的账号，再看关联店铺销量前三。
- **Web 工作台**：添加商品/店铺链接，每天跟踪累计销量、趋势和日增估算。

三项功能可以分开用，只装自己需要的部分。

> 本仓库公开，无需 GitHub 账号即可下载：`git clone https://github.com/yinsheng508-byte/xhs-selection-platform.git`。数据仅用于选品学习与交流，请遵守平台规则，控制采集频率。

## 一、先选你的电脑

**Mac 和 Windows 共享核心代码，并分别维护平台分支**。程序会自动识别系统；安装脚本和模拟器按平台选择：

| | Mac | Windows |
|---|---|---|
| 源码分支 | `platform/mac` | `platform/windows-ldplayer` |
| 模拟器 | MuMu | 雷电 9（官方本地 64 位版） |
| 安装脚本 | `scripts/mac/setup.sh` | `scripts/windows/setup.ps1` |
| 启动 / 停止 | `scripts/mac/dev start \| status \| stop` | `scripts/windows/dev.ps1 start \| status \| stop` |
| 模拟器工具 | — | `scripts/windows/ldplayer-preflight.ps1`、`ldplayer-install-ca.ps1` |
| 详细指南 | [Mac 安装指南](docs/installation/macos.md) | [Windows 安装指南](docs/installation/windows.md) |

自建长期运行的 Web 监控服务推荐 Linux 服务器，见 [Linux 部署](docs/deployment.md)。**只想用老师已部署好的 Web 工作台？用浏览器打开网址即可，什么都不用装。**

## 二、各功能需要准备什么

| 你想做什么 | 需要安装 | 使用手册 |
|---|---|---|
| 按关键词发现商品、笔记、评论 | Python 依赖 + PostgreSQL + 模拟器 + 抓包环境 | [手机采集](docs/features/mobile-collection.md) |
| 从千帆成交榜找低粉账号和店铺 | 千帆独立环境 + 模拟器（不需要数据库和 Web） | [千帆榜单](docs/features/qianfan-ranking.md) |
| 自己运行 Web 工作台做每日监控 | Python 依赖 + PostgreSQL + 前端 + Chromium | [Web 工作台](docs/features/web-workbench.md) |

## 三、5 步完成安装

以下以「本机运行 Web 工作台 + 手机采集」为例。每一步的详细说明见对应平台指南。

**1. 安装基础工具**：Git、[uv](https://docs.astral.sh/uv/)、Node.js（20.19+ / 22.12+）、pnpm 11.2.2、PostgreSQL 16。

```sh
# Mac（需先装 Homebrew：https://brew.sh/）
brew install git uv node@24 postgresql@16
npm install --global pnpm@11.2.2
```

```powershell
# Windows（PowerShell）
winget install --id Git.Git --exact
winget install --id astral-sh.uv --exact
winget install --id OpenJS.NodeJS.LTS --exact
npm install --global pnpm@11.2.2
# PostgreSQL 16 从官网下载安装：https://www.postgresql.org/download/windows/
```

**2. 下载源码**

```sh
git clone https://github.com/yinsheng508-byte/xhs-selection-platform.git
cd xhs-selection-platform
```

安装前选择对应路线：Mac 运行 `git switch platform/mac`；Windows 运行 `git switch platform/windows-ldplayer`。直接克隆默认 `main` 不会自动切换到平台分支。

**3. 运行安装脚本**（按锁文件装依赖、生成 `.env`、自动做环境自检）

```sh
# Mac
./scripts/mac/setup.sh --with-capture
```

```powershell
# Windows
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows\setup.ps1 -WithCapture
```

不需要手机采集可去掉 `--with-capture` / `-WithCapture`；需要 Web 每日监控再加 `--with-browser` / `-WithBrowser`。

**4. 建数据库并填写 `.env`**：为本项目建一个专用数据库和账号（步骤见平台指南），把 `.env` 里的 `REPLACE_ME` 换成你的密码，然后：

```sh
uv run alembic upgrade head
uv run python scripts/doctor.py   # 再检查一遍，全部 ✅ 即可
```

**5. 启动**

```sh
./scripts/mac/dev start                                                   # Mac
```

```powershell
powershell -ExecutionPolicy Bypass -File scripts\windows\dev.ps1 start    # Windows
```

浏览器打开 <http://127.0.0.1:15173>。第一次使用先创建运营账号：`uv run python -m xhs_platform.workbench.cli invite 我的账号 --role operator`，然后在登录页切换到「运营登录」。

## 四、让 AI 帮你安装

不熟悉命令行时，可以用能操作本机终端的 AI 编程助手（如 Claude Code、Codex）。把下面这段发给它：

```text
请帮我安装这个项目：https://github.com/yinsheng508-byte/xhs-selection-platform
先读 README.md 和 docs/installation/ai-setup.md，自动判断我是 Mac 还是 Windows，
使用 scripts/ 下对应平台的安装脚本。
我的目标是：【手机商品采集 / 千帆榜单 / 本机 Web 工作台】。
只装我需要的部分；遇到系统授权、App 登录、验证码、证书信任时告诉我怎么操作。
密码只写进 .env，不要显示在聊天里。装完先不要开始大规模采集。
```

更细的分阶段流程见 [AI 安装指南](docs/installation/ai-setup.md)。

## 五、当前平台支持情况

| 功能 | Mac + MuMu | Windows + 雷电 |
|---|---|---|
| 商品采集（列表 / 卖家身份补全） | ✅ | ✅ |
| 笔记列表与详情、指定笔记评论 | ✅ | ✅ |
| 店铺商品采集 | ✅ | ✅ |
| 千帆榜单 | ✅ | ⚠️ 设备适配已完成，完整榜单流程待验收 |
| 两台模拟器同时采集 | ✅ | ⚠️ 可并行启动，同时完成采集待验收 |
| 本机 Web 工作台 | ✅ | ✅ |

✅ 表示已经过真实小样本验证；换一台电脑后仍建议先用 1 个关键词、少量目标试跑，确认结果正常再扩大范围。目前没有 `.exe` / `.dmg` 安装包，都是源码安装。

## 六、文档导航

| 文档 | 内容 |
|---|---|
| [安装路线总览](docs/installation/README.md) | 选择系统、组件、工具版本 |
| [Mac 安装指南](docs/installation/macos.md) / [Windows 安装指南](docs/installation/windows.md) | 从零安装、数据库、模拟器、启动 |
| [手机采集](docs/features/mobile-collection.md) · [千帆榜单](docs/features/qianfan-ranking.md) · [Web 工作台](docs/features/web-workbench.md) | 三个功能的使用手册 |
| [命令速查](docs/usage.md) | 常用命令、端口 |
| [常见问题](docs/faq.md) | 安装、设备、登录、无数据等排查 |
| [Linux 部署](docs/deployment.md) · [系统结构](docs/architecture.md) | 服务端部署与数据说明 |
| [更新记录](CHANGELOG.md) | 每次更新的内容 |

## 使用须知

- 网页展示的是平台公开计数及推算结果，不是真实订单明细，也不代表收益承诺。
- 只在自己有权访问的账号和数据范围内使用；App 登录、验证码由本人处理，不要通过换账号、改设备标识来绕过平台限制。
- 仓库不含任何真实数据、账号、Cookie、证书私钥或设备配置；你的 `.env`、`data/` 目录也不会被提交到 Git。
- 站点名称可在 `apps/web/.env.local` 中用 `VITE_BRAND_NAME`、`VITE_LOGIN_NOTICE` 自定义，Logo 替换 `apps/web/public/brand-logo.png`。
