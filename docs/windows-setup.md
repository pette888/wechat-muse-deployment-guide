# Windows V14 本机分析部署

本模块连接本机 Alpha、隐私模型和 Muse。Windows 分析设备和 Linux 微信收发设备各自配对。没有可用的收发桥时，请先按[主指南](../README.md)和 [Linux 部署说明](linux-setup.md)完成微信双向收发，并让 ClawBot 给本人发来一条回复。建议仅在自己有权管理的 Windows 账户和电脑上执行。

## 给部署助手的命令

从同一版仓库根目录运行。可把 `D:\MuseBridge` 换成短的本机独立路径。不要把运行目录放在仓库中，也不要在运行目录中存放仓库。默认使用 `D:\Alpha\Alpha.exe`，实际安装位置不同就给每条 Windows 分析命令加相同的 `--alpha-exe "E:\Apps\Alpha\Alpha.exe"`。

```powershell
python -I -B -X utf8 scripts/windows_setup.py --root "D:\MuseBridge" --json
```

默认只核验文件、已有安装的本机保护、启动配置和健康状态。不联网、不写配置、不启动桥接服务或打开授权窗口。检查已有安装时，会在当前用户的隔离子进程中核对本机加密绑定。它只向调用者返回结果。

取得本人的部署授权，并完成下述准备后执行。中途中止后，先用上面的只读命令确认当前阶段，再重复下面的命令。

```powershell
python -I -B -X utf8 scripts/windows_setup.py --root "D:\MuseBridge" --apply --json
```

| 退出码 | status | 助手下一步 |
|---|---|---|
| 0 | `ready` | 进入微信实收与定时任务核验 |
| 2 | `invalid` | 核对本机盘符、命令与路径，不传秘密参数 |
| 3 | `pending` | 根据 `step` 补依赖、等本人在本机窗口授权或等预热，完成后只读检查 |
| 4 | `blocked` | 保留现场，核查冲突、权限、文件完整性或配对状态，不自动删除、覆盖或循环重试 |

只将单行 JSON 交给助手，字段为 `status`、`step`、`message` 和布尔值字典 `checks`。请勿让助手查看授权窗口、截图、原始日志、设备凭据、聊天记录或剪贴板。

## 先备齐环境

