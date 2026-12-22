# 业务与宿主接入

[安装和权限](../README.md) · [完整示例](../examples/route_demo.py) · [接口与决策协议](design-v0.3.md#api)

## 选择入口

`STRATEGY_ROUTER_BUILTIN_PLUGINS` 默认是 `["message"]`。加上 `"help"` 可启用独立的 Alconna `route-help` 命令，仅超级管理员可分页查看授权业务。`["help"]` 不接收普通消息；`[]` 时由宿主决定何时调用路由。插件总开关仍需启用。

`message` 使用 `on_message` 和 `on_fullmatch`。命令前缀取自宿主 `COMMAND_START`，同时检查框架命令匹配状态和 Alconna 字面命令头。不要再用第二个监听器提交同一条消息。`on_route()` 不是 `on_command()`，不接受命令别名、分隔符、全局优先级或阻断选项。

中文控制短语为“取消当前任务”（仅取消未移交的待处理请求、缓冲消息和待确认提示，不中止已移交的后台业务）与“清除会话历史”。仅在等待确认时消费确认词或编号；带文件的控制短语不是控制指令。英文文案见 [en-US.json](../src/nonebot_plugin_strategy_router/i18n/en-US.json)。

未开放业务且没有相关任务时，控制短语让行，不回复也不创建轮次。`--trigger all` 下，未指向机器人的闲聊不会消费待确认项或其他成员的原生等待。

## 绑定和共享

`manage` 是可选的超级管理员入口。参考[首次绑定](../README.md#在目标群开放业务)。`/router list` 查看注册目录；`/router group list` 查看各组。`/router group create team demo.echo demo.report` 创建自动组，`/router group add team demo.review` 和 `/router group remove team demo.review` 立即修改所有引用该组的场景，组修订后重新开始任务。`/router show` 查看当前有效范围。

- `/router bind team other` 替换当前场景绑定，取两组并集。`--private-user 103` 配置个人范围，`--user 103` 配置当前群内成员限制。群内两种限制只会缩小群开放范围，不会扩大它。尚未指定的场景使用 `STRATEGY_ROUTER_DEFAULT_GROUPS`，默认 `[]`。`disable` 明确关闭，`unbind` 撤销覆盖。绑定变更均需 `/router confirm <token>`；预览显示变更前后的有效范围，成员预览按目标成员而非管理员计算。它不模拟业务权限。相关组或限制变化后需重新预览。
- `--conversation personal` 默认任务、历史按人隔离。`hybrid` 任务独立，允许共享的业务通过 `ctx.scene_history` 读取最多 10 条本地文本投影；`/router clear-history` 二次确认后清除此窗口，不删除个人任务。`shared` 共用任务与队列，支持跨成员结构化补件。只有发起者或管理员能暂停、取消和切换进行中的共享任务。清除共享会话仅限超级管理员，需确认。
- `shareable=True` 只适用于 `context_scope="task"`。原生 `got`、`receive` 等待只允许原成员回答。共享场景窗口不会传给分类扩展；`shared` 也不附加任务摘要、提问和文本历史。当前输入仍可能外发，业务自身的数据处理由业务负责。
- `--trigger mention` 为默认值。超级管理员确认群成员知情后才应启用 `--trigger all`，它允许未寻址的普通消息参与路由，不会自动记录所有群聊。控制和确认仍需指向机器人。入口会排除自身、同适配器已连接的机器人及带机器人标记的发送者，无法保证识别未标记的外部机器人。管理确认暂存在当前进程，重启后需重新申请。

`direct` 固定业务，不固定任务。未完成时续接，完成后重新检查 `rule` 并创建新任务。`auto` 可把有权访问的已完成任务作为追问候选。其他成员未命中不会清掉原任务。

## 群聊响应策略

以下规则仅适用于内置消息入口中 `--trigger all` 下未指向机器人的普通群消息。是否指向机器人以适配器的 `event.is_tome()` 为准，不只看字面 @。私聊、明确指向机器人的消息、控制与确认操作、宿主显式 `dispatch()` 仍按明确请求处理。命令继续让行。重放使用原轮次保存的消息语义。

| 场景 | 普通群消息的处理 |
| --- | --- |
| 自动组无候选、未命中、意图有歧义、输入不支持 | 静默让行，不创建澄清、选择或文件等待。 |
| 自动组明确命中 | 执行业务，保留业务回复。`sticky` 也需判断关联性，不把闲聊直接交给旧任务。 |
| 有未完成任务，模型建议新建或恢复其他任务 | 不暂停原任务，不创建切换确认。需要换题时请明确指向机器人。 |
| 等待确认、先前附件的用途说明、原生 `got()` / `receive()` 或本地任务交互 | 不消费等待内容。请明确指向机器人继续。 |
| 等待业务补件 | 不依据附件种类直接续接。自动组可根据配文或启用的图片识别判断；没有可用内容时请明确指向机器人补交。直达组等待补件时也需明确指向。 |
| `direct` 直达组 | 不调用模型。普通群消息即使续接也检查业务 `rule`。不设规则意味着所有兼容且获授权的输入都可能被接管。 |
| 队列繁忙、模型超时或故障 | 不向群内发送路由器错误提示，日志保留实际故障类型。 |

静默轮次返回 `message=None`、`accepted=False`，不会阻断后续 Matcher。已入队且正常提交的忽略轮次记录终态和去重标识，不新增任务、历史或 Outbox；过期维护仍执行。已由业务主动发送的消息不受路由器控制。

同一路由可以连续处理不同问题。`new` 生成新 `task_id`，`continue` 和 `resume` 沿用原 ID。例如，问题 A、按要求补图、已完成后独立问题 B 对应 A、A、B。B 的 `ctx.history` 不含 A；显式启用的 `ctx.scene_history` 是独立共享窗口。模型看不到历史图片，关联判断取决于本轮输入和可用的任务摘要、问题与历史。

## 群聊批量路由

**上线前**：备份数据库，排空旧进程，通过现有 NoneBot ORM 迁移流程升级到 `0003_batch_routing`，再启动新进程。不要混跑新旧 worker。要求接入层允许并发处理同群的消息，同一场景固定到一个入口实例。串行等待上一条 `handle_event` 完成的适配器应保持关闭。

1. 启用 `message`、`manage` 和支持 `BatchExtension` 的扩展（内置 `@openai`）。先确认使用的网关支持 Responses 结构化输出。`@jev` 不能启用批次，不会暗中回退逐条请求。
2. 将业务加入自动组。由超级管理员执行 `/router bind team --trigger all --batch actor`，核对模型、图片外发和等待时间，再用 `/router confirm <token>` 确认。命令前缀沿用宿主配置。
3. 已获群成员授权且组中所有业务均为 `shareable=True` 时，可选 `/router bind team --trigger all --conversation hybrid --batch scene`。`shared` 也允许 `scene`，但会共用任务。不同权限集合分开判断，单个问题始终只交付一个人的消息。场景模式会将不同成员的当前输入一起送给扩展，不附带群聊历史或任务原文。
4. `/router show` 查看生效模式。重新绑定时带齐原有组、会话与触发选项，使用 `--batch off` 关闭；例如 `/router bind team --trigger all --conversation hybrid --batch off`。未指定的绑定选项恢复默认值。

```python
from nonebot.adapters import Event
from nonebot_plugin_strategy_router import RouteContext, on_route

minutes = on_route(
    "minutes",
    "Summarize meeting recordings and extract action items",
    accepts={"text", "audio", "video", "file"},
    batch=True,
    shareable=True,
)

@minutes.handle()
async def handle(event: Event, ctx: RouteContext):
    recordings = [
        item.event.get_message()[ref.index]
        for item in ctx.messages
        for ref in item.attachments
        if ref.kind in {"audio", "video"}
    ]
    await minutes.finish(f"Received {len(recordings)} recording(s).")
```

`event`、`EventMessage()`、Rule 和依赖注入使用原生主事件，`ctx.messages` 按入口顺序保存该问题每条消息的 `event/text/attachments`。`ctx.text` 是非空文字换行拼接，不修改原事件；`ctx.attachments` 是平铺视图，索引相对各自消息。单条消息也有一项，通知为空。`batch=True` 要求业务 Handler 或其依赖接收 `RouteContext`，否则启动时拒绝注册；每条消息检查权限，但只有主事件负责触发业务规则。未声明批量的路由仍可收到独立单条请求。

- 仅未寻址的普通群消息入窗。空闲 800 ms、最早消息后 3 秒或满 20 条即结算（末条属于原生媒体组时保留空闲等待以识别超限组）；输入上限、权限分桶也可提前拆批。窗口不占业务执行槽。已确认的同一会话按登记顺序执行，独立会话可并发。一个问题只调用一次 Matcher，只有主事件回复。等待补充最多一次、额外 2 秒，只有同一作者的新输入才重判；接管前预算 12 秒，业务执行另计。
- 未知候选、跨人、漏项、重复、非法主事件或未授权合并会拒绝整份决策，不逐条重试。模型失败、闲聊和不确定输入静默让行。取消和绑定变化使相关未接管输入失效。明确请求提前结算本人的窗口，不清空同群其他人的队列。业务已开始但执行结果未知时按 `review` 处理，不盲目重试。
- 录音、视频和文件只提交类型和关联文字，不上传文件名、路径或内容。纯附件无证据时等配文，超时静默；图片按下节开关和整次请求限额处理。附件由业务自行检查有效期并处理。**不自动转写、抽帧或解析文档**。
- 关闭快照时，重启后未接管输入过期。开启快照也只尝试恢复完整、可验证的纯文本计划（每条 128 KiB、每组 512 KiB）；附件组不持久化媒体快照。已进入执行的未知结果不重放。生产部署仍需按实际模型和适配器验证误分组率、时延和费用。
- 同场景最多两个批次同时判定，超出排队。每场景 40 条、全局 512 条待定输入；超过容量或截止时间让行。同人补充会等待前次判断，前次延后时可在同授权桶内合并。非共享 `actor` 可按 `strategy_router_history_turns` 发送授权历史；`scene` 不附带个人历史。跨窗引用仅提供当前可用的候选键，不重发原文。
- 原生 `media_group_id` 在同一窗口内按作者整体归属。模型最多预览前 4 张图片，业务仍能拿到整组原件；无原生分组标识时不猜测相册边界。引用、媒体组及不确定的结构化附加字段不会生成批量恢复快照。
- `message` 自动处理携带原作者和消息 ID 的 `group_recall`。其他适配器可在可信编辑或删除回调中调用 `await invalidate_message(bot, original_event)`，使用自定义事件键时传原 `event_id`。返回 `True` 表示成功作废未接管输入或其计划；不会撤销已经发出的模型请求或业务副作用。编辑后需要重新分发时，请使用独立的版本 ID。

第三方扩展继承 `BatchExtension`，保留 `select()`，另实现 `async select_batch(self, request: BatchRequest) -> BatchDecision`。图片以 `(消息/附件标签, MIME 类型, bytes)` 放在 `request.images`，不会序列化到 JSON。返回 `selections`、`deferred` 和 `ignored` 三个数组；每个选择项只包含 `messages`、`anchor` 和 `key`。详见 [RFC 004](design-v0.5.md#protocol)。

## 图片输入与外发范围

`STRATEGY_ROUTER_ENABLE_IMAGES` 默认关闭。关闭时只发送附件种类和已有的文本投影；明确请求中无明确用途的纯图片会询问用途；普通群消息按上表静默。开启后，选用支持视觉输入的模型，并将业务加入当前场景的路由组：

```python
invoice = on_route("invoice", "Extract invoice details", accepts={"text", "image"})
```

- 纯图、新消息中的多图、图文可以直接分类。`accepts={"image"}` 只接受无正文的图片。业务仍从原生 `EventMessage()` 取得消息，路由不生成识别结果。
- `direct`、显式目标、已明确续接的等待不需要模型。明确请求的纯附件匹配多个待补任务时先询问用户。权限和规则过滤后没有候选，不读取图片。
- 只读取本次待分类消息中的图片，不补传历史图片、其他文件或引用消息中的图片。开启群 `--trigger all` 后，未寻址消息的图片也可能被发送。启用前确认成员知情，并仅使用可信适配器及媒体来源。
- 通过 Alconna `image_fetch` 获取图片。仅接受 PNG/JPEG 文件头，每次选路最多 4 张、原始数据合计 10 MiB；大小在适配器返回数据后检查。无法读取或格式不支持时对明确请求提示重发，超限拒绝，不降级成仅文本识别。获取和选路共用扩展超时。平台链接过期后可能需要重新发送。
- 自定义 `Extension` 默认仅接收文本投影。声明 `supports_images = True` 后，开关开启时可通过 `request.images` 按顺序读取 `(mime_type, bytes)`，该字段不随 `model_dump()`、JSON 或 `repr` 输出。Jev 在确需第二阶段时会再次提交本轮图片，第一阶段仍不带历史。切换图片开关后不会跨配置回放旧请求。

## 业务接入与控制面移交

在业务模块中先 `require("nonebot_plugin_strategy_router")`。业务可传 NoneBot `permission=`，例如 `SUPERUSER` 或自定义权限。注册后将业务加入已绑定组：

```python
from typing import Annotated

from nonebot.adapters import Event, Message
from nonebot.params import EventMessage
from nonebot_plugin_strategy_router import RouteContext, on_route

report = on_route(
    "demo.review",
    "Review a report",
    accepts={"text", "file"},
    affinity="sticky",
)


@report.handle()
async def handle(event: Event, message: Annotated[Message, EventMessage()], ctx: RouteContext):
    await report.send("Processing...")
    await report.finish(f"Received {len(ctx.attachments)} attachment(s): {ctx.text}")
```

`EventMessage()` 注入适配器原生消息，`Event` 保留原始事件；可选 `RouteContext` 提供 `route_id`、`task_id`、`turn_id`、`text`、`attachments`、`messages`、`history` 和 `scene_history`。附件视图保留原段及索引，构造视图时不下载文件。先发文件后补说明的场景，通过 `ctx.attachments` 读取 `previous=True` 的段，不向新消息拼接旧文件。

- 业务统一用 `on_route()` 注册，**不对业务执行设路由级超时**；选路完成并提交命中记录后即返回 `DispatchResult(status="dispatched", accepted=True)` 并释放调度槽位与租约。
- 业务直接使用 NoneBot2 原生 `await route.send(...)` / `await route.finish(...)` / `await bot.send(...)` 回复用户，支持多次发送与流式更新；**不支持路由托管的进程内 `got()`、`receive()`、`pause()`、`reject()` 续接**，长耗时任务与多轮状态由业务自行管理。
- `prefer` 默认允许模型判断追问或换题；`sticky` 在有效期内且明确寻址时优先交回原业务；`none` 不保留追问绑定。`context_scope="local"` 不进入远端候选，用显式 `route_id` 进入。

## 自定义入口

宿主收到可信的 `bot`、`event` 后调用 `result = await dispatch(bot, event, state=state)`。未受理时检查 `result.accepted`，不要无条件阻断其他插件。`send=True` 时路由器负责发送自身控制提示（歧义选择、确认、拒绝等），业务回复始终由业务通过原生 `send`/`finish` 发送。通知必须显式指定支持 `notice` 的 `route_id` 和稳定事件标识，不通过模型，也不自动回复。

| 目的 | 异步调用 |
|---|---|
| 指定新业务，仍需鉴权 | `dispatch(bot, event, route_id="demo.echo")` |
| 查询可见业务 | `list_routes(bot, event)` |
| 取消未移交的待处理请求与提示 | `cancel_pending(bot, event)` |
| 读取待确认种类和令牌 | `pending_choice(bot, event)` 返回 `(kind, token)` 或 `None` |
| 用新事件回答澄清或确认 | `dispatch(bot, event, choice=(token, 1))`，或用 `"confirm"`、`"reject"` |
| 清除路由历史 | 先调用 `forget_history(bot, event)`，仅在用户明确同意后用新事件调用 `forget_history(bot, next_event, token=result.token)` |

不要从用户文本构造身份、路由权限或令牌。选择编号从 1 起，令牌仅用于当前会话的一次提示。业务收到的是被确认的原请求，不是编号。

## 自定义选择扩展

继承 `Extension`，实现 `async select(self, request: RouteRequest) -> RouteDecision`，仅返回本轮候选键。无匹配用 `RouteDecision.no_match()`，多个候选可用 `RouteDecision.ambiguous(keys)`，协议或网络错误抛 `ExtensionError`。模块导出 `__extension__ = MyExtension`，配置模块导入路径，或直接配置 `package.module:MyExtension`。需要资源时实现 `on_startup()` 和 `on_shutdown()`。不要在扩展中执行业务或写任务。参见[离线规则](../examples/local_rules.py)。
