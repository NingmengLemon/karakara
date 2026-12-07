# 归档：变更记录

> 这里是**历史**。它回答「这个项目以前踩过什么坑、怎么修的」，不描述现状。
> 现状请看 [../current/](../current/)；每条修复对应的当前行为散落在相应的现状文档里。
>
> 早期条目按主题归并（当时的文档是「已修 + 已知问题」混排的），日期是它们进入仓库的时间。

## 2026-12-08（没有词级时间的输出不再算成功）

- **对齐器返回空词表、所有词都没有 `position`、或所有可对齐行被 `--min-vocal-activity`/越界
  条件跳过时，不再写出一个只有行级标签的 `.kara.lrc` 并退出 0。** 症状：一份每行都带
  `[开始]文本[结束]` 的 LRC 在服务端返回 `{"words": []}` 后，产物只有行级标签，CLI 仍打印
  `saved:`。根因有两处：`_build_aligned_content` 在没有带 `position` 的词时把全文包成一个
  无时间的 tail token 当成成功；`_check_alignment_health` 只数异常，且 `attempted == 0` 直接返回。
- 改法：`_build_aligned_content` 在没有任何带 `start` 的词时返回 `None`；`gen_kara` 统计
  `alignable`（通过保留策略、真正需要对齐的行）和 `word_timed`（产物里是否有带 `start` 的
  token）；`_check_alignment_health` 在「有可对齐行但一行都没送进对齐器」或「所有已尝试行都
  没有产出词级时间」时报错并拒绝写盘。只有输入里确实没有可对齐行（全是元数据/空行/按策略
  保留）时才降级为 warning。
- 旧测试里有四条「保留原行」的用例其实是被零音频的 `min-vocal-activity` 提前跳过，没有走到
  对齐器；改成非零音频、两行输入、显式 `min_vocal_activity=0`，并补空词表、无 position、
  全越界、全低活动、无对齐行 warning 的回归。
- 验证：`just check` 12 步全绿（根环境 563 passed、2 skipped）；
  `tmp/review/repro_empty_words.py` 与 `repro_all_skipped.py` 现在分别抛「全部 1 行的对齐都
  失败了」与「没有任何一行真正送进对齐器」。

## 2026-12-07（preserve 不再把行尾当逐字标签）

- **`--existing-byword-policy preserve` 不再把显式行尾当成逐字标签。** 症状：一份每行都带
  `[开始]文本[结束]` 的普通行级 LRC，在 `preserve` 下 28 行全部原样吐回，一次对齐都没做。
  根因在 `_is_byword_line`：它把 `token.end is not None` 也算作逐字行，而行尾标签会给
  末词元的 `end` 赋值，于是每一行都命中。判据改成只看 `token.start`：行级行的末词元只有
  `end`，真正的逐字行至少有一个词元带 `start`。
- 实测 `samples/whisper_a_secret_to_me.lrc`（28 行，其中 26 行是带行尾的行级行，2 行带
  粗粒度逐字标签）：修复前 `preserve` 保留 28 行、对齐 0 行，产物 32 个单元；修复后保留
  2 行、对齐 26 行，产物 184 个单元。默认 `realign` 那次是 197 个单元；两次跑动各自重新
  分离，分离有 run-to-run 差异，所以 184 与 197 只作量级参考，不当作严格对照。
- 回归用例在 `packages/karakara/tests/test_core.py`。`just check` 12 步全绿（根环境
  559 passed、2 skipped）。

## 2026-12-07（llp 0.6.0）

- **`lemony-lrc-parser` 升到 0.6.0**。0.6.0 是破坏性版本，但破坏面只有 0.5.x 的弃用项：
  模型上的 `in` 改成抛 `TypeError`、`Lyrics` 的 `+` / `+=` 移除、CLI 的 `validate --strict`
  移除。本仓库这些接口一个都没用，代码零改动。中间 0.5.1 也一并跨过：它加的是
  `lines_in_range` 与 `merge` 等新接口，本仓库没有采用。
- 判据是「对产物零影响」，不是「上游说没影响」：6917 个 LRC（`samples/` 7 个 +
  `D:\MUSIC` 6910 个）逐文件结构签名与 0.5.0 完全相同（0 个文件有差异、0 个解析错误）；
  全量文本不动点 6917/6917 稳定，触发写入告警的文件 0 个。`just check` 12 步全绿
  （根环境 558 passed、2 skipped）。
- 门槛从 `>=0.5.0,<0.6.0` 改成 `>=0.6.0,<0.7.0`，核心与 GUI 两个发行版同步。`uv.lock`
  的 revision 从 3 升到 5，那是当前 uv 0.13.9 的写法；锁定内容的变化只有 llp 这一项。

