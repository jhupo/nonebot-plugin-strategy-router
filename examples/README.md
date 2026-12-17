# 离线验证

1. 按[部署说明](../docs/operations.md)安装插件和迁移数据库。将 `examples` 目录加入宿主的 Python 模块搜索路径。
2. 加载 `nonebot_plugin_strategy_router` 和 `route_demo` 两个插件。`local_rules` 是扩展模块，不是 NoneBot 插件。
3. 设置 `STRATEGY_ROUTER_ENABLED=true`、`STRATEGY_ROUTER_EXTENSION=local_rules`，设置 `STRATEGY_ROUTER_BUILTIN_PLUGINS=["message","manage"]` 并重启。用超级管理员执行 `/router group create demo demo.echo demo.report`，在测试会话执行 `/router bind demo`、`/router confirm <token>`。无需 API 密钥。
4. 私聊或明确 @ 机器人，依次发送：

| 输入 | 预期 |
|---|---|
| `echo hello` | 返回原消息，包括 `echo` |
| `report` | 提示上传文件 |
| `/demo_echo hello` | 独立命令返回参数，不把命令填入等待中的任务；前缀以宿主为准 |
| 一个文件消息段 | 返回文件数，不读取内容 |
| `end` | 结束报告任务 |

[业务插件](route_demo.py) 演示原生 `finish` 与可选 `RouteResult`。[本地扩展](local_rules.py) 只按英文首词匹配，不模拟模型对上下文的理解。原生 `got`、`receive` 示例见[接入文档](../docs/integration.md)。
