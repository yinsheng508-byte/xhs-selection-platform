# 手机模拟器采集手册

[返回总说明](../../README.md) · [Mac 安装](../installation/macos.md) · [Windows 雷电准备](../installation/windows.md)

## 这项功能适合做什么

在正常小红书App中搜索和浏览，收集商品、笔记、店铺商品或评论资料，保留来源与证据，供后续查询和选品。它解决“先发现和整理对象”的问题；每天持续跟踪已知链接属于[Web监控](web-workbench.md)。

本地路线分为 Mac + MuMu 和 Windows + 雷电。Windows 分支已验收商品列表 `list_only` 的 2 件小样本、笔记列表与详情、指定笔记评论；默认 `identity_only` 的卖家身份补全、店铺商品和千帆仍需分别核验。Windows 的环境、证书步骤及验收矩阵见[雷电指南](../installation/windows.md)。

## 运行前需要什么

| 项目 | 要求 |
|---|---|
| 中心 | 自己的PG数据库已迁移；内部采集API可达 |
| 设备 | 明确的MuMu实例、ADB路径和真实serial |
| App | 本人正常登录、能进行目标操作 |
| 抓包 | 专用capture-runtime、本人证书与App信任已验证 |
| 任务 | 明确关键词/店铺/笔记、数量、排序和预算 |
| 独占 | 该设备没有被千帆或其他采集任务占用 |

本地文档约定内部API为18001，启动时`XHS_WORKBENCH_ENABLED=false`；Web API为18000。两者共用本人指定数据库，权限模式不同。只做采集也可以使用自己的其他空闲内部端口，须统一CLI与执行器配置。

## 第一次先做一个有限商品任务

下列步骤针对自己的新实例。已有任务时先检查队列和执行器；不要启动一个不限定task_id的新执行器去领取未知旧任务。

### 1. 先检查中心

```sh
uv run xhs health --api-url http://127.0.0.1:18001
```

核对响应体中的API、数据库名和角色。不要只看HTTP200或进程是否存在。

### 2. 创建小范围任务

将`YOUR_KEYWORD`替换为自己的关键词。示例目标2件并设置较小时间/操作预算；达不到目标时应保留真实部分结果。

```sh
XHS_API_PORT=18001 uv run xhs collect goods --keyword 'YOUR_KEYWORD' --target 2 --max-runtime-seconds 120 --max-operations 100 --max-swipes 6 --idempotency-key my-first-goods
```

保存响应中的真实任务ID。相同幂等键用于同一请求的重复确认，不要为同一任务每次更换键并重复创建。

### 3. 写自己的执行器配置

在`data/collector.json`保存以下结构，替换serial、任务ID和路径。文件属于私有运行配置，不提交Git。

```json
{
  "device_id": "my-mumu-1",
  "serial": "REPLACE_WITH_ACTUAL_SERIAL",
  "api_url": "http://127.0.0.1:18001",
  "adb_path": "/Applications/MuMuPlayer.app/Contents/MacOS/MuMuEmulator.app/Contents/MacOS/tools/adb",
  "capture_python": "data/capture-runtime/bin/python",
  "allow_temporary_proxy": true,
  "task_types": ["collect_goods"],
  "task_id": "REPLACE_WITH_TASK_UUID",
  "once": true
}
```

`allow_temporary_proxy=true`表示允许本次执行器按原值记录、临时接管并恢复该设备代理。设备和目标任务必须准确；这不是对全机网络的修改授权。

```sh
uv run xhs-mobile-agent --config data/collector.json
```

`once=true`限制执行一个工作片后退出，不表示整任务必然达到目标；需要继续时按原任务和实际状态处理。

### 4. 核对中心与本地收尾

```sh
XHS_API_PORT=18001 uv run xhs task get TASK_UUID
XHS_API_PORT=18001 uv run xhs goods query --limit 10 --text 'YOUR_KEYWORD'
```

把`TASK_UUID`换成真实ID。商品文本查询匹配的是商品目录，不是任务范围；应由任务回执与来源记录核对该任务的入库，不能把别的任务已有商品当成这次新增。

一次有限验证至少看四项：

1. 任务/分片真实状态和已确认数量，失败或部分完成原因。
2. 中心已提交的商品与来源；新增去重、历史复用等口径分别核对。
3. 本地Outbox是否还有待上传原包，不能因画面出现商品就写成功。
4. 执行器退出、代理和ADB reverse恢复、设备锁释放；清理失败单独记录。

## 笔记、店铺商品和评论

CLI入口：

```sh
uv run xhs collect --help
uv run xhs comment --help
```

创建对应任务后，执行器配置必须明确包含相应类型：

| 任务类型 | 用途 |
|---|---|
| `collect_goods` | 商品关键词采集，默认类型 |
| `collect_notes` | 笔记任务 |
| `collect_shop_goods` | 指定店铺商品任务 |
| `collect_note_comments` | 笔记评论/回复任务 |

不应把四种任务都默认放开后让执行器领取同库未知任务。普通双设备配置最多两个明确槽位，需独立serial和capture_port；先完成单设备验证，再按`mobile/multidevice/config.py`配置。千帆当前不是普通双槽执行器的一种任务。

未验收候选中的项目总控、效率改造和断词续采，不作为当前公开版的默认安装入口。

## 停止、暂停和恢复

```sh
XHS_API_PORT=18001 uv run xhs task pause TASK_UUID
XHS_API_PORT=18001 uv run xhs task get TASK_UUID
```

暂停请求提交后，再看执行器是否完成资源收尾；必要时在其前台终端`Ctrl+C`正常退出。不要用杀全机ADB、清Outbox或改数据库状态来结束任务。

普通任务恢复使用原任务ID和预算：

```sh
XHS_API_PORT=18001 uv run xhs task resume TASK_UUID
```

这不自动证明登录/验证码/账号限制已解决。遇到未知操作效果、身份归属冲突、失租或新账号风险时，先按真实状态处理并保存原件。

## 把采集结果用于监控

发现商品不等于已加入每日监控。先预览选中范围，再用同一范围的摘要提交：

```sh
XHS_API_PORT=18001 uv run xhs monitor preview-collection --task-id TASK_UUID --limit 10
XHS_API_PORT=18001 uv run xhs monitor add-collection --task-id TASK_UUID --limit 10 --preview-digest PREVIEW_DIGEST --include-shops
```

`PREVIEW_DIGEST`来自刚才真实预览。加入监控后，仍要经过网页采样、指标计算和数据版发布。继续看[Web工作台手册](web-workbench.md)。
