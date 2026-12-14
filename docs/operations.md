# 部署、迁移与故障处理

## 上线前

1. 在宿主环境安装本插件。需要 Python 3.11–3.14、Git 和异步数据库驱动。依赖 `nonebot-plugin-uniperm` 固定为 `dbd0d9a0a497bdd3077b8da2c8a8d91716ea968b`，加载名为 `uniperm`。本版通过 GitHub Release 分发。安装 wheel 时解析 Git 依赖也可能需要网络，并非离线整合包。
2. 使用已有 NoneBot 项目，注册适配器，把 `nonebot_plugin_strategy_router` 加入插件加载列表。在 `.env` 中合并[配置示例](../.env.example)。先保留 `STRATEGY_ROUTER_ENABLED=false`，核对数据库地址和备份，避免在生产库试迁移。单实例开发可以安装 `sqlite` extra 并设置 `SQLALCHEMY_DATABASE_URL=sqlite+aiosqlite:///router.db`。
3. 在同一宿主和 Python 环境中，通过装有 ORM 命令的 nb-cli 执行：

   ```shell
   nb orm upgrade
   nb orm check
   ```

   这会处理宿主加载的插件迁移，不仅是 Router。先在测试库预演。Router 的初始版本为 `0001_strategy_router`，创建 `router_conversation`、`router_task`、`router_turn`、`router_history`、`router_outbox`。启动时会检查所需表和列能否查询，插件自身不主动建表。不要为了跳过缺表错误关闭生产迁移检查。回滚前停入口、排空在途请求并备份；初始迁移的 downgrade 会删除五张表，不能用作普通版本切换。
4. 业务插件在导入期声明自己的 UniPerm 节点并绑定 Handler。用 `/perm whoami` 获取测试主体，通过有管理权限的账号分别执行 `/perm grant <主体> router.use` 与 `/perm grant <主体> <业务节点>`。不要把全部业务授权给默认主体。`router.manage` 是预留节点，不代替业务权限。跨实例部署需考虑 UniPerm 的授权缓存失效时间。
5. 选定 Provider 后再启用。先在测试账号验证入口冲突、撤权、补参、换题、取消和重启。检查平台对文件是消息段还是独立通知。检查出站文本、费用、拒识率和业务误切换率，再扩大范围。切换 Provider 需重启，先排空待处理请求；不兼容版本的任务不会自动转交其他业务。

## 配置迁移

- **入口变更。** 总开关仍默认关闭；启用后默认 `mention`，接收指向机器人的普通消息和管理命令；业务显式声明的 `cmd` 是独立入口。旧配置如果写死 `command`，升级后不会自动接收普通消息；需要自动选路请改为 `mention`。原来的带前缀业务请求改为直接发正文。换题先发 `/route new`，再单独发新需求。
- 命令名由 `STRATEGY_ROUTER_COMMAND` 设置，默认 `route`，不包含前缀。旧部署设为 `ai` 即可沿用原名；宿主的 `COMMAND_START` 继续生效。`mention` 会跳过命令前缀和 NoneBot 已识别的命令。空前缀无法区分所有未注册的裸词与自然语言，存在歧义时使用 `command` 或 `api_only`。
- 移除 `STRATEGY_ROUTER_LOCALE`。语言包由 Tarina 统一管理，支持 `zh-CN`、`en-US`。宿主启用 Alconna 内置 `lang` 插件后，可用 `/lang list nonebot_plugin_strategy_router` 和 `/lang switch en-US`。它切换的是进程语言，不是用户级偏好；是否开放切换由宿主决定。Router 不额外注册语言命令。业务回复由业务自行本地化。
- 旧开关 `STRATEGY_ROUTER_PERSIST_ONEBOT` 已移除，使用过的部署请显式迁移为 `STRATEGY_ROUTER_PERSIST_EVENTS`。默认关闭，普通分发不需要安装 OneBot。`events/persistence.py` 复用当前 Bot 已加载的事件模型，不需为普通消息逐平台实现编解码器。不再为缺少适配器或事件模型标识的历史快照猜测协议。升级前请先处理待确认和待投递记录，无法还原的输入需要重发。

### 网关和代理

**升级时需要迁移旧字段。** 本版只读取下面的统一模型配置，不再从全局或厂商专用变量自动拼接凭据。每个进程只启用一个 Provider。切换服务时一起替换或删除旧模型、地址与密钥，确认服务地址可信后重启。不要把两个供应商的凭据混在同一组中。

