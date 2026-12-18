# 部署、迁移与故障处理

## 迁移到 0.3 的业务接口

- 路由只通过 `on_route()` 注册，不再使用 `declare()`。删除 `max_bytes`、`formats`、`effect`、`requires`、`input_schema`、`result_schema` 参数及 `ctx.validate_input()` 调用。将文件、输入输出和依赖检查放在业务插件内，涉及副作用时由业务自行授权。
- 把 `RouteResult(display_text=...)` 改为 `RouteResult(message=...)`，宿主把 `TurnResult` 改为 `DispatchResult`。不再通过路由结果传递 `data` 或 `sources`，业务自行保存或发送。没有旧接口别名。
- 直达业务若希望下一轮继续当前任务，使用原生等待或显式返回 `working`、`need_input`。正常完成后下一轮新建任务。

## 上线前

1. 在宿主环境安装插件、异步数据库驱动及所选扩展依赖。Python 3.11–3.14，OpenAI 使用 `openai` extra，Jev 使用 `jev` extra，本地扩展不需要厂商 SDK。
2. 使用已有 NoneBot 项目，注册适配器，把 `nonebot_plugin_strategy_router` 加入插件加载列表。在 `.env` 中合并[配置示例](../.env.example)。先保留 `STRATEGY_ROUTER_ENABLED=false`，核对数据库地址和备份，避免在生产库试迁移。单实例开发可以安装 `sqlite` extra 并设置 `SQLALCHEMY_DATABASE_URL=sqlite+aiosqlite:///router.db`。
3. 在同一宿主和 Python 环境中，通过装有 ORM 命令的 nb-cli 执行：

   ```shell
   nb orm upgrade
   nb orm check
   ```

   这会处理宿主加载的插件迁移，不仅是 Router。先在测试库预演。Router 的初始版本为 `0001_strategy_router`，创建 `router_conversation`、`router_task`、`router_turn`、`router_history`、`router_outbox`。启动时会检查所需表和列能否查询，插件自身不主动建表。不要为了跳过缺表错误关闭生产迁移检查。回滚前停入口、排空在途请求并备份；初始迁移的 downgrade 会删除五张表，不能用作普通版本切换。