## 2026-10-11（日文粒度改默认）

- **日文片段的默认粒度改成逐字（`char`）**。两周前把粒度做成开关、默认留在按词，依据是
  一首歌上「逐字 22.7% 的单元短于 30ms」；25 首等距取样的评估（见
  [records/2026-10-11-ja-granularity-default.md](../records/2026-10-11-ja-granularity-default.md)）
  显示那首歌在样本之外（样本 2.5% 到 13.0%，中位 5.9%），于是那个依据不再成立。评估同时
  确认逐字在 25/25 首上更细（单元中位 202 -> 423）、两种粒度都不产生零长度单元。

- **默认值做成「按后端」，不是一个全局常量。** 登记表给每个后端一个
  `default_granularity`（`hfa` 给 `char`、`qwen3` 给 `word`），命令行上「不指定」是
  `None`，开跑前的预检用解析后的值。原因：`char` 只有带 G2P 层的 `hfa` 给得起，若命令行
  默认就是 `char`，不传任何参数的 `--aligner-backend qwen3` 会被自己的预检拦下。

- 命令行解析出的值会**显式发下去**（不是让服务端用自己的默认），与 `--aligner-language auto`
  同一个取向：产物不该取决于服务端的默认值，否则换个服务版本就会改变同一条命令的结果。
  `--aligner-ja-granularity word` 仍是随时可用的退路。

## 2026-10-11（llp 0.5.0）

- **`lemony-lrc-parser` 升到 0.5.0 正式版**。与 0.5.0rc1 代码相同（上游只改了 changelog 与
  发布分类），实测 6659 个真实 LRC 的结构签名与 rc1 逐文件相同。这次也做了「同版本连采两次」
  的对照，语料没有漂移，所以那 0 处差异可以归给这一跳。
- 门槛从 `>=0.5.0rc1,<0.6.0` 收成 `>=0.5.0,<0.6.0`：不再是预发布版本，解析时不必再去
  碰预发布规则。上游说 0.5.x 之间只修 bug，接口已冻结。

## 2026-10-11（llp 0.5.0rc1）

- **`lemony-lrc-parser` 升到 0.5.0rc1**（0.5.0 的候选版，公开接口冻结）。对产物零影响：
  6659 个真实 LRC 的结构签名与 0.5.0b3 逐文件相同。

- 这一版改了两处报告行为，正对着本仓库上一轮记下的那条观察：

  - **`end-marker-ignored` 移出 `STRICT_ERROR_CODES`**。理由与 karakara 的判断一致：只有
    时间戳的行补不上行尾，丢的是一个时间点，不丢正文也不丢逐字时间。实测同一份语料里
    `strict=True` 从拒绝 670 份（10.1%）变成 0 份。
  - **重复的结束标记改成只计数**（`ParseReport.end_markers_redundant`，实测 189 个文件、
    1266 条），于是那些文件的报告直接变空。karakara 的汇总行因此少一类噪声：同一首歌的
    读入行从 `9 declaration(s) ignored, nothing lost (end-marker-ignored 9)` 变成
    `nothing to report`。

  两处都不需要 karakara 改代码：分级判据本来就没有照抄 `STRICT_ERROR_CODES`。

- 另有上游的 `fix(parser): empty cues never anchor, host or join translations`。上游说真实
  曲库里没有这种 cue，实测本库语料同样零命中。

- 验证方法同上一跳（两个版本各跑一遍逐文件结构签名再比），这次多做了一步**对照**：拿同一
  个版本连采两次签名，确认语料本身没有漂移。第一次比 b3 与 rc1 时有 2 个文件对不上，对照
  之后发现是那两个文件在两次采样之间被外部改写过（曲库里另有 26 个文件是近两天动过的），
  不是 rc1 的影响。

## 2026-10-11（统计更正）

- **更正上一节里两个统计数字**。写「读写保真度可见」时把一个**按事件累加**的计数器当成
  「命中文件数」报了：`end-marker-ignored` 实际是 6659 个真实文件里 672 个（10.1%）命中、
  共 2600 条，不是 2630 个文件（40%）；`bracket-first-tag-adds-token` 是 5 个文件、145 条，
  不是 145 个文件。按 llp 自己的统计（6646 份里 strict 拒绝 672 份）也对得上，是我这边错了。

  探针里 `tally()` 对每条事件都 `files[code] += 1`，而它的入参本来就是摊平的事件列表，
  于是两个计数器算的是同一件事。同一份输出里 `6639 - 5965 = 674` 其实已经给出正确的文件数，
  我没做交叉核对就把比例报了出去。

  降级那个决定不变，依据换掉：不是因为「40% 的文件告警等于不告警」，而是因为
  `end-marker-ignored` 丢的是一个时间点，不丢正文也不丢逐字时间。llp 在 0.5.0rc1 里独立
  得出同一结论（把它移出了 `STRICT_ERROR_CODES`，重复的那类改成只计数）。

