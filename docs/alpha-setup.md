# Alpha 0.5.0 准备与复用

常规安装从[统一入口](../AGENTS.md)开始，下面是单独排查 Alpha 时使用的方法。统一入口在本人确认后可打开已校验的安装向导。

## 两处 AI 各用什么接口

[Alpha 的 AI 助手](https://github.com/Alpha-zua/alpha-releases#ai-助手)会把按需读取的资料交给用户配置的模型，可用于问答、总结和记忆。[0.5.0 的公开 HTTP 接口](https://github.com/Alpha-zua/alpha-releases/blob/v0.5.0/docs/api/http-api.md)提供会话、消息、推送状态和消息订阅等能力，未列出让本地模型在推送前逐条脱敏的专用接口。这里由桥订阅消息，交给[本机 NPU 进程](../local-bridge/v14_npu.py)，再由[隐私处理模块](../local-bridge/v14_privacy.py)核实片段。配置 Alpha 的聊天模型不等于启用这条流程。

## 单独使用本模块

本模块供 Windows 10/11 x64 使用。已经安装 Alpha 时先复用现有程序。脚本只检查程序路径、版本、安装结构以及本机监听进程，不读取微信内容和令牌，不更改 Alpha 设置，不启动、停止、升级或降级任何客户端。

## 默认只检查

从仓库根目录执行，使用 64 位 Python 3.12 或更高版本。所有模块共用同一个运行根目录。

```powershell
python -I -B -X utf8 scripts/alpha_setup.py --root "D:\MuseBridge" --json
```

已运行的 Alpha 优先。程序未运行时，查常用安装位置和 Windows 卸载信息。如果 Alpha 装在其他目录，可加 `--alpha-exe "E:\Apps\Alpha\Alpha.exe"` 指定已有的可信程序。该参数只用于定位，不指定安装目标。

| step | 退出码 | 下一步 |
|---|---|---|
| `ready` | 0 | 当前 Alpha 0.5.0 进程与本机端口匹配，进入 [Windows 分析部署](windows-setup.md) |
| `prepare` | 3 | 没有找到现有安装，确认确实需要后再加 `--apply` |
| `install` | 3 | 已验证安装包，等待本人打开安装向导 |
| `start`、`api` | 3 | 本人打开程序、登录微信、授权并启用接口后复查 |
| `selection`、`alpha_exe` | 3 | 本机核实可信安装位置，补充或修正 `--alpha-exe` |
| `download` | 3 或 4 | 核对网络和官方发布页。不要绕过下载地址检查 |
| 参数或平台不符 | 2 或 3 | 使用本机固定盘、完整绝对路径和指定的解释器参数 |
| `listener`、`version`、`client`、`installer` 等冲突 | 4 | 停止自动部署，保留原文件和程序，核查端口归属、版本及散列 |

`ready` 表示程序版本和监听位置符合本桥接要求。现有安装的版本信息无法独立证明发布者身份。请优先使用本人从官方渠道安装的程序。账号状态、实际推送和后续消息送达需要分开验证。

## 缺少时准备安装包

```powershell
python -I -B -X utf8 scripts/alpha_setup.py --root "D:\MuseBridge" --apply --json
```

只有未发现安装时才从官方 GitHub 发布页下载 [Windows x64 安装器](https://github.com/Alpha-zua/alpha-releases/releases/tag/v0.5.0)，核对 SHA-256 后放到运行根目录的 `tools\alpha\Alpha-0.5.0-x64-Installer.exe`。相同安装包会复用，散列不符立即停止。下载使用 NTFS 目录并保留 Windows 互联网区域标记。工具不会启动安装器、修改系统权限或代替本人确认系统提示。

若自动准备失败，在[官方文件清单](https://github.com/Alpha-zua/alpha-releases/releases/expanded_assets/v0.5.0)核对文件。固定选择 `Alpha-0.5.0-x64-Installer.exe`。同一版本的 `Setup.exe` 是另一份文件，散列不同。该发布清单未列出 Windows 便携版。

```text
SHA-256  6e49a7038a0aa3cd42f3d04c4f96172908f5e697ef6f746df5b86081b0ef1886
```

若直接从官方发布页下载，可用 PowerShell 的 `Get-FileHash -Algorithm SHA256 -LiteralPath "安装包绝对路径"` 对照上面的值。校验未通过不要运行。

## 本人在本机完成授权

1. 需要新安装时，本人打开已核验的安装包，按向导操作。已有可信安装则保持原程序和配置。
2. 保持电脑版微信已登录。按 [Alpha 官方说明](https://github.com/Alpha-zua/alpha-releases#下载与安装)确认自己的账号、数据目录和使用授权。
3. 在 Alpha 的“设置 → 接口与集成 → 本机 HTTP API”确认端口为 `5031`，仅监听 `127.0.0.1`。按[官方接口说明](https://github.com/Alpha-zua/alpha-releases/blob/main/docs/api/http-api.md)保存并启动，再开启主动推送并应用。已有设置保持不变，除非本人决定处理冲突。应用锁定时先由本人解锁。
4. 重复只读检查。半途无需重装。Alpha 的访问令牌仅在后续 Windows 模块的本机遮罩窗口输入，禁止提交给 AI、命令行或日志。

## 主调程序与离线测试

主调程序可在 `ready` 后调用 `alpha_setup.ready_exe(root, explicit=None)` 重新核对并取得本机路径。将返回值私下传入 Windows 模块的 `--alpha-exe`。默认路径 `D:\Alpha\Alpha.exe` 才可省略。对话中只交换单行 JSON 的 `status`、`step`、`message`、`checks`，不要公开个人路径或完整命令行。

```powershell
python -I -B -X utf8 scripts/test_alpha_setup.py
```

测试使用虚构程序、安装包和端口状态。测试期间禁止真实网络、程序启动及注册表访问。
