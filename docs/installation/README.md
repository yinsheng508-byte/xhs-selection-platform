# 先选安装路线

[返回总说明](../../README.md) · [AI 安装提示词](ai-setup.md)

仓库为私有资料。请先按老师公布的申请方式提供学员身份和GitHub用户名，无需提供邮箱，完成核验及授权；收到邀请后登录同一账号接受，再进行安装。链接不是自动审批入口。认证方法见[AI指南](ai-setup.md#先完成私有仓库授权)。

## 1. 只装自己要用的部分

| 目标 | 数据库/API | 前端 | 模拟器/抓包 | 推荐路线 |
|---|---|---|---|---|
| 使用现有 Web 网站 | 不需要本机安装 | 浏览器即可 | 不需要 | 向部署者取得地址和访问方式 |
| 只跑千帆榜单 | 不需要 | 不需要 | 需要 | [Mac + MuMu](macos.md#只安装千帆榜单) |
| 手机商品/笔记采集 | 需要 | 可选 | 需要 | [Mac 本地安装](macos.md) |
| 自建 Web 监控 | 需要 | 需要 | 不需要 Android；需要 Chromium | [Linux 部署](../deployment.md) |
| Windows 雷电商品列表采集 | 需要 | 按需 | 雷电与独立抓包环境 | [Windows 指南](windows.md)，`list_only` 已验收 |

千帆榜单和 Web 销量榜是两个模块。前者来自 App 账号榜和店铺前三；后者来自自己的监控事实与已发布数据版。

## 2. 平台支持以当前源码为准

- **Mac：** 本地手机采集、千帆按 MuMu 路线使用；新机器需要重新完成设备、证书和有限样本验证。
- **Windows：** `platform/windows-ldplayer` 的雷电商品列表 `list_only` 已完成 2 件小样本端到端验收。默认 `identity_only` 的卖家身份补全、千帆榜单和其他任务类型仍需分别验证。
- **Linux：** Web/API/Worker/scheduler 的服务端路线。Android 模拟器不是 Web 监控的前提。
- **WSL2 / Docker Desktop：** 可以作为 Linux 服务环境准备方案；本次商品列表验收使用的是 Windows 原生 Python、PostgreSQL 与雷电。不要混用 WSL 的 Python 路径与 Windows 的 adb.exe。

当前没有 `.exe`、`.msi`、`.dmg` 安装包，Release 记录的是源码快照。不要在 Releases 页面寻找并不存在的桌面安装器。

## 3. 工具版本与来源

| 工具 | 建议 | 什么时候需要 |
|---|---|---|
| Git | 官方安装或可信包管理器 | 获取和更新源码 |
| Python | 严格使用 3.12，优先由 uv 管理 | Python 程序 |
| uv | 按官方当前安装方式 | 创建独立环境并按锁安装 |
| Node.js | 推荐当前维护的 24 LTS；核对依赖要求 | 构建前端 |
| pnpm | 以根 package.json 固定的 11.2.2 为准 | 安装前端依赖 |
| PostgreSQL | 16，独立应用角色和自己的数据库 | 手机中心与 Web |
| MuMu / 雷电 | Mac 走 MuMu；Windows 推荐雷电并记录实际版本 | App 环境 |
| Chromium | 由项目所用 Playwright 安装 | Web 页面采样 |

此前公开副本实际构建使用 Node 25。Node 24 LTS 是根据当前官方版本与工具要求给出的安装路线，不表示本仓已经完成所有 Node 24 / Windows 组合的实机测试。让 AI 核对版本并实际构建。来源：[Node 下载](https://nodejs.org/en/download)、[Vite 环境要求](https://vite.dev/guide/)、[uv 安装](https://docs.astral.sh/uv/getting-started/installation/)。

## 4. 安装顺序

1. 确定目标：只看 Web、只跑千帆、手机采集，还是自建监控服务。
2. 检测操作系统、已有软件、端口和设备，记录源码提交。
3. 安装对应依赖，保留项目锁文件。
4. 创建自己的私有配置；需要数据库时使用新的专用数据库。
5. 做离线检查和服务检查；设备路线另核 ADB、登录和证书。
6. 用户给出样本范围后，完成一次小样本业务验证，再决定是否扩大规模。

不需要为了千帆先搭一整套网站；也不需要为了查看 Web 监控去安装模拟器。

## 5. AI 的交付结果应包含什么

请它输出一张简单表：组件、实际版本/位置、检查结果、仍需完成的步骤。敏感值不进入聊天或公开文档。至少明确：

- 本次安装的是哪一个源码提交，哪些组件实际可用。
- 页面/API 的实际地址；哪些服务需要常驻，怎样正常停止。
- 设备的实际 serial、实例身份和使用的 ADB，不凭默认端口猜测。
- 配置文件保存在哪里；凭据仅说明已配置，不展示内容。
- Windows 的未适配项、没有做的业务验证和下一步。

下一步：[Mac 安装](macos.md) / [Windows 雷电准备](windows.md) / [Linux 部署](../deployment.md)。