## 2026-10-11（模块表指错发行版）

- **修掉现状文档模块表里两行指向已不存在文件的表项**：`karakara/paths.py` 与
  `karakara/logging.py` 早随包结构重构搬进了 `karakara-runtime`，表里却还挂在核心包下。
  两行并成一行 `karakara_runtime/`，职责也按它现在的样子写。

- **路径闸门扩到包内模块路径**。原来只查「顶层目录/文件」（`scripts/...`、`tests/...`），
  而文档提到包内模块时写的是导入名（`karakara/cli.py`），相对仓库根并不存在，于是
  「模块搬去别的发行版之后文档没跟着改」这类腐烂一直漏网。现在按
  `packages/*/src/<导入名>` 解析之后再查存在性，上面那两行就是它抓出来的（全仓库只此
  两处，没有误报）。

## 2026-10-11（读写保真度可见）

- **把 llp 的结构化报告接进流水线**：每个文件报两行「这次读/写丢了什么」。llp 从 0.5.0
  起给出 `ParseReport` / `DumpReport`，把「哪些行被丢弃 / 哪些逐字标记被忽略 / 哪条行尾
  推断被丢弃 / 哪些东西写不出来」从日志变成了数据。此前这些都不可见：llp 的日志被压到
  `INFO`，它 `DEBUG` 级别的逐行细节本来就看不到，而「这份输入一共丢了什么」根本没有出口。

  落地在新增的 `karakara/loss_report.py`，读入与写出各一行，由 `batch.process_job` 调用。
  干净文件只记 `debug`（那一行是「检查过了」的证据），真有损失才 `warning` 并附首条事件的
  可读描述。

- **分级按「丢的是什么」定，不照抄 llp 的 `STRICT_ERROR_CODES`**。`end-marker-ignored`
  （只有时间戳的行补不上行尾）丢的是一个时间点，不丢正文也不丢逐字时间，所以降到 `debug`。
  实测 6659 个真实 LRC 里 672 个（10.1%）会产出它，共 2600 条，两种实际形态都不带信息：
  文件开头那种没有正文的占位时间戳行，以及文件结尾重复的结束标记。豁免清单只有两个代码，
  改它要带实测依据，测试会钉住这个集合。
  序列化侧直接用 llp 的 `DumpReport.lossy`，`bracket-first-tag-adds-token`（本项目产物的
  常态，实测 5 个文件、145 条）本就被它排除在有损之外。

- 顺带记一条上游的观察：`ParseOptions(strict=True)` 会拒绝本仓库的两个样例文件，因为
  `end-marker-ignored` 也在 llp 的 strict 集合里。实测真实语料里 672/6653 份会被它拒掉
  （10.1%），所以这个模式对真实 LRC 不好用。karakara 没有用它。

  **这条在 llp 0.5.0rc1 里已经改掉**：`end-marker-ignored` 移出了 `STRICT_ERROR_CODES`
  （同语料改后 0 份被拒），重复的那一类改成只计数 `ParseReport.end_markers_redundant`。

## 2026-10-11（llp 0.5.0b3）

- **`lemony-lrc-parser` 升到 0.5.0b3**，对产物零影响：6639 个真实 LRC 的结构签名与
  0.5.0b2 逐文件相同，上游也声明相对 b2 无不兼容接口改动、默认输出不变。

- 这一版主要是回应本仓库那份消费方报告（见
  [records/2026-10-10-llp-upgrade-and-feedback.md](../records/2026-10-10-llp-upgrade-and-feedback.md)）
  里提的四条，其中三条落地：

  - **首词元告警按真实后果分级**。判据与解析器的重复行简写分支同一套：真会拆行才 warning，
    不拆的降到 debug。措辞也分成两种。实测本仓库一次正常运行（`spark_for_dream`）的产物
    从 35 条 warning 降到 **0 条**，调试日志里能看到新的 debug 说明。
  - **README 补了「从看日志改成读报告」的前后对照**，并且由上游的测试真的执行并核对输出。
  - **0.4.1 段补了升级提示**：空正文行改读作结束标记会让按行遍历的消费方看到行下标前移，
    影响面远大于标题里的 420 处。

  第四条（序列化时把首词元改写尖括号以消除方括号歧义）被**明确拒绝**：选了
  `use_bracket_for_byword_tag=True` 就等于接受方括号能表达的东西，混用尖括号会让只认方括号
  的播放器读不到。理由成立，这里留档。

