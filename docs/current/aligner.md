# 对齐

对齐器负责把「一段音频 + 这行的文本」变成「逐单元的时间」。这一页讲现在的契约、
语言怎么定、片段粒度，以及零长度单元怎么处理。HubertFA 成为唯一对齐后端的评估过程见
[records/2026-09-18-aligner-choice-and-stability.md](../records/2026-09-18-aligner-choice-and-stability.md)。

## 一个后端，一套契约

客户端只依赖 `/v1/align` 契约，换服务就是换地址。但「后端」在登记表里不只是个名字：
它决定默认 URL、支持的语言与片段粒度，并参与开跑前的拦截。新增后端要在
`karakara_core/backends.py` 登记这几样，流水线本身不用改。

| 后端 | 服务脚本 | 默认地址 | 说明 |
|---|---|---|---|
| **`hfa`** | `workers/aligner-hfa` | `127.0.0.1:8788` | HubertFA，**为歌声训练**，ONNX，帧移 **10ms**；单元有真实时长。服务返回前会过滤 `SP`/`AP`/`EP`/`sil` 区间，产物里不出现呼吸音与静音单元 |

```bash
# 起服务（--preload 会在启动时就把模型加载好）
uv --project workers/aligner-hfa run python -m karakara_align_hfa --preload

# 主程序：地址按后端缺省，也可以直接指地址
uv run karakara align -l song.lrc -a song.flac
uv run karakara align -l song.lrc -a song.flac --aligner-url http://other-host:9000
# 显式拉起本地受管对齐节点（与 --aligner-url 互斥）
uv run karakara align -l song.lrc -a song.flac \
  --aligner-cmd workers/aligner-hfa/.venv/Scripts/karakara-align-hfa.exe
# 日文逐字（默认就是 char，这里显式写出；退回按 pykakasi 分词用 word）
uv run karakara align -l song.lrc -a song.flac --aligner-ja-granularity char
```

对齐后端目前只有 HFA。通过 `karakara-engine` / 桌面 app 使用时，未显式设置
`KARAKARA_ALIGNER_URL` 会默认拉起受管本地对齐节点（`karakara-align-hfa --port 0`），
也可在 `Engine -> Engine Instances...` 预热或停止；独立 CLI 默认仍连接 `127.0.0.1:8788`
（传 `--aligner-cmd` 可切换为受管本地拉起）。CLI 的 `--aligner-language` 固定接受 `auto` / `zh` / `ja` / `en`；
`auto` 会在开跑前按整首歌判定，HFA 不支持的语言在**开跑前**报错，而不是等人声分离跑完
才从服务端拿到 400。后端能力仍登记在 `karakara_core/backends.py`，新增后端时要同步更新
这里与 app 的语言选项。

对齐服务也实现统一节点接口：`GET /v1/health`、`POST /v1/info`（协议、能力、模型可用性与
语言/粒度能力，不加载模型）、`POST /v1/shutdown` 与 `DELETE /v1/requests/{request_id}`；
错误统一为 `{"error": {"code", "message", "retryable"}}`，配置了 `KARAKARA_NODE_TOKEN` 时
要求 Bearer token。

HubertFA 需要额外的模型与词典（在 `models/aligner/HubertFA/`，不进仓库）与上游代码
（submodule `third_party/HubertFA`，首次使用需 `git submodule update --init`）。
两者缺失时服务返回 **503** 并说明缺的是哪一个：模型缺失指向
`models/aligner/HubertFA/SOURCE.md`，上游代码缺失直接给出
`git submodule update --init third_party/HubertFA`，不会是裸 ImportError。

## 响应形状是契约的一部分

客户端读 `response["words"]`：

- **单个文件 → 对象** `{"words": [{"text", "start_time", "end_time"}]}`
- 多个文件 → 数组 `[{"words": [...]}, ...]`

判断「单文件还是多文件」必须按**实际收到的文件数**，不能按形参的运行时类型：FastAPI 对
`list[UploadFile] | UploadFile` 这种联合类型，对单个上传也会走 list 分支。踩错这个坑的后果
不是报错，而是**逐行降级把异常吞掉、最后写出一个没有词级时间戳却退出码为 0 的文件**。

