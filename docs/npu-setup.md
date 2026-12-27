# 在 Windows 上准备千问和 AstrLink Guard

这一步给本地微信桥准备 Intel NPU 推理环境。它不会启动微信桥、修改 Alpha、配对、读取聊天或发送消息。NPU 在本机处理文本，之后桥会按授权把处理后的内容交给 Muse。模型可能漏掉敏感信息，部署自检只覆盖少量虚构样例。

## 从仓库根目录运行

使用你信任的完整仓库和自己的专用目录。要求 64 位 Windows、64 位 CPython 3.12 或更高版本，以及 OpenVINO 能识别的 Intel NPU 和驱动。使用普通用户身份。所有 Windows 安装步骤使用相同的 `--root`。不要预先创建模型子目录。

先只读检查。这个命令不联网、不写安装目录，也不调用 NPU。

```powershell
python -I -B -X utf8 scripts/npu_setup.py --root "D:\MuseBridge" --json
```

确实要安装或复用已有环境并验证硬件时运行以下命令。首次下载约 2.03 GB，含约 149 MB 的 Guard 文件，安装前检查目标磁盘至少有 6 GiB 可用。首次导出和编译会花一些时间。

```powershell
python -I -B -X utf8 scripts/npu_setup.py --root "D:\MuseBridge" --apply --json
```

成功后应看到 `status=ready`、`step=verified` 以及 `checks.inference=true`。此时可继续 Windows 微信桥安装。只读检查成功时是 `step=checked`，此时 `checks.inference=false`，表示本次未运行推理。去掉 `--json` 可看简短中文提示。

| 退出码 | 含义与处理 |
| --- | --- |
| 0 | 本次请求的检查或部署已完成。部署助手须区分 `checked` 和 `verified`。 |
| 2 | 参数或路径错误。使用短的本地固定磁盘绝对路径，避开盘符根目录、网络盘和链接。 |
| 3 | 缺少环境、设备、空间或下载条件。首次出现 `missing` 时可执行 `--apply`。出现 `device` 时先检查 NPU 驱动。出现 `busy` 时等待另一次安装结束。 |
| 4 | 校验失败、路径冲突或子进程失败。不要覆盖旧目录或绕过校验。按 `step` 定位问题，必要时换一个全新的专用根目录重新安装。 |

## 两个模型怎么配合

同一个本地推理进程加载两套模型。安装器仅下载固定版本，运行时不依赖喜鹊的程序、缓存或模型服务。自动分析保留原来的授权、来源与收件人检查。

| 环节 | 实际处理 |
|---|---|
| 千问 | 在 Intel NPU 上标记敏感片段。只接受能与原文准确对齐的结果，无法核验的消息延后重试 |
| Guard | 补查姓名、邮箱、家庭地址等。输入连同特殊标记共 16 至 128 个词元时优先使用 NPU，其他长度使用本机 CPU。长文每段 510 个内容词元，相邻段重叠 128 个 |
| 本机规则 | 独立检查凭据、口述门禁码、链接和路径。公共日期、课程地点按上下文核实。只从原文和经核验的遮盖位置重建输出 |
| 重复处理 | 同一审阅实例、同一推理进程内，最多复用 128 条完全相同的预处理文本，最长 10 分钟。新增缓存只存随机密钥计算的摘要、位置和类别，不落盘。重启、模型降级或核验失败会清空旧结果 |

Guard 启动时比较 CPU 与 NPU 的预测，差异过大或加速推理异常时使用 CPU。Guard 整体不可用时，千问和固定检查继续生效，降级结果不加入双模型缓存。千问无法核验时仍会暂缓。两套模型都可能误遮或漏遮。

在运行目录用 `v13_service.ps1 -Mode status` 查 `npu_online` 和 `guard_online`。前者表示千问的 NPU 进程，后者表示 Guard 最近能正常返回。`guard_npu_ready` 表示 Guard 的加速设备已通过自检。查看 `guard_cpu`、`guard_npu`、`guard_hits`、`guard_errors` 的变化，区分实际推理、重复命中和异常。计数随审阅实例重建而重置。没有新消息时设备可以空闲。

## 安装和验证过程

