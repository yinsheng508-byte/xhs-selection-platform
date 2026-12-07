# 千帆榜单与店铺销量前三

[返回总说明](../../README.md) · [Mac 安装](../installation/macos.md) · [Windows 雷电准备](../installation/windows.md)

## 得到什么

这个模块从当前登录千帆账号可见的市场/同行范围开始，采集成交榜前200名账号，筛出粉丝少于2,000的账号，再核对其小红书身份与关联店铺，读取店铺销量排序前三商品。

榜单范围随账号可见市场、时间窗口和页面变化，不能把一次可见榜单解释为小红书全平台完整排名。报告保留观测时间与范围。

```text
前200名账号 → 低粉筛选 → 用户身份核实 → 店铺身份核实 → 销量前三 → 报告
```

它与Web工作台的低粉商品榜、店铺榜不同。这里的2,000是千帆流程的固定账号筛选门槛，不应套到Web低粉榜。

## 当前支持与安装前提

- 当前设备适配：Mac、标准MuMu安装位置、第一台（index0）正在运行的模拟器。
- 同一模拟器已安装千帆与小红书，本人登录正常，并完成抓包证书信任。
- 不需要先安装PostgreSQL、API或Web；报告与断点存在本机私有目录。
- Windows 分支已有雷电实例发现、设备锁、抓包子进程和断点报告适配。当前机器已安装官网旧版千帆 App，仍待本人确认隐私协议、升级并登录；Windows 成交榜与店铺前三尚未端到端验收。
- 同一设备不要同时跑普通手机采集或另一个榜单执行器。

## 独立安装

在源码仓库根目录执行：

```sh
uv python install 3.12
uv venv --python 3.12 .venv-ranking
uv pip install --python .venv-ranking/bin/python -e . -r requirements-ranking.txt
.venv-ranking/bin/xhs ranking --help
.venv-ranking/bin/xhs ranking collect --help
```

榜单依赖与主环境隔离。它自己启动抓包子进程，不需要普通采集的`collector.json`和`capture_python`字段。当前证书路径检查为`~/.mitmproxy/mitmproxy-ca-cert.pem`；文件存在与App真正信任需要分别核验。

Windows 使用独立环境时，把命令中的 `.venv-ranking/bin/` 换成 `.venv-ranking\\Scripts\\`，并在运行前设置 `XHS_RANK_LDPLAYER_DIR`、`XHS_RANK_LDPLAYER_INDEX`、`XHS_RANK_CAPTURE_PYTHON`、`XHS_RANK_CONFDIR`。具体预检和实例绑定见 [Windows 指南](../installation/windows.md)。

## 创建一次正式运行

准备完成且本人确认开始后：

```sh
.venv-ranking/bin/xhs ranking collect --device emulator-1 --limit 200 --fans-lt 2000 --top-k 3
```

当前这四个参数必须是上述组合，不支持改成`--limit 2`、任意设备或任意top_k来做通用采样。安装检查先使用帮助入口和只读设备检测。

正常流程通过原生页面定位触发和被动抓包JSON处理，不依赖逐账号截图识别。遇到异常会留下断点与下一步动作，交给Agent或本人处理。

## 记录 run_id，再查看进度

每次运行有自己的`run_id`。保留创建回执，不要重新collect来试图接续旧运行。

```sh
.venv-ranking/bin/xhs ranking status --run-id RUN_ID
.venv-ranking/bin/xhs ranking report --run-id RUN_ID
```

默认私有根目录为`~/.xhs-selection-platform/ranking-runs/`。如果指定其他目录，全局`--root`必须放在子命令前，并在后续命令保持一致：

```sh
.venv-ranking/bin/xhs ranking --root data/my-ranking-runs status --run-id RUN_ID
```

不要中途换root后把“找不到运行”误认为断点丢失。

## 状态怎么理解

| 状态/字段 | 含义 | 下一步 |
|---|---|---|
| `running` | 正在执行当前阶段 | 查看阶段和实际计数 |
| `needs_agent` | 技术异常，需要检查/纠偏 | 保留错误和证据，让AI先检查 |
| `needs_human` | 登录、验证码、明确限制或其他人工条件 | 本人处理后重新核验 |
| `stopped` | 已请求停止/中止 | 查看清理和可恢复条件 |
| `finished` | 流程已结算 | 继续核对outcome、counts与覆盖 |
| `completed_with_limits` | 完成范围内存在客观缺口 | 阅读短店、字段缺失等说明 |
| `partial` | 只获得部分结果 | 不宣称全部低粉对象都处理完 |

`finished`和进程退出码都不能单独证明“200排名、低粉对象和所有前三全部采齐”。还应核实际排名数量、低粉数量、待处理数、完整前三/客观限制、店铺复用与清理结果。

## 输出文件和五张表

以命令返回的`report_paths`为准，通常位于：

```text
运行根目录/RUN_ID/exports/0001/
  report.xlsx
  report.md
  result.json
  evidence-manifest.json
```

后续导出会增加revision目录，不覆盖上一份。报告中的`interim`会标记尚未结束运行时的中间结果。

| Excel工作表 | 看什么 |
|---|---|
| 运行概览 | 范围、时间、数量、完成情况和限制 |
| 低粉账号 | 排名、账号指标、关联店铺与前三摘要 |
| 商品明细 | 商品、价格、销量原文、链接和店内顺序 |
| 完整榜单 | 实际抓到的排名及粉丝筛选依据 |
| 异常与证据 | 缺口、事件、纠偏状态和证据引用 |

账号粉丝与店铺粉丝、账号视角商品行与按店铺商品去重后的数量，是不同口径。多个账号关联同店时可复用已核店铺事实，不能按店名把不同seller合并。

前三按接口实际销量排序布局读取，不本地按概数重排；缺失卡片不拿第四件顶替。只有明确店铺结束证据，才能说实际少于三件。

## 停止与恢复

```sh
.venv-ranking/bin/xhs ranking stop --run-id RUN_ID
```

先查看`cleanup`，确认本次抓包子进程、代理、ADB reverse和设备占用已收尾。不要删除state.sqlite或锁来“强行继续”。

完成实际错误检查及必要人工处理后，按同一run_id接续：

```sh
.venv-ranking/bin/xhs ranking resume --run-id RUN_ID
```

需要修正记录时查看`resume --help`中的`--repair-note`，如实说明实际处理，不把写了一段说明当作风险消除证据。相同问题反复失败时应保存事故并处理根因，不以循环resume替代纠偏。

## 与其他模块怎样衔接

- 榜单SQLite是这条流程的私有断点，不是中心业务库。
- `report`使用已有断点结果导出，不触发重新采集。
- 榜单结果不会自动写入PG或每日监控。需要跟踪时，自己选择报告中的商品/店铺链接，再按[Web手册](web-workbench.md)提交。
- 当前CLI没有“每天自动排除昨天账号/商品”的通用开关；内部项目的某次日榜处理不能当作公开版内置能力。