4. 迁移 `0002_route_bindings` 增加 `router_group`、`router_binding` 和 `router_turn` 的 `actor`、`policy` 两列。使用 `permission=` 声明业务权限；不再要求 UniPerm。先在测试环境按[绑定步骤](integration.md#绑定和共享)显式开放场景，未绑定默认关闭。
5. 选定扩展后再启用。先在测试账号验证入口冲突、撤权、补参、换题、取消和重启。检查平台对文件是消息段还是独立通知。检查出站文本、费用、拒识率和业务误切换率，再扩大范围。切换扩展需重启，先排空待处理请求；不兼容版本的任务不会自动转交其他业务。

## 从 0.2 升级到 0.3

1. 停入口，排空队列并核对 `unknown` 和 `review`，备份数据库及配置。不要让两个版本的进程共用同一组活跃任务。先在副本验证迁移；原记录保留，不自动转换为共享任务或回填新会话键。先结束或取消旧任务，升级后重新发起，不批量改写业务版本。
2. 使用 [新配置](../.env.example) 替换旧扩展和入口配置。设置 `STRATEGY_ROUTER_EXTENSION`，OpenAI 另装 `openai` extra。切换服务时一起更换凭据、模型和 API 根地址，清除不支持的思考等级。非本机地址必须使用 HTTPS；默认不使用环境代理。
3. 将命令与 `on_route` 分开，移除旧命令参数；将业务版本改为 `version`。自定义扩展改为 `Extension.select(request)`，不提供旧名兼容。验证普通消息、权限、原生交互、取消和附件后再恢复流量。

## 调度与排障

默认同会话串行，跨会话最多并发 16，扩展并发 8。进程受理上限为并发数的 9 倍（默认 144，含执行中），每会话另可等待 3 条，排队、单轮和扩展超时分别为 30、60、8 秒。Jev 两阶段共享扩展时间和一次重试。取消会阻止旧轮次继续提交，无法回滚已发生的外部副作用。多实例部署要保证同会话落到同一进程，数据库租约不能转移 Matcher 现场。

排查时区分 `no_match`（没有适用业务）与 `extension_error`（扩展异常、超时或返回格式错误）。先核对模型和 API 地址，再检查权限和候选。不要在日志中记录凭据、事件正文或附件链接。

## 全量群聊与图文评测

启用 `--trigger all` 前请确认群成员知情。普通消息即使最终静默也可能产生模型费用；开启图片选路后，本轮图片也可能外发。先限制路由组、业务权限与规则，再检查请求量、排队时间和错误率。Jev 的意图和关联阶段可能分别提交一次图片。

在源码检出目录中，配置 `ROUTER_EVAL_PROVIDER`（`openai` 或 `jev`）、`ROUTER_EVAL_KEY` 和对应模型的 `ROUTER_EVAL_MODEL`，按需配置 `ROUTER_EVAL_BASEURL`。设置 `ROUTER_EVAL_IMAGES=1` 后执行 `python -m pytest -q -s tests/evaluate.py`，将额外使用合成的数据库报错、Python 报错和菜单截图，交换候选顺序进行有费用的真实请求。按 `correct`、`expected`、`order_changes` 评估结果；用例通过只表示请求无扩展错误，不是准确率保证。常规测试不调用外部模型。

## 结构化日志

插件复用 NoneBot 的 Loguru，不安装额外的日志处理器。控制台显示 `key=value`，采集端直接读取 `record["extra"]`，按 `component="strategy-router"` 过滤。每次调度的 `trace_id` 独立，跨并发任务传递；使用 `turn_id` 关联持久化轮次及后台补投，不使用平台原始消息 ID。每条记录包含 `phase` 和 `result`。

| 阶段 | 如何排查 |
| --- | --- |
| `received` | `event_type`、`adapter`、`session_type`。未解析会话时为 `unknown`。 |
| `binding` | `groups` 为基础路由组，`trigger`、`mode`、`conversation` 为生效策略。最终候选还受成员范围及权限限制。 |
| `admission` | `allowed` 表示已入队或受理取消；拒绝和忽略看 `reason`，例如 `not_addressed`、`no_routes`、`duplicate`。排队后也可能因等待其他成员而让行。 |
| `permission` | 按 `route` 记录首次业务权限结果及后续变化。重复复核照常执行，不重复输出相同结果。 |
| `candidates` | `routes` 为去重后的候选路由，`count` 为候选动作数，同一业务可能有多个动作。DEBUG 下 `eligibility` 汇总仅限本地、输入不兼容和权限拒绝的数量。 |
| `decision` | `route`、`source`、`model`、`duration_ms`。扩展选路含取图及重试；本地决策不调用模型，`model` 为 `null`。 |
| `handler` | 按 `route`、实际 `action`、`task_id` 和 `turn_id` 查看执行结果和 `duration_ms`，包括超时、取消或失败。 |
| `delivery` | `sent` 为已发送，`delegated` 表示交给宿主发送，`unknown` 表示结果不确定，不应盲目重发。后台补投按 `turn_id` 查找。 |
| `turn` | 每次 `Router.dispatch()` 的最终状态、`reason`、`accepted`、`route`、`task_id`、`delivery` 和包含排队的总耗时 `duration_ms`。 |
| `lifecycle` / `configuration` | 启停耗时、扩展、路由数量、并发上限、图片开关，以及已保存的路由组和绑定变更。 |
| `input` / `images` | DEBUG 查看是否含文本、附件数量、取图数量、字节数和耗时。 |
| `queue` / `scheduler` / `lease` | DEBUG 查看本地队列深度及 `wait_ms`。超时看 `step` 区分排队与执行，`lost` 表示租约复核失败。 |
| `request` | DEBUG 查看 `responses`、`intent`、`association` 的请求耗时及次数。重试看 `status_code`、`delay_ms`；请求完成不代表决策有效。 |
| `storage` / `task` / `prompt` | DEBUG 查看事务提交耗时；提交后记录任务状态变化、等待输入或清除提示。 |
| `recovery` | 按 `turn_id` 查重放、补投放弃原因和异常；`review` 表示业务可能已执行，需人工核对。 |

排查慢请求时可临时设置 NoneBot 的 `LOG_LEVEL=DEBUG`，注意宿主与其他插件也可能输出敏感信息。先查 `turn`，再按 `trace_id` 比较等待、决策、执行、提交和投递耗时；嵌套阶段不能直接相加。只有明确未送达才重试，`attempts` 统计本次投递调用的发送次数。

`decision=no_match` 是模型结论；同一 `trace_id` 下 `phase=turn result=ignored reason=ambient_no_match` 是路由器的响应策略。`ambient_ambiguous` 表示歧义，`ambient_switch` 表示保护未完成任务，`extension_error` 表示扩展失败而非未命中。

按实际路径记录，不补写未执行的阶段。命令在自动入口直接让行，只记录接收和忽略；直达不会生成模型候选。路由与组名会进入日志，请勿用个人信息或凭据命名。插件的阶段日志不记录正文、附件内容、回复、原始用户 ID、密钥或异常原文；宿主、适配器和业务插件的日志需单独配置。

## 数据、恢复与投递

**图片外发与事件持久化是独立开关。** `STRATEGY_ROUTER_ENABLE_IMAGES=true` 允许选路扩展接收本轮图片原始字节，可能包含敏感内容和元数据。启用前核对[图片外发范围](integration.md#图片输入与外发范围)，并在适配器侧限制媒体来源和下载大小。

**关闭 `PERSIST_EVENTS` 不等于无存储。** 会话键为摘要，任务、待补字段、业务摘要、恢复引用、历史文本、待发文本等仍在宿主数据库。默认历史每条输入和文本回复各最多 4096 字符，业务最多读取最近 20 条。共享任务不发送历史、摘要和问题。其他任务分类默认提供工作文本、段类型、状态、允许的摘要和问题及候选描述；启用 `HISTORY_TURNS` 后还会提供当前任务的有限文本历史；用户主动写在文本中的隐私信息不会自动识别或抹除。禁止外发时使用本地扩展或只走本地直达入口。日志还要单独检查宿主和适配器的配置。

`STRATEGY_ROUTER_PERSIST_EVENTS=true` 会为有稳定 ID、`send=True` 且能无损往返的消息暂存原生事件（上限 128 KiB）。仅在当前 Bot 对应适配器包内查找已加载的 `Event` 子类，复核机器人、适配器、事件类型及序列化数据，不按快照动态导入模块。已验证 OneBot V11 和 V12 的示例事件，不代表全部平台和消息段。事件可能含用户信息、原文、文件链接和临时凭据。插件不提供数据库加密；开启前由部署方限制访问、加密存储和备份。通知、未知适配器、无法无损编码的段及超限载荷不会降级成纯文本重放。

维护任务约每 30 秒扫描一次。默认保留 7 天：轮次、历史和待发记录按创建时间，任务按最近更新时间。过期任务不再恢复；业务确认有效期为 300 秒，管理确认有效期为 120 秒。原文缓存仅在本进程可用，跨进程恢复依赖可用的原生事件快照及对应 Bot。“清除会话历史” 二次确认后清除该会话任务、历史、待发记录和旧载荷；去重键等最小元数据按保留策略处理。不会删除平台消息、数据库备份或供应商数据。

| 状态 | 处理 |
| --- | --- |
| `queued` | 仍在等待的队列由原请求协程推进。超出排队时限的遗留记录过期，不在重启后无限等待或补执行。 |
| `running` | 租约已过期、未进入业务、扩展未变且能还原原生事件时才会重新核权并争抢租约。否则过期或暂等机器人重连。 |
| `executing` → `review` | 执行结果未知，不重做 Handler。先核对业务记录。 |
| `pending` | 可恢复的目标和文本只补发回复，不重跑分类或业务。每轮只尝试每个会话最早的可发送项。身份不符、撤权或路由已移除时标为 `undeliverable` 并清除目标和正文。无法还原的目标可等待重连至回复创建后 `TURN_TIMEOUT_SECONDS + 内部租约 30 秒`（默认 90 秒），之后同样清除。原生富消息不持久化为可重发文本。 |
| `sending` → `unknown` | 发送超时或回执丢失，清除目标和正文，不能断言未发送。阻止该会话后续有序回复越过该条；查询任务和取消等独立控制回复仍可返回。 |
| `sent`、`cancelled` | 不重复投递。平台没有可靠幂等保证时，不能承诺端到端恰好一次。 |

### 处理未知回执

1. 根据轮次 ID 或时间范围，在该宿主的 `router_outbox` 中核对唯一完整 `turn_id`、作用域、序号和时间。只允许可信运维人员进行；不要向用户暴露数据库或将下列操作绑定到普通消息。
2. 对照平台记录及发送日志。不能确定是否送达时保持 `unknown`。**不要重放原始事件或修改去重键**。
3. 确认后，在已经启动的受控宿主维护环境中调用内部方法：

   ```python
   from nonebot_plugin_strategy_router import lifecycle

   from nonebot_plugin_strategy_router.storage import outbox

   # Use False only if delivery failed and the operator abandons this reply.
   changed = await outbox.reconcile(lifecycle.runtime.store, full_turn_id, delivered=True)
   ```

   只允许从 `unknown` 转换一次，不会重新执行或重发。核对后对应的确认提示失效，需用户重新发起。运维方需记录核对依据。后续可恢复文字由维护任务继续处理；不可恢复的结果请回业务系统核对。