- 目的目录为 `<root>\outputs\data\muse-pii-qwen-08b`。已有环境先检查解释器核心文件、依赖版本目录、模型文件、ONW 源文件和转换后的 19 个文件。只复用本人信任的环境，已有环境的依赖版本目录检查无法证明每个已安装文件都未被改动。
- 新装在同一磁盘的独立临时目录完成。按 [依赖清单](../scripts/npu-lock.json) 下载公开文件，逐个核对大小与 SHA-256。无需预装 uv、PyTorch、Ollama 或系统级模型服务。独立的 CPython 3.12.14 使用自带 pip 从已核验的本地 wheel 离线安装。不会给系统 Python 增加包。
- 先检查 OpenVINO 能否列出 NPU，再下载模型权重。文本导出器通过 ONW 直接读取 safetensors 中的 320 个语言模型张量，关闭视觉和多词预测，使用长度 1024、分段 1 和 4、主权重 Q4G128、DeltaNet Q8G128、注意力 Q8。导出时固定量化比例下限，并调整 L2 和 RMS 归一化以减少 FP16 下溢。转换结果须通过锁文件校验。
- 随后准备 Guard 的 FP32 图、外部权重、分词器和配置。已有兼容千问环境缺少 Guard 时，只读检查返回 `guard`，执行 `--apply` 时仅补齐这个模型目录。已有文件校验失败时停止，保留原文件。
- `--apply` 始终调用仓库中 [正式推理入口](../local-bridge/v14_npu.py) 的隔离子进程，通过标准输入依次传入普通会议通知、虚构验证码、同一条普通通知。要求两次普通文本原样返回，中间验证码被替成隐私占位符。同时让 Guard 标注虚构邮箱并验证精确位置和置信度。千问入口校验提示词、模型形状及各图实际运行在 `NPU.0`，不接受千问回退到 CPU 或 GPU。不会将测试正文或第三方命令输出写进 JSON。
- 新环境通过检查后才改名放到目标位置。失败时会清理本次的临时工作目录，重试可能需要重新下载。对已有环境运行推理可能写入本地编译缓存。若设备正承担实时过滤，先用只读检查，避免重复加载模型。

## 排查与维护

首次使用空编译缓存时，千问在同一个隔离进程内编译固定模型分段，检查设备并写入本地编译缓存。驱动变化后可能重新编译。请让当前检查完成，避免同时启动另一个推理进程。运行中的推理进程不允许联网或启动外部程序。

可选的[喜鹊隐私更新检查](../scripts/magpie_guard_watch.py)只访问 GitHub 和 Hugging Face 公开接口，比较喜鹊的隐私模块、Guard 版本和许可。需要时把脚本复制到自己的空目录，用 `python -I -B -X utf8 magpie_guard_watch.py` 执行。结果保存在同目录的 `latest.md` 和 `status.json`，发现变化时另存复核清单。该工具不会改模型、读微信或注册计划任务。升级前请用同一批虚构消息复核遗漏、误遮和耗时，再更新固定版本与校验值。

首次部署需要能访问 GitHub 发布文件、PyPI 文件站和 Hugging Face 及其 HTTPS 下载跳转。若 `download` 报错，先检查网络和磁盘。若 `graphs` 或 `smoke` 失败，保留原有环境，检查仓库文件是否是同一版本、驱动是否正常、设备是否有可用内存。不要将失败当成已完成脱敏，也不要让 AI 索取微信账号、聊天样本或密钥来诊断这一阶段。

以下命令仅运行隔离测试，不下载模型、不调用实际 NPU。它无法替代目标电脑上的 `--apply` 推理验收。

```powershell
python -I -B -X utf8 scripts/test_npu_setup.py
```

## 上游和许可

- [LenovoSecLab 中文 PII 千问模型](https://huggingface.co/lenovoseclab/pii-qwen3.5-0.8b/tree/536a4ad57e8b11d68fe7bfceb11631b42fda03b8) 保留模型卡、LICENSE 和 NOTICE。
- [QuantumNous AstrLink Guard](https://huggingface.co/QuantumNous/astrlink-guard/tree/7216b6a3b897ef903d4b1ba367ae6fb95b0fa5e4) 固定修订 `7216b6a3b897`，见上游 [Apache 2.0 许可](https://huggingface.co/QuantumNous/astrlink-guard/blob/7216b6a3b897ef903d4b1ba367ae6fb95b0fa5e4/LICENSE) 和 [第三方说明](https://huggingface.co/QuantumNous/astrlink-guard/tree/7216b6a3b897ef903d4b1ba367ae6fb95b0fa5e4/licenses)。仓库不包含权重。
- [ONW 3.21.1](https://huggingface.co/ryugyosoft/onw/tree/c931f893100dcd69fa823ae6502f53f632782184) 只取固定修订的 Python 源文件、许可及说明，不启用 ONW Web 服务或附带的 NPU Kit。
- [Intel OpenVINO NPU 设备说明](https://docs.openvino.ai/2026/openvino-workflow/running-inference/inference-devices-and-modes/npu-device.html) 和 [OpenVINO 2026.5.1](https://pypi.org/project/openvino/2026.5.1/) 可用于核对驱动与推理环境。
- [Astral Windows CPython 发行包](https://github.com/astral-sh/python-build-standalone/releases/tag/20260901) 和各 Python 依赖按上游许可使用。仓库包含下载校验信息和项目适配脚本，第三方模型及 ONW 源码在安装时取得。