- 0.5.0b3 另有两项本仓库暂时没用上的新能力：写出侧的结构化报告 `dump_with_report`（与
  `parse_with_report` 对称，事件同时照旧打日志），以及 `SerializationOptions(line_ending=...)`
  与 `detect_line_ending`。行尾那条对本仓库没有实际影响：产物本来就是 CRLF（写文件走文本
  模式的副作用，与曲库一致），显式指定只是去掉对平台的依赖。

## 2026-10-10（llp 0.5.0b2）

- **`lemony-lrc-parser` 升到 0.5.0b2**（预发布，只发在 PyPI，索引声明见
  [environments.md](../current/environments.md)）。实测**对产物零影响**：6639 个真实
  LRC 的解析结构与 0.4.1 逐文件相同（两版各跑一遍逐行签名对比，0 个文件有差异），
  文本不动点也仍然成立。

- 0.5.0 的破坏性改动都没有被本仓库用到，所以这次只是把依赖跟上：
  `lyrics.metadata` 不再是 `dict`（换成有序、同名可重复的 `Metadata`），`Lyrics ==`
  改比 metadata，`lemonyrics` 命令移除（改用 `python -m lemony_lrc_parser`），
  `parse_line(on_event=...)` 的回调改收 `ParseEvent`。metadata 那条验证过：`test.lrc`
  的 5 个条目进出无损，本仓库全程只把它整体透传，不按下标取值也不序列化它。

- 一并记下升级途中确认的两件事，免得以后再查一遍：
  - 0.4.1 起序列化器会对「首词元起点晚于行首」的方括号写法告警，措辞是「重新解析会把
    这行拆成两行」。实测只有**行没有显式结尾**时才真的拆；有结尾时读回来仍是一行，
    只是行首多一个零文本词元。karakara 的产物全是后者。
  - 只有时间戳、没有正文的行改当上一行的行尾，影响面是 53% 的真实文件（见上一条
    0.4.1 的条目），消费方从 changelog 的标题看不出来。

## 2026-10-10（llp 0.4.1）

- **`lemony-lrc-parser` 从 0.4.0b3 升到 0.4.1**。门槛 `>=0.4.0b2,<0.5.0` 本来就允许
  0.4.1（实测这个范围解析到 0.4.1），只是锁文件一直停在 0.4.0b3，`uv lock` 不主动升级。
  所以这是一次「补上一跳」，不是放宽上界。实测 6639 个真实 LRC 里 53% 的解析结构因此
  变化，来源是 0.4.1 的一条修复。

- **行为变化：只有时间戳、没有正文的行不再产生空歌词行，改当上一行的行尾**。实测
  3512 个文件受影响：行数少 1，上一行的 `end` 从 `None` 变成具体时间，后续行下标整体
  前移。另有 37 个文件是「行尾从隐式补成显式」，即原文里那个行尾标签以前被当乱序标签
  丢掉（自带 `Unordered time tag dropped` 告警），现在保住了。

- **适配：把「行尾标签造出来的零时长」也合并掉**。`_merge_zero_length_tokens` 原来的
  判据只看词元自带的零时长（`start == end`，或 `start is None` 且 `end` 不晚于前一个
  时间戳）。0.4.1 保住行尾标签之后多出一种：末词元的 `end` 缺省，而起点正好落在行尾，
  于是它被行尾标签收成零时长，产物里出现行内重复标签（播放器无法单独高亮）。
  判据加上这一类，并把行尾时间在对齐与保留两条路径上都传下去——对齐器没覆盖到行尾文本
  时也会留下这样一个尾巴。实测触及 6639 个文件里的 34 个、共 121 行。

- 顺带修掉 `core._canonicalise` 与 `test_zero_length.py` 里一处不准确的举例：它们说
  `samples/ashen.lrc` 自带 47 处连续重复标签，实际那 47 处是「主行 + 同时间戳的翻译行」
  跨行相邻，按行内计数是 0 处，也不是零时长词元。

## 2026-09-25（失效引用）

