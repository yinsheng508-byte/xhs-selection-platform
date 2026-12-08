# 让 AI 帮你安装和配置

[返回总说明](../../README.md) · [选择安装路线](README.md)

这份指南给能够读写本机文件、执行终端命令的 AI 编程助手使用。它负责检测、安装、配置与验证；你负责必要的系统授权、App 登录和验证码。普通聊天窗口只有在连接了这些能力后，才能操作你的电脑。

## 先完成私有仓库授权

按老师公布的申请方式提供学员身份和GitHub用户名，无需提供邮箱，核验通过后按安排获取访问。收到邀请时，先在GitHub登录同一个账号并接受；AI只能使用你本人已有的访问权限，不能绕过私有仓库限制。

已配置Git凭据或SSH的电脑可以继续使用。若选择GitHub CLI认证路线，先安装官方`gh`，再由本人完成浏览器登录：

```sh
gh auth status
gh auth login --web --hostname github.com
gh auth setup-git --hostname github.com
```

已登录正确账号时不需要重复login；setup-git会为该主机配置Git凭据助手，使用其他凭据管理方式时可沿现有配置。认证完成后才能clone私有仓库。不要把Token放进聊天、URL或提交的文件；具体见[GitHub CLI认证说明](https://cli.github.com/manual/gh_auth_login)。

## 可以直接复制的安装请求

把方括号中的目标改成自己的需要：

```text
请在我的电脑上安装并配置：
https://github.com/yinsheng508-byte/xhs-selection-platform

目标：【手机商品采集 / 千帆榜单 / 自建 Web 监控 / 使用现有 Web】。

这是私有仓库。请先确认我本人已获授权并接受邀请，核对本机GitHub认证账号。
如未授权，请明确提醒我联系老师；不要使用他人账号或要求我把Token发到聊天。
请先读取 README.md、docs/installation/README.md、
docs/installation/ai-setup.md，再自动选择 macos.md 或 windows.md。
功能步骤按 docs/features/ 下对应手册执行。

1. 先检测系统、CPU架构、已有工具、端口和模拟器，不覆盖现有环境。
2. 只装本目标需要的组件，使用Python3.12、项目锁定依赖和固定pnpm版本。
3. 需要数据库时，在我自己的环境创建专用角色和新库，不导入未知数据。
4. 私有配置放本机，替换占位值；不要把口令、Cookie、CA私钥打印到聊天。
5. Mac采用MuMu，用 scripts/mac/setup.sh 安装、scripts/mac/dev 启停；
   Windows采用雷电，用 scripts\windows\setup.ps1 安装、scripts\windows\dev.ps1 启停，
   雷电设备用 scripts\windows\ldplayer-preflight.ps1 预检。不要用 WSL 的 Python 驱动 Windows 的 adb。
6. 核对配置与CLI帮助，完成适用的离线检查和服务健康检查。
7. 需要本人操作的系统权限、登录、验证码和证书信任，请一次讲清具体步骤。
8. 不自动恢复旧任务或开始大规模采集；我给出样本后再做有限业务验证。
9. 结束时报告已完成、未测试、待适配和我需处理的事项，给出启动/停止方式。

如果某一步受阻，请保存实际错误和已有结果，说明原因与最小下一步。
不要循环重装、换账号、清历史状态或把“依赖装好”写成“采集已经成功”。
```

## 不同目标的补充要求

### Mac：只跑千帆

```text
这次只需要千帆榜单，不安装PostgreSQL、Web或监控服务。
请创建 .venv-ranking，按 requirements-ranking.txt 安装项目和依赖。
检查MuMu第一台运行实例、千帆和小红书、本人登录与抓包证书状态。
先跑CLI帮助和只读设备检测，不执行collect。
完成后说明真实采集前还差哪些条件。
```

### Mac：手机采集与 Web 都需要

```text
请按macos.md建立本地中心数据库和API，Web使用18000、前端15173；
手机内部API单独使用18001，并明确设置XHS_WORKBENCH_ENABLED=false。
两个API共用本人指定数据库，但不要共用一个权限模式。
采集CLI、collector.json的api_url都指向内部18001。
启动命令前先检查端口，不结束其他程序来抢占端口。
```

### Windows：雷电手机采集

```text
请在PowerShell中按 docs/installation/windows.md 安装：
运行 scripts\windows\setup.ps1 -WithCapture，建好PostgreSQL库并填写 .env。
雷电使用官方本地64位版，找到实际安装目录后运行 ldplayer-preflight.ps1，
用它输出的 serial 写 data\collector.json，不假定端口。
不更改设备标识、不关闭系统安全功能；root 与证书安装前先告诉我要做什么。
装好后先用 1 个关键词、目标 2 件商品做小样本验证。
```

### 自建 Web：Linux 服务端

```text
请按docs/deployment.md，在我指定的Linux环境准备新实例。
先准备镜像、PostgreSQL16、私有配置和静态文件；
核对域名、HTTPS、数据库身份、0019迁移及访问账号。
配置同一个镜像的API、Worker、scheduler，避免启动第二个采集Worker。
在我确认业务样本前不开始批量监控。
需要迁移已有数据库时，先给出准确范围、备份与回滚方案。
```

## AI 的执行顺序与检查点

| 步骤 | AI 应完成 | 如何判断通过 |
|---|---|---|
| 识别 | 系统/架构、源码版本、用户目标、已有服务 | 输出匹配的平台路线和组件清单 |
| 准备 | 必需工具和独立运行环境 | 版本可读；锁定安装正常，未改锁文件 |
| 配置 | 私有环境、自己的库、端口、按需设备配置 | 所有占位值已处理，配置来源明确 |
| 离线检查 | CLI、语法/构建、迁移head与配置 | 检查成功或报告准确阻塞，未接业务数据 |
| 服务检查 | 数据库身份、API、Web登录 | 响应体与实际连接正确，账号可用 |
| 小样本 | 用户指定关键词/链接/榜单范围后执行 | 核实际入库、报告覆盖、清理与数据发布 |

千帆本版固定采前200排名，不能把`--limit 2`当成它的“小样本开关”。其安装验收先做离线和只读准备；业务运行遵原固定范围与停止/恢复规则。

## 需要注意的配置关系

### 两个 API 的用途不同

| 入口 | 本地文档约定 | 用途 |
|---|---|---|
| Web API | 127.0.0.1:18000，workbench_enabled=true | 浏览器登录、授权和工作台业务 |
| 内部采集 API | 127.0.0.1:18001，workbench_enabled=false | 设备执行器、建单、中心入库与内部CLI |
| 开发前端 | 127.0.0.1:15173 | 默认通过代理访问18000 |

这些是新安装文档的约定，不是要求修改已有实例。若已有端口被占用，AI 应选择新端口并同步相关配置，不停止别人的服务。`XHS_WORKBENCH_ORIGIN`要与实际浏览器地址一致；本地HTTP与正式HTTPS的Cookie设置不同。

### 三种 Python 环境不要混淆

- `.venv`：主程序，由`uv sync --locked`管理。
- `data/capture-runtime`：通用手机采集的专用抓包运行环境。
- `.venv-ranking`：千帆独立运行环境，包含自己的抓包和Excel依赖。

只用千帆可以只装最后一种。不要把Mac专用的抓包锁文件直接搬到Windows安装后，靠忽略失败冒充完整环境。

## AI 安装完成时的汇报模板

```text
安装目标与操作系统：
源码提交（git log -1 --oneline）：
已安装组件与实际版本：
配置位置（不含敏感值）：
服务地址和启动/停止方式：
已完成的离线检查：
已完成的业务验证：
未测试与待适配项：
需要用户本人处理的步骤：
下一次从哪里继续：
```

硬件、App账号和网络环境不同，没有统一的安装耗时或采集速度承诺。先完成最小可用目标，再按真实结果增加规模。
