# 微信接入 Muse 实战指南

**用一个微信账号，在 ClawBot 里和 Muse 聊天、收提醒、看日报。** 先部署收发桥，确认能双向聊天，再按需接入已有任务或本机消息分析。

[从头部署](#start) · [已有配对](#migrate) · [切换旧桥](#switch) · [V14 设计](#design) · [验证收发](#verify) · [排查日报](#alerts) · [故障恢复](docs/troubleshooting.md)

## 先选你需要的功能

| 你想做什么 | 需要准备什么 | 配对电脑能关机吗 |
| --- | --- | --- |
| 在微信里和 Muse 聊天 | 用手机和 Windows 电脑通过蓝牙配对，在 Linux 上部署收发桥，用微信扫码绑定 ClawBot | 可以。Linux 服务器无需蓝牙，保持桥和两端连接在线即可 |
| 在微信里收到已有任务的结果 | 让任务把提醒或日报正文发到同一个 Muse 收发专用会话 | 任务在云端独立运行时可以 |
| 让 Muse 从其他私聊或群聊中发现事项 | 电脑微信和 Alpha 在线，另行授权并运行本机分析程序 | 负责读取的电脑需要在线 |

> [!NOTE]
> **v1.0.0** 是本仓库的部署指南和三个辅助脚本的发布版本。**V14** 是下文介绍的完整接入方案。公开仓库未包含本机分析程序、模型权重和定时任务配置。

## 收发桥怎么工作

![微信 ClawBot 经 Linux 收发桥与 Muse 专用会话双向通信，已有任务把正文投递到同一个会话](docs/bridge-flow.svg)

- **你主动提问**　把问题发给 ClawBot，Linux 上的桥会转给 Muse。桥持续订阅专用会话，收到助手回复就转回微信。
- **Muse 主动通知**　任务将最终正文投递到同一个专用会话，桥沿用原路发到微信。你不必先发一条消息来唤醒它。

绑定 ClawBot 只接通这个窗口。桥无法据此读取其他私聊或群聊。普通对话会经过你部署的服务器和 Muse，不经过下面的本机脱敏流程。请单独建立收发会话，并将配对凭据保存在仓库之外。

<a name="design"></a>

## V14 设计　让 Muse 从聊天中发现重要事项

V14 在收发桥之外增加了本机分析程序。它读取授权消息、处理隐私、记录投递状态。**Muse 有两个独立会话**，一个结合上下文判断哪些事值得提醒，另一个只负责和微信互通。这样，内部分析过程就不会跟着提醒一起发出。

![Alpha 读取授权会话，千问在本机脱敏，由 Muse 分析，再分别处理即时提醒、每十分钟补交和晚九点日报](docs/v14-flow.svg)

### 例子　会议从上午 9 点改到 10 点

> 虚构消息（脱敏后）　“明早 9 点到北楼 1203 开会，临时口令为［已隐藏］。”
>
> 随后更正　“改到 10 点，南楼 1302。”

1. **Alpha 提供消息。** 本机程序从 [Alpha 的本机接口](https://github.com/Alpha-zua/alpha-releases/blob/v0.5.0/docs/api/http-api.md) 订阅新消息和撤回，断线后按授权范围补查历史。新会话自动加入需要单独授权。程序排除本人和绑定的 ClawBot 会话，避免把收到的提醒再分析一遍。
2. **千问只处理隐私。** 本机程序通过 OpenVINO 在 Intel NPU 上运行 [千问 0.8B 隐私模型](https://huggingface.co/lenovoseclab/pii-qwen3.5-0.8b)。这里要遮住口令，同时保留时间和教室号。程序对照原文核验遮盖位置，无法核验的消息留在本机重试。新消息和历史补查走同一套处理流程，无需把模型配置成 Alpha 的聊天助手。
3. **Muse 判断是否值得提醒。** 分析会话结合上下文判断这件事和你是否有关。若更正在投递前到达，程序会暂缓相关提醒，交给 Muse 复核。确认改期后，提醒应写“明早 10 点，南楼 1302”。取消或已完成的安排无需再催。
4. **提醒回到本人微信。** 本机程序复查来源、撤回状态和接收人绑定，再将有效提醒交给收发专用会话。原消息撤回并核实后，后续查询会排除旧摘录，已经发到微信的提醒无法自动收回。

**数据边界**　脱敏在本机执行，模型仍可能漏检。脱敏片段及必要上下文会进入 Muse 云端。本例只给分析工具开放了读取和提交判断的能力，未开放直接发送微信、写入长期记忆或修改日程的权限。

### 即时提醒、十分钟补查和日报如何配合

| 触发时机 | 处理规则 |
| --- | --- |
| 发现重要事项 | 复核通过后立即交给收发会话，无需等定时任务。 |
| 每 10 分钟 | 与即时通道共用投递记录，只补交确认尚未交给 Muse 的有效事项。已提交或回执不明时不自动重发。 |
| 每晚 21 点（北京时间） | 按当天可用摘录汇总。已经提醒过且仍有效的事项可以进日报，确认取消的安排不再列为待办。 |

十分钟补查和日报需要另行配置。Muse 确认接收时，消息还要经过收发桥。要验证微信送达，请在绑定的微信窗口核对内容、时间和条数，详见[第 7 节](#verify)。

## 实测范围

| 测试 | 观察结果 | 怎么理解 |
| --- | --- | --- |
| 普通对话 | 一次短消息约 **5 秒** | 从桥收到微信消息到桥记录发送成功。微信也收到了对应回复。 |
| 主动提醒 | 一次虚构会议提醒约 **8 秒** | 从 SDK 向 Muse 提交到电脑微信实收一条。未计入前面的分析时间。 |
| 本机脱敏 | 244 条虚构样本中，206 个预设敏感片段全部遮盖，545 个应保留片段中留下 543 个 | 两处误遮涉及公开链接和疑似指令。这里统计的是片段，未测真实消息的提醒准确率。 |

两次收发测试计时起点不同，未测量手机通知延迟。旧桥两次冷启动约 57 秒和 59 秒，新桥持续连接，省去了逐条唤醒的等待。[查看分段计时和复测方法](docs/architecture.md)

测试环境另配了外部探活。连续 24 小时运行和整机停机后的自动恢复仍待验证。

## 选择起点

[下载 v1.0.0 辅助脚本（ZIP）](https://github.com/pette888/wechat-muse-deployment-guide/archive/refs/tags/v1.0.0.zip) · 压缩包保留发布时的说明，部署步骤请以本页为准。

- **首次接入**　准备[环境与工具](#start)，完成 [Windows 蓝牙配对](#pair)，然后[迁移到 Linux](#migrate)。
- **已经配对**　保留现有设备身份，从[迁移凭据](#migrate)开始。避免在两台机器上同时运行同一身份。
- **正从旧桥迁移**　先[验证 Muse 订阅](#subscribe)，再[暂停旧桥并扫码](#switch)。保留旧配置和消息进度，便于回滚。

<a name="start"></a>

## 1　准备这份指南的辅助工具

在本仓库的标签列表中选择 `v1.0.0`，点击 **Code → Download ZIP**，解压到 Windows 本地。在解压后的仓库根目录打开 PowerShell 7，确认有 [scripts/transfer.py](scripts/transfer.py)。首次操作前请阅读三个脚本，尤其是传输目的地和账号限制。

| 工具 | 运行位置 | 作用 |
| --- | --- | --- |
| [transfer.py](scripts/transfer.py) | Windows | 使用 Windows OpenSSH 传输三份配对文件并核对完整性，拒绝覆盖旧状态 |
| [bridge_ctl.py](scripts/bridge_ctl.py) | Linux | 验证订阅、扫码、限定唯一账号、加锁启动 |
| [status.py](scripts/status.py) | Linux | 核验心跳及收发计数，不输出正文或会话标识 |

推荐先用空的专用 Muse 会话，确认双向收发后再接定时任务。本文的辅助脚本从成功部署步骤整理而来，公开版经过语法检查和离线模拟，未用真实微信重复扫码。

## 2　准备环境和固定版本

| 位置 | 需要准备 | 本次验证范围 |
|---|---|---|
| 手机 | 可使用 ClawBot 的个人微信、Muse App、本人 Muse 账号、蓝牙权限 | 用一个微信账号扫码，单独新建 Muse 会话 |
| 配对电脑 | Windows、Python、Git、OpenSSH、可由 WinUSB 接管的 USB 蓝牙控制器 | Windows 11、Python 3.14、Bumble 0.0.236，内置 USB 蓝牙完成一次配对 |
| 运行服务器 | 可持久化的 Linux 用户目录、出站 HTTPS 和 WSS、Python、tmux | Ubuntu 24.04、Python 3.12、无蓝牙、无 systemd 的轻量容器 |
| 连接方式 | ssh 登录以及主机指纹的可信核验渠道 | 仅需从服务器向外连接，无需对公网开放桥接 API |

固定上游源码，避免把后来版本的字段混入本次流程。

- [Windows BLE 配对工具](https://github.com/mayaakarin/muse-gadget-windows-ble-pairing/tree/8cf4ed0df7c04cf3a7bcd66aecbd14045db5c6d5) 为社区实现。按 Git 文本换行规范校验过配对脚本、依赖清单与 10 个配套 Python 文件。
- [微信桥 v0.5.1 源码](https://github.com/cdle/wechat-muse-bridge/tree/03ea050124a2d686b6da4ce6134effa7f46b9518) 的安装包与当次检出的 21 个 Python 源文件一致。其 [pyproject.toml](https://github.com/cdle/wechat-muse-bridge/blob/03ea050124a2d686b6da4ce6134effa7f46b9518/pyproject.toml) 指定了 Gadget SDK 的提交。其余依赖存在版本区间。
- [Muse 官方无蓝牙迁移说明](https://github.com/meta/muse-gadget-sdk/blob/main/linux/docs/raspberry-pi-2-headless.md) 说明了配对与运行可分机完成。仅使用自己有权管理的设备和服务器。

**先做两件事。** 在 Muse 新建专用旁聊，获取该会话的 UUID，可请 Muse 帮忙确认该旁聊的会话 ID。再确认目标微信的 ClawBot 入口可用。不要填主会话 ID、设备 ID 或微信号。旧桥此时照常运行。

以下命令使用全新的目录。Windows 与服务器分别保留一个终端。单段出现错误就停下来核对，已有目录或凭据不要覆盖。示例路径、服务名均已泛化，与实际部署位置不同。

<a name="pair"></a>

## 3　Windows 只做一次蓝牙配对

### 3.1 先准备程序和私有目录

在普通 PowerShell 里运行。确认已有 Git、Python 3.14 和 OpenSSH。先检查两个目录不存在。配对材料单独保管，不放进源码或云同步目录。

~~~powershell
$ErrorActionPreference = 'Stop'
$pair = Join-Path $env:LOCALAPPDATA 'MuseBleTool'
$state = Join-Path $env:LOCALAPPDATA 'MuseBlePrivate'
if ((Test-Path $pair) -or (Test-Path $state)) { throw '请选择新的空路径' }
git clone https://github.com/mayaakarin/muse-gadget-windows-ble-pairing.git $pair
if ($LASTEXITCODE) { throw '克隆失败' }
$rev = '8cf4ed0df7c04cf3a7bcd66aecbd14045db5c6d5'
git -C $pair checkout --detach $rev
if ((git -C $pair rev-parse HEAD) -ne $rev) { throw '版本不符' }
py -3.14 -m venv "$pair\.venv"
$py = "$pair\.venv\Scripts\python.exe"
& $py -m pip install -r "$pair\requirements.txt" libusb-package
if ($LASTEXITCODE) { throw '依赖未安装完整' }
New-Item -ItemType Directory -Path $state | Out-Null
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
icacls.exe $state /inheritance:r /grant:r "*$($sid):(OI)(CI)F"
if ($LASTEXITCODE) { throw '请先修复目录权限' }
& $py -c "import getpass,pathlib,sys; t=getpass.getpass('SDK token: ').strip(); assert t and not any(x.isspace() for x in t); (pathlib.Path(sys.argv[1])/'sdk_token').open('x',encoding='utf-8').write(t)" $state
if ($LASTEXITCODE) { throw '令牌未保存' }
~~~

从 [Gadget 开发者页面](https://gadgets.muse.ai/) 登录本人账号获取 SDK Token，在本机隐藏提示中输入。文件名是 `sdk_token`，无扩展名。不要在聊天、截图、命令历史或 Git 里留下内容。

### 3.2 备份和临时切换驱动

有备用蓝牙适配器时优先用备用设备。只有内置蓝牙时先准备触控板、笔记本键盘或有线输入。切换后蓝牙耳机、鼠标、跨设备剪贴板可能暂时断开。以下步骤只针对硬件 ID 已经确认的蓝牙控制器。

1. 打开设备管理器，找到物理蓝牙控制器。记录“详细信息 → 硬件 ID”中的 VID 和 PID、原服务、驱动提供商、版本、INF 名称。不要选择 Wi-Fi 网卡、USB 根集线器、耳机或虚拟枚举器。
2. 在**管理员 PowerShell** 用下方命令列出驱动。在目标设备的匹配项中确认本机实际的第三方 INF，包含相关厂商扩展。示例会为每个包单独导出并检查。系统内置驱动如没有第三方 INF，应先核实系统恢复手段。没有可靠备份时不要动唯一蓝牙设备。

~~~powershell
pnputil.exe /enum-devices /class Bluetooth /connected /drivers
$backup = Join-Path $env:LOCALAPPDATA ('BleBackup-' + (Get-Date -Format yyyyMMddHHmmss))
New-Item -ItemType Directory -Path $backup | Out-Null
$names = (Read-Host '输入已核实的 oem 数字.inf 名称，多个用英文逗号分开').Split(',')
foreach ($raw in $names) {
    $inf = $raw.Trim()
    if ($inf -notmatch '^oem\d+\.inf$') { throw 'INF 名称错误' }
    $dest = New-Item -ItemType Directory -Path (Join-Path $backup $inf)
    pnputil.exe /export-driver $inf $dest.FullName
    if ($LASTEXITCODE -or !(Get-ChildItem $dest.FullName -Filter *.inf -Recurse)) {
        throw '驱动备份不完整，请停止'
    }
}
Get-ChildItem $backup -File -Recurse | Get-FileHash | Format-Table -AutoSize
$backup
~~~

3. 记下备份路径。退出依赖蓝牙的厂商协同程序，保存工作。在 [Zadig 官网](https://zadig.akeo.ie/) 下载工具，管理员打开，选 **Options → List All Devices**。按 VID/PID 二次核对，右侧只选 **WinUSB**，执行 **Replace Driver**。
4. 安装提示成功后，确认该设备实际使用 WinUSB。若提示拒绝访问、仍为原驱动或需要重启，先关闭占用程序，按 Windows 提示重启再检查。不要反复替换、不强制终止系统服务。部分设备需要厂商固件，单台成功不能保证其他型号也能工作。

### 3.3 配对并立刻恢复

回到普通 PowerShell。即使重启过，下方也会重新设置路径。

~~~powershell
$pair = Join-Path $env:LOCALAPPDATA 'MuseBleTool'
$state = Join-Path $env:LOCALAPPDATA 'MuseBlePrivate'
$py = "$pair\.venv\Scripts\python.exe"
$usb = Read-Host '输入目标蓝牙的 VID:PID，两边各四位十六进制'
if ($usb -notmatch '^[0-9a-f]{4}:[0-9a-f]{4}$') { throw 'USB ID 格式错误' }
& $py "$pair\pair_bumble.py" "usb:$usb" --state-dir $state --timeout 600
if ($LASTEXITCODE) { throw '配对未完成，先恢复蓝牙' }
foreach ($n in 'identity.json','pairing.json','sdk_token') {
    if ((Get-Item -LiteralPath (Join-Path $state $n) -ErrorAction Stop).Length -lt 1) {
        throw "缺少有效文件 $n"
    }
}
~~~

脚本提示后按回车广播。在手机 Muse 设备配对页选择与屏幕一致的 `MuseGadget…`，按提示确认。若出现网络选择，选用当前连接。看到配对完成并通过回读校验后，退出配对进程。

**成功或失败都恢复蓝牙。** 在设备管理器的通用串行总线设备中，用相同 VID/PID 找回设备。优先回退驱动或从兼容驱动列表重新选原驱动。若需移除，只移除这次确认生成、专属于目标设备的临时驱动包，保留系统 WinUSB 与厂商包。扫描硬件改动。原包缺失时用管理员命令 `pnputil.exe /add-driver "备份目录\*.inf" /subdirs /install`，按提示重启。核对驱动版本、服务、设备状态、蓝牙开关及实际连接，再打开之前退出的协同软件。详见 [Microsoft PnPUtil 说明](https://learn.microsoft.com/en-us/windows-hardware/drivers/devtest/pnputil-command-syntax)。

<a name="migrate"></a>

## 4　安装桥，并迁移三份凭据

### 4.1 登录和安装

在 Windows OpenSSH 里使用单独的 SSH 密钥，私钥留在电脑。先在可信控制台核对主机地址、端口和 ED25519 指纹。只有首次连接显示的指纹一致才确认，后续要求严格匹配。没有专用密钥可用下面的方式建立，按提示设置口令。服务器管理者只需要公钥文件的一行。

~~~powershell
[IO.Directory]::CreateDirectory((Join-Path $HOME '.ssh')) | Out-Null
$key = Join-Path $HOME '.ssh\wechat-bridge'
if ((Test-Path $key) -or (Test-Path "$key.pub")) { throw '已有密钥，请复用或更换名称' }
ssh-keygen.exe -t ed25519 -f $key -C 'wechat-bridge'
if ($LASTEXITCODE) { throw '密钥未生成' }
Get-Content -LiteralPath "$key.pub"
~~~

把公钥加到目标用户 SSH 设置后，回到本指南的 Windows 仓库根目录再运行下段。先在私有终端完成首登核验，禁止关闭主机密钥检查。使用同一 Linux 用户完成以下全部命令。SSH 会话内只在安装系统包时需要管理员权限。

~~~powershell
$key = Join-Path $HOME '.ssh\wechat-bridge'
$server = Read-Host '输入 Linux用户名@主机名'
$port = [int](Read-Host '输入 SSH 端口')
if ($server -notmatch '^[a-z_][\w.-]*@[a-z0-9][\w.-]*$' -or $port -lt 1 -or $port -gt 65535) { throw '请检查地址和端口' }
ssh.exe -o IdentitiesOnly=yes -o StrictHostKeyChecking=ask -i $key -p $port $server
~~~

Ubuntu 服务器上先安装系统包。普通用户可在两条 apt-get 前加 sudo。若已有同名目录，先检查旧实例。脚本固定使用当前用户的主目录，建议另选专用 Linux 用户，避免状态冲突。

~~~bash
apt-get update
apt-get install -y git ca-certificates python3-venv tmux ffmpeg libgomp1
~~~

~~~bash
(
  set -eu
  umask 077
  cd "$HOME"
  mkdir wechat-bridge
  cd wechat-bridge
  git clone https://github.com/cdle/wechat-muse-bridge.git repo
  rev=03ea050124a2d686b6da4ce6134effa7f46b9518
  git -C repo checkout --detach "$rev"
  test "$(git -C repo rev-parse HEAD)" = "$rev"
  python3 -m venv .venv
  .venv/bin/python -m pip install './repo[dev]'
  .venv/bin/python -m pip check
  .venv/bin/wechat-muse-bridge --help
)
~~~

可在服务器上执行 `(cd ~/wechat-bridge/repo && ../.venv/bin/python -m pytest -q)`。本次全量结果为 293 通过、2 失败。[查看复测命令与失败项](docs/troubleshooting.md)。后续运行需要虚拟环境和状态目录，两者都要保留。

### 4.2 只传三份文件，不打包整个目录

在刚才的 SSH 终端输入 `exit` 返回原 PowerShell，保留 `$server`、`$port` 和 `$key`。以下 Python 脚本用 SSH 传输二进制，不依赖 SFTP。远端独占创建 `~/wechat-state/muse`，已有状态会停止，不合并或覆盖。必须确认允许这三份敏感文件进入目标服务器及其可能的备份。若本地有撤销标记，停止迁移，回到官方配对流程。

~~~powershell
$state = Join-Path $env:LOCALAPPDATA 'MuseBlePrivate'
$py = Join-Path $env:LOCALAPPDATA 'MuseBleTool\.venv\Scripts\python.exe'
& $py -I -B .\scripts\transfer.py $state $key $port $server
if ($LASTEXITCODE) { throw '传输未核验，请查明原因后再继续' }
ssh.exe -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -i $key -p $port $server
~~~

成功标志为 `3/3 verified`。如果远端提示已存在，先查清是否已有正在运行的身份，勿用强制覆盖。不要在两端同时运行同一 Gadget 身份。服务器以后可能刷新认证状态，旧副本不保证能直接回滚。

### 4.3 准备 Linux 端的两个脚本

回到本仓库页面，点 **Code → HTTPS** 复制本指南的公开克隆地址。为确保两端一致，在服务器使用与 Windows 相同的版本。请核对仓库归属，避免粘贴陌生人提供的仓库地址。命令会在主目录新建独立目录，不会将运行凭据放入仓库。

~~~bash
(
  set -eu
  umask 077
  cd "$HOME"
  read -r -p '粘贴本指南的 GitHub HTTPS 克隆地址：' guide
  case "$guide" in
    https://github.com/*/wechat-muse-deployment-guide.git) ;;
    *) echo "请检查仓库地址"; exit 1 ;;
  esac
  git clone --depth 1 --branch v1.0.0 "$guide" wechat-guide
  for name in bridge_ctl.py status.py; do
    test ! -e "wechat-state/$name"
    install -m 600 "wechat-guide/scripts/$name" "wechat-state/$name"
  done
)
~~~

<a name="subscribe"></a>

## 5　先验证 Muse 专用会话

以下都在服务器 Bash 中执行。将会话 UUID 存入仅当前用户可读写的配置，避免放在命令行参数、公开日志和代码仓库里。

~~~bash
(
  set -eu
  umask 077
  cd "$HOME/wechat-state"
  python3 -I -B - <<'PY'
import getpass, uuid
from pathlib import Path
sid = str(uuid.UUID(getpass.getpass('Muse session UUID: ').strip()))
with Path('bridge.env').open('x') as f:
    f.write('MUSE_SESSION_ID=' + sid + '\nMUSE_BACKEND=gadget\n')
    f.write('DEVICE_TOOLS=off\nMCP_ENABLED=off\nBRIDGE_DEBUG=0\nPUSH_PORT=0\n')
PY
)
~~~

在接入微信前单独检查 Muse 授权。该命令使用上游的会话订阅接口，不发消息，不打印事件内容，退出时断开连接。

~~~bash
"$HOME/wechat-bridge/.venv/bin/python" -I -B "$HOME/wechat-state/bridge_ctl.py" probe
~~~

看到 `Muse subscription OK` 再继续。如果超时，先检查系统时间、网络对 WSS 的支持、凭据和会话 UUID。普通网页可以打开不代表会话订阅能够成功。

<a name="switch"></a>

## 6　绑定微信、启动与回滚

**切换前检查。** 第一次部署、没有旧桥的读者可直接扫码。已有旧桥时，先确认没有待处理或发送中的任务，暂停旧轮询任务，确认心跳停止推进。保留旧登录状态、游标、去重记录和配置。暂停期间定时提醒可能延迟。不要让两个程序同时轮询同一微信登录态。

### 6.1 扫码一次

在可信的私人 SSH 终端执行。这里使用上游提供的终端二维码。不要录屏、重定向终端输出或分享二维码链接。

~~~bash
"$HOME/wechat-bridge/.venv/bin/python" -I -B "$HOME/wechat-state/bridge_ctl.py" login
~~~

用准备接收消息的微信账号扫码，在手机确认绑定。如需验证码，只在登录终端输入。若二维码太宽，缩小终端字体并加宽窗口。部分响应会在私有目录 `~/wechat-state/wechat/login_qr.png` 生成临时图片。登录完成应显示 `One owner pinned`。若没有返回主人 ID，保持停机，查明登录状态，不能开放给所有人。重新绑定有可能让旧凭据失效。

### 6.2 后台运行

~~~bash
tmux new-session -d -s wechat-main -c "$HOME/wechat-state" \
  'umask 077; exec "$HOME/wechat-bridge/.venv/bin/python" -I -B "$HOME/wechat-state/bridge_ctl.py" run'
~~~

新桥使用私有配置和进程文件锁。tmux 名已存在时先核查原进程。窗口关闭与主机停机的影响不同，退出 SSH 后 tmux 通常仍运行，主机重启后需重新执行本节命令。

### 6.3 健康检查

等待约 20～35 秒再检查。首个心跳可能处于 `starting`。单看 `ok` 或 tmux 会话存在都不够。

~~~bash
tmux has-session -t '=wechat-main'
python3 -I -B "$HOME/wechat-state/status.py"
~~~

正常时两端连接都为真。空闲时队列和状态未明的消息数应归零。若有发送结果不明的记录，先核对手机，避免重复通知。不要直接清空队列。

### 6.4 需要回滚时

先暂停指向新会话的定时投递，等在途消息结束。确认 tmux 会话名和目标进程后，在该会话中按 Ctrl+C，或执行 `tmux send-keys -t '=wechat-main' C-c`。确认进程退出且心跳停止，再按原配置恢复旧轮询和任务投递。若旧登录凭据已失效，按旧桥方式重新扫码。保留双方状态以便排查，避免两端抢消息。回退微信登录与重新进行蓝牙配对是两个独立操作。

<a name="verify"></a>

## 7　验收、主动通知和常驻恢复

| 要验证什么 | 怎么做 | 通过标准 |
|---|---|---|
| 双向聊天 | 从微信目标账号给 ClawBot 发一条无隐私的短句，如“请只回复测试通过” | 手机看到一条对应回复，专用会话同步，主会话没有同一条消息 |
| 主动推送 | 首次微信对话后，在 Muse 建一个仅执行一次的短提醒，投递目标选同一个专用会话。期间微信不再发消息 | 微信入站计数不变，出站增加，且手机收到唯一测试文本。仅标记 sent 不等于用户已读 |
| 定时提醒与日报 | 验证通过后，把原任务的最终消息投递到专用会话。保留原任务、频率、游标和去重，关闭旧脚本的重复发送 | 在下一次实际触发时核对一次且仅一次。没有新事项就不发的任务不要用空轮次证明成功 |
| 跨时段可用性 | 记录连续 24 小时的心跳、断线、恢复和实际消息样本。长时间静默后再做一次主动测试 | 区分空闲时的可达性、微信会话时效和服务器暂停。不能靠一次短测推断全天可用 |
| 故障恢复 | 等自然故障或安排授权维护窗口，分别验证桥进程退出和整机停止 | 主机、进程、两端连接均恢复。旧消息没有重复转发，能收发新消息 |

有些任务系统只保存任务输出，不向会话投递新消息。要确认提醒正文确实成为指定会话里的助手消息。若没有可选投递目标，任务系统需要另行适配。上述方案未开启本地推送 HTTP 服务。

<a name="alerts"></a>

### 主动提醒与日报

**能聊天，却收不到日报？** 先打开 Muse 专用会话，查看预定时间后有没有出现日报正文。

- **没有正文**　检查任务的投递目标。运行记录里显示成功，可能只说明任务生成了结果。
- **有正文**　确认它是专用会话里的助手消息，再按第 6.3 节用 [status.py](scripts/status.py) 核对两端连接、发送计数和结果不明的队列。重试前先看微信是否已经收到。

## 8　排错与反馈

[查看已知失败测试、停机恢复和清理建议](docs/troubleshooting.md)。遇到问题请提供系统大版本、桥版本、复现步骤和脱敏后的报错类型。不要把微信登录码、原始日志、私钥、令牌、会话 ID 或服务地址放到公开 Issue。

感谢 [cdle/wechat-muse-bridge](https://github.com/cdle/wechat-muse-bridge)、[mayaakarin/muse-gadget-windows-ble-pairing](https://github.com/mayaakarin/muse-gadget-windows-ble-pairing)、[Bumble](https://github.com/google/bumble) 和 [Muse Gadget SDK](https://github.com/meta/muse-gadget-sdk) 的维护者。各上游项目适用各自的许可证。详见[版权与许可说明](LICENSE)。