- 使用当前用户的普通交互桌面、固定磁盘和 NTFS 权限。需要 64 位 CPython 3.12 或更高版本，包含 Tk、venv、pip，系统自带 Windows PowerShell 5.1、ScheduledTasks 模块和 .NET Framework 4.x 的 64 位 C# 编译器。建议从短路径运行，避免 Windows 路径长度限制。部署工具不请求提升权限。
- 本人登录微信并启动可信的 Alpha。按自己需要启用本机 API 和消息推送，地址为 `127.0.0.1:5031`。运行时会核对监听进程路径，工具不修改 Alpha 设置。Alpha 自身推送范围仍生效。
- 在同一个运行根目录先完成 NPU 模块。用 `python -I -B -X utf8 scripts/npu_setup.py --root "D:\MuseBridge" --apply --json`，确认 `checks.inference` 为真。本模块复用 NPU 依赖锁校验文件和解释器，再通过常驻进程心跳确认千问和 Guard 实际就绪。仅升级模型文件不会替换正在运行的桥。已有安装若显示 `source` 或 `conflict`，使用原管理入口核对版本，保留现有安装清单和配对。仅允许已校验的同级 3.12.14 解释器联接。
- 未配对时，按主指南准备 [Windows BLE 工具](https://github.com/mayaakarin/muse-gadget-windows-ble-pairing/tree/8cf4ed0df7c04cf3a7bcd66aecbd14045db5c6d5)。运行根目录中应有 `tools\muse-ble\pair\pair_bumble.py`、同目录的 `musegadget\` 和 `.venv\Scripts\python.exe`。配对虚拟环境要包含社区工具依赖及 Tk，不能另装同名 SDK。11 个配对源文件按 `local-bridge/v6_pair_hashes.json` 统一为 CRLF 后在内存中比对摘要。不要把 Linux 收发设备的凭据复制到此处。
- 当前内置分析配对入口只支持一个已启动的 Intel USB 蓝牙设备 `8087:0033`，原驱动服务为 `bthusb`。其他蓝牙型号需另行适配。临时驱动会中断蓝牙，请先准备有线输入设备或触控板。安装器不会自动切换驱动。

## 本人需要在本机处理的窗口

1. **独立配对。** 在配对窗口输入本人的 Gadget SDK Token。确认准备后，在允许的配对时间内按主指南执行临时 WinUSB 切换，等窗口显示广播名，在手机 Muse 中核对并添加该设备。结束后恢复系统蓝牙驱动，必要时继续 `--apply`。已经配对的安装会复用其独立设备。
2. **Alpha 和回流。** 在本机遮罩框输入 Alpha Token，选择本人微信账号。按需单独同意全账号历史同步，默认不启用。选择已经收到机器人回复的 ClawBot 私聊，核对重名。程序检查最近 50 条返回记录中的入站消息，保存会话和消息标识的摘要。回流会话不进入自动分析。
3. **分析范围。** 在本机选择器加载会话。希望全量读取时，清空搜索后点“全选当前列表”，核对已选数，再勾选“以后新会话自动加入”和所需的断线补查。可以只选部分会话。默认不替你同意任何范围。获准的新增内容和附近上下文经本机处理后可进入 Muse 云端。隐私模型可能漏判。手动查询、本机历史和导出开关各有独立范围。
4. **本人提醒出口。** 有本机加密候选项时无需手输。否则将 Linux 收发桥的 `MUSE_SESSION_ID` 对应的专用旁聊 UUID 输入本机遮罩框。程序用已配对实例只读检查旁聊是否存在，禁止把分析会话当作投递目标。旁聊存在无法单独证明最终收件人，请本人核实与已绑定收发桥一致。脚本不会自动发送测试消息。
5. **启动。** 在本机窗口确认当前用户的登录任务和托盘自启。程序注册或复用 `Muse-Alpha-Review-V13`，启动 `Liuli.exe --tray`，最多等待约 90 秒核对在线状态。实际分析启动后可以产生正常提醒。没有建立或修改任何云端定时任务。

## 收件配置可选接口

主部署程序可将仅含标准小写 UUID4 的 ASCII 字节（无换行）以 Windows DPAPI CurrentUser 保护，不加额外熵。新建在运行根目录下 `outputs\data\muse-setup-private\personal-session.dpapi`，上级私有目录只允许当前用户和 SYSTEM 访问。禁止覆盖已有文件、接受链接或经命令行传入 UUID。安装器仅在尚无正式收件绑定时读取候选项，仍要求本人在本地窗口核对并确认用途。取消时不写入正式绑定。已有正式绑定保持不变。候选项由提供方管理。

## 确认状态和恢复

- `step=health` 时先等待预热，再只读重查。脚本核对近期托盘状态、绑定的审阅心跳、千问 NPU、Guard、回流、即时与兜底及未确认项。若仍有缺口，使用应用目录的 `v13_service.ps1 -Mode status` 查看本机摘要。不要重配设备或盲目重发。
- `step=paused` 时维持暂停。已有安装需要人工调整范围时，在应用目录按 `pause`、等待进程释放锁、`edit`、`resume` 的顺序使用 `v13_service.ps1 -Mode`。恢复和修改范围都需要本人决定。要停用兼容文件接口，还需从托盘退出并关闭相应登录启动项。
- `step=ble_attempt` 表示配对已开始但本机未确认完成。先恢复原驱动，并在 Muse 和本机核实设备状态。保留原标记，不要删除标记重新生成设备。如果更早的安装缺少本工具的清单，或运行入口属于其他版本，工具会拒绝接管。
- 同一版本、同一路径再次运行时，复用匹配的设备、授权和服务。不同版本不自动升级，不清空数据。应用位于 `outputs\data\Muse-Alpha-V13-Release\app-V14-local`，旁边是受保护的 `sdk-env` 和 `private`。兼容资料位于 `outputs\data\Muse-Alpha-V3\private`，交换目录为 `temp\Muse-Alpha-V3`。V3 和 V13 为兼容目录或任务名。
- **最后确认微信实收。** 按主指南独立核对本人微信会话中的提醒、十分钟任务是否重复、晚间日报实际抵达。新部署还需为 Muse 配好受限文件接口和定时读取任务，参阅应用目录中的 `Muse.txt`。本模块的 `ready` 只代表本机状态通过。

## 来源与离线验证

运行时从 [Muse Gadget SDK 固定提交](https://github.com/meta/muse-gadget-sdk/tree/7765e008f105eab11b27c8b041e99f8701c60d64/linux) 提取 48 个经内容摘要校验的 Python 源文件，不运行上游安装脚本。Windows 适配层只使用连接接口。独立虚拟环境按脚本中的 `WHEELS` 固定五项依赖版本，使用二进制轮包。第三方代码、模型、驱动及依赖各自遵循其上游许可。仓库不附带个人环境或凭据。

```powershell
python -I -B -X utf8 scripts/test_windows_setup.py
```

测试使用临时目录、虚构记录和进程替身，拦截外网和进程启动。它不执行蓝牙配对、计划任务、真实账号授权、NPU 推理或微信发送。
