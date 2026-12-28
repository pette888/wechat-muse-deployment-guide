# 微信接入 Muse · 给部署助手的操作说明

用户明确要求部署后，在**本人电脑**完成可自动化的步骤，无需重复询问。仅询问原理、审查代码、排查现状时保持只读。以用户当前指示、实际设备和已有安装为准。

<a name="start"></a>

## 1　拿到仓库就能开始

在已授权的普通 Windows x64 交互桌面上操作。优先复用用户选定的干净仓库。只有链接时，获取 `pette888/wechat-muse-deployment-guide` 的 main 分支，记录提交号，保持该版本直至部署结束。没有 Git 也可使用[完整 ZIP](https://github.com/pette888/wechat-muse-deployment-guide/archive/refs/heads/main.zip)。源码和运行目录各自独立。不要将仓库放在 `D:\MuseBridge` 里面。不要下载来历不明的镜像，或把网络响应当命令执行。

用户只要喜鹊插件时，请按[插件安装说明](docs/magpie.md)安装侧栏并核对页面。已有桥可直接查看状态。请勿因此重做配对、修改模型路由或运行 `--apply`。部署自动分析前核实喜鹊本机脱敏已启用。

先读本文件，核对 [install.ps1](install.ps1) 和 [deploy.py](deploy.py)。在仓库根目录执行只读预检。默认不安装、不配对、不发送。若已有本机加密保存的 SSH 目标，预检也会连向该目标读取状态。

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\install.ps1 --json
~~~

用户已经明确要求部署时，在同一目录用下面的入口继续。可直接进入该模式，它已包含缺失依赖的准备和各项确认。运行时间可能较长，保持进程并等候本人操作，不要启动第二份。

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\install.ps1 --apply --interactive --json
~~~

- 自动分析只用[喜鹊本机脱敏](docs/magpie.md#route)。先核实本机端口、脱敏和专用账号。返回 `magpie` 时先修复本机线路，保留待处理消息。
- 仅需微信双向收发时，两条命令都加 `--messaging-only`。该入口不分析其他会话。
- 无交互桌面时，可在本人授权下使用 `--apply --json` 准备当前阶段能自动处理的部分。遇到需要本人操作的步骤，在原机的私人桌面继续。云端代码助手没有用户电脑权限，不能把云端运行算成本机安装。
- 默认优先复用现有默认目录，新装优先 `D:\MuseBridge`，否则使用 `%LOCALAPPDATA%\MuseBridge`。指定其他目录用 `--root "E:\MuseBridge"`，此后每次都带相同参数。Alpha 无法唯一定位时用 `--alpha-exe "E:\Apps\Alpha\Alpha.exe"`。有可信 Python 时复用，缺少时仅在申请部署后为当前用户准备独立解释器，不改系统 PATH。
- 首次连接优先让用户在本机窗口选已有 Linux 主机。也支持已获授权的 `--server`、`--port` 和 `--key` 路径参数。端口和私钥参数必须同时指定主机。密钥文件内容、主机信息、密码、Token、二维码和会话 ID 均不进对话。若需口令，请本人在私人终端解锁 SSH 代理。禁止关闭主机指纹校验。
- 下载的脚本被 Windows 拦截时，保留组织策略，优先使用本人信任的 Git 检出。也可在确认仓库与版本后使用可信的 64 位 CPython 3.12–3.14 执行 `python -I -B -X utf8 deploy.py --json` 和相同部署选项。不要批量解除文件阻止或全局修改执行策略。
- Linux 主机上单独运行 `python3 -I -B -X utf8 deploy.py --json` 仅核查收发端。首次绑定仅在本人的独立终端执行 `--apply --interactive`，不能同时指定 `--json`。从 Windows 统一入口操作时会自动分发必要的 Linux 文件，无需手动复制。

## 2　看一个结果，决定下一步

只读取安装器最后的单行 JSON。字段为 `status`、`step`、`message`、`checks`。不要要求粘贴完整控制台、私密窗口或原始异常。缺失的检查项代表尚未核实。

| 退出码 | status | 处理 |
|---|---|---|
| 0 | `ready` | `bridge` 表示 Linux 收发在线。`services` 表示两端服务和本人收件旁聊匹配。转到第 4 节核对任务与实际效果 |
| 2 | `invalid` | 修正参数、路径和模式，保留已有配置 |
| 3 | `pending` | 根据当前步骤继续。用户只需要处理下面列出的本人环节 |
| 4 | `blocked` | 保留现场。先核对冲突、版本或未确认状态，解决原因后只读复查，禁止循环重装和重发 |

`python`、`prepare`、`ble`、`install`、`linux_install` 等首次准备提示通常可由同一交互入口接续。无需用户自己逐个装依赖。系统缺少 OpenSSH 时，通过 Windows 的可选功能启用官方客户端，需要系统授权时交给本人。下载失败核对网络与发布源，保持摘要和来源校验。

`conflict`、`paused`、`binding_changed`、`identity`、`transfer_review`、`ble_attempt`、`linux_first_chat_review`、`linux_inspect_delivery` 或 `remote_changed` 时，优先检查原安装、原账号和待处理记录。保留暂停决定、配对、授权、去重、游标和待发状态。不删标记、不换目标、不自动停服或用旧凭据重配。其他版本由原管理入口维护。`health` 表示仍未核实全部服务，等预热或补查推进后只读复查。确认最近一次喜鹊调用的 `magpie_online` 及 `privacy_retry`。

## 3　只在需要本人时提示

按实际阶段集中说明，已完成的步骤跳过。已有同一绑定的运行记录能够证明的事情不重复测试。

1. **主机与本机软件**　用户提供自己有权使用的 Linux 账号，建议 Ubuntu 24.04 和持久主目录，核对指纹和迁移目的地。安装器可在确认后通过 apt 安装所需系统包。无需购买或另外开通云服务。Windows 使用已有微信登录，按 [Alpha 设置](docs/alpha-setup.md)确认本人授权、仅回环 HTTP 5031 和主动推送。
2. **首次设备配对**　使用[官方 SDK Token](https://gadgets.muse.ai/settings/sdk-tokens)和手机 Muse 确认。收发设备与分析设备独立。对新设备先参考[驱动备份与恢复](docs/manual.md#pair)，明确设备、恢复办法和备用输入方式。安装器不会替用户切换驱动。配对后恢复并核实。已有身份不再广播。
3. **微信收件人**　私人终端可输入已有专用旁聊 UUID4，或输入 `NEW` 后由本人确认 `SEND` 初始化一个旁聊。核实旧桥和在途消息后，按提示微信扫码绑定。本人在微信和 ClawBot 交互并收到回复，以便确定回流排除。不要将技术协作或分析旁聊选为收发目标。
4. **读取范围**　只在本机窗口提供 Alpha Token，选择微信账号、ClawBot 会话、授权范围、未来新增会话和断线补查。历史同步另行选择。用户需要全量时，清空搜索，全选普通会话，勾选以后自动加入，保留本人和回流排除。核实唯一收件目标并确认启动。脱敏片段和必要上下文会进入 Muse 云端。

## 4　核对后交付

- 统一入口只管理受支持的 V14 服务。代码在 [local-bridge](local-bridge/README.md)，不要启动 `local-bridge/start.cmd`、实验程序、旧托盘或第二个轮询。V3/V13 名字是兼容保留。不要为部署重跑完整测试或执行真实发信测试。
- 全功能部署成功后检查 `checks.windows`、`checks.linux`、`checks.route_match`。`checks.templates` 仅表示本地生成成功。两个私人模板位于运行根目录的 `outputs\data\muse-setup-private\tasks`。按 [Muse 任务说明](docs/muse-tasks.md)优先核实旧任务。具备权限且用户要求时再配置缺失任务，保留游标和唯一目标。缺少任务管理能力时说明待核实项，不能用模板文件代替任务状态。
- 分开说明微信双向聊天、授权消息分析、即时提醒、十分钟补查、日报的证据。已有同版本记录直接沿用。服务在线、SDK 受理和本人微信实收分别记录。未经明确授权不要发测试消息、创建任务、替用户确认、发帖或提交任何个人信息。
- 出现问题查[运行手册](local-bridge/V13.md)、[收发端](docs/linux-setup.md)、[本机端](docs/windows-setup.md)和[排错说明](docs/troubleshooting.md)。只给用户当前需要的下一步，保留已有进度。
