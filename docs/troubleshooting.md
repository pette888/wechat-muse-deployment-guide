# 运行维护、排错与清理

[返回部署指南](../README.md) · [时延分析](architecture.md)

## 故障恢复

需要一个运行在目标主机以外的检查任务。如果每两小时探活一次，故障可能接近两小时才被发现。建议按下列顺序配置，调度器和主机控制台的权限由部署者单独管理。

1. 查询主机状态。若已停止，先从服务商控制台启动，等 SSH 可用并核验主机指纹。机器停止时无法靠本机 tmux 自救。
2. 核验 tmux、对应进程、心跳、两端在线状态及积压。主机活着但桥已退出时只拉起一次。进程仍在且连接异常时先报警，避免启动第二个实例。
3. 按[手动指南](manual.md#switch)第 6.2 节启动，再按 6.3 节复查。失败时停止重试并从其他渠道通知。不要自动重新扫码或改动凭据。

本次已配置外部探活，尚未完成整机停机恢复和连续 24 小时的实测验收。免费沙盒的具体休眠与归档规则应查当前服务商说明，不能把持续轮询当作不停机承诺。

## 测试与常见问题

以下命令只适用于已装开发依赖的手动测试环境。统一入口仅安装运行依赖，无需在部署时复跑。无需绑定微信或加载个人凭据。

~~~bash
(
  cd "$HOME/wechat-bridge/repo" || exit 1
  PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 ../.venv/bin/python -I -B -m pytest \
    -p pytest_asyncio.plugin -p no:cacheprovider -q --tb=short \
    tests/test_muse_client.py::test_gadget_unreachable_wakes_once_and_logs_structured_fields \
    tests/test_muse_web.py::test_web_media_fallback_binds_primary_vm_reuses_session_and_starts_backend
)
~~~

- Gadget 模拟唤醒报 `wake task did not finish`。现网普通聊天正常，未证实真实断线唤醒是否受影响。
- Web 媒体回退测试的 `stop_event` 为 None。本流程仅用 Gadget，没有启用 Cookie 回退。
- 两项失败已向上游反馈。若在新环境中测试结果不同，先比较提交、Python 和依赖版本，保留原始断言。

| 现象 | 先检查 |
|---|---|
| 手机搜不到配对设备 | WinUSB 是否实际生效、VID/PID、蓝牙权限、脚本是否已按回车开始广播。多台设备不要用序号盲选 |
| HTTPS 能通，订阅仍失败 | 认证、会话 UUID、代理是否允许 WSS、系统时间、是否有撤销标记。不要公开完整报错或令牌 |
| 只能收不能回，或微信端没有新消息 | 核对扫码账号、唯一主人、其他轮询进程、队列和登录状态。不要为排障放开白名单 |
| 能回复但不能主动推送 | 先在微信与机器人交互，再检查任务最终投递目标、专用会话是否产生新助手消息、微信发送上下文是否仍有效 |
| 摘录接口返回 `REVIEW_UNAVAILABLE` | 核对 Alpha 推送、审阅心跳、Muse 连接和授权。首次读取仅在可核验的重连期间等待，默认上限 25 秒。仍失败就保留原游标，等下一轮补查，不能按零条新消息结案 |
| 已受理但无法核实本人收到 | 先核对原收件会话中是否有对应的入站消息。Alpha 0.5.0 有时把 ClawBot 维护通知显示为应用消息卡片。核对原会话、发件人、时间、接收方向和完整正文，卡片前可能有一次固定的“[应用消息] ”前缀。排除引用、转发、撤回和重复编号。无法确定时先保留记录，不盲目重发 |
| 刚重启就找不到桥 | 重新登录原 Linux 用户，检查持久盘及解释器绝对路径，按[手动指南](manual.md#switch)第 6 节恢复。不要仅检查服务器通电 |

## 哪些文件可以清理

**按角色判断目录，不能凭文件夹名字里有 test 就整删。** 本表中的路径均为本文示例。

| 文件或目录 | 建议 |
|---|---|
| `~/wechat-bridge/.venv`、私有启动脚本、配置、主人文件 | 持续使用。缺失时下次重启可能无法恢复 |
| `~/wechat-state/muse` 和 `wechat` | 保留。包括身份、微信登录、上下文和去重记录。凭据只保留必要受控副本，不能加入项目仓库 |
| 队列、处理中批次、媒体缓存、日志 | 先查队列和引用。只考虑已过保留期且不再使用的媒体和已轮转日志，保留故障窗口 |
| `repo/build`、`repo/.pytest_cache`、已经结束的测试临时目录 | 常见候选。先确认没有安装、构建和测试在运行。不要删除测试源码 |
| pip 下载缓存 | 可再下载，可能与同一用户的其他项目共用。离线恢复依赖本地缓存时保留 |
| 旧桥的实验心跳、空转日志、临时调试脚本 | 确认未被探活、任务或回滚流程引用后列入候选。保留可恢复的旧配置、必要状态和去重记录 |
| Windows 原驱动备份和 SSH 主机指纹记录 | 保留。完成恢复后，另行审核临时驱动工具、重复安装包和失效二维码 |

只读盘点示例。输出是占用量，不能直接当成可释放量。

~~~bash
du -sh "$HOME/wechat-bridge/.venv" "$HOME/wechat-bridge/repo" \
  "$HOME/wechat-state" "$HOME/.cache/pip" 2>/dev/null
du -sh "$HOME/wechat-bridge/repo/build" "$HOME/wechat-bridge/repo/.pytest_cache" \
  "$HOME/wechat-state"/{logs,tmp,queue,media,files} 2>/dev/null
~~~

公开分享只需本文。不要附运行目录、私钥、真实主机指纹、会话标识、登录二维码、原始日志、聊天截图或云服务备份。可列出平台大类、版本、复现命令、脱敏错误和计时口径。

## 提交反馈

请先说明异常出现在哪一步、使用的桥版本、系统大版本和错误类型。复现步骤只用合成数据，不附含登录信息的终端录屏或 SSH 信息。教程和示例脚本的问题可在本仓库提 Issue。桥接程序自身的问题请在[上游 Issues](https://github.com/cdle/wechat-muse-bridge/issues)检索后再提交。
