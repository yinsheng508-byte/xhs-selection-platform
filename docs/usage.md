# 本地运行与使用

所有命令在仓库根目录执行。环境变量的实际定义见 `src/xhs_platform/core/config.py`；以下配置都使用自己的数据库、设备与凭据。

## 初始化空库

安装依赖后，为 PostgreSQL 创建专用非超级用户角色和空数据库，修改 `.env` 中 `XHS_DATABASE_URL` 和 `XHS_EXPECTED_DATABASE`，使连接库名与预期身份一致。不要把示例或他人的运行数据库直接当作初始化输入。

```sh
uv run alembic upgrade head
uv run alembic current
uv run xhs version
```

本版迁移头为 `0019_monitor_policy_context`；实际以 `uv run alembic heads` 为准。迁移已有库前先备份并检查当前版本。`alembic upgrade head` 会修改指定数据库。迁移并不自动完成历史复算、v3 指针切换或首版数据发布。

## 启动内部采集 API 与前端

```sh
uv run uvicorn xhs_platform.core.api:create_app --factory --host 127.0.0.1 --port 18000
```

另一个终端：

```sh
pnpm --dir apps/web dev
```

API 健康检查 `http://127.0.0.1:18000/health`，内部接口文档 `/docs`；前端默认 `http://127.0.0.1:15173`。内部 Core API 应保持回环监听。macOS 也可用 `./scripts/dev start`、`status`、`stop` 管理本仓 LaunchAgents；其中普通 Worker 启动项和显式采集配置由原 runtime 决定，看到 bootstrap idle 不表示已经采集。

工作台启用时配置 `XHS_WORKBENCH_ENABLED=true`、`XHS_WORKBENCH_DATABASE_MODE=single`、实际 `XHS_WORKBENCH_ORIGIN`；HTTP 本地开发用 `XHS_WORKBENCH_SECURE_COOKIE=false`，HTTPS 部署使用 true。启用工作台后内部 Core 路由受隔离，设备采集端应连接另外的受控内部 API 实例，不能把工作台公开地址当作全权限采集 API。

## Android 采集端

需要真实可用的 ADB serial、已登录的小红书 App，以及设备已信任的独立抓包证书。项目不随源码提供账号、CA 私钥或设备配置，不自动安装信任证书。

抓包 sidecar 使用独立 Python 环境：

```sh
uv venv --python 3.12 data/capture-runtime
uv pip install --python data/capture-runtime/bin/python -r src/xhs_platform/mobile/capture/runtime-requirements.lock
uv pip install --python data/capture-runtime/bin/python --no-deps -e .
```

在 `data/collector.json` 创建私有配置，并替换所有占位值：

```json
{
  "device_id": "YOUR_DEVICE_ID",
  "serial": "YOUR_ADB_SERIAL",
  "api_url": "http://127.0.0.1:18000",
  "capture_python": "data/capture-runtime/bin/python",
  "allow_temporary_proxy": true
}
```

确认设备/端口未被其他活动占用，且有权临时使用代理后，启动执行器：

```sh
uv run xhs-mobile-agent --config data/collector.json
```

另一个终端创建有限商品采集任务：

```sh
uv run xhs collect goods --keyword '自己的关键词' --target 2 --idempotency-key my-first-collection
uv run xhs task get TASK_UUID
```

`TASK_UUID` 替换为创建响应中的真实任务 ID。用 `xhs collect --help` 查看笔记、店铺商品入口；用 `xhs comment --help` 查看评论入口。任务目标、销量门槛、时间与操作预算以真实请求和回执为准。验证必须同时看任务状态、中心入库和 Outbox 待上传状态。

```sh
uv run xhs task pause TASK_UUID
uv run xhs task resume TASK_UUID
```

风险暂停不能仅凭普通 resume 就视为已消除，按实际状态核验账号与资源后再操作。停止设备执行器使用其前台终端正常退出，不要杀全机 ADB 或其他活动。

## 从采集结果加入监控

以下操作连接内部 API。先预览，再使用响应的 `preview_digest` 提交：

```sh
uv run xhs monitor preview-collection --task-id TASK_UUID --limit 10
uv run xhs monitor add-collection --task-id TASK_UUID --limit 10 --preview-digest PREVIEW_DIGEST --include-shops
uv run xhs monitor list goods
uv run xhs monitor list shop
```

