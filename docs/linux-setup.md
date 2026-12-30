# Linux 收发桥准备与续跑

配合[手动指南](manual.md)使用。服务器使用同一个专用 Linux 用户，主目录需要持久保存，支持文件锁和硬链接。按 Ubuntu 24.04、Python 3.12 环境设计。开始前先核对 SSH 主机指纹。请将同一版本的 `linux_setup.py`、`first_chat.py`、`bridge_ctl.py`、`reply_recovery.py` 和 `status.py` 放在同一目录。下文命令从指南根目录执行。

## 可以交给 AI 的步骤

先检查。默认不创建文件、不安装、不发送消息，也不探测个人 Muse 服务。

```bash
python3 -I -B -X utf8 scripts/linux_setup.py --json
```

得到本人部署授权后再执行下面这条命令。每次补齐缺少的条件后，都用同一命令继续。仅在得到授权后安装系统包或向服务器传配对文件。

```bash
python3 -I -B -X utf8 scripts/linux_setup.py --apply --json
```

| stage | 退出码 | 下一步 |
|---|---:|---|
| `dependencies` | 2 | 根据 `missing` 参照手动指南 4.1 安装缺少的系统包，脚本不自行提权 |
| `install` | 2 | 经授权加 `--apply` 安装或续装固定版本 |
| `transfer` | 2 | 仅在本阶段按 4.2 从 Windows 使用 `transfer.py` 独占创建远端状态。确认 3/3 校验通过后再执行上面的继续命令 |
| `bind` | 2 | 先执行一次 `--apply --json`。若提示 `private_terminal` 或 `confirm_existing`，请本人在私人终端按下一节操作 |
| `start` | 2 | 已有绑定，执行带 `--apply` 的命令。旧部署第一次续跑可能需要本人确认 |
| `healthy` | 0 | 检查通过。按第 7 节验证微信双向消息和主动提醒实际送达 |
| `blocked` | 1 | 保留原处数据，按下文核查 `reason`，不要循环重试 |

机器输出为一行 JSON，仅包含 `ok`、`stage`、`reason` 和适用时的 `missing` 或 `counters`。AI 只接收这行结果。安装和订阅探测的子进程输出不转发。不要将标识、令牌、二维码、日志或凭据传给 AI。

## 本人在私人 SSH 终端绑定

确认在目标 Linux 用户下，旧轮询已暂停且没有待发或发送中的消息。脚本只能检查当前主机、同一用户下已知的进程和默认 tmux。另一台主机、容器或其他用户的旧轮询需要单独确认。

```bash
python3 -I -B -X utf8 scripts/linux_setup.py --apply --interactive
```

此命令只能由本人在未录屏、未重定向、没有 AI 读取终端内容的交互式 SSH 窗口中运行。不与 `--json` 同用。已有配置会复用。首次无配置且无微信绑定时，在隐藏输入框二选一。

- 已有本人专用旁聊时输入对应 UUID。此路径不会发送初始化语。勿使用分析旁聊、技术协作旁聊或其他人的会话。
- 尚无专用旁聊时输入大写 `NEW`。核对所有旧桥均已停止且无待发，再阅读终端中的固定初始化语。只有同意后才输入大写 `SEND`。助手不能代填。此步骤只向全新 Muse 旁聊发送一次下列文字，此时还没有登录微信。

> 专用旁聊初始化。请只回复“已就绪”，不要调用工具、创建任务或向其他会话发送消息。

新建流程核对配对实例、设备工具关闭状态和固定 SDK，生成随机 UUID4。只有确认该编号尚不存在才提交一次。要求服务成功应答、回执含匹配的旁聊编号与有效消息编号、明确为旁聊，随后复查同一旁聊存在。通过后把编号留在私有的 `bridge.env`，不输出到终端或 JSON。既有旁聊方式和新建方式都需要本人核实专用目标。新建时先在 Muse 确认回复已结束，再输入 `YES` 同意继续绑定。不要把配置文件或编号发给 AI。

探测订阅成功后，首次绑定在该终端显示二维码，使用本人微信扫码并在手机确认。若已保存完整绑定则跳过登录。脚本继续启动桥并等待约 36 秒检查心跳。可以在私人终端退出后交回 AI 执行只读检查。

## 保护现场和故障恢复