- **修掉一批指向已删文件的失效引用**。`tests/` 跟着包走、worker 从 PEP 723 单文件脚本
  变成独立 project 之后，说明文字里仍按旧结构写的地方有六处：

  | 位置 | 原来写的 | 实际 |
  |---|---|---|
  | hfa 服务 docstring | `tests/test_aligner_contract.py` | 已拆成两侧各自的 `tests/test_server.py` |
  | hfa 服务 docstring | `tests/test_aligner_backends.py` | `packages/karakara/tests/…` |
  | hfa `languages.py` | `tests/test_languages.py` | 从来没存在过，改指 `tests/test_server.py` |
  | qwen3 服务 docstring | `uv run --script scripts/qwen3aligner_server.py` | `uv --project workers/aligner-qwen3 run python -m karakara_align_qwen3` |
  | CLI 与核心的偏移提示 | `scripts/offset_gui.py` | `karakara-gui` |
  | `paths.py` 与两份现状文档 | `tests/test_xxx.py` | `packages/*/tests/…` |

  另外删掉 qwen3 服务里残留的 PEP 723 内联元数据块（依赖早就在它自己的
  `pyproject.toml` 里）与根 `pyproject.toml` 里一条指向已删脚本的 ruff 豁免
  （`extend-immutable-calls` 已经覆盖了同一件事，所以那条豁免既死又多余）。

- **补一条闸门**：说明文字里点名的仓库文件必须真的存在。此前只有「几个写死的入口路径」
  那一条，拦不住搬家造成的任意路径失效。范围是生产代码与「照着做就能跑」的那一层
  （README + 现状文档），不含测试文件：回归用例的 docstring 经常要引用当年那个已经不
  存在的路径来描述现象。`models/` 与 `third_party/` 也不查，它们不进仓库。

  这条闸门第一版**自己就是坏的**：前缀写成了捕获组，`re.findall` 于是只返回 `tests`
  这样的前缀而不是整条路径，测试在任何情况下都绿。自检（塞一个不存在的路径看它红不红）
  才发现。教训与 §9 那条一致：闸门写完必须喂一个已知会红的输入。

## 2026-09-25（日文粒度）

- **日文产物可以细到逐字**（`--aligner-ja-granularity char`，默认仍是 `word`）。
  对齐器给的本来就是**モーラ级**区间（TextGrid 的 `words` 层一个区间一个モーラ），
  产物里的单元是聚合出来的：此前一律按 pykakasi 的分词聚合，于是同一行里
  `なんもねえ` 整块只有一个时间、`俺` 和 `ら` 却各自一块，粒度看着不一致。

  改法只落在 `languages.py` 的聚合这一步：两种粒度下的音节序列完全相同，拼出来的
  `.lab` 一个字节都不变，所以模型的工作量、耗时与它报告的边界都不受影响。实测某首
  日文歌（51 行、分离后的人声）：对齐器报告的单元 154 → 431，产物 token 212 → 509，
  两种粒度下零长度单元都是 0、重复相邻标签都是 0。

  实测里量到两件必须写下来的事：

  * **逐字会暴露很短的单元**：同一首歌里 23% 的单元短于 30ms（词级 3%）、中位跨度
    257ms（词级 680ms）。那些是模型真实报告过的モーラ边界，词级聚合只是把它们平均
    掉了。这是默认没有改成 `char` 的原因。
  * **两条不变量是整条改动的安全阀**：展开后要能「按序拼回原文」且「音节序列不变」，
    任一条不成立就退回整块。主程序靠 `text.find` 把单元映射回原行文本、`.lab` 靠音节
    序列拼装，这两条一破就会产出错位的产物。

  已知切不动的三类：一个汉字覆盖多个モーラ（`俺` = `o`+`re`，没有 ruby 就切不开，
  但汉字加假名可以按读音比例分，`殺す` = `殺`[ko,ro] + `す`[su]）、促音 `っ`
  （不贡献モーラ，只会并进相邻字符）、以及非日文语言（中文本来就逐字、英文按词）。

- **粒度能力进了对齐后端登记表**，与语言能力同一套：`qwen3` 没有 G2P 层，对它指定
  `char` 会在**开跑前**报错，而不是跑完人声分离才从服务端拿到 400。契约上补了一道
  机械检查：两个服务的 `/align` 表单字段必须完全一致。客户端只认地址不认后端，任何
  一边少声明一个字段，参数都会在那一侧被静默忽略。

## 2026-09-25（worker 转包）

- **四个单文件 worker 变成独立 project**。此前它们是 `scripts/*.py`，靠 PEP 723 内联依赖
  由 `uv run --script` 拉起；一个 600 行的文件里塞着后端、协议循环、日志配置与命令行，
  两个分离 worker 的协议循环与分发还是各写一份（注释都差不多）。

  现在：

  | 位置 | 是什么 |
  |---|---|
  | `workers/separator-demucs/` | Demucs 后端（`backend.py`）+ 入口（`__main__.py`），自己的 lock 与 `.venv` |
  | `workers/separator-audio-separator/` | 同上，audio-separator 后端 |
  | `workers/aligner-hfa/` | G2P / TextGrid 解析 / 推理 / HTTP 服务四层分开 |
  | `workers/aligner-qwen3/` | 服务 + 入口 |
  | `packages/karakara-runtime/` | 核心与 worker 共用的底座：仓库定位、日志配置、行协议（只有标准库） |