加入名单不等于已经获得有效观测；如需立即创建有限任务：

```sh
uv run xhs monitor run-manual goods --idempotency-key my-first-monitor --target-id GOODS_ID
```

Worker 与 Scheduler 使用相同数据库和数据根；初次验证在自己的环境仅处理指定任务一片：

```sh
uv run python -m xhs_platform.monitoring.worker --once --task-id MONITOR_TASK_UUID --max-inflight 1 --hourly-limit 120 --round-limit 100
```

需配置 `XHS_MONITOR_TRANSPORT=browser_page`、`XHS_MONITOR_BROWSER_FALLBACK=false`、`XHS_MONITOR_IDENTITY_ENABLED=true` 并安装 Chromium。桌面运行可用图形环境；Linux headed Chromium 需要 Xvfb，部署镜像已提供。

## Web 操作

工作台的商品与店铺页面支持添加完整链接或分享短链、查看状态、趋势及收藏。运营 `/manage` 可上传 CSV/XLSX/历史包并显式选择加入监控，也可分页检查导入和首次采集回执。运营上传不会自动把所有新目录数据变成每日目标。展示页面读取已发布稳定数据版，原始采样成功与新数据版发布是两个步骤。

v3 算法实现位于 `monitoring/policy_v3.py`；计算指针由 `monitoring/versions.py` 管理。未配置指针的新环境默认仍为 v2。已有历史的切换需要离线重算、输入校验、显式激活和新数据版发布，不要只改版本文件来冒充计算完成。`python -m xhs_platform.display --help` 查看首版构建和数据版回退入口；这些命令会写自己的指定数据库。

同一浏览器 Cookie 丢失时，登录流程会尝试本地恢复秘密；不要清理该站点的 localStorage 或把其中内容当作显示偏好分享。换浏览器或同时清空两种存储无法自动恢复原收藏。

创建自己的运营账号使用交互口令，避免把密码放进命令历史：

```sh
uv run python -m xhs_platform.workbench.cli invite YOUR_OPERATOR --role operator
```

学员统一入口还需要配置自己的 `XHS_WORKBENCH_ENTRY_PASSWORD_HASH`。散列格式和算法见 `workbench/auth.py` 的 `password_hash`，真实散列只保存在私有环境文件。普通用户可见范围与额度由服务端校验。

数据集导出可通过 `xhs dataset --help` 使用。固定 Skill 包只用于原有导出/选品规则，不包含任何采集结果。完整 AI 报告导入校验的范围限制见根 README。

## 千帆榜单与店铺销量前三

当前适配 macOS 的 `/Applications/MuMuPlayer.app` 和第一台正在运行的 MuMu 模拟器（index 0），需要自行登录千帆、小红书并准备受信任的抓包证书。Windows、其他模拟器路径及其他槽位不属于本版已适配范围。

单独安装依赖，避免 mitmproxy 与日常环境相互影响：

```sh
uv venv --python 3.12 .venv-ranking
uv pip install --python .venv-ranking/bin/python -e . -r requirements-ranking.txt
.venv-ranking/bin/xhs ranking --help
```

确认该模拟器没有其他活动占用后，手动执行：

```sh
.venv-ranking/bin/xhs ranking collect --device emulator-1 --limit 200 --fans-lt 2000 --top-k 3
.venv-ranking/bin/xhs ranking status --run-id RUN_ID
.venv-ranking/bin/xhs ranking report --run-id RUN_ID
```

`RUN_ID` 来自创建回执。私有断点默认保存在 `~/.xhs-selection-platform/ranking-runs/`，全局 `--root` 参数放在子命令前。`stop --run-id RUN_ID` 请求当前流程停止；只有完成错误检查和必要的人工登录后，才使用 `resume --run-id RUN_ID`。`needs_agent`、`needs_human` 和 `finished/partial` 都要查看实际 counts、outcome 和清理回执，不能只看进程退出。

五张 Excel 表、Markdown 和 JSON 分别保留排名、低粉筛选、账号店铺映射、前三商品及覆盖情况。榜单不会自动写入中心目录或加入每日监控。公开仓提供原生 CLI；内部项目的快捷 Skill 和当日排除历史账号的一次性适配不随本仓发布。
