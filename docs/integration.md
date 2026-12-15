# 业务插件与 Provider 接入

## 1. 注册业务，不重复监听消息

先在业务插件顶层调用 `require("nonebot_plugin_strategy_router")`，再从包根导入 API。路由在启动时冻结，修改声明或更换 Provider 需要重启。`on_route()` 返回一个局部的 NoneBot `Matcher` 子类。它不额外监听全局消息；只有被选中并通过鉴权时，Router 才用原始事件运行它。自然语言入口负责全局优先级和阻断；路由可以额外声明自己的 `rule` 与 `permission`。业务处理器使用 NoneBot 的依赖注入。

```python
from nonebot import require
from nonebot.adapters import Event, Message
from nonebot.params import EventMessage

require("nonebot_plugin_strategy_router")
from nonebot_plugin_strategy_router import on_route
from uniperm import NodeSpec, declare as declare_node

declare_node(NodeSpec("demo.read", description="Read demo messages"))
demo = on_route("demo.count", "Count message segments", permission_node="demo.read")

@demo.handle()
async def count(event: Event, message: Message = EventMessage()):
    await demo.finish(f"{event.get_type()}: {len(message)} segments")
```

- `Bot`、`Event`、`Matcher`、`T_State`、`EventMessage()`、`EventPlainText()`、`Depends()` 均按需使用。多个 `@demo.handle()` 按声明顺序执行；同轮共享状态和依赖缓存，不沿用全局入口或上一轮的实例。
- `await demo.finish(message)` 暂存回复并终止处理链；`await demo.finish()` 只终止。普通函数无返回值时继续下一个处理器，全部运行结束且没有回复就静默完成。无需 `ctx` 或 `RouteResult`。
- `await demo.send(message)` 暂存回复但不终止。每轮最多一条托管回复，不支持适配器发送选项或即时回执；不要再 `finish(另一条消息)` 或返回第二条结果。Router 复核权限、取消并提交后才投递。直接调用 `bot.send()` 会绕过这些保护。

### `on_route` 支持哪些 Matcher 能力

`on_route()` 返回 `type[RouteMatcher]`，不是全局监听器。最少只写 `route_id`、`description`、`permission_node` 和一个异步 `@route.handle()`。自然消息先按权限和规则过滤候选，只有命中的业务处理链会运行。未命中候选的规则仍可能被求值，规则和依赖不要执行不可逆操作。

| 需要做什么 | 接口与约束 |
| --- | --- |
| 描述能力 | `route_id` 是持久化标识。`description`、`when_to_use`、`when_not_to_use` 可能发给模型，不要放用户信息。`route.spec` 可查看归一化后的只读声明。 |
| 限制访问 | `permission_node` 必填，`private_only`、原生 `permission` 和 `rule` 可选。`requires` 是模块名集合。`effect` 当前只接受 `read`，不是阻止业务代码写入的沙箱。 |
| 处理消息和通知 | `event_types` 默认仅 `message`；`notice` 需宿主指定目标。`accepts` 默认仅 `text`。`formats`、`max_bytes` 限制附件；`timeout` 是业务执行秒数，不能延长全局轮次上限。 |
| 执行处理链 | `handlers` 先于 `@route.handle()`；支持 `state`、`Depends` 和 `parameterless`。`route.skip()` **不加 await**，撤销该处理器暂存的回复并尝试下一个，之前处理器的回复保留。全部跳过返回 `no_match`，不新建或切换任务；正常执行但不回复是静默 `done`。 |
| 选用会话能力 | `affinity` 决定追问策略，`context_scope` 控制上下文；`revision` 和 `resume_version` 关联恢复兼容性。`input_schema`、`result_schema` 只校验业务数据，不改原文。 |
| 绑定独立命令 | `cmd` 是可选的第二个入口。`route.command_matcher` 是注册时生成的原生类；未创建时为 `None`。`priority`、`block`、`temp`、`expire_time`、`aliases`、`force_whitespace` 不传 `cmd` 就不能设置。 |
| 等下一轮 | `got()`、`receive()` 在声明时拒绝；`pause()`、`reject()`、`reject_arg()`、`reject_receive()` 在调用时报错，本轮失败且不发送暂存回复。需要原生临时 Matcher 时，由独立 `on_message()` 或 `on_command()` 持有会话，不要让两个入口抢同一条补参。 |