| 旧变量 | 新变量 |
| --- | --- |
| `STRATEGY_ROUTER_OPENAI_MODEL`、`STRATEGY_ROUTER_JEV_MODEL`、`LLM_MODEL` | `STRATEGY_ROUTER_MODEL` |
| `STRATEGY_ROUTER_OPENAI_BASE_URL`、`LLM_BASE_URL` | `STRATEGY_ROUTER_BASEURL` |
| `OPENAI_API_KEY`、`TYPESAFE_API_KEY`、`LLM_API_KEY` | `STRATEGY_ROUTER_KEY` |
| `STRATEGY_ROUTER_OPENAI_TRUST_ENV` | `STRATEGY_ROUTER_TRUST_ENV`，两种内置 Provider 共用，默认关闭 |

- `STRATEGY_ROUTER_PROVIDER` 接受 `openai`、`jev` 和原来的 `~openai`、`~jev`，第三方继续用 `模块[:类]`。不指定 API 根地址时，分别使用 `https://api.openai.com/v1` 或 `https://api.typesafe.ai/v1`。根地址只允许 HTTPS 或本机回环 HTTP，拒绝认证字段、查询参数和片段。路径结尾可带 `/`，由 Provider 追加 `/responses` 或 `/systemone`。
- `STRATEGY_ROUTER_REASONING_EFFORT` 只映射到 OpenAI 请求里的 `reasoning.effort`。未配置时连同 `reasoning` 一起省略；Jev 不转发此字段。若网关不支持，删除该行，不要设为空字符串。代理和证书选项仅在信任宿主环境时开启。
- 升级前排空在途请求。恢复校验对 Provider 路径、地址、模型和有效的 OpenAI 思考等级取摘要，不包含密钥。指纹不一致的轮次和待确认原件需用户重发。第三方 Provider 的内部地址变更时也应先排空请求；切换后端前核对现有任务摘要的外发授权。

## 调度与边界

| 项目 | 默认规则 |
| --- | --- |
| 会话 | 租户、适配器、平台范围、机器人、事件类型、父场景、场景、线程、用户共同隔离。每个会话按成功入队顺序执行，不保证网络到达顺序。 |
| 去重 | 优先使用可信事件 ID，否则消息使用三秒时间桶的弱去重，可能误合并或漏判；通知没有稳定 ID 不执行。 |
| 容量 | 每会话 1 执行 + 3 等待。每进程总执行 16、选路在途 8、额外排队 128；超限返回 `busy`。多进程不会自动共享这些信号量。 |
| 时限 | 排队 30 秒，整轮执行 60 秒，Provider 预算 8 秒且含最多一次瞬时重试，租约 30 秒，按期续租。CPU 阻塞操作必须由业务自行隔离。 |
| 取消 | `/route cancel` 不排业务队列。事务递增代次，使旧队列、未发回复和迟到写回失效。不能保证撤回正在发送的消息、已发生的调用和费用。 |
| 多实例 | 必须共享数据库、租户、版本与路由配置。建议同一会话固定到同一实例，尤其是未开启原生事件暂存时。SQLite 只用于单实例开发。多机部署前要在目标数据库实测并发、故障切换与时钟偏差。 |

## 排查日志

使用宿主 NoneBot 的 `logger` 和日志级别，无需配置单独的日志文件。过滤 `strategy-router`，通过 `turn` 短号关联同一轮的记录。若只看到平台事件日志，请确认插件已启用，宿主日志级别允许 `INFO`，且消息已通过寻址与命令入口筛选。

| 级别 | 典型记录 |
| --- | --- |
| `INFO` | 启动时的入口、Provider 类名和路由数；`decision`、`handler`、`delivery`、`turn`、`control` 和独立 `command` 的结果。粘性直达不产生 `decision`。 |
| `WARNING` | 拒绝、超时、重试、待发或投递结果未知。 |
| `ERROR` | 选路异常、业务异常类型、存储或恢复失败。 |

示例：`strategy-router phase=handler result=done turn=12ab34cd56ef route=demo.lookup duration_ms=16`。插件自己的运行日志不写消息正文、用户标识、模型输入输出、密钥或异常原文。NoneBot、适配器、UniPerm 和业务插件的日志需分别检查。

## 数据、恢复与投递

**关闭 `PERSIST_EVENTS` 不等于无存储。** 会话键为摘要，任务、待补字段、业务摘要、恢复引用、历史文本、待发文本等仍在宿主数据库。默认历史每条输入和文本回复各最多 4096 字符，业务最多读取最近 20 条。分类只提供工作文本、段类型、允许的摘要和问题及候选描述；用户主动写在文本中的隐私信息不会自动识别或抹除。禁止外发时使用本地 Provider 或只走本地直达入口。日志还要单独检查宿主和适配器的配置。