现在这几种失败都有防线：`is_batch` 按实际文件数判定；客户端同时容忍「长度为 1 的数组」，
其他形状抛 `AlignerProtocolError`；`_check_alignment_health` 在**产物里没有任何一行拿到带
`start` 的词级时间**时直接报错并拒绝写盘。它覆盖逐行异常、对齐器返回空词表/所有词都没有
`position`、以及所有可对齐行被 `--min-vocal-activity` 或越界条件跳过；只有输入里确实没有
可对齐行（全是元数据/空行/按策略保留的行）时才降级为 warning，不报错。响应形状两侧
各有回归测试：服务端在 `workers/aligner-hfa/tests/test_server.py`，客户端在
`packages/karakara-core/tests/test_http_aligner.py`；客户端与服务端的表单字段一致性由
`packages/karakara-core/tests/test_aligner_backends.py` 机械检查。

## 语言怎么定

`--aligner-language auto`（默认）按**整首歌**判定，而不是逐行：

1. 出现任意假名（平假名/片假名）⇒ 日语；
2. 否则出现 CJK 汉字 ⇒ 中文；
3. 否则出现拉丁字母 ⇒ 英语；
4. 都没有 ⇒ 交给后端默认。

第一条是关键：纯汉字行（如「畜生」「苛立つ　臓器の末端」）在逐行判据下会被判成中文，按行
计票时随时可能把整首日文歌翻盘。代价是「以中英文为主、只夹了几个假名」的歌会被判成日语，
这类情况可以用 `--aligner-language` 显式覆盖。

`--target-lang` 是另一回事：它**跳过**语言不符的行（例如夹在日文歌词里的中文翻译行），
这些行原样保留。它用的是逐行判据，所以对纯汉字行不可靠。

## 片段粒度（`--aligner-ja-granularity`）

对齐器给的是**モーラ级**区间：TextGrid 的 `words` 层一个区间一个モーラ（`o`/`wa`/`te`/`ru`），
`phones` 层还细到音素（`o`/`w`/`a`/`t`/`e`）。产物里的单元是**聚合**出来的，所以粒度由
「把モーラ归回哪一段」决定。

| 值 | 日文片段 | 中文 | 英文 |
|---|---|---|---|
| `word` | pykakasi 的分词 | 逐字 | 逐词 |
| `char`（默认） | 逐字 | 逐字 | 逐词 |

`char` 只对日文有意义：中文本来就是逐字，英文的词典键是单词。而 LRC 的文本流最小单位是
字符，所以逐字就是这套格式的**上限**（`phones` 层更细，但表达不出来）。

改动只落在「聚合」这一步。两种粒度下的音节序列完全相同，拼出来的 `.lab` 一个字节都不变，
因此模型的工作量、耗时与它报告的边界都不受影响。

25 首日文歌（等距取样、1205 行）上的评估，两种粒度都在**同一次对齐**里算出来：

| | `word` | `char` |
|---|---|---|
| 单元数（每首中位） | 202 | 423（2.09 倍） |
| 零长度单元 | 0 | 0 |
| 跨度中位数（每首中位） | 570ms | 258ms |
| 短于 30ms 的单元（每首中位） | 1.0% | 5.9% |
| 短于 30ms（池化） | 1.3% | 6.7% |
| 短于 100ms（池化） | 5.0% | 16.9% |

`char` 在 25 首上全部更细，而且两种粒度都不产生零长度单元。代价是短单元：逐字下约 1/17
的单元短于 30ms（按词约 1/100），高亮时会一闪而过。每首的短单元占比在 2.5% 到 13.0%
之间（见 [records/2026-10-11-ja-granularity-default.md](../records/2026-10-11-ja-granularity-default.md)，
那里也记了为什么早先那个 23% 是单首极端值）。

默认值记在 `karakara_core/backends.py` 的登记表里，而不是命令行上的一个全局常量。
想要更平滑的观感时用 `--aligner-ja-granularity word` 退回。

三条边界：

* **一个汉字覆盖多个モーラ时切不开。** `俺`(おれ)、`胸`、`夢` 这类一个汉字两个モーラ，
  没有 ruby 就无法把文本切开，它们保持整块。汉字加假名的词可以切，按读音比例分配
  （`殺す` = `殺`[ko,ro] + `す`[su]、`神様` = `神`[ka,mi] + `様`[sa,ma]）。
* **促音 `っ` 拿不到自己的单元。** 它不贡献モーラ（上游 `ja/cl` 的 bug，见「精度与代价」），
  只会并进相邻字符：`ってる` 变成 `って` + `る`，词尾的 `笑っ` 则整块保留。
* **粒度只在 HFA 上有定义。** HFA 的 G2P 给出モーラ区间，聚合层才知道怎么归回字符；
  其它后端如果没有这一层，就不该声称支持 `char`。

