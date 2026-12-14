# 不用模型密钥的业务示例

两个文件配合使用：[route_demo.py](route_demo.py) 是 NoneBot 业务插件，[local_rules.py](local_rules.py) 是一个只在本地匹配关键词的 Provider。它们不需要 OpenAI 或 Jev 账号。不要同时加载仓库首页的最小示例，以免重复注册 `demo.echo`。

## 放入已有项目

1. 按[部署说明](../docs/operations.md)安装插件、注册适配器、配置并迁移数据库。把 `route_demo.py` 放入宿主已加载的插件目录，例如 `plugins/route_demo.py`。把 `local_rules.py` 放在 Python 可导入的位置，例如与宿主启动脚本同级，不要把它作为 NoneBot 插件加载。
2. 在宿主 `.env` 合并以下配置，然后重启。业务侧只需 `require("nonebot_plugin_strategy_router")` 和 `on_route()`。入口和生命周期由 Router 自行注册，无须调用初始化函数，也不要为同一条消息再写一个全局 `on_message()`。

   ```dotenv
   STRATEGY_ROUTER_ENABLED=true
   STRATEGY_ROUTER_ENTRY=mention
   STRATEGY_ROUTER_PROVIDER=local_rules
   ```

3. 通过 UniPerm 为测试用户授权 `router.use` 和 `demo.read`。先在私聊中测试。以下命令假设宿主使用默认前缀 `/`。

## 按顺序试一次

| 发送内容 | 应看到的结果 | 是否调用 Provider |
| --- | --- | --- |
| `echo hello` | 回复原始消息 `echo hello`，包括原有空格 | 是 |
| `report` | 提示 `Please upload a file.`，任务等待补参 | 是 |
| `/demo_echo hello` | 只回复参数 `hello`；上一行的任务仍在等待 | 否 |
| 一条含一个文件段的私聊消息 | 回复 `Files received: 1. Send end to finish.`，保持当前任务 | 否 |
| `end` | 回复 `Report complete.`，结束当前任务 | 否 |

等待文件时可以用 `/route cancel` 取消。若平台将上传文件作为独立通知而非消息段发送，请参考[通知接入](../docs/integration.md)，或在支持 `file` / `document` 消息段的适配器上测试。示例只统计附件数量，不下载文件，也不读取文件内容。

`echo` 演示 `EventMessage()`、`CommandArg()` 和 `finish()`；`report` 只在需要说明任务状态时返回 `RouteResult`。本地 Provider 根据示例的英文描述筛选候选，修改描述时要同步调整 `local_rules.py`。切换到内置模型时，替换 Provider 配置即可，不需要改 Handler。

## 在仓库中验证

安装开发依赖后，执行 `python -m pytest -q tests/test_examples.py`。测试使用真实的 NoneBot 事件分发和本地数据库，模拟机器人发送，不连接聊天平台。
