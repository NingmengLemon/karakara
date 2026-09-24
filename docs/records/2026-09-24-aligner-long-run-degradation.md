# 记录：对齐服务「跑得越久越慢」（2026-09-24）

> 这是**一次实测的记录**，不是规范。修复本身在 `scripts/hubertfa_aligner_server.py`，
> 现状行为见 [../current/aligner.md](../current/aligner.md)。

## 现象

常驻的对齐服务在长时间复用之后明显变慢。用长材料（`tmp/` 下那首 48.9 分钟、487 行的
中文歌）做**固定输入**测量（同一个 8 秒窗口连发 150 次，这样每次请求的推理成本完全相同，
任何趋势都只能来自服务端累积的状态）：

| 指标 | 修复前 |
|---|---|
| 前 1/3 平均 | 661ms |
| 后 1/3 平均 | **761ms（1.15×）** |
| 前 10 / 后 10 平均 | 623ms / **834ms（1.34×）** |
| 服务进程内存 | 680MB → **1054MB** |

## 根因（源码级）

上游 `tools/infer_base.py` 里 `self.predictions` 是**累加**的（`__init__` 初始化一次，
`infer()` 只 append），而 `tools/export_tool.py` 的 `Exporter.save_textgrids()` 会遍历
**全部** predictions：

```python
for wav_path, wav_length, words in self.predictions:
    ...
    tg_path = self.output_folder / "TextGrid" / wav_path.with_suffix(".TextGrid").name
    tg.write(tg_path)
```

我们的服务端每次请求只清了 `dataset`、**没清 `predictions`**：

```python
inference.dataset.clear()  # 有
inference.predictions.clear()  # ← 缺这一行
```

于是第 k 次请求要写 k 份 TextGrid。因为服务端每次都把片段命名成 `clip.wav`，k 份都写到
同一个 `clip.TextGrid`，而**当前请求的预测排在列表最后**，所以结果仍是对的——但工作量随
请求数线性增长，累计开销是**二次的**：`c·N(N-1)/2`，实测 c ≈ 1.4ms/份。

| 一次会话处理的请求数 | 白白多花的时间 |
|---|---|
| 150 | ≈ 16 秒 |
| 487（长材料那首歌） | ≈ 2.8 分钟 |
| 1000 | ≈ 11.6 分钟 |

这就是「越跑越慢」：慢的不是模型，是导出循环。

## 修复

`align_one` 里补上 `inference.predictions.clear()`（与 `dataset.clear()` 同一处，注释写明
为什么两个都要清）。

## 验证

修复后重启服务，同样固定输入：

| 批次 | 前 1/3 | 后 1/3 | 比值 |
|---|---|---|---|
| 150 次 | 522ms | 509ms | 0.98× |
| 150 次 | 501ms | 508ms | 1.01× |
| 150 次 | 505ms | 508ms | 1.01× |
| 300 次 | 478ms | 483ms | 1.01× |

- **延迟平了**（累计 750 次请求），而且绝对值也降下来（不再重复导出）。
- **内存收敛**：680MB 基线 → 一次性的 944MB → 之后一直是 944MB，不再增长。
- 每次请求的返回单元数不变（同一输入恒为 11 个），结果没有被这个修复改变。

## 残留的 944MB 是什么

`tools/decoder.py` 的 `AlignmentDecoder` 把大数组挂在 `self` 上（`self.ph_frame_pred` 是
`[vocab_size, T]` float32，8 秒片段约 16MB），这些数组每次请求被覆盖而不是累积，所以内存
会到稳态后停住（实测 300 次请求后仍是 944MB）。**它不是泄漏**，但如果将来要压内存，可以
在每次请求后显式把这些属性置 `None`。

## 顺带确认：对齐器跑在 CPU 上

同一批排查里确认了两件事（详见 [../current/environments.md](../current/environments.md)）：

- 对齐环境装的是 **onnxruntime 的 CPU 构建**（1.30.0，可用 providers 只有
  `AzureExecutionProvider` / `CPUExecutionProvider`），而上游 `create_session()` 请求
  `['CUDAExecutionProvider', 'DmlExecutionProvider', 'CPUExecutionProvider']`——启动时那两条
  `UserWarning` 就是这个回退。`nvidia-smi --query-compute-apps` 里也**没有**对齐服务进程。
- CPU 上的实测速度：**8 秒片段约 0.5 秒**（≈16× 实时），487 行的长歌约 4 分钟。

## 复现

```powershell
# 起服务
uv run --script scripts/hubertfa_aligner_server.py --preload --port 18120

# 固定输入连发，看前后 1/3 的比值（>1 就是有累积）
uv run python tmp/probe_aligner_throughput.py --requests 150 --window-ms 8000 `
  --out tmp/long_test/before.json

# 服务进程内存：Get-Process python | Where WS>100MB
```

原始数据在 `tmp/long_test/`（`mix16k.wav` 是长材料的 16kHz 单声道转码）。
