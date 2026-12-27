# 在 Windows 上准备千问隐私过滤模型

这一步给本地微信桥准备 Intel NPU 推理环境。它不会启动微信桥、修改 Alpha、配对、读取聊天或发送消息。NPU 在本机处理文本，之后桥会按授权把处理后的内容交给 Muse。模型可能漏掉敏感信息，部署自检只覆盖少量虚构样例。

## 从仓库根目录运行

使用你信任的完整仓库和自己的专用目录。要求 64 位 Windows、64 位 CPython 3.12 或更高版本，以及 OpenVINO 能识别的 Intel NPU 和驱动。使用普通用户身份。所有 Windows 安装步骤使用相同的 `--root`。不要预先创建模型子目录。

先只读检查。这个命令不联网、不写安装目录，也不调用 NPU。

```powershell
python -I -B -X utf8 scripts/npu_setup.py --root "D:\MuseBridge" --json
```

确实要安装或复用已有环境并验证硬件时运行以下命令。首次下载约 1.88 GB，安装前检查目标磁盘至少有 6 GiB 可用。首次导出和编译会花一些时间。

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

## 安装和验证过程

- 目的目录为 `<root>\outputs\data\muse-pii-qwen-08b`。已有环境先检查解释器核心文件、依赖版本目录、模型文件、ONW 源文件和转换后的 19 个文件。只复用本人信任的环境，已有环境的依赖版本目录检查无法证明每个已安装文件都未被改动。
- 新装在同一磁盘的独立临时目录完成。按 [依赖清单](../scripts/npu-lock.json) 下载公开文件，逐个核对大小与 SHA-256。无需预装 uv、PyTorch、Ollama 或系统级模型服务。独立的 CPython 3.12.14 使用自带 pip 从已核验的本地 wheel 离线安装。不会给系统 Python 增加包。
- 先检查 OpenVINO 能否列出 NPU，再下载模型权重。文本导出器通过 ONW 直接读取 safetensors 中的 320 个语言模型张量，关闭视觉和多词预测，使用长度 1024、分段 1 和 4、主权重 Q4G128、DeltaNet Q8G128、注意力 Q8。导出时固定量化比例下限，并调整 L2 和 RMS 归一化以减少 FP16 下溢。转换结果须通过锁文件校验。
- `--apply` 始终调用仓库中 [正式推理入口](../local-bridge/v14_npu.py) 的隔离子进程，通过标准输入依次传入普通会议通知、虚构验证码、同一条普通通知。要求两次普通文本原样返回，中间验证码被替成隐私占位符。入口校验提示词、模型形状和各个编译或导入的图实际运行在 `NPU.0`。不接受 CPU 或 GPU 回退。不会将测试正文或第三方命令输出写进 JSON。
- 新环境通过检查后才改名放到目标位置。失败时会清理本次的临时工作目录，重试可能需要重新下载。对已有环境运行推理可能写入本地编译缓存。若设备正承担实时过滤，先用只读检查，避免重复加载模型。

## 排查与维护

首次部署需要能访问 GitHub 发布文件、PyPI 文件站和 Hugging Face 及其 HTTPS 下载跳转。若 `download` 报错，先检查网络和磁盘。若 `graphs` 或 `smoke` 失败，保留原有环境，检查仓库文件是否是同一版本、驱动是否正常、设备是否有可用内存。不要将失败当成已完成脱敏，也不要让 AI 索取微信账号、聊天样本或密钥来诊断这一阶段。

以下命令仅运行隔离测试，不下载模型、不调用实际 NPU。它无法替代目标电脑上的 `--apply` 推理验收。

```powershell
python -I -B -X utf8 scripts/test_npu_setup.py
```

## 上游和许可

- [LenovoSecLab 中文 PII 千问模型](https://huggingface.co/lenovoseclab/pii-qwen3.5-0.8b/tree/536a4ad57e8b11d68fe7bfceb11631b42fda03b8) 保留模型卡、LICENSE 和 NOTICE。
- [ONW 3.21.1](https://huggingface.co/ryugyosoft/onw/tree/c931f893100dcd69fa823ae6502f53f632782184) 只取固定修订的 Python 源文件、许可及说明，不启用 ONW Web 服务或附带的 NPU Kit。
- [Intel OpenVINO NPU 设备说明](https://docs.openvino.ai/2026/openvino-workflow/running-inference/inference-devices-and-modes/npu-device.html) 和 [OpenVINO 2026.5.1](https://pypi.org/project/openvino/2026.5.1/) 可用于核对驱动与推理环境。
- [Astral Windows CPython 发行包](https://github.com/astral-sh/python-build-standalone/releases/tag/20260901) 和各 Python 依赖按上游许可使用。仓库包含下载校验信息和项目适配脚本，第三方模型及 ONW 源码在安装时取得。