`need_input` 的 `missing` 是非空字段名元组，例如 `("city",)`，不是 `"city"`。请求 `file`、`image`、`audio`、`video` 时要在 `accepts` 声明对应类别，否则本轮失败，不保存无法完成的等待任务。`RouteContext` 也可由嵌套 `Depends` 和无参数依赖注入，先传文件再补说明时仍能取得原附件。

### 注册参数与独立命令

`route_id`、`description` 和 `permission_node` 描述业务能力，不是命令名。无需手动拼命令，也不把普通消息发回 `handle_event()`。以下示例假设已声明 `demo.read`：

```python
from nonebot.adapters import Event, Message
from nonebot.params import EventMessage
from nonebot.typing import T_State
from uniperm import PermCtx
from nonebot_plugin_strategy_router import on_route

async def eligible(event: Event, state: T_State) -> bool:
    state["kind"] = event.get_type()
    return state["kind"] == "message"

lookup = on_route(
    "demo.lookup", "Look up a product", permission_node="demo.read",
    rule=eligible, state={"label": "Lookup"},
    cmd=("stock", "read"), aliases={"lookup"}, force_whitespace=True,
    priority=20, block=True,
)

@lookup.handle()
async def handle(user: PermCtx, state: T_State, message: Message = EventMessage()):
    await lookup.finish(f"{state['label']} ({user.scene_type}): {len(message)} segments")
```

- **自然消息**：先检查 UniPerm 节点、原生 `permission` 和 `rule`，未通过的候选不交给 Provider。显式直达、粘性追问也检查权限和规则。`handlers` 可预置异步处理器，随后用 `@lookup.handle()` 追加。`_depth` 供包装函数修正源码位置。
- **原样交付**：同进程使用收到的 Bot、Event 和原生消息，不以 `ctx.text` 替代。`state=` 设置默认值；入口 `T_State` 按候选浅拷贝，规则写入传给命中处理器。宿主也可用 `dispatch(bot, event, state=state)` 传入。对象值按引用保留，请勿修改共享嵌套对象。入口状态不写入事件快照，重启恢复时需由规则重新建立。
- **独立命令**：仅设置 `cmd` 时额外注册原生 `on_command`。`cmd`、`aliases`、`force_whitespace`、`rule`、`permission`、`state`、`priority`、`block`、`temp` 和 `expire_time` 使用 NoneBot 语义。命令前缀和分隔符来自宿主。示例在默认前缀和分隔符下支持 `/stock.read red`、`/lookup red`。`EventMessage()` 保留命令头；命令入口可通过 `Command()`、`CommandArg()` 读取解析结果。自然消息没有命令时，两者返回 `None`，建议使用可选类型。直接调用 `dispatch()` 和恢复待确认消息时，若缺少命令状态，路由会在规则执行前调用 NoneBot 的 `TrieRule` 补齐。
- **命令边界**：业务命令必须通过 `router.use` 和业务权限检查，直接运行同一处理链，不进入 Provider、对话队列、历史或待发箱，不受 `/route cancel` 取消。该入口只接受单轮 `done` 或 `failed`；如要保持多轮，使用自然消息。注册前按宿主 `COMMAND_START` 和 `COMMAND_SEP` 展开命令及别名；与已有 NoneBot 命令前缀完全相同或声明内重复时抛出 `ValueError`，不会留下半注册路由。原生命令构造失败时撤销本次路由和新加的前缀，修正参数后可重新声明。无法预判后加载插件或独立解析器的命令，请避免重名。插件关闭或 `api_only` 不安装快捷命令。
- **用户信息**：`PermCtx` 是 UniPerm 原生依赖，提供 `user_id`、`user_name`、`scene_id`、`scene_type`、`roles` 和 `session`。角色和用户信息只用于本地判断，Router 不自动放入 Provider 输入或日志。

### 需要多轮任务时

`RouteDecision` 是 Provider 的选路决定。`RouteResult` 是可选的业务执行结果，用于声明待补字段、继续任务等；它不能指定下一位处理者。下面的业务在缺少文件时追问，收到文件后保持任务，用户发 `end` 时结束。

