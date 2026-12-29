# 在喜鹊里使用 Muse 微信桥

[返回首页](../README.md) · [Windows 安装](windows-setup.md) · [验收方法](verification.md)

插件把状态页、Windows 分析端、Linux 收发桥的部署工具和文档放在同一个包里。已有桥可直接看状态。没有安装桥的电脑会显示安装步骤。侧栏不会创建配对、启动审阅或发送消息。

## 安装侧栏

在装有[喜鹊](https://github.com/yetone/magpie)的电脑上运行。测试版本为喜鹊 0.1.7905。需要 Windows 才能查看本机分析状态。

在喜鹊的“插件”里打开“发现”，在“非官方，来自 GitHub”中搜索 `Muse 微信桥` 或 `wechat-muse-deployment-guide`，核对作者 `pette888` 后安装。目录还没更新时，可用下面的命令直接安装同一仓库。

~~~powershell
magpie plugin add github:pette888/wechat-muse-deployment-guide
~~~

也可在[发行页](https://github.com/pette888/wechat-muse-deployment-guide/releases/latest)下载 ZIP 或 TGZ，核对 `SHA256SUMS` 后先解压。喜鹊 0.1.7905 直接添加 TGZ 文件时会登记路径，但无法加载插件。请在解压后能看到 `package.json` 和 `index.mjs` 的目录中运行下面的命令。

~~~powershell
magpie plugin add (Get-Location).Path
~~~

使用本地目录时请保留该目录。安装一种来源即可。已有侧栏先通过喜鹊插件管理更新原来的来源，避免重复加载。

**更新侧栏只更新插件和随包工具。** 已部署的微信桥需通过原来的管理入口单独升级。若安装检查返回 `source` 或 `conflict`，请保留原目录、配对和投递记录，先核对安装来源。侧栏页脚显示插件版本，不能用它判断后台版本。

打开侧栏中的“Muse 微信桥”。首页读取本机状态、待审与脱敏重试、会话补查、提醒交接和技术旁聊回执。插件通过本机 `127.0.0.1:43877` 提供页面，只接受状态查询。它不会向页面提供原文、账号、配对信息或旁聊编号。Windows 安装检查需本人在 PowerShell 中运行。只要看状态时无需执行安装命令。

<a name="route"></a>

## 自动分析的本机脱敏线路

每条新消息和用于审阅的上下文都由喜鹊处理。微信桥没有独立的脱敏模型，也没有发送未处理正文的选项。喜鹊会保留未命中规则的文字。

即时提醒、补查、日报和自动审阅的上下文只使用经喜鹊处理并核验过的摘录。升级后，后台在空闲时从已授权的原消息重建七天内缺少来源记录的摘录。新消息优先。原消息已撤回、无法核实或喜鹊不可用时，自动任务不会改用旧正文。重建不要求 Muse 重新判断，也不会重新投递已交接的提醒。

1. 在喜鹊的“隐私与安全”确认开启脱敏。请勿开启把敏感请求转交其他模型的选项。已有专用线路时先核对，不要重复添加。
2. **只有缺少专用线路时**才运行下面两条命令。第一条创建本机接收端，第二条从其他助手的模型列表隐藏它。`local-only` 仅用于本机回环地址，勿填云端密钥。

~~~powershell
magpie provider add muse-alpha-local url=http://127.0.0.1:38173/v1 key=local-only models=wechat-review list=off fallback-for-others=no
magpie provider listed muse-alpha-local no
~~~

3. 让 `muse-alpha-local` 只保留一个启用的本机账号，并保持地址和模型名一致。不要把它放进路由组，不设备用供应商，不设免脱敏。保留原有默认供应商和模型。
4. 需要其他应用关闭脱敏时仍让桥继续工作，可在喜鹊的 `settings.json` 内把 `agentRedact` 里的 `muse-alpha-bridge` 设为 `"on"`。先用 `magpie data` 核对当前用户的配置目录。备份设置，只合并这一项，保留同级配置和其他 Agent 的值。下面是字段片段。

~~~json
{
  "agentRedact": {
    "muse-alpha-bridge": "on"
  }
}
~~~

| 喜鹊的设置或状态 | 微信桥如何处理 |
|---|---|
| 微信桥固定为 `on` | 即使全局开关关闭，也在喜鹊内脱敏 |
| 微信桥没有独立设置 | 全局开启凭据脱敏时可以工作。关闭后保留待审消息 |
| 微信桥设为 `off`，或专用线路无法核验 | 暂停转交该条内容，恢复后重试 |

桥以独立身份调用喜鹊网关 `127.0.0.1:3425`，锁定 `muse-alpha-local/wechat-review` 的账号。处理本条请求时才临时监听 `127.0.0.1:38173`，仅接收喜鹊发往供应商一侧的版本。桥向喜鹊返回随机回执，避免喜鹊在回复里还原占位符。空闲时 38173 没有监听是正常现象。Muse 通过原有 SDK 的审阅接口读取结果。喜鹊的本机请求记录遵循喜鹊设置。

## 首次部署和排查

在插件的“安装与接入”页复制只读检查命令，或在解压的项目根目录运行。

~~~powershell
.\install.ps1 --json
~~~

若已保存 Linux 主机，预检还会连接该主机只读查询。只有本人要安装、配对或继续未完成的部署时才执行 `.\install.ps1 --apply --interactive`。具体步骤见[部署说明](../AGENTS.md)。版本冲突时请保留原安装和绑定，用原来的管理入口核对。启用或移除侧栏不会替换已运行的桥。

- `magpie` 表示喜鹊网关、脱敏设置或专用账号没有通过检查。先核对上面的线路，勿用其他模型代替。
- `magpie_online` 反映启动检查或最近一次调用。`privacy_retry` 是等待重试的数量。设备重连后会逐个核查会话，留意“待补查”是否逐步减少。
- [技术旁聊](../local-bridge/ruri-link/README.md)需要单独绑定。首次手动读取只记录起点。已受理、Muse 回报已转达与本人原会话实收需要分开核对。
- 直接与 ClawBot 对话走独立收发通道。手动查看历史或导出也不经过自动审阅。详情见[数据去向](verification.md)。
