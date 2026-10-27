# Linux 部署与版本核对

[返回总说明](../README.md) · [安装路线](installation/README.md) · [让AI安装](installation/ai-setup.md) · [Web功能手册](features/web-workbench.md)

本文是 **Linux服务端版** 的部署路线。Windows和Mac用户可通过浏览器使用已部署的网站，不需要先安装Android模拟器。Mac本地开发见平台指南；Windows雷电采集尚待适配，不能以Linux镜像可运行替代Windows设备验收。

第一次使用时，把AI安装指南中的“自建Web”请求交给有服务器访问权限的助手，先完成新实例、账号和有限样本，再按本页开启常驻服务。下面涉及真实数据库和进程；示例不应覆盖已有服务。

部署模板位于 `deploy/workbench`，包含 PostgreSQL 16、同一个应用镜像的 API / Worker / scheduler，以及宿主 Nginx 静态站点模板。所有示例值必须替换成自己的值；本仓不包含正式服务器配置。

## 构建固定制品

在仓库根目录、干净工作区构建。使用公开仓库自己的完整提交 SHA 标记未来发布；`SOURCE_BASELINE.json.source_revision` 是这次源码的原始溯源标识，两者不可混用。

```sh
REVISION=$(git rev-parse HEAD)
docker build --platform linux/amd64 -f deploy/workbench/Dockerfile --build-arg RELEASE_SHA="$REVISION" -t "xhs-workbench:$REVISION" .
pnpm --dir apps/web build
```

构建环境需要网络获取依赖和 Chromium。镜像带完整 Chromium / Xvfb。`Dockerfile.runtime` 和 `Dockerfile.release` 是已有受控运行层的增量打包入口，第一次部署使用常规 Dockerfile；不能拿来源不明或依赖输入不同的旧镜像替代。

将 `apps/web/dist` 作为静态制品发布，另写 `release.json` 记录同一 `REVISION`。`dist` 是构建产物，不随源码提交。不要在运行中的生产目录临时构建或覆盖源文件。

## 首次安装

将 compose、`init-db.sh` 和需要的运维脚本放到自己的部署目录，创建只在该服务器保存的私有文件：

| 文件 | 必需内容 |
|---|---|
| `release.env` | `XHS_IMAGE=xhs-workbench:完整公开提交SHA` |
| `db.env` | 自行设置 `POSTGRES_PASSWORD` 与 `XHS_APP_DB_PASSWORD` |
| `workbench.env` | 从示例复制，填相同应用数据库口令、自己的域名与登录散列 |

三个 env 文件均使用 0600 权限，`data` 目录仅给应用 UID 10001 必要读写权限；API 数据根总体只读，导入/图片专用子目录按 compose 单独可写。PostgreSQL 不映射公网端口，API 只映射宿主回环。

保留 `XHS_WORKBENCH_DATABASE_MODE=single`、`XHS_EXPECTED_DATABASE=xhs_workbench`，不填旧的第二目录库配置。`init-db.sh` 仅在新 PostgreSQL 数据卷初始化时创建专用业务角色和空库，后续不会重建现有卷。

```sh
docker compose --env-file release.env up -d db
docker compose --env-file release.env run --rm --no-deps api .venv/bin/alembic upgrade head
docker compose --env-file release.env up -d --no-deps api
docker compose --env-file release.env run --rm --no-deps api .venv/bin/python -m xhs_platform.workbench.cli invite YOUR_OPERATOR --role operator
```

`initialize.py` 是历史数据恢复后的专用登记工具，普通空库安装不需要执行。不要将 `initialize.py` 或内部历史修复程序当成通用启动命令。

Nginx HTTPS 模板的域名、证书路径和静态根均为 `workbench.example.com` 占位值。静态资源放入固定 release 目录，通过 `current` 符号链接切换；配置证书后先 `nginx -t` 再 reload。公开工作台只暴露所需接口，内部采集 API 留在受控网络。

## 监控运行

示例监控参数是配置输入，实际吞吐必须在自己网络和对象上测量。先确认新库、迁移版本、访问状态与有限单任务结果，再按实际计划启动常驻进程：

```sh
docker compose --env-file release.env up -d --no-deps worker scheduler
```

默认每日北京时间 00 点排期。服务健康只说明进程/数据库状态，业务完成还须检查原任务终态、有效观测、计算回执与下一时间槽。不能以容器 healthy 代替采集完成。

新版本沿原 scheduler 执行离线导入、计算、对账、正文留存和稳定数据版发布；无需再建第二个采集 Worker。普通页面读取已发布数据版，须分别核验采样、计算、发布三个阶段。初次部署先迁移至 `0019_monitor_policy_context`，在自己的库内完成首版构建。v3 支持不会自动激活，计算版本切换必须有已完成的复算与输入证据。

物化发布可能使用 PostgreSQL 并行查询共享内存；容器默认资源不等于十万对象容量验收。遇到发布失败时检查数据库与 scheduler 的实际错误、共享内存和数据版状态，保留上一个有效数据版，不以手动发布一次成功判断自动维护已恢复。

人工暂停使用独立 hold：

```sh
docker compose --env-file release.env run --rm --no-deps worker .venv/bin/python -m xhs_platform.monitoring.control hold
docker compose --env-file release.env stop worker scheduler
```

`control resume` 仅解除人工 hold，不清除独立风险状态。不得通过清空状态文件、重启刷计数或轮换账号绕过明确挑战。

## 更新、回滚与同版核验

每次生产发布前保存完整 PGdump、实际三角色镜像 ID、私有配置、静态版本、访问控制和计算指针；检查备份可读及恢复路径。`release.py` 是已有服务器原子发布工具，要求当前任务没有在途租约且已 hold，参数中显式核对原 API/Worker 镜像，保留完整备份；它不会安装依赖、执行 schema migration 或恢复采集。

先构建并校验新镜像和静态包，再按 `python3 release.py --help` 提供固定 revision、镜像、静态 archive SHA-256 与预期旧镜像。生产进程改版与数据库迁移分别验收。回滚应用恢复原镜像/配置/静态，不用旧数据库 dump 覆盖发布后新事实。

核验必须同时满足：

1. 本地源码为干净的固定提交，构建输入与逐文件哈希已保存。
2. API、Worker、scheduler 实际 image ID 与 revision 标签一致，不能只读 env 中的镜像名。
3. `/health` 的 release、静态 `release.json`、实际静态目录及发布清单一致。
4. 必要时在三个容器内对 `/app/src`、`/app/migrations` 与依赖输入逐文件计算 SHA-256，与源码清单对比。
5. 真实用户关键路径、任务状态、数据库回执和日志通过；设备采集工作树单独核对，不随 Web 发布自动切换。

本次同步逐文件核对了实际三个后台角色；静态版本和发布清单可能仍保留此前的提交标记，须将标记差异与实际源码/制品内容差异分开。GitHub 源码更新不改生产发布清单、不部署新进程，也不保证既有自动维护问题已经解决。新环境部署、账号和设备准备、跨天运行、整窗吞吐需要各自验收。