```python
from nonebot import require
from nonebot.adapters import Message

require("nonebot_plugin_strategy_router")
from nonebot_plugin_strategy_router import RouteContext, RouteResult, on_route
from uniperm import NodeSpec, declare as declare_node

declare_node(NodeSpec("report.read", description="Read reports"))
report = on_route(
    "report.inspect", "Inspect a submitted report file",
    permission_node="report.read", accepts={"text", "file"},
    private_only=True, affinity="sticky", timeout=20,
    when_not_to_use="Do not use for weather or invoicing",
)

@report.handle()
async def inspect_report(message: Message, *, ctx: RouteContext):
    if ctx.text == "end":
        return "Inspection complete."
    if ctx.text == "change topic":
        return RouteResult(status="out_of_scope")
    files = [ref for ref in ctx.attachments if ref.kind == "file"]
    if not files:
        return RouteResult("Please upload a report.", "need_input", missing=("file",))
    return RouteResult(f"Received {len(files)} files. Contents have not been read.", "working")
```

原有的首参数 `message: Message` 和直接返回 `str`、`Message` 或 `RouteResult` 的写法仍可用；非空返回值会结束处理链。若已有异步函数，可用 `declare(RouteSpec(...), handle)` 绑定；同 ID、同声明、同函数重复调用 `declare` 幂等。一个 ID 只能声明一次，同一处理函数不能重复挂载。`requires` 填运行所需的可导入模块名。`revision` 或 `resume_version` 变化会阻止恢复旧任务。

### 输入与回复

- **原生消息**：`EventMessage()` 注入 `event.get_message()`。歧义选择或换题确认后，`Event` 和消息都来自待确认的原始事件，而非确认词。消息保留空白、换行、引用、@ 和附件段。入口前被适配器处理掉的内容无法找回。请按只读使用，修改前自行复制。`ctx.text` 来自 `event.get_plaintext().strip()`，不应用它代替完整消息。管理命令不会传给 Handler。
- **附件**：`ctx.attachments` 提供 `index`、`kind`、`segment`、`previous`。用户先传文件后说明用途时，上一轮引用标为 `previous=True`，索引指向上一条消息；没有 `ctx` 的 Handler 会要求同条重发。`max_bytes`、`formats` 只检查段元数据，声明限制但元数据缺失会拒绝。`expires_at` 为 Unix 秒。下载权限、实际类型、内容检查与存储由业务负责。Router 不自动访问链接。
- **上下文**：`ctx.task_id` 跨轮稳定；`ctx.turn_id` 标识本轮。`history` 最多含本任务最近 20 条记录，`missing`、`summary`、`resume_ref` 来自业务上一次返回。长任务应响应协程取消并检查 `ctx.cancelled.is_set()`。不要把用户状态放在共享 Handler 或 Provider 实例上。
- **结构化数据**：`input_schema` 和 `result_schema` 接受 Pydantic 模型类。业务自行解析后调用 `ctx.validate_input(data)`；返回 `done` 时校验 `RouteResult.data`。`data`、`sources` 只交给调用者，不作为聊天文本发送。
- **会话策略**：默认 `prefer`，文本补参、纠正、追问和插问由一次分类区分，明确换题默认不确认。`sticky` 的 `working` 和 `need_input` 不经过语义选路。`none` 完成即解绑，不能返回 `working`。`need_input` 需要提示和非空 `missing`；使用 `file`、`image`、`audio`、`video` 声明附件类别。`done` 后的 `sticky` 和 `prefer` 仅在追问期内提供继续候选。`out_of_scope` 需要确认后重选；`failed` 不自动改派。
- **默认不需要额外返回值**：普通 `finish()` 表示本轮完成。能否识别省略句取决于模型收到的证据；可按部署授权启用 `STRATEGY_ROUTER_HISTORY_TURNS`，也可显式返回可外发的 `summary` 和 `question`。私人恢复引用只放 `resume_ref`。本地 `ctx.history` 的 20 条上限和模型历史的 0–3 条是两个独立限制。
- **可见性**：`context_scope="task"` 允许必要的摘要和问题参与分类；`"none"` 不写本路由历史、不向模型附加历史摘要，仍保留任务控制信息；`"local"` 不作为自动分类候选，只适用于显式直达等本地路径。不要在 `summary`、`question` 和 `resume_ref` 放密钥。`private_only=True` 限制私聊。首版拒绝 `effect="write"`。

