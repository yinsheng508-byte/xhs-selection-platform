# 平台操作参考

## 调用与上下文

先从当前项目WORKING_CONTEXT及明确的运行配置核对已验源码工作树、设备与数据库环境，使用该工作树 `.venv/bin/xhs` 的绝对路径。不要只凭目录名选中旧的code/xhs-selection-platform，也不要自动升级正在运行的服务。跨工作目录沿用同一绝对XHS_ENV_FILE：

```sh
/已核对源码工作树绝对路径/.venv/bin/xhs selection run --request /私有路径/request.json
```

请求用文件工具写UTF-8 JSON，文件仅本人可读，不拼接 shell 参数。结构：`{"request_id":"本次操作UUID","context_key":"本客户端及会话唯一ID","action":"collect_goods","params":{"keyword":"辅导员","target":20},"wait_seconds":0}`。

同一用户动作重试使用同一request_id；明确重新采集换新ID。不要把request_id写成固定关键词。上下文不可跨聊天复用。只保存 task/selection/report 引用，不把长正文塞入对话。返回pending/running只是已建单，不能说已采完；用结果指令查原任务。失败显示返回code和有用原因，不反复建单。

## 菜单与参数

|命令|action|params|
|---|---|---|
|采集商品|collect_goods|keyword或keywords，target默认每词200，sort_type默认general|
|采集笔记|collect_notes|keyword或keywords，target默认100，detail_top默认20且不大于target|
|采集店铺|collect_shop|seller_id、goods_id或link，或entries列表；target默认100|
|采集结果|results|task_id/task_ids，或当前上下文；view=progress看状态，view=recent看最近任务|
|查询数据|query|kind=goods/note/shop，filters使用原目录过滤；task_id或keyword_id限制来源|
|导出数据|export|selection_id或task_id、kind；format=csv（默认）或json|
|选品研究|research|title=方向，其余沿用RunRequest|
|选品调研|survey|title，task_id/selection_id或原RunRequest export.input_file|
|选品分析|analysis|title、products（key/keyword/goods_id）及task_id/selection_id或原RunRequest|
|加入监控|monitor_add|links或task_id/selection_id；include_shops必须用户明确要求；只预览时preview_only=true|
|更新监控|monitor_update|targets={goods:[ID],shop:[ID]}，；不带参数读取当前active商品及店铺名单，明确“刚才对象”才use_context=true|
|查看榜单|rankings|name=goods-growth/shop-growth/low-fan-high-sales；filters沿用原接口；默认前20|
|网络恢复|network_recover|device_id及serial明确目标设备（从已核对设备配置/ADB映射读取）|

默认数据上限10000，查询预览50不代表完整选择。后台无设备时保留排队状态，不能承诺执行完成。

“暂停刚才任务/继续/取消/重试失败”转action=control、operation=pause/resume/cancel/retry-failed，沿用唯一task_id。明确指向持续活动时用campaign_id控制原owner，活动仅支持pause/resume/cancel，不另建活动绕过失败；目标有歧义才补问。

查询或结果返回selection_id时，“上面的结果/导出这些”必须沿用它；明确任务与选择冲突应澄清，不能默认全库。新查询会更新当前选择。报告生成继续遵守原研究/评分/逐品七章规范：平台入口准备冻结输入和guide，不替代AI联网和写作；按guide调用既有reports runs命令保存、合并、finalize、登记，中断只补未完成品。

网络恢复只操作指定设备，在线多设备缺控制hook时返回待依赖；不得杀共享Agent、暂停整个跨设备任务、改电脑网络或自动继续采集。

## 结果与报告继续执行

`results`默认只读本任务观测；`query`按原目录条件查询当前投影，可用task_id限制成员来源，二者的值时间口径不同。用返回selection_id配offset/limit翻页，导出同一选择；不要重新发无范围查询。CSV已展开任务字段和笔记正文，ID/数值按文本导入表格；JSON保留原结构。

报告准备返回ai_work_required时，AI继续读取guide执行，不能把准备输入当成最终报告。统一的原CLI为：

```sh
<绝对路径>/.venv/bin/xhs report survey --run-id <ID> --root <返回的report_root>
<绝对路径>/.venv/bin/xhs report save-product --run-id <ID> --key <key> --draft <逐品正文> --sources <来源JSON数组> --decision <决策JSON> --root <report_root>
<绝对路径>/.venv/bin/xhs report merge --run-id <ID> --root <report_root>
<绝对路径>/.venv/bin/xhs report finalize --run-id <ID> --report <合并草稿> --root <report_root>
<绝对路径>/.venv/bin/xhs report retry-register --run-id <ID> --root <report_root>
```

报告CLI需沿用同一环境/数据库配置；跨cwd时设置绝对XHS_ENV_FILE，report_root沿用返回值，不重建运行。登记失败保留正文，只补登记。

网络恢复若network_verified=false，只说明代理/缓存直连及App证据状态，不能回复“正常联网已验证”。源码已有目标槽hold/status控制；实际运行版本须支持且原owner释放目标槽后ACK。第二台仍保持旧版时不得热切、停止共享Agent或把源码合入当实际接入。

## 持续商品活动与运行方式

用户明确要求“持续采集多个关键词/自动换词”时，collect_goods沿用keywords，增加campaign对象。例如params：

```json
{"keywords":["硕士答辩PPT","初中物理课件PPT"],"target":200,"max_runtime_seconds":240,"campaign":{"collector_config":"/已核对的单设备私有配置绝对路径","min_sales":50,"qualification_rule":"ppt"}}
```

collector_config从已核对的目标设备运行配置读取，不让用户填写实现细节；不存在或被其他owner占用时明确说明，不自动猜第二台。活动返回campaign_id，后续results/query/export和control沿用这个ID；活动导出仍用csv/json，活动控制operation=pause/resume/cancel。只查询状态不启动新任务。

当前持续活动绑定单台设备；D01的devices配置用于普通双槽任务，不能直接传给campaign，不让两个owner抢同一物理设备。原单次商品/笔记/店铺操作继续可用，笔记独立作为创作参考。

活动中间随机等待，每完成10个正常批次额外休息8～12秒；暂停/继续保留截止与预算。通过原活动摘要汇报真实阶段、正式新增、待上传、回执时间和需要处理的错误；没有新事实时不重复报喜。AI只有在当前轮或已有后续触发时才能汇报，源码合入不会自动创建新定时器/AI后台。