`STRATEGY_ROUTER_PERSIST_EVENTS=true` 会为有稳定 ID、`send=True` 且能无损往返的消息暂存原生事件（上限 128 KiB）。仅在当前 Bot 对应适配器包内查找已加载的 `Event` 子类，复核机器人、适配器、事件类型及序列化数据，不按快照动态导入模块。已验证 OneBot V11 和 V12 的示例事件，不代表全部平台和消息段。事件可能含用户信息、原文、文件链接和临时凭据。插件不提供数据库加密；开启前由部署方限制访问、加密存储和备份。通知、未知适配器、无法无损编码的段及超限载荷不会降级成纯文本重放。

维护任务约每 30 秒扫描一次。默认保留 7 天：轮次、历史和待发记录按创建时间，任务按最近更新时间。过期任务不再恢复；待确认有效期为 300 秒与绑定期中的较小值。原文缓存仅在本进程可用，跨进程恢复依赖可用的原生事件快照及对应 Bot。`/route forget` 二次确认后清除该会话任务、历史、待发记录和旧载荷；去重键等最小元数据按保留策略处理。不会删除平台消息、数据库备份或供应商数据。

| 状态 | 处理 |
| --- | --- |
| `queued` | 仍在等待的队列由原请求协程推进。超出排队时限的遗留记录过期，不在重启后无限等待或补执行。 |
| `running` | 租约已过期、未进入业务、Provider 未变且能还原原生事件时才会重新核权并争抢租约。否则过期或暂等机器人重连。 |
| `executing` → `review` | 执行结果未知，不重做 Handler。先核对业务记录；`/route status` 会提示。 |
| `pending` | 可恢复的目标和文本只补发回复，不重跑分类或业务。每轮只尝试每个会话最早的可发送项。身份不符、撤权或路由已移除时标为 `undeliverable` 并清除目标和正文。无法还原的目标可等待重连至回复创建后 `TURN_TIMEOUT_SECONDS + LEASE_SECONDS`（默认 90 秒），之后同样清除。原生富消息不持久化为可重发文本。 |
| `sending` → `unknown` | 发送超时或回执丢失，清除目标和正文，不能断言未发送。阻止该会话后续有序回复越过该条；`/route status` 和取消等独立控制回复仍可返回。 |
| `sent`、`cancelled` | 不重复投递。平台没有可靠幂等保证时，不能承诺端到端恰好一次。 |

### 处理未知回执

1. 根据 `/route status` 显示的短号，在该宿主的 `router_outbox` 中核对唯一完整 `turn_id`、作用域、序号和时间。只允许可信运维人员进行；不要向用户暴露数据库或将下列操作绑定到普通消息。
2. 对照平台记录及发送日志。不能确定是否送达时保持 `unknown`。**不要重放原始事件或修改去重键**。
3. 确认后，在已经启动的受控宿主维护环境中调用内部方法：

   ```python
   from nonebot_plugin_strategy_router import lifecycle

   from nonebot_plugin_strategy_router.storage import outbox

   # Use False only if delivery failed and the operator abandons this reply.
   changed = await outbox.reconcile(lifecycle.runtime.store, full_turn_id, delivered=True)
   ```

   只允许从 `unknown` 转换一次，不会重新执行或重发。核对后对应的确认提示失效，需用户重新发起。运维方需记录核对依据。后续可恢复文字由维护任务继续处理；不可恢复的结果请回业务系统核对。

## 验证与排查

- 无响应：确认插件启用、Provider 路径可导入、业务已加载、当前入口接受该消息、主体具备两个权限、没有更高优先级 Matcher 阻断。默认 `mention` 下直接回复确认词；`command` 下用 `/route forget yes` 或 `/route forget no` 确认或拒绝清理。
- `provider_error`：检查所选模型、凭据和出站网络。默认不读取环境代理，不跟随重定向；不会自动把内容送到另一家服务。
- `unavailable` 或 `review`：先查数据库、迁移、路由版本和业务侧记录，不要对未知执行结果直接重试。`denied` 时核对主体、场景和 `private_only`。
- 本地执行 `python -m pytest -q`。测试覆盖真实 NoneBot 生命周期、命令入口、UniPerm、临时 SQLite 迁移和 OneBot V11 事件，另有 V12 快照测试；平台发送及厂商接口为模拟。CI 不需要真实密钥，亦不替代真实服务商、真实平台或生产数据库的联调。