实现是 `workers/aligner-hfa/src/karakara_align_hfa/languages.py` 的 `_expand_to_chars`：
按读音把每个モーラ归到字符，切点只取「有モーラ的字符的开头」，因此不会造出模型没报告过的
边界。展开后有两道自检（片段文本按序拼回原文、音节序列不变），任一条不成立就退回整块。
已知答案与不变量在 `workers/aligner-hfa/tests/test_server.py`。

## 零长度单元怎么处理

零长度单元指 `start == end` 的单元：它的真实时长短于后端的一个帧，在播放器里**无法被单独
高亮**。HFA 日文样本 1.9%，处理方式共用同一套三层：

**① 统计并告警（总是生效）。** 每首歌跑完记录一行
`aligner returned N unit(s), M zero-length (x%)`，超过 **30%** 升级为告警。这个比例应当被
当作「这首歌是否顶到了当前后端的能力边界」，不是质量门槛。

**② 合并（总是生效）。** 序列化按 `[start]文本[end]` 写标签，零长度单元会写出与前一个
**完全相同**的标签；解析器把这种重复标签当异常丢掉（自带 `Unordered time tag dropped`）。
`karakara_core.pipeline._merge_zero_length_tokens` 把这件事显式化：文本一个字符不变，产物变规范、
告警消失。合并后的产物里不会有连续重复的时间标签，
`packages/karakara-core/tests/test_zero_length.py` 直接断言这一点。

**③ 细分（`--refine-collapsed-words`，默认关闭）。** 把折叠单元摊进**它后面**的空隙。
三条不变量：不改动任何被模型报告过的边界；不越过下一个正常单元的起点；单个折叠单元的时长不
超过本行正常跨度的中位数。分配按文本长度加权。默认关闭的原因是这是**推断值**：模型只说了
「这两个边界落在同一帧里」，我们不知道该往哪边分。

实现：`karakara_core/postprocess.py`（统计与细分）+
`karakara_core.pipeline._merge_zero_length_tokens`（合并）。

## 行尾拖进间奏（`--trim-line-tail`）

送给对齐器的片段是 `[本行起点, 本行行尾)`；行没有显式行尾时用下一行起点。一行唱完之后
如果还有长间奏，这段窗口的后半截全是间奏；而 HubertFA 的输出是对整段的**连续划分**，
最后一个单元会把剩下的时间吃掉，产物的行尾正是它的结束时刻。所以「唱完之后剩下的内容
全是间奏」会变成「这一行的高亮一直拖到间奏结束」。

`--trim-line-tail`（默认关闭）把窗口右端提前到「人声结束 + 300ms」。判据是 20ms 一窗的人声
能量曲线（阈值取全曲峰值的 5%，要求持续 ≥200ms），并带两道守卫：尾部短于 1s 不裁；裁剪点
之后若仍有超过 5% 的时间处于阈值之上（说明判据漏掉了突发式人声）就放弃裁剪。

（8 首歌、353 行，见 [records/2026-09-23-line-tail-trimming.md](../records/2026-09-23-line-tail-trimming.md)）：

| | 数值 |
|---|---|
| 会被裁的行 | 15/353（4.5%） |
| 行尾变化（裁剪后减裁剪前） | 中位 **−11ms**，最大推后 +121ms |
| 大幅提前的行 | 3 行（−2.9s / −3.8s / **−88.3s**） |
| 被推后超过 300ms 的行 | **0** |
| 送进对齐器的音频 | 少约 17.5% |

它默认关闭是因为判据有一个已知失败模式：**安静间隙之后的短促人声会被漏掉**（评估里 22 行
出现 1 例）。守卫把那一例拦下了，但守卫本身也偏保守：评估里判为「对齐器把静音摊给了末单元」
的 4 例中有 1 例被它拒绝（那行的窗口末尾有 200ms 略高于阈值的能量，来源不明）。

## 精度与代价

- 默认后端的帧移是 **10ms**，日文样本行区间覆盖率 88.8%、零长度单元 1.9%。
- 片段粒度（`word`/`char`）**不影响精度**：它只改聚合方式，送进模型的东西完全一样。
- 已知代价：日文路径会**丢掉促音**（上游 G2P 的 bug，见归档调研文档），汉字读音靠
  `pykakasi` 猜（用假名歌词可以完全绕开）；片段边界 ±100ms 对它的结果基本无影响，
  所以生产路径的紧切片段不需要加 padding。
- 真正影响质量的是**分离质量**，不是切段：换成原始混音后边界漂移远大于一个帧。
- 还没做人工标注（BER/IOU），所以「它比另一个后端更准」这类跨后端结论不在本页维护。