## 2. 自有入口、通知与发送责任

默认 `mention` 使用 `on_message(rule=to_me() & Rule(...))` 接收普通消息，管理命令单独使用 `nonebot_plugin_alconna.on_alconna()`。`command` 安装管理命令和显式声明的业务命令，不安装自然消息入口；宿主已有自然消息入口时可用它。`api_only` 不注册任何入口，由宿主独立完成匹配和依赖解析。

`await list_routes(bot, event)` 只列可见的 `RouteSpec`。`await dispatch(bot, event)` 自动选择；指定 `route_id` 则跳过分类，但仍需核权并检查输入。宿主希望处理控制命令时，可明确传入 `command=True` 按宿主前缀识别 `/route`，不可同时指定 `route_id`。传入可信的适配器事件，不要拼造身份。

**管理命令。** `Option` 和 `Args` 定义语法，`@route.assign()` 分派单个操作。发送 `/route` 或 `/route --help` 可获取当前语言的帮助。参数错误、组合或重复操作及带附件的管理命令只返回帮助，不修改任务。直接调用 `dispatch(command=True)` 时，这类请求的 `status` 为 `invalid`，已授权用户可读取 `message`。`status`、`tasks`、`cancel` 不等待业务队列；`new`、`resume`、`forget` 保留会话顺序。

**命令不选路。** 普通 `dispatch` 遇到宿主非空命令前缀、已识别的空前缀 NoneBot 命令或 Alconna 固定命令头，返回 `ignored`，即使指定 `route_id` 或已有强绑定也不会调用业务。`command=True` 只允许本插件管理语法，不会把参数当业务需求。`/route new` 只暂停绑定，后续普通消息才重新分类。其他插件自行识别的正则、别名或快捷方式不一定出现在框架命令表中，应提前阻断或在宿主入口过滤；不要用尝试执行其他插件的解析器来探测命令。

```python
from nonebot import on_notice
from nonebot.adapters.onebot.v11 import Bot, GroupUploadNoticeEvent
from nonebot_plugin_strategy_router import dispatch, on_route

uploads = on_route("report.upload", "Record an upload notice", permission_node="report.read",
                   event_types={"notice"})

@uploads.handle()
async def received(event: GroupUploadNoticeEvent):
    return "Upload received."

notice = on_notice(block=False)

@notice.handle()
async def forward(bot: Bot, event: GroupUploadNoticeEvent):
    # Prefer a native event ID. Use a composite key only if uniqueness is guaranteed.
    key = f"{event.group_id}:{event.user_id}:{event.file.id}:{event.time}"
    return await dispatch(bot, event, route_id="report.upload", event_id=key)
```

通知必须有可解析主体、明确目标和稳定事件 ID，Handler 接收的是原生 `Event`，不选路、不建立消息任务、不自动发信。群文件上传通知不等同于上一节的消息文件段。心跳和请求事件不进入 Router。

普通 `dispatch` 默认 `send=False`，宿主处理 `TurnResult.message`。设置 `send=True` 后不要再自行发送。`status` 是业务或控制结果；`delivery` 单独报告 `sent`、`pending`、`held`、`unknown`、`cancelled`，无发送时通常为 `None`。即使用了 `demo.finish()`，`send=False` 也只返回回复。路由内不要用 `got()`、`receive()`、`reject()` 或 `pause()` 等待下一条事件；需要跨轮补参时用 `need_input`，由 Router 继续管理队列与权限。

## 3. 扩展选路 Provider

```python
from collections.abc import Mapping
from nonebot_plugin_strategy_router import Provider, RouteState, RouteOption, RouteDecision

class RulesProvider(Provider):
    async def decide(self, *, state: RouteState,
                     options: Mapping[str, RouteOption]) -> RouteDecision:
        matches = [key for key, opt in options.items()
                   if "report" in state.text and "report" in opt.description]
        if not matches:
            return RouteDecision.no_match()
        if len(matches) != 1:
            return RouteDecision.ambiguous()
        return RouteDecision.matched(matches[0])
```

保存到 `mybot/rules.py` 后设置 `STRATEGY_ROUTER_PROVIDER=mybot.rules:RulesProvider`。如果模块末尾写 `Provider = RulesProvider`，可直接配置 `mybot.rules`。无需注册函数。模块必须可信且可导入，具体类须能无参实例化。可覆写异步 `startup()`、`aclose()` 复用并释放资源。