- **协议与日志配置只剩一份**。行分隔 JSON 的服务端循环、请求校验、计时、错误兜底
  （含 `SystemExit` 拦成 `ok: false`）搬进 `karakara_runtime.protocol`，两个分离后端只实现
  `separate` 与 `info`；日志配置两边共用同一份 `LOG_FORMAT`，原先那份「格式串各写一份 +
  测试比对」的权宜做法随之删除。
- **仓库根定位改成往上找标记**。以前按 `__file__` 数层数（`parents[4]`），核心与四个 worker
  的深度各不相同；现在统一走 `karakara_runtime.paths.repo_root()`：「pyproject.toml 里有
  `[tool.uv.workspace]`」+ `packages/` + `docs/` 三个一起要求，找不到就报错。
- **启动方式改成 `uv --project <目录> run python -m <模块>`**（登记表在 `karakara/backends.py`，
  实现是 `karakara_runtime.paths.uv_project_command`）。用 `--project` 而不是 `--directory`：
  后者会改掉子进程的工作目录，与手动运行时的行为不一致。
- **实测发现平台限定是必需的**：`uv lock` 默认按所有平台解一遍，而 demucs 的 git 版本在
  darwin 上把 torch 钉在 `<2.3`（本项目要 `>=2.9`），不写
  `environments = ["sys_platform == \"win32\""]` 就 lock 不出来，报错还指向一个根本不会
  运行的平台。这个冲突在 PEP 723 的脚本环境里看不到（脚本只按当前平台解析）。
- **闸门拆成两层**：`uv run python scripts/check_all.py` 一次跑 ruff（全仓库）+ 每个环境
  各自的 ty 与 pytest，project 清单按目录扫描，新加一个 worker 会被自动带上。根
  `.venv` 的 `ty`/`pytest` 只覆盖 workspace 成员，因为 worker 的重依赖不在那里。

## 2026-09-25（包结构）

- **仓库改成 uv workspace 管理的 monorepo**。此前根目录就是 `karakara` 这个包
  （`src/` + 根 `main.py`），图形工具塞在 `karakara/gui/` 里却靠 `scripts/offset_gui.py`
  拉起，两者共享一套依赖与一个入口约定，边界只存在于文档里。现在：

  | 位置 | 是什么 |
  |---|---|
  | `packages/karakara/` | 核心发行版，CLI 是 `karakara/cli.py`，命令名 `karakara` |
  | `packages/karakara-gui/` | 图形工具发行版，导入名 `karakara_gui`，命令名 `karakara-gui` |
  | 根 `pyproject.toml` | 虚拟根（`package = false`），只管工作区与工具配置 |

  图形工具**改了导入名**（`karakara.gui` → `karakara_gui`）而不是继续占 `karakara/` 的
  子目录：两个发行版各往同一个目录里塞东西会让 editable 安装互相打架。
- **测试跟着包走**：`packages/*/tests/` 放各包自己的测试，根 `tests/` 只留仓库级检查
  （文档链接、入口一致性、worker 脚本契约）。共用夹具因此移到仓库根 `conftest.py`
  （pytest 只加载从 rootdir 到测试文件路径上的 conftest），顺带删掉了「按路径加载
  `main.py`」的那套 hack，CLI 与图形入口现在都是正常 import。
- **`metadata_filter.toml` 的定位收进 `paths.repo_file`**：以前是相对 `main.py` 所在目录，
  现在它是仓库里的可编辑配置，按仓库根定位（`scripts/compare_separators.py` 那个
  CWD 相对的默认值也一并修掉）。
- **补一条文档闸门**：现状文档与 README 里再出现 `main.py` / `scripts/offset_gui.py`
  就报错。这类「文档还在教旧命令」的问题不会让任何测试变红，只会让人照着做然后失败。

## 2026-09-25

- **日志补成一套**。此前 `setup_logging()` 在 `parse_args` **之前**以硬编码级别调用，
  于是级别根本调不动，`--log-file` 也不存在；四个 worker 脚本各写一份
  `logging.basicConfig`，格式互不相同（`[worker]` / `[aligner]` / `[hfa]`），
  父进程与 worker 的 stderr 混在同一个终端里分不清谁写的。
  现在：stdout 与 stderr 的分工写死为「界面 / 诊断」（逐项失败也走诊断流），
  三个入口共用 `--log-level` / `-v` / `--log-file`，每行带进程标签，
  父进程把级别与日志文件通过 `KARAKARA_LOG_LEVEL` / `KARAKARA_LOG_FILE` 传给 worker，
  两边的 `setup_*` 都改成幂等（重复配置不再累积 handler）。
  worker 侧因为 import 不到包，格式串与环境变量名各存一份，由
  `tests/test_worker_logging.py` 机械比对。现状见
  [../current/logging.md](../current/logging.md)。