- 固定版本与手动指南 4.1 一致。使用 `~/wechat-bridge/repo` 和 `~/wechat-bridge/.venv`。安装阶段核验 Git 提交、已跟踪改动、已安装 Python 源文件、包版本和依赖。其余依赖仍按上游范围解析。安装失败可续跑，未成功的临时克隆保留在独立目录。旧目录无法核实时停止。
- 配对与微信记录留在 `~/wechat-state`。脚本只会新增缺失的辅助文件和首次配置。已确认绑定的摘要保存在私有文件 `.linux-start-v1`，供后续授权启动时对照。脚本不重写已有配置、配对、主人记录、游标和队列。上游探测及运行期间可能按协议刷新凭据。不要同时使用 Windows 旧身份副本。
- `existing_or_starting` 或 `check_start` 表示已发现实例迹象或尚未确认启动。约 90 秒后再只读检查。核对默认 tmux 的 `wechat-main`、进程、文件锁、心跳及两端连接。无论结果如何都不会自动停旧桥。若已退出且绑定完整，确认没有其他轮询后用 `--apply --json` 续跑。
- `partial_transfer`、`rejected`、`partial_binding`、`old_state`、`changed_binding` 或 `inspect_delivery` 需要私下查清旧记录、登录状态或实际送达情况。不要删除状态、盲目补发、重复扫码或放开账号限制。若扫码中断并留有文件，先按[排错指南](troubleshooting.md)核查。
- `first_chat_stopped` 表示新建步骤未完成且未查到提交标记。先核对本人是否同意、配对实例是否唯一、固定版本和目录是否符合要求。程序不会自行重试。已知有多个实例时需要配对中有唯一匹配的首选实例。
- `first_chat_review` 表示已存在一次性标记但配置未完成或不匹配。初始化语提交前，程序会独占创建并同步私有文件 `~/wechat-state/.first-chat-v1`，其中只有随机生成的旁聊编号。即使提交超时、回执不明、程序中断或随后检查失败也不会自动重发。保留标记，先在本人 Muse 和本机私有终端核实实际情况，不删除标记、不另建旁聊。若配置已成功落盘而后续扫码前中止，下次继续会复用配置。
- `helper_conflict`、`different_revision`、`modified_checkout`、`source_mismatch` 或 `unsafe_permissions` 表示脚本、版本或权限不符合预期。核实本地修改和目录所有者，保留旧文件。回滚按手动指南 6.4 操作。
- `healthy` 仅证实本机采样时服务在线，仍需结合队列和实际收件验证。首次微信交互、主动提醒、定时任务及整机恢复分别验收。脚本不会发送微信测试消息、设置定时任务或安装开机自启。

<a name="resume"></a>

## 收发桥升级与核对

已有用户更新喜鹊侧栏后，服务器仍运行原来的代码。先核实收件账号、正在运行的进程和队列。需要升级时，在没有待发、发送中或回执不明的消息时，通过原管理入口正常停桥，等待旧心跳超过 90 秒。使用同一 Linux 用户按本页的只读预检和 `--apply` 步骤继续。运行中的实例不会被安装器重启。只对匹配已知摘要的上一版启动器备份后更新，保留 `.bridge_ctl.before-recovery`。定制启动器按原部署方式升级，不要启动第二个轮询。

首次启用时记录当前历史位置，跳过旧消息。以后每次成功订阅，桥通过同一连接从上次处理的位置分页读取已绑定的收件旁聊。只补已完成、对本人可见的文字，按消息编号复用原发送记录。稍后才生成完整正文的回复会再核对。文件和媒体不在补发范围。此过程不重新分析微信，不触发定时任务。

在服务器私有终端检查额外的心跳字段即可，无需发测试消息。

```bash
python3 -I -B - <<'PY'
import json
from pathlib import Path
h = json.loads((Path.home() / "wechat-state/heartbeat.json").read_bytes())
print({k: h.get(k) for k in ("reply_history", "reply_checks", "reply_recovered", "reply_waiting")})
PY
```

`ready` 表示本次历史查询完成。`reply_checks` 和 `reply_recovered` 是进程启动以来完成的检查次数和补发成功数。`pending` 表示仍有回复没生成完，`retry` 表示校验或查询暂未完成。处理位置、绑定摘要和待核编号摘要保存在 `wechat/reply-position.json`，不保存消息正文。请与 `wechat/outbound_seen.json` 一并保留。回滚时在停桥后只恢复启动脚本，保留最新的这两份记录。

## 离线自测

```bash
python3 -I -B -X utf8 scripts/test_linux_setup.py
python3 -I -B -X utf8 scripts/test_reply_recovery.py
"$HOME/wechat-bridge/.venv/bin/python" -I -B -X utf8 scripts/check_reply_delivery.py
```

测试只使用临时模拟目录，替代所有外部进程、网络、终端输入与登录。Windows 上另模拟 Linux 的硬链接语义。未在该测试中连接真实服务器、绑定微信或验证用户收件。
