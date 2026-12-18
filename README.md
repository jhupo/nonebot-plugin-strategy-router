# nonebot-plugin-strategy-router

把发给机器人的自然语言和附件交给有权限的业务 Matcher。模型只在本轮候选中选一个动作，不生成业务回复，也不执行工具。支持 OpenAI Responses、Jev 和本地扩展。

**v0.4.2** · [接入与多轮交互](docs/integration.md) · [部署与升级](docs/operations.md) · [离线示例](examples/README.md) · [架构与流程图](docs/design-v0.3.md)

## 在现有 NoneBot2 项目中使用

在本仓库根目录安装到宿主环境。需要 Python 3.11–3.14。使用 Jev 或本地扩展时不需要 `openai` extra；已有其他异步数据库驱动时可省略 `sqlite`。

```shell
python -m pip install -e ".[sqlite,openai]"
```

1. 把 `nonebot_plugin_strategy_router` 加入宿主插件列表。默认禁用，先配置数据库并在宿主目录执行 `nb orm upgrade`、`nb orm check`。
2. 加载业务插件，通过 `permission=` 声明业务权限，UniPerm 可选。先用[离线扩展](examples/README.md)验证入口，不需要模型凭据。
3. 选择一个扩展并重启。下例为宿主 `.env`，请替换模型名并从部署环境注入 `STRATEGY_ROUTER_KEY`，不要提交凭据。

```dotenv
STRATEGY_ROUTER_ENABLED=true
STRATEGY_ROUTER_EXTENSION=@openai
STRATEGY_ROUTER_MODEL=your-model-name
STRATEGY_ROUTER_BUILTIN_PLUGINS=["message","manage"]
```

改用 `@jev` 时安装 `.[sqlite,jev]`（官方 `typesafe-sdk`），更换密钥，并清除上一家服务的地址、模型和思考等级。两者共用 `MODEL`、`BASEURL`、`KEY`，`REASONING_EFFORT` 仅用于支持它的 OpenAI 模型。详见 [.env.example](.env.example)。

## 群聊全量识别

默认仅处理指向机器人的群消息。使用 `/router bind team --trigger all` 并确认后，自动组会识别普通群消息，未命中或有歧义时不回复、不创建追问、不阻断其他 Matcher。**静默不代表不调用模型**。直达组不调用模型，需用业务 `rule` 限定接收范围。详见[群聊响应策略](docs/integration.md#群聊响应策略)。

## 图片选路

默认不向选路模型发送图片。需要让 OpenAI 或 Jev 根据单图、多图或图文选择业务时，在宿主 `.env` 设置 `STRATEGY_ROUTER_ENABLE_IMAGES=true`，选择支持图片的模型，业务声明 `accepts={"text", "image"}`。重启后生效。图片用于选路，不替业务生成回答。详见[图片输入与外发范围](docs/integration.md#图片输入与外发范围)。

## 定义业务

```python
from typing import Annotated

from nonebot import require
from nonebot.adapters import Message
from nonebot.params import EventMessage

require("nonebot_plugin_strategy_router")
from nonebot_plugin_strategy_router import on_route

echo = on_route("demo.echo", "Echo the original message", shareable=True)


@echo.handle()
async def reply(message: Annotated[Message, EventMessage()]):
    await echo.finish(message)
```

## 在目标群开放业务

默认不开放任何路由。启用上面的 `manage` 后，由宿主 `SUPERUSER` 在目标群执行（前缀跟随 `COMMAND_START`）：

```text
/router group create demo demo.echo --mode direct
/router bind demo --conversation shared --trigger mention
/router confirm <token>
/router show
```

把 `<token>` 替换成上一步返回的确认码，120 秒内由同一管理员在同一场景确认。`direct` 仅允许一个业务，不调用路由模型。未完成任务可以续接，完成后的下一条消息重新检查 `rule` 并新建任务；默认 `auto` 支持多业务和拒识。路由扩展仍在启动时初始化，纯离线运行可用示例 `local_rules`。`shared` 允许跨成员续接，仅适合明确声明 `shareable=True` 的业务。要隔离个人任务，省略 `--conversation shared`。详见[绑定和共享](docs/integration.md#绑定和共享)。

默认入口只接收指向机器人的消息，命令让行。用户直接说需求，无需 `/route`。业务不需要再注册 `on_message()`，也不要求返回 `RouteResult`。建议只开放只读业务，不把模型选择当成执行高风险操作的授权。

**部署限制：**原生 `got()`、`receive()` 和 `pause()` 的续接现场只在当前进程内有效。数据库保存任务，不保存 Python 执行现场。重启后不能从断点继续时需要重新发起。真实模型的选路准确率需在目标环境单独评估。