## 2026-09-24

- **对齐服务「跑得越久越慢」**（`scripts/hubertfa_aligner_server.py`）。上游
  `InferenceBase.predictions` 是累加的，而 `Exporter.save_textgrids()` 会遍历**全部**
  predictions 逐个写 TextGrid；服务端每次请求只清了 `dataset`，于是第 k 次请求要写 k 份，
  累计开销是二次的（实测固定输入连发 150 次：前 10 次 623ms、后 10 次 834ms，内存
  680MB→1054MB）。补上 `predictions.clear()` 后 750 次请求延迟全平、内存收敛在 944MB。
  见 [../records/2026-09-24-aligner-long-run-degradation.md](../records/2026-09-24-aligner-long-run-degradation.md)。
- **自动偏移估计改为显式 opt-in**：默认不再自动估计（实测误判偏多），要估计得显式给
  `--estimate-offset`，`--no-offset-estimate` 随之删除。
- **移除 mypy**：类型检查只留 ty，清掉 16 处只服务于 mypy 的 `# type: ignore`，并用 ruff 的
  `ANN` 规则接住「函数必须有注解」这条纪律。

## 2026-09-21

- **分离 worker 解码容错**（`scripts/separator_worker.py`）。单个损坏的音频包会让整个
  分离请求失败（实测某曲库文件有 5 个坏包 / 9569 个好包，位置在文件尾部），而主进程侧的
  `utils.io._decode` 默认开着 `skip_invalid`、同一个文件能正常解码。现在 worker 与它对齐：
  坏包跳过并告警，全部包都解不出时仍然报错。
- **worker 脚本路径改为绝对路径**（`karakara/paths.py`）。此前默认命令里是相对路径
  `scripts/separator_worker.py`，由 uv 按当前工作目录解析；从仓库外运行时它去找
  `E:\scripts\separator_worker.py`，以 `returncode=2` 退出，而主程序只报「分离 worker
  提前退出」。同一次改动给这个异常补上了启动命令与工作目录。
- **对齐请求改用 32 位浮点 WAV**（`utils.io.save_audio` 新增 `subtype`）。分离链路刻意全程
  32 位浮点，最后一步却把它量化成 int16 才上传，等于在终点丢掉前面保住的动态范围。A/B 实测
  影响被限制在一个帧以内（40/58 行逐单元完全一致）。
- **`load_audio_native` 支持内存缓冲区**：它内部把容器打开两次（先取采样率、再解码），同一个
  `BytesIO` 第二次打开必然失败，与音频是否合法无关。
- **补三条「只在生产里疼」的测试**：分离请求超时链路、过期 id 响应被忽略、`run_batch` 的
  `--fail-fast` 与 `finally` 语义。
- **代码内过期的后端数字**：`--refine-collapsed-words` 的帮助文本、`postprocess.py` 与
  `core._report_zero_length` 的说明都还把 qwen3 的 80ms / 22.5% 当成通用事实，默认后端
  早已是 HubertFA（10ms / 1.9%）。

## 2026-09-18

- **HubertFA 上游代码从 zip 快照改为 git submodule**（`third_party/HubertFA`，钉在 `b3f0869`）。
  快照没有出处与提交号、换台机器就没了；submodule 只让仓库多一个 gitlink，还能把第三方代码
  排除在 mypy/ty/ruff 之外。模型权重仍在 gitignored 的 `models/aligner/HubertFA/`。
- **V4 扰动稳定性检查进仓库**（`scripts/check_aligner_stability.py` + `tests/test_aligner_stability.py`），
  实测结论见 [../records/2026-09-18-aligner-choice-and-stability.md](../records/2026-09-18-aligner-choice-and-stability.md)。

## 2026-09-13

- **接入 HubertFA 后端并设为默认**（`--aligner-backend {hfa,qwen3}`）。对齐侧照搬分离侧的形状：
  一个 `AbstractAligner` 契约、每后端一个服务脚本、能力登记在 `backends.py`。契约不变，差异
  全部关在服务端。选型依据见上面那份记录。

## 2026-09-12（初版整理）

