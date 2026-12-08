# 使用入口与常用命令

[返回总说明](../README.md) · [安装路线](installation/README.md) · [AI安装](installation/ai-setup.md)

不熟悉命令行时，先把AI安装提示词交给有本地终端能力的助手。下面的命令以 Mac/Linux 写法为例；Windows 在 PowerShell 中把 `VAR=值 命令` 写成 `$env:VAR='值'; 命令`，启动/停止服务用 `scripts\windows\dev.ps1`。占位ID、关键词和摘要都要换成真实回执。

## 按任务选择手册

| 需求 | 完整步骤 |
|---|---|
| Mac从零安装 | [Mac与MuMu指南](installation/macos.md) |
| Windows从零安装 | [Windows与雷电指南](installation/windows.md) |
| 关键词商品、笔记、店铺与评论 | [手机模拟器采集](features/mobile-collection.md) |
| 千帆成交榜与店铺前三 | [千帆榜单](features/qianfan-ranking.md) |
| 浏览、加入监控、导入与数据发布 | [Web工作台](features/web-workbench.md) |
| Linux常驻服务与更新 | [部署指南](deployment.md) |

## 环境和端口约定

本地新安装的示例使用：

- Web API：18000，`XHS_WORKBENCH_ENABLED=true`，通过浏览器认证。
- 内部采集API：18001，显式`XHS_WORKBENCH_ENABLED=false`，供执行器和内部CLI。
- 开发前端：15173，代理到Web API。

这是安装文档约定，不强改已有实例。CLI默认读取根`.env`中的`XHS_API_PORT`；使用内部采集CLI时显式覆盖到18001。数据根和数据库配置也应指向同一个本机新实例。

## 不触发采集的检查

```sh
uv run xhs --help
uv run xhs collect --help
uv run xhs monitor --help
uv run alembic heads
uv run xhs health --api-url http://127.0.0.1:18000
```

`alembic heads`显示源码迁移头，当前为`0019_monitor_policy_context`；`alembic current`读取实际连接库版本。`upgrade head`会修改数据库，先核身份，已有库先备份。帮助命令与健康不等于真实采集已通过。

## 手机采集

```sh
XHS_API_PORT=18001 uv run xhs collect goods --help
XHS_API_PORT=18001 uv run xhs task get TASK_UUID
uv run xhs-mobile-agent --config data/collector.json
```

首次创建任务、设置task_id与一次执行器的完整配置见[手机手册](features/mobile-collection.md)。未指定任务的执行器可能领取其他符合条件的任务，不要在已有业务队列上盲启动。

## 千帆榜单

```sh
.venv-ranking/bin/xhs ranking --help
.venv-ranking/bin/xhs ranking status --run-id RUN_ID
.venv-ranking/bin/xhs ranking report --run-id RUN_ID
```

安装、固定采集范围、停止和恢复见[千帆手册](features/qianfan-ranking.md)。这条流程独立于PG/API，报告与中心监控不会自动同步。

## Web、发布与账号

```sh
uv run python -m xhs_platform.workbench.cli --help
uv run python -m xhs_platform.monitoring.worker --help
uv run python -m xhs_platform.monitoring.scheduler --help
uv run python -m xhs_platform.display --help
uv run python -m xhs_platform.monitoring.control status
```

创建自己的运营账号：

```sh
uv run python -m xhs_platform.workbench.cli invite my-operator --role operator
```

在本机交互输入口令，登录页切换“运营登录”。学员入口散列由`workbench.auth.password_hash`在本机生成并存私有配置，不能把固定口令写进公开教程。

有限Worker任务、首次数据版发布和正常暂停见[Web手册](features/web-workbench.md)。v3计算、空库迁移、历史复算和版本激活是不同步骤，不能只改growth-version文件替代计算。

## 数据集和报告能力

```sh
uv run xhs dataset --help
uv run xhs report --help
```

固定Skill运行包用于数据集导出及规则身份校验。完整AI报告导入/结构校验依赖内部测试契约，未作为本仓独立可运行能力交付；不要因为显示了帮助入口就宣称全流程可用。限制见[总说明](../README.md#当前源码与发布范围)。

遇到问题先看[FAQ](faq.md)，保留准确错误、来源版本、状态和已有结果，不通过清库、清锁或重置预算来伪造成功。
