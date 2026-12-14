# 业务插件与 Provider 接入

## 1. 注册业务，不重复监听消息

先在业务插件顶层调用 `require("nonebot_plugin_strategy_router")`，再从包根导入 API。路由在启动时冻结，修改声明或更换 Provider 需要重启。`on_route()` 不是 NoneBot 的 `on_message()`，不会新增全局监听器。原生 Matcher 的 `Rule`、依赖注入和阻断行为只属于入口。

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

只需原文时用 `async def handle(message: Message)`。若已有异步函数，可用 `declare(RouteSpec(...), handle)` 绑定；同 ID、同声明、同函数重复调用 `declare` 幂等。每个 ID 只能绑定一个函数。`requires` 填运行所需的可导入模块名。`revision` 或 `resume_version` 变化会阻止恢复旧任务。

### 输入与回复

- **第一参数**：消息事件传入 `event.get_message()`，保留空白、换行、引用、@ 和附件段。入口前被适配器处理掉的内容无法找回。请按只读使用，修改前自行复制。`ctx.text` 来自 `event.get_plaintext().strip()`，不应用它代替完整消息。管理命令不会传给 Handler。
- **附件**：`ctx.attachments` 提供 `index`、`kind`、`segment`、`previous`。用户先传文件后说明用途时，上一轮引用标为 `previous=True`，索引指向上一条消息；没有 `ctx` 的 Handler 会要求同条重发。`max_bytes`、`formats` 只检查段元数据，声明限制但元数据缺失会拒绝。`expires_at` 为 Unix 秒。下载权限、实际类型、内容检查与存储由业务负责。Router 不自动访问链接。
- **上下文**：`ctx.task_id` 跨轮稳定；`ctx.turn_id` 标识本轮。`history` 最多含本任务最近 20 条记录，`missing`、`summary`、`resume_ref` 来自业务上一次返回。长任务应响应协程取消并检查 `ctx.cancelled.is_set()`。不要把用户状态放在共享 Handler 或 Provider 实例上。
- **结构化数据**：`input_schema` 和 `result_schema` 接受 Pydantic 模型类。业务自行解析后调用 `ctx.validate_input(data)`；返回 `done` 时校验 `RouteResult.data`。`data`、`sources` 只交给调用者，不作为聊天文本发送。
- **会话策略**：`none` 完成后解绑，不能返回 `working`；`sticky` 活跃时直达；`prefer` 每轮一次分类，建议换题须确认。`need_input` 必须有提示和非空 `missing`，优先于所有亲和策略。`done` 后的 `sticky` 或 `prefer` 在追问期内仅作为继续候选。`out_of_scope` 要等本人确认才重选一次，不能先做有副作用的操作。`failed` 不会自动改派。
- **可见性**：`context_scope="task"` 允许必要的摘要和问题参与分类；`"none"` 不写本路由历史、不向模型附加历史摘要，仍保留任务控制信息；`"local"` 不作为自动分类候选，只适用于显式直达等本地路径。不要在 `summary`、`question` 和 `resume_ref` 放密钥。`private_only=True` 限制私聊。首版拒绝 `effect="write"`。

## 2. 自有入口、通知与发送责任

默认 `mention` 使用 `on_message(rule=to_me() & Rule(...))` 接收普通消息，管理命令单独使用 `nonebot_plugin_alconna.on_alconna()`。`command` 只注册管理入口；宿主已有自然消息入口时可用它。`api_only` 不注册任何入口，由宿主独立完成匹配和依赖解析。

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

普通 `dispatch` 默认 `send=False`，宿主处理 `TurnResult.message`。设置 `send=True` 后不要再自行发送。`status` 是业务或控制结果；`delivery` 单独报告 `sent`、`pending`、`held`、`unknown`、`cancelled`，无发送时通常为 `None`。原生 Matcher 的 `finish()`、`got()`、`reject()` 不属于路由 Handler，多轮用 `RouteResult` 表达。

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

`options` 的键只对本轮有效。相同业务可能有“继续”和“新建”两个键，区分 `option.continuation`，不要缓存键。空候选不调用；单候选也允许拒识。分类故障抛出 `ProviderError`，仅在确定是瞬时故障时指定 `retryable=True`。不得在 Provider 中调用业务、发送消息或更新会话。更完整的状态机见[设计第 5 节](design.md#5-任务与多轮状态机)。

## 4. 分类输入与输出

两种内置 Provider 都读取 [共享 Markdown](../src/nonebot_plugin_strategy_router/providers/routing.md)。这份英文 Markdown 说明角色、数据与指令的边界、续问与换题、拒识、歧义和输出约束。用户可以用不同语言提问。模板不插入原始用户文本；每次分类都把用户输入当作独立数据发送，不允许模型选择任意业务 ID 或调用工具。

`RouteInput(state=state, options=options).model_dump_json()` 是统一输入。OpenAI 的 `input` 与 Jev 的 `state` 接收相同 JSON 字符串。例如：

```json
{
  "state": {"text": "Compare with yesterday", "attachments": ["file"], "summary": "Sales", "question": "Which day?"},
  "options": {
    "c1": {"description": "Inspect a report", "when_to_use": "", "when_not_to_use": "", "continuation": true},
    "c2": {"description": "Inspect a report", "when_to_use": "", "when_not_to_use": "", "continuation": false}
  }
}
```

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

新增语言时复制一份语言 JSON，保留字段与格式占位符，翻译内容和确认词，重启宿主。新增文案键时同步修改 `.template.json` 与所有语言文件，在资源目录执行 `python -m tarina.lang schema`，再通过 `tarina.lang.model.write_model(Path.cwd())` 更新 `model.py`，对生成文件执行 Ruff 格式化。不要手写生成类。测试会对比模板、模型、Schema 以及中英文占位符。不要在每条消息处理时调用 `lang.select()`，它会影响同一进程内的其他会话和插件。
