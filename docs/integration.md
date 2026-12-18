# 业务与宿主接入

[安装和权限](../README.md) · [完整示例](../examples/route_demo.py) · [接口与决策协议](design-v0.3.md#api)

## 选择入口

`STRATEGY_ROUTER_BUILTIN_PLUGINS` 默认是 `["message"]`。加上 `"help"` 可启用独立的 Alconna `route-help` 命令，仅超级管理员可分页查看授权业务。`["help"]` 不接收普通消息；`[]` 时由宿主决定何时调用路由。插件总开关仍需启用。

`message` 使用 `on_message` 和 `on_fullmatch`。命令前缀取自宿主 `COMMAND_START`，同时检查框架命令匹配状态和 Alconna 字面命令头。不要再用第二个监听器提交同一条消息。`on_route()` 不是 `on_command()`，不接受命令别名、分隔符、全局优先级或阻断选项。

中文控制短语为“查看当前任务”“查看任务列表”“开始新任务”“继续上次任务”“取消当前任务”“清除会话历史”。开始新任务会先暂停当前任务，下条业务消息重新选路。恢复时有多个暂停任务则列出选项，宿主可通过 `resume_task` 指定任务。仅在等待确认时消费确认词或编号；带文件的控制短语不是控制指令。英文文案见 [en-US.json](../src/nonebot_plugin_strategy_router/i18n/en-US.json)。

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

## 原生多轮交互

在业务模块中先 `require("nonebot_plugin_strategy_router")`。业务可传 NoneBot `permission=`，例如 `SUPERUSER` 或自定义权限。注册后还要将 `demo.review` 加入已绑定组：

```python
from typing import Annotated

from nonebot.adapters import Event
from nonebot.params import ArgPlainText, Received
from nonebot_plugin_strategy_router import on_route

report = on_route(
    "demo.review", "Review a report for a city",
    accepts={"text", "file"}, affinity="sticky",
)


@report.got("city", prompt="City?")
async def city(value: Annotated[str, ArgPlainText("city")]):
    if not value.strip():
        await report.reject_arg("city", "Please enter a city.")
    await report.send("Send the report.")


@report.receive("document")
async def document(event: Annotated[Event, Received("document")]):
    await report.finish(event.get_message())
```

`receive()` 接收下一条符合条件的事件，不验证文件内容。业务需自行检查载荷。`EventMessage()` 注入适配器原生消息，`Event` 保留原始事件；可选 `RouteContext` 提供 `text`、`attachments`、`task_id` 和 `history`。附件视图保留原段及索引，构造视图时不下载文件。先发文件后补说明的场景，通过 `ctx.attachments` 读取 `previous=True` 的段，不向新消息拼接旧文件。

- 业务统一用 `on_route()` 注册。`accepts` 只筛选消息段种类，文件格式、大小和业务数据由 Handler 校验。`timeout=60` 以秒为单位，限制业务执行和依赖清理，不延长整轮预算。
- 普通业务可以直接 `await route.finish(message)`。需要等待附件时可返回 `RouteResult(message="Please upload a file.", status="need_input", missing=("file",))`。宿主 `dispatch()` 返回 `DispatchResult`，用 `accepted` 判断是否接管事件。
- `prefer` 默认允许模型判断追问或换题；`sticky` 在未完成且明确寻址时优先交回原业务；`none` 完成后不保留追问绑定。`rule` 用于新任务，续接仍会核对权限和版本。
- `context_scope="local"` 不进入远端候选，用显式 `route_id` 进入。`none` 不记录业务历史。`task` 默认按任务保留历史，原文历史外发默认关闭；业务摘要仍可能用于选路。
- `reject()` 重试当前 Handler，`pause()` 进入下一个 Handler。不要在可能重入的 Handler 里执行不可重复的副作用。需要显式声明缺失附件、业务摘要或工作状态时才使用 `RouteResult`，见[示例](../examples/route_demo.py)。

## 自定义入口

宿主收到可信的 `bot`、`event` 后调用 `result = await dispatch(bot, event, state=state)`。未受理时检查 `result.accepted`，不要无条件阻断其他插件。默认 `send=False`，宿主发送 `result.message` 并保证成功后才转交下一轮。消息设 `send=True` 由路由器负责投递，宿主不要重复发送。通知必须显式指定支持 `notice` 的 `route_id` 和稳定事件标识，不通过模型，也不自动回复。

| 目的 | 异步调用 |
|---|---|
| 指定新业务，仍需鉴权 | `dispatch(bot, event, route_id="demo.echo")` |
| 查询可见业务与任务 | `list_routes(bot, event)`、`list_tasks(bot, event)`、`get_active_task(bot, event)` |
| 暂停、恢复、取消 | `pause_task(bot, event)`、`resume_task(bot, event, task_id)`、`cancel_task(bot, event)` |
| 读取待确认种类和令牌 | `pending_choice(bot, event)` 返回 `(kind, token)` 或 `None` |
| 用新事件回答澄清或确认 | `dispatch(bot, event, choice=(token, 1))`，或用 `"confirm"`、`"reject"` |
| 清除会话 | 先调用 `forget_tasks(bot, event)`，仅在用户明确同意后用新事件调用 `forget_tasks(bot, next_event, token=result.token)` |

不要从用户文本构造身份、路由权限或令牌。选择编号从 1 起，令牌仅用于当前会话的一次提示。业务收到的是被确认的原请求，不是编号。

## 自定义选择扩展

继承 `Extension`，实现 `async select(self, request: RouteRequest) -> RouteDecision`，仅返回本轮候选键。无匹配用 `RouteDecision.no_match()`，多个候选可用 `RouteDecision.ambiguous(keys)`，协议或网络错误抛 `ExtensionError`。模块导出 `__extension__ = MyExtension`，配置模块导入路径，或直接配置 `package.module:MyExtension`。需要资源时实现 `on_startup()` 和 `on_shutdown()`。不要在扩展中执行业务或写任务。参见[离线规则](../examples/local_rules.py)。
