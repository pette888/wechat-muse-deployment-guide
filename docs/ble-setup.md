# Windows 蓝牙工具与首次收发配对

两座桥可以共用蓝牙配对工具，各自需要独立的设备身份。以下命令在完整仓库根目录、本人 Windows 普通用户桌面执行。请使用带 Tk、venv 和 pip 的 Windows x64 CPython 3.12 至 3.14，运行目录放在仓库、同步盘和共享目录之外。

## 先确定是否需要配对

| 已有情况 | 下一步 |
| --- | --- |
| Linux 收发桥已经绑定或正在运行 | 跳过收发配对和迁移。需要首次配对分析桥时只准备工具。 |
| 已有独立收发身份，Linux 提示 `transfer` | 保留旧身份，按[迁移指南](manual.md#migrate)用原目录操作。不要创建新设备。 |
| Linux 提示 `transfer`，确认从未配过收发设备 | 先准备工具，再按下文在本人窗口首次配对。 |
| 本机分析桥已有身份 | 保留原身份，跳过分析配对。不要将分析身份转给服务器。 |
| 本机分析桥尚未配对 | 只准备工具，后续由 `windows_setup.py` 在独立流程中处理。 |

脚本不会连接 Linux 核实旧身份，也不会搜索其他磁盘上的历史凭据。部署助手需要先核对 Linux 阶段和用户确认的旧设备情况。遇到绑定异常、撤销或不完整记录，请先核查，避免重复配对。

## 只准备工具

```powershell
python -I -B -X utf8 scripts/ble_setup.py --root "D:\MuseBridge" --json
python -I -B -X utf8 scripts/ble_setup.py --root "D:\MuseBridge" --apply --json
```

第一条只读检查。第二条准备 `<root>\tools\muse-ble\pair` 和其下的 `.venv`，检查依赖导入与 TLS。两条命令都不会切换驱动、广播设备或打开配对窗口。首次准备需要访问 GitHub 原始文件和 PyPI。

采用[固定版 Windows BLE 工具](https://github.com/mayaakarin/muse-gadget-windows-ble-pairing/tree/8cf4ed0df7c04cf3a7bcd66aecbd14045db5c6d5)。核对 [11 个配对源码文件](../local-bridge/v6_pair_hashes.json)、上游 LICENSE 与 requirements.txt。按[已锁定的依赖及 SHA-256](../scripts/ble-requirements.txt)先下载 wheel，再离线安装至独立虚拟环境。已有环境核对版本目录与模块来源，必须使用本人信任的运行目录。脚本不更改系统 Python 或系统驱动。

## 仅为新的微信收发桥配对

1. 按[手动指南 3.2](manual.md#pair)核实控制器和原驱动，做好恢复准备。优先选择备用 USB 蓝牙适配器，保留有线输入。本人按指南临时切换选中设备至 WinUSB，记下对应 VID 和 PID。此脚本不负责换驱动。若运行分析桥，请先核对分析配对代码支持的控制器型号。
2. 在普通权限的桌面运行下方命令。本人在私密窗口确认没有旧收发身份，输入控制器 VID:PID 和来自 [Muse Gadget](https://gadgets.muse.ai/) 的 SDK Token。不要将令牌发给 AI、写进命令或共享窗口。手机 Muse 中核对窗口显示的设备名再确认。如提示选择网络，选当前连接。
3. 成功与失败都按手动指南 3.3 恢复原驱动。配对完成后确认设备状态、原服务、驱动版本和实际连接，再在窗口点确认。程序只检查所选设备已启动且退出 WinUSB，原驱动型号与实际连接由本人核对。若中途重启，用同一命令继续。已有配对成功标记时仅确认恢复。
4. 收发配对成功且恢复确认后，脚本返回 `status=ready`、`step=messaging`、`checks.messaging=true`。三份明文文件保存在受限目录 `D:\MuseBridge\private\messaging\muse`，文件为 `identity.json`、`pairing.json` 和 `sdk_token`。访问控制限本人和 SYSTEM。请使用本地支持 Windows ACL 的磁盘，保护整个运行目录。脚本不会上传文件。

```powershell
python -I -B -X utf8 scripts/ble_setup.py --root "D:\MuseBridge" --messaging --apply --json
```

随后再次确认 Linux 仍停在 `transfer`。经本人明确授权、核对 SSH 目标和主机指纹后，按[迁移指南](manual.md#migrate)运行 `scripts/transfer.py`，把该指南中的 `$state` 指向上面的 `muse` 目录。只迁移指定的三份文件，收到 3/3 校验成功后继续 [Linux 安装](linux-setup.md)。迁移后不要同时运行 Windows 上的这一份收发身份。

## 给部署助手的返回值

- 退出码 0 表示请求的步骤完成。只有 `checks.kit=true` 表示本次检查过工具，只有 `checks.messaging=true` 表示检测到完成标记与三份文件。已保存的身份只检查元数据，仍需通过 Linux 实际订阅确认可用。
- 退出码 2 表示参数或路径错误。退出码 3 表示缺少条件或需要本人操作。按 `step` 处理 `missing`、`messaging`、`restore`。没有 `--apply` 时不会安装或打开窗口。
- 退出码 4 表示校验、权限、驱动、环境或既有状态异常。出现 `partial` 或 `rejected` 时保留所有文件，恢复原驱动并私下核查。不要清空目录、不断重试、尝试替代身份或向 AI 发送凭据。
- 离线测试命令为 `python -I -B -X utf8 scripts/test_ble_setup.py`。测试使用模拟文件、控制器与配对响应，不验证实际硬件、SDK 凭据或微信收发。
