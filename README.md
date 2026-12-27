# 微信接入 Muse · V14

在微信里直接和 Muse 聊天。获得授权后，Muse 还能从群聊和私聊里发现与你有关的安排，把重要变化发回你自己的 ClawBot，晚上再给一份日报。

**把下面这句话发给能操作你电脑的 AI 就能开始。** 不用先装 Python、下载模型、找旁聊编号或逐条复制命令。

~~~text
请按 https://github.com/pette888/wechat-muse-deployment-guide 根目录的 AGENTS.md 帮我部署。复用已有配置，自动补齐依赖，需要我扫码或授权时提示我，完成后继续。
~~~

[给 AI 的部署说明](AGENTS.md) · [下载完整项目 ZIP](https://github.com/pette888/wechat-muse-deployment-guide/archive/refs/heads/main.zip) · [测试与隐私](docs/verification.md) · [手动部署](docs/manual.md) · [故障恢复](docs/troubleshooting.md)

<a name="start"></a>

## 不用 AI 也能启动

在 Windows 上将完整仓库解压到独立目录，双击根目录的 **`Install.cmd`**。首次使用普通用户权限即可。中断后再打开同一个入口，程序会核对已完成的步骤。请保留原仓库版本和运行目录。若 Windows 拦截了下载的脚本，请先核实来源和本机策略，详见[启动说明](AGENTS.md#start)。

| 你想怎么用 | 需要什么 | 电脑关机后 |
|---|---|---|
| 只在微信和 Muse 聊天 | 本人微信、可用的 ClawBot 和 Muse 账号、自己的 Linux 主机。已有收发配对可复用 | Linux 端持续在线时仍可收发 |
| 从授权聊天中发现重要事项 | 在收发桥基础上，另需 Windows 微信、Alpha 和支持的 Intel NPU | 本机分析暂停，恢复后按授权补查 |
| 每 10 分钟补查、每晚 21 点汇总 | 让 Muse 的周期任务访问受限交换目录，并投递到本人收发旁聊 | 依赖本机数据的任务需要电脑在线 |

程序可准备独立 Python、Alpha 安装包、模型与依赖、蓝牙工具、Linux 收发桥、托盘和登录任务。选择自己的 Linux 主机后，程序使用 Windows OpenSSH 公钥登录。无需开放桥接服务端口。它不会替你购买服务器或创建账号。

首次配对要用手机 Muse 确认设备、微信扫码。蓝牙驱动切换和恢复需本人核准。完整分析适配 Windows x64、Intel NPU 和单个 `8087:0033` 蓝牙控制器。模型环境首次下载约 2.03 GB，预留 6 GiB 空间。硬件不匹配时可以只选收发，不会改用云端模型处理原文。

<a name="design"></a>

## 一条改期通知怎么到微信

> **虚构群消息**　明早 9 点到北楼 1203，门禁密码是 123456。
>
> **后来更正**　改到 10 点，南楼 1302。
>
> **希望收到的提醒**　明早会议改到 10 点，地点是南楼 1302。

![授权消息经 Alpha 到达本机，千问和 Guard 处理隐私，Muse 分析并通过独立收发旁聊送回微信](docs/v14-flow.svg)

1. **Alpha 提供数据。** 按所选范围订阅新消息和撤回，保留断线补查。可授权所有普通会话和后续新增会话。排除本人的自聊和 ClawBot 回流会话。普通会话中，能确认是你发出的回复只用作上下文，不能单独触发提醒。
2. **在电脑上遮盖敏感片段。** [千问 0.8B](https://huggingface.co/lenovoseclab/pii-qwen3.5-0.8b) 运行在 Intel NPU，[AstrLink Guard](https://huggingface.co/QuantumNous/astrlink-guard/tree/7216b6a3b897ef903d4b1ba367ae6fb95b0fa5e4) 补查姓名、住址等，固定规则另查验证码和密钥。本机核对原文位置，尽量保留教室号、日期和金额。千问结果无法核验时暂缓并重试。无需启动喜鹊或另配 Alpha 的 AI 助手。
3. **Muse 理解上下文。** 独立分析旁聊判断事项与你的关系，遇到改期、取消或撤回时重新核对。Windows 桥在投递前复查来源和收件人，已经发出的微信无法自动收回。
4. **ClawBot 只向绑定本人提醒。** 有效的新事项立即交给收发专用旁聊。十分钟任务只补交确认还没交给 Muse 的事项。已提交或回执不明的记录不盲目重发。同一批里的重复标题和相同摘要会合并。日报仍可汇总已经提醒过、当天仍有效的事项。

**遇到短时掉线怎么办？** 当 Alpha 仍在线、授权和绑定一致、Muse 正在重连时，十分钟补查和日报的首次读取默认最多等待 25 秒。到时仍无法读取，就保留原游标，等恢复后补查。读取失败的时段仍需核对。

![本人微信和 Muse 收发专用会话之间经 Linux 桥双向收发](docs/bridge-flow.svg)

**隐私边界**　自动分析的脱敏片段和必要上下文会进入 Muse 云端。直接和 ClawBot 的聊天经过自己的 Linux 服务器与 Muse，另走收发通道。手动查询与本机历史可能包含原文。仓库只提供源码、工具、文档和虚构样本，不含个人微信库、账号、私钥、配对或真实运行日志。

**维护与更新**　同一条内容在十分钟内再次核验时，可复用本机已经确认的遮盖位置。改期、改地点等文字变化会触发重新分析。模型与依赖固定到已核验的版本。可选的[上游检查工具](docs/npu-setup.md#排查与维护)跟踪喜鹊与 Guard 的公开变化，供维护者复测后决定是否升级。

**可选技术协作**　[技术旁聊](local-bridge/ruri-link/README.md)可复用已有 V14 配对，独立于微信通知和消息分析。自动征询只用十道固定的虚构题，真实故障信息留在本机。默认安装不创建技术旁聊，不配置个人维护账号，也不自动执行代码变更。

<a name="verify"></a>

## 实际测到了什么

| 验证 | 结果 |
|---|---|
| 本次公开版回归 | 核心 **735 项**、SDK **44 项**、部署工具 **187 项**通过。覆盖授权、回流、本人回复、撤回、去重、重连、隐私处理和安装恢复 |
| 真实重要消息 | 一条自然发生的事项从微信来源到本人电脑微信实收约 **28 秒**，只收到一次，下一轮补查没有再次领取 |
| 主动提醒 | 一次虚构提醒从交给 Muse 到电脑微信实收约 **8 秒** |
| 公开脱敏样本 | **244 条**虚构消息，标注的 **206/206** 个敏感片段遮盖，**543/545** 个保留目标命中。两处差异涉及链接和疑似指令 |
| 公开样本实机推理 | 千问与 Guard 预热后，单条中位数 **1.06 秒**，第 95 百分位 **2.22 秒**。不含 Muse 分析和微信投递 |

微信实收时间来自此前的 V14 运行记录。双模型耗时来自本次虚构样本实测。全新用户从零配对的完整流程、整机重启恢复及长期稳定性仍需按环境验证。公开版不会因为复用已有测试而自动发送微信。[查看测试方法、未通过项和安全边界](docs/verification.md)

<a name="alerts"></a>

## 安装后看这里

- **任务和微信实收**　[配置十分钟补查与 21 点日报](docs/muse-tasks.md) · [双向聊天与实际送达](docs/manual.md#verify) · [能聊天却没收到日报](docs/manual.md#alerts)
- **分步操作**　[Windows 分析端](docs/windows-setup.md) · [Linux 收发端](docs/linux-setup.md) · [蓝牙配对](docs/ble-setup.md) · [Alpha](docs/alpha-setup.md) · [千问、Guard 与 NPU](docs/npu-setup.md)
- **开发与维护**　[完整本机源码](local-bridge/README.md) · [运行手册](local-bridge/V13.md) · [脱敏回归](docs/privacy-regression.md) · [消息链路与时延](docs/architecture.md) · [项目展示](docs/showcase.md)

<a name="pair"></a><a name="migrate"></a><a name="subscribe"></a><a name="switch"></a>

原指南的分步操作已移到手册，保留[设备配对](docs/manual.md#pair)、[凭据迁移](docs/manual.md#migrate)、[旁聊订阅](docs/manual.md#subscribe)和[切换与回退](docs/manual.md#switch)。

安装完成时，统一入口会生成两份适配本机路径的任务文本。需要在有权限的 Muse 私密管理会话核实周期任务和唯一收件目标。**服务在线、任务启用和本人微信实收是三件事。** 旧版本号 V3、V13 仍用于兼容目录和协议。旧标签 [v1.0.0](https://github.com/pette888/wechat-muse-deployment-guide/tree/v1.0.0) 保留最初的手动指南。

本项目为社区作品。本机隐私处理借鉴了[喜鹊](https://github.com/yetone/magpie)的分段检测、设备自检和重复内容复用思路。感谢 [Muse Gadget SDK](https://github.com/meta/muse-gadget-sdk)、[Alpha](https://github.com/Alpha-zua/alpha-releases)、[wechat-muse-bridge](https://github.com/cdle/wechat-muse-bridge)、[Windows BLE 配对工具](https://github.com/mayaakarin/muse-gadget-windows-ble-pairing)与 [Bumble](https://github.com/google/bumble) 的维护者。第三方软件与模型遵循各自许可。详见[版权与许可](LICENSE)。
