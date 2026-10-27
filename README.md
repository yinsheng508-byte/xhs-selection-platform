# 小红书采集与监控平台

从本地 Android 采集、中心入库，到商品与店铺持续监控、销量变化计算和 Web 选品工作台的源码。

本仓于 **2026-10-27 同步本地主线**，原始源码基线为 `f265c99ed5a5bb992f7b78969c07156462c7ddeb`。公开仓库使用独立 Git 历史，因此公开提交 SHA 与原始源码 SHA 不同。业务源码按原始版本逐字节保留；基线、安装模板例外和逐文件 SHA-256 见 [SOURCE_BASELINE.json](SOURCE_BASELINE.json)，更新内容见 [CHANGELOG.md](CHANGELOG.md)。

## 功能

- 采集商品、笔记、店铺商品及笔记评论，保留来源、采样时间、字段精度和证据索引。
- 中心任务、分片、租约与幂等回执；设备端 SQLite Outbox 暂存待上传包。
- 商品与店铺独立监控，支持完整链接、分享短链、采集结果和运营导入。
- 北京时间每日排期，浏览器会话复用、会话老化冷启、软限制退避及独立人工暂停。
- 来源可追溯的销量计算，包含 v3 同来源精确计数、异常分段、24 小时预估日增和独立七日端点；缺失、真实零和概数分别展示。
- 稳定数据版：离线计算、物化概览与趋势、原子发布；列表、榜单及导出读取同一版。
- Vue 工作台：概览、商品监控、店铺监控、趋势、分类、收藏、首次采集回执及运营数据管理。
- 同一浏览器 Cookie 丢失时，通过本地恢复秘密找回原学员身份和收藏；仍需正确访问口令。
- 千帆成交榜前 200 账号 → 粉丝少于 2,000 的账号 → 关联店铺销量前三，输出 Excel / Markdown / JSON 与证据索引。

## 目录

| 路径 | 用途 |
|---|---|
| `src/xhs_platform/mobile` | Android 控制、被动响应接收、采集执行及本地缓冲 |
| `src/xhs_platform/tasks`、`catalog`、`outbox` | 中心执行与事实入库 |
| `src/xhs_platform/monitoring` | 监控计划、抓取、解析、观测、计算与恢复 |
| `src/xhs_platform/display` | 稳定数据版、物化发布、离线维护与回退 |
| `src/xhs_platform/mobile/rankings` | 千帆榜单、低粉账号身份链、店铺前三与报告 |
| `src/xhs_platform/workbench`、`web_query` | 工作台权限、上传、提交与查询接口 |
| `src/xhs_platform/reports`、`selection` | 数据集导出与选品操作适配 |
| `apps/web` | Vue / TypeScript 前端及品牌静态资源 |
| `migrations` | PostgreSQL 结构迁移 |
| `deploy/workbench` | Docker、Nginx 示例及发布工具 |
| `skills/xuan-pin` | 数据集导出所需的固定 Skill 运行包及版本锁 |

## 开始使用

依赖 Python **3.12**、uv、PostgreSQL **16**、pnpm **11.2.2**，以及满足 Vite 8 / pnpm 11 要求的 Node 环境（本次独立构建使用 Node 25）。Android 采集还需要 ADB、已登录的小红书 App、受支持的 Android 设备或模拟器及已信任的抓包证书环境。

```sh
git clone https://github.com/yinsheng508-byte/xhs-selection-platform.git
cd xhs-selection-platform
uv sync --locked --group mobile --group browser --group datasets
pnpm install --frozen-lockfile
pnpm --dir apps/web build
cp .env.example .env
```

先为自己创建空 PostgreSQL 数据库和专用角色，在 `.env` 填入连接信息，然后按 [运行说明](docs/usage.md) 初始化、启动。凭据和数据库内容均由使用者在自己的环境配置，本仓不提供真实账号或数据。

- [系统结构与数据语义](docs/architecture.md)
- [本地运行与采集到监控流程](docs/usage.md)
- [Linux 部署与版本一致性](docs/deployment.md)
- [本次功能更新](CHANGELOG.md)

千帆榜单使用独立环境，见 [运行说明中的榜单步骤](docs/usage.md#千帆榜单与店铺销量前三)。当前适配 macOS 的 MuMu 第一台模拟器，不是通用设备后端；不随安装自动采集。

## 发布范围

本仓只包含应用源码、迁移、依赖清单/锁文件、安装模板、必要运行资源和使用说明。原开发历史、需求/任务/验收记录、测试与 fixture、独立诊断脚本、真实数据库、商品与店铺清单、Cookie、密钥、设备配置、证书、日志、截图及备份均未发布。依赖锁中的开发工具条目仅用于保持原依赖解析一致，不代表附带了测试文件。

本版本已对照正式 API、Worker、scheduler 的实际源码文件。服务器发布清单、镜像标签与静态版本可能各有历史，必须核对实际文件；不能单凭版本号判断内容相同。手机采集活动可锁定其他独立工作树，不能通过本仓版本推断其运行版本；本次源码发布没有切换设备或运行活动，也未整合未验收的手机效率、断词续采、作者全店候选。

v3 是已包含的计算能力；新的空环境仍须显式选择计算版本、生成并发布数据版，复制源码不会迁入既有数据或自动切换算法。有限构建和离线检查不代表新环境的设备登录、采集速度、跨日维护或生产容量已验收。

AI 报告导入/校验是附加能力：原实现中的 `reports/runs/contracts.py` 从内部测试目录加载报告结构契约。该内部文件按发布范围排除，因此完整 AI 报告编排未作为本仓可独立运行功能交付；核心采集、监控、Web 查询及数据集导出不依赖该报告结构文件。未为发布而改写原业务源码。

只对自己有权访问的数据开展有限采集；账号认证与验证码由使用者处理。遇到认证、验证码或明确访问限制时，按现有状态与恢复规则处理，保留原任务和已确认事实。