- **全局偏移估计重写**（`src/karakara/offset.py`）。原实现把每行按 `[start, start+5000ms)` 的
  方块标记，密集歌词会让指示曲线退化成近乎全 1 的实心块，任何打分函数都只能对齐两条曲线的
  重心而非起唱点；而且用的是裸点积（随重叠长度单调增长，等于惩罚偏移量本身），平局时还会被
  扫描顺序推到区间极端。改成行首窄窗 + 分母固定的判别式对比度 + 平局取更小偏移量。
- **负偏移被静默抵消**（`core._apply_offset`）。此前出现负时间戳时会把**整条时间轴回退**，
  而 LRC 里几乎总有一条 `[00:00.000]` 的元数据行，它不参与对齐却会让任何负偏移被精确抵消
  （实测含 0ms 行的文件上 `--offset -200` 的净偏移为 0，人工兜底对负值完全失效）。现在改为
  逐个把负时间戳夹到 0，偏移本身保留；被夹住的是参与对齐的行时额外告警。
- **自动偏移加两道互相独立的校验**（行区间对比度 + 首次持续人声锚点）。
- **对齐服务的响应契约**。服务端写成 `audio: list[UploadFile] | UploadFile` 时，FastAPI 对
  单个上传也会走 list 分支，于是单文件请求拿到数组响应，客户端读 `response["words"]` 抛
  `TypeError`，而逐行降级会把异常吞掉，最终写出一个**没有任何词级时间戳、退出码却是 0** 的
  文件。现在按实际文件数判定 `is_batch`，客户端容忍「长度为 1 的数组」，整首歌全部对齐失败时
  直接报错并拒绝写盘。
- **对齐服务曾被单个慢请求拖死**。`/align` 原本是 `async def` 而推理是阻塞的，一个耗时请求会
  把 `/health` 与所有后续请求一起堵死，客户端放弃后服务端还在算，最终连监听套接字都废掉。
  现在端点改成同步 `def`（FastAPI 丢进线程池），推理用一个锁串行化。
- **对齐服务端口与启动方式**：`__main__` 此前硬编码 `0.0.0.0:8000`，与 `--aligner-url` 的
  默认值（8787）和文档都不一致。现在默认 `127.0.0.1:8787`，可 `--host/--port/--model/--device`。
- **批处理容错**：`discover_batch_jobs` 此前在第一个「找不到唯一同名音频」的 LRC 上抛异常，
  导致整个曲库一首都不处理（实测 6622 首的曲库里有 86 个这样的 LRC，能配对的 6536 首全被拖死）。
  现在默认跳过并汇总，`--strict-pairs` 才恢复立即失败；发现阶段改成每个目录只枚举一次，
  同样的曲库从 >10 分钟降到 **1.8 秒**。
- **不再无限等待**：对齐请求默认 120s、分离请求默认 900s 超时（此前都是不超时）。
- **配置路径**：`metadata_filter.toml` 此前按 CWD 加载（换目录即 `FileNotFoundError`），现在按
  项目根目录定位并可用 `--metadata-filter` 覆盖。
- **元数据行滤除**：关键字从 28 项扩到约 200 项、打开 `parenthetical` 与 `id3_tags`、支持全角
  括号、新增自定义正则。度量与假阳性证据见 [../records/2026-09-12-metadata-corpus-scan.md](../records/2026-09-12-metadata-corpus-scan.md)。
- **对齐语言**：此前语言在构造时硬编码为 `Chinese`，语言判定结果从未被使用，于是英文与日文歌
  全部按中文对齐。现在 `--aligner-language auto` 按整首歌判定。
- **对齐后端的语言能力进了登记表**：`--aligner-language` 的选项是两个后端语言集合的并集
  （`yue`/`ko` 只有 qwen3 支持），此前选 `hfa` 又给 `ko` 会一路跑到服务端才拿到 400，那时人声
  分离（几十秒）已经白跑完。现在 `main()` 开跑前检查并以退出码 2 报错，另有一道机械防漂移
  测试保证登记表与服务端真正接受的语言一致。
- **`separator/demucs/patch.py` 已删除**：它在 module-level 去 patch `demucs.states.load_model`，
  但全仓库没有任何地方 import 它，完全没生效。
- **`scripts/demucs_separator_server.py` 已退役**（移到 `tmp/`，gitignored、可恢复）：`src/` 下
  从来没有客户端实现它，而它的能力已被 `scripts/separator_worker.py` 覆盖。以后若确实要跨机
  分离，更干净的做法是把 HTTP 变体放在同一套 worker 协议之后，而不是另立一套接口。
- **主进程不再 `import torch`**，`release_item_resources()` 只剩 `gc.collect()`。
- **工程卫生**：补 `[tool.ruff]` 配置（此前 ruff 是 dev 依赖却没有配置，干净检出上就报 12 条）、
  统一格式、加 `.gitattributes` 把行尾钉成 LF。