`options` 的键只对本轮有效。相同业务可能同时出现 `continue`、`new` 和多个 `resume`，必须使用 `option.action`，不要缓存键。旧 Python 构造参数和只读属性 `continuation` 仅兼容当前任务继续的判断；序列化不再输出该字段。空候选不调用；单候选也允许拒识。分类故障抛出 `ProviderError`，仅在确定是瞬时故障时指定 `retryable=True`。不得在 Provider 中调用业务、发送消息或更新会话。更完整的状态机见[设计第 5 节](design.md#5-任务与多轮状态机)。

## 4. 分类输入与输出

两种内置 Provider 都读取 [共享 Markdown](../src/nonebot_plugin_strategy_router/providers/routing.md)。这份英文 Markdown 说明角色、数据与指令的边界、续问与换题、拒识、歧义和输出约束。用户可以用不同语言提问。模板不插入原始用户文本；每次分类都把用户输入当作独立数据发送，不允许模型选择任意业务 ID 或调用工具。

`RouteInput(state=state, options=options).model_dump_json()` 是统一输入。OpenAI 的 `input` 与 Jev 的 `state` 接收相同 JSON 字符串。以下省略取默认值的字段：

```json
{
  "state": {"text": "Compare with yesterday", "status": "waiting_input", "attachments": ["file"], "summary": "Sales", "question": "Which day?"},
  "options": {
    "c1": {"description": "Inspect a report", "when_to_use": "", "when_not_to_use": "", "action": "continue"},
    "c2": {"description": "Inspect a report", "when_to_use": "", "when_not_to_use": "", "action": "new"}
  }
}
```

`state.history` 是按时间排序的 `RouteTurn(text, reply)`，只属于当前任务。`state.status` 为空意味着没有合格的当前任务。`expected` 是期望附件类型，不是已收到的 `attachments`。暂停任务用各自选项的 `summary`、`question`、`expected`、`waiting_input` 表达，绝不能拿当前任务历史填充暂停任务。

统一输出为 `RouteDecision`，`status` 与 `key` 都必须出现。这个例子可以返回 `{"status":"matched","key":"c1"}`；无法唯一选择返回 `{"status":"ambiguous","key":null}`；没有匹配返回 `{"status":"no_match","key":null}`。`matched` 的键必须属于本轮快照，其他状态必须为空，额外字段一律拒绝。没有候选时本地拒识，不发请求。

OpenAI 的严格响应格式由 `RouteDecision.model_json_schema()` 生成，并将键限制为当前候选和 `null`。Jev 仅在共享规则后追加适用性或选择问题，按原生 `noul`、`choice` 和概率分布校验后转换成同一决策。两种服务的 HTTP 响应不是同一种 JSON；相同的输入和规则也不保证不同模型给出相同结果。第三方仍实现 `decide(*, state, options)`，不要求依赖 HTTP。

在已加载插件的宿主中，可调用 `RouteInput.model_json_schema()` 和 `RouteDecision.model_json_schema()` 查看结构。状态与键的关联、当轮候选归属由运行时校验，不依赖 Schema 单独保证。


## 5. 维护语言包

资源目录为 `src/nonebot_plugin_strategy_router/i18n/`。使用与 Alconna 相同的 Tarina `lang` 实例，固定文案使用生成的 `Lang.strategy_router`，运行时才确定的键用 `lang.require()`。在已加载插件的宿主中可检查：

```python
from nonebot_plugin_strategy_router.i18n import Lang, lang

available = lang.locales_in("nonebot_plugin_strategy_router")
text = Lang.strategy_router.task.none()
english = Lang.strategy_router.task.none("en-US")
```

新增语言时复制一份语言 JSON，保留字段与格式占位符，翻译内容和确认词，重启宿主。新增文案键时同步修改 `.template.json` 与所有语言文件，在资源目录执行 `python -m tarina.lang schema`，再通过 `tarina.lang.model.write_model(Path.cwd())` 更新 `model.py`，对生成文件执行 Black 格式化（120 列），再用 Ruff 检查。不要手写生成类。测试会对比模板、模型、Schema 以及中英文占位符。不要在每条消息处理时调用 `lang.select()`，它会影响同一进程内的其他会话和插件。
