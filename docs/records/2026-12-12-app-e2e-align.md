# app 端到端对齐：真实 hfa + demucs

这是记录，不是规范。记录 2026-12-12 在 `feat/app-rebuild` 上用真实对齐服务与分离 worker
跑通 app `AlignWorker` 的一次端到端；产品行为与限制见 [app/README.md](../../app/README.md)。

## 环境

- Windows 10 IoT Enterprise LTSC 2021。
- 对齐服务：`workers/aligner-hfa`，HubertFA，服务地址 `127.0.0.1:8788`，预加载模型。
- 分离 worker：`workers/separator-demucs`，模型 `UVR_Demucs_Model_1`，`device=cuda:0`。
- 音频：[`samples/whisper_a_secret_to_me.mp3`](../../samples/whisper_a_secret_to_me.mp3)，
  207 秒。
- 歌词：[`samples/whisper_a_secret_to_me.lrc`](../../samples/whisper_a_secret_to_me.lrc)，
  28 行，行级为主，其中 2 行已有逐字标签。

## 过程

- 08:51:38 HFA 服务启动；08:51:50 模型加载完成，开始监听。
- 08:52:00 app 脚本开始，阶段依次为 `separating`、`preprocessing`、`offset`、`aligning`、`done`。
- 08:52:24 demucs worker 收到 shutdown；08:52:25 导出 LRC 落盘。
- HFA 的 onnxruntime 日志显示 CUDA/DML provider 不可用，实际走 `CPUExecutionProvider`；
  demucs 使用 `cuda:0`。
- 本次没有通过 QThread/QProgressDialog 的窗口路径，而是在 headless 脚本里直接调用
  `AlignWorker.run()`；worker、`KaraokeService`、结果映射和导出都是 app 的真实代码。

## 结果

- `RunCounts(total_lines=28, alignable=28, attempted=28, aligned=28, preserved=0,
  skipped=0, failed=0, trimmed_lines=0, units=143, zero_length=0)`。
- 映射回 app 工程：28 行、181 个词。
- 导出 `tmp/e2e_app.kara.lrc`，3201 字节；llp 重新读入仍是 28 行，首行 7 个 token。
- 产物首行：

```text
[00:20.945]Hey[00:21.795], [00:22.143]whisper [00:23.224]a [00:23.403]secret [00:24.424]to [00:24.784]me?[00:25.945]
```

## 判读

- core 服务层、app 的 `AlignWorker`、llp 序列化和 app 的工程映射在真实输入上闭环了。
- 这次没有出现 P0 的“没有词级时间仍算成功”；28 行都有词级结果。
- 行级输入的两行已有逐字标签按 `realign` 策略重新对齐，输出 token 结构正常。
- 对齐服务走 CPU，28 行仍在几十秒内完成；但这是一首歌、单次、模型已预加载的结果，
  不能当成吞吐基准。

## 限制

- 没有走真实窗口的 `Timing -> Align All...` 按钮和 `QProgressDialog`；QThread 的 UI 路径
  只有 fake service 单测。
- 没有测取消、失败恢复、第二次对齐、锁定行保留的真实服务行为。
- 没有测 qwen3 后端、audio-separator 后端、GPU 版 HFA。
- 样本是 207 秒、28 行；长歌、多轨、逐词编辑都没有覆盖。

## 复现

```bash
uv --project workers/aligner-hfa run python -m karakara_align_hfa --preload
uv run --project app python tmp/spike/pyside6_timeline/e2e_align.py
```

脚本在 `tmp/`，没有入库；它直接调 app 的 `AlignWorker`，不是 UI 自动化。
