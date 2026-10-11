# 消费方报告：karakara 升级 lemony-lrc-parser 到 0.5.0b2（2026-10-10）

> 这是写给上游的反馈，不是 karakara 的规范。所有数字都可在本机复现，命令见文末。
> karakara 侧对应的改动见 [../archive/changelog.md](../archive/changelog.md) 的
> 2026-10-10 与 2026-10-11 两组条目。
>
> 上游已经回应：四条建议里三条落地、一条被拒（理由见下方「上游回应」一节）。下面
> 一到八节是反馈原文，未按回应回头改写。

## 摘要

1. **这次升级的实际差异全部来自 0.4.1，不是 0.5.0。** karakara 原来的门槛是
   `>=0.4.0b2,<0.5.0`，实测这个范围解析到 **0.4.1**；只是锁文件一直停在 0.4.0b3，
   而 `uv lock` 不会主动升级。0.4.1 到 0.5.0b2 在 6639 个真实文件上是零变化。
2. **0.4.1 的两条修复合并起来改变了 53% 真实文件的解析结构**：只有时间戳、没有正文的
   行不再产生空歌词行，改当上一行的行尾。
3. **0.4.1 起序列化器新增的那条告警，措辞描述的后果在多数情况下不会发生。** 行有显式
   结尾时读回来仍是一行，只是行首多一个零文本词元；真会拆行的只有「行没有显式结尾」那
   一种写法。karakara 一次正常运行就会吐 35 条。
4. **0.5.0 对消费方是零成本升级。** 破坏性改动（`metadata` 换类型、`==` 语义、
   `lemonyrics` 命令、`on_event` 签名）karakara 一个都没用到。
5. 三条建议加一条可选取舍：告警按 `line_end is None` 分成两种措辞；把 0.4.1 那条行尾
   语义变化在 changelog 里单列并写明影响面；在 README 给一个「从看日志改成读
   `ParseReport`」的前后对照；以及序列化时能否对首词元改用尖括号。

## 上游回应（2026-10-11 补记）

四条建议的处理结果，以及 karakara 侧的复核：

| 建议 | 结果 | 上游做了什么 |
|---|---|---|
| 6.1 告警按后果分两种措辞 | 采纳 | 判据与解析器的重复行简写分支同一套：真会拆行才 warning，不拆的降到 debug |
| 6.2 行尾语义那条在 changelog 单列 | 采纳 | 0.4.1 段补升级提示，写明按行遍历的消费方会看到行下标前移 |
| 6.3 README 给「从看日志改成读报告」的例子 | 采纳 | 新增该节，并由上游的测试真的执行示例、核对输出，中英两份都查 |
| 6.4 序列化时把首词元改写尖括号 | 拒绝 | 选了 `use_bracket_for_byword_tag=True` 就等于接受方括号的表达能力，混用会让只认方括号的播放器读不到；写进上游的 not-planned |

拒绝那条的理由成立，不再跟进。上游随后发布 0.5.0b3，karakara 已升上去；再往后是
0.5.0rc1，karakara 也跟上了。

复核（不只看上游的说明）：

- 告警判据独立验过：另外构造五类形状（无后续标签、后续标签更大、更小、相等、多词元），
  逐例比对「是否发 warning」与「真实重解析后是否真拆行」，五例全部一致。真实产物里被
  点名的那一行现在只记 debug。一次正常运行（`spark_for_dream`）的 WARNING 从 35 条降到
  0 条。
- 产物零影响：6639 个真实 LRC 的结构签名与 0.5.0b2 逐文件相同，0 个文件有差异（那是当时
  的语料规模；到 0.5.0rc1 那次已经涨到 6659 个）。
- 端到端：270 个对齐单元、0 个零长度，与此前一致。

0.5.0b3 另有两项本仓库暂未采用的能力：写出侧的结构化报告 `dump_with_report`（与
`parse_with_report` 对称，正是 6.3 那条建议在写出侧的对应物），以及
`SerializationOptions(line_ending=...)`。行尾那条对本仓库没有实际影响（产物本来就是
CRLF，与曲库一致），显式指定只是去掉对平台的依赖。

另有一条不在这四条里的观察，是后续单聊时补的：`strict=True` 会因为 `end-marker-ignored`
拒绝真实文件。上游在 0.5.0rc1 里把它移出了 `STRICT_ERROR_CODES`（同语料从拒绝 10.1% 变成
0），并把重复的结束标记改成只计数。

## 一处表述更正（2026-10-11）

§6.3 里写的「karakara 现在把 `lemony_lrc_parser` 的日志整个静音」不准确。实际是
`karakara_runtime/logging.py` 里的 `setLevel(max(level, logging.INFO))`，也就是**压到
INFO**：llp 的 WARNING 与 INFO 照旧会进 karakara 的日志，只有 DEBUG 被丢掉。证据是那次
反馈发出时留下的日志：同一条命令在 0.5.0b2 下有 35 行来自 `lemony_lrc_parser`。

因此 §6.3 的结论要收一下。「完全不可见」只对**只在报告里计数的东西**成立（
`reference_lines_attached` / `end_markers_applied` 根本没有日志），以及只在 DEBUG 记的
那些（例如没有正文的参考行被跳过）。WARNING 级别的事件（孤儿行、乱序逐字标签）当时是
进日志的，只是淹没在噪声里，而且没有可编程的形式。

上游 0.5.0b3 的 changelog 沿用了「把库的日志静音的消费方（例如 karakara）」这个说法，
同属这条不准确的表述。

## 一、karakara 用到 llp 的哪些面

karakara 是「音频 + 行级 LRC 到逐字 LRC」的对齐工具。llp 在它这里只承担两件事：
**读入 LRC** 与 **按固定选项写出 LRC**。

用到的 API 很少：`Lyrics.loads` / `Lyrics.dumps` / `Lyrics.copy` / `SerializationOptions`
/ `lemony_lrc_parser.offset` 的 `apply_delta` 与 `iter_all_timestamps`，以及模型侧的
`line.start` / `line.end` / `line.text` / `line.content` / `line.reference_lines` 与
参考行里的 token。

写出选项固定为：

```python
SerializationOptions(
    use_bracket_for_byword_tag=True,  # foobar2000 兼容，是本项目产物的主要消费方
    line_tag_decimal_length=3,
    word_tag_decimal_length=3,
)
```

`metadata` 只被整体透传（`Lyrics(metadata=working_lyrics.metadata)`），既不按下标取值
也不序列化它。

## 二、语料与对比方法

| | |
|---|---|
| 语料 | 6639 个 `.lrc`：仓库的 `samples/` 6 个，加 `D:\MUSIC` 全库（只读） |
| 方法 | 逐文件记一份结构签名（每行的行首、行尾、正文长度、词元数、无 `end` 的词元数），跨版本比签名 |
| 补充判据 | 文本不动点：`dumps(loads(raw))` 再读再写，是否仍是同一段文本 |

## 三、真正的分界线是 0.4.0b3 到 0.4.1

| 对比 | 结构有变化的文件 |
|---|---|
| 0.4.0b3 → 0.4.1 | 3549 / 6639（53.5%） |
| 0.4.1 → 0.5.0b2 | **0 / 6639** |

按变化类型分：

| 类型 | 文件数 |
|---|---|
| 完全相同 | 3090 |
| 只丢了「空正文行」 | 23 |
| 只补了行尾 | 37 |
| 丢空行 + 补行尾 | 3489 |

前两类加最后一项是同一个现象（下面第一小节）；只有 37 个文件是单纯的行尾从隐式变显式。

### 3.1 只有时间戳没有正文的行，改当上一行的行尾

`samples/test.lrc` 里的这一段：

```text
[01:10.50]含有空格的    歌词文本
[01:15.00]
```

| | 0.4.0b3 | 0.4.1 / 0.5.0b2 |
|---|---|---|
| 解析出的行数 | 2（第二条是空行） | 1 |
| `[01:10.50]` 那行的 `end` | `None` | `75000` |

影响面是 3512 个文件：行数少 1，上一行的 `end` 从 `None` 变成具体时间，**后续行的下标
整体前移**。按行遍历的消费方（karakara 的日志与逐行处理都是按下标走的）会看到所有行号
变化。

### 3.2 行尾标签不再被当乱序标签丢掉

`[00:00.00]あ[00:00.00][00:01.00]い[00:01.00]`：

| | 0.4.0b3 | 0.4.1 / 0.5.0b2 |
|---|---|---|
| 提示 | `Unordered time tag dropped: prev=1000, now=1000` | 无 |
| 行的 `end` | `None`（标签被丢弃） | `1000` |
| 写回 | `[00:00.000]あ[00:00.000][00:01.000]い` | `[00:00.000]あ[00:00.000][00:01.000]い[00:01.000]` |

这是修 bug：旧版静默丢掉了信息，新版保住了。但它同时给消费方带来一个新的组合态（见
第四节），karakara 为此做了一处适配。

## 四、那条新告警：措辞与后果不符

告警原文：

```text
Byword tag for the first token of the line starting at 22950ms is written as
'[00:23.120]' because use_bracket_for_byword_tag=True; re-parsing will read it
as a line time tag and split this line into two
```

**只有行没有显式结尾时才真的拆**，而且拆得很难看：

```text
写出   [00:01.000][00:02.000]abc
读回   2 行
         第 0 行 'abc'
         第 1 行 'abc'          <- 正文在两行里各出现一次，且只有 warning
```

**行有显式结尾时不拆**，读回来是一行，只是行首多一个零文本词元：

```text
写出   [00:01.000][00:02.000]abc[00:03.000]
读回   1 行，正文 'abc'，2 个词元：''@1000..2000 | 'abc'@2000..3000
```

karakara 的产物全部是后者（行尾一定是显式的）。这不是推测，用真实产物可以复现。一次
正常运行 `samples/spark_for_dream.mp3` 的产物，日志里 **35 条 WARNING 全部来自这一条
告警**，其中被点名的一行是：

```text
原文   [03:43.150][03:43.369]Feel [03:43.728]my [03:44.059]electricity[03:45.830]
读回   1 行，正文 'Feel my electricity'，4 个词元
         ''@223150..223369 | 'Feel '@223369..223728 | 'my '@223728..224059 |
         'electricity'@224059..225830
```

整份产物 55 行进出都是 55 行，行内重复标签 0 处。

告警还有第二个来源：把尖括号写法的文件改写成方括号时也会命中。`D:\MUSIC` 里有 5 个
这样的文件，合计 145 条；仓库 `tmp/` 下 karakara 自己的产物 4 个文件 70 条。

## 五、0.5.0b2 相对 0.4.1 的改动

对 karakara 是零影响，逐条核过：

| 0.5.0 的改动 | karakara 是否受影响 |
|---|---|
| `Lyrics.metadata` 由 `dict` 换成 `Metadata`（有序、同名可重复） | 否。只整体透传，不按下标取值也不 json 序列化 |
| `Lyrics == Lyrics` 改比 metadata | 否。没有用 `==` 比较歌词 |
| `lemonyrics` 命令移除，改用 `python -m lemony_lrc_parser` | 否。没有引用 |
| `parse_line(on_event=...)` 回调改收 `ParseEvent` | 否。没有用这个参数 |
| `Metadata.items()` 相对 b1 改回 `Mapping` 视角 | 否。与 0.4.x 的 `dict.items()` 一致，正是我们期望的 |

另外实测：6639 个文件里**没有**出现重复同名 metadata tag，所以「保留重复」这条改进在
真实数据上测不出差别，只能靠单元测试保证。

## 六、给上游的建议

### 6.1 那条告警按后果分两种措辞，或只在真会拆时告警

现在一条措辞覆盖了两种完全不同的后果（拆行且正文重复，与只多一个零文本词元），而后者
才是常见情形。建议：

- `line_end is None` 时保留现在的措辞，它是真的会丢结构；
- `line_end is not None` 时改成「会多一个零文本词元，正文不受影响」，或者降为 debug。

判据是现成的（序列化时就知道 `line_end`），不需要额外推导。这样 karakara 这类消费方的
日志不会再被 35 条/首的噪声占满。

### 6.2 行尾语义那条变化值得在 changelog 里单列并写明影响面

它现在在 0.4.1 的 `Fixed` 段里，标题是「空正文行按 SPL 读作纯结束标记，不再产生空
歌词行」。但从消费方看，这条的实际影响是「53% 的真实文件解析结构变化、行数少 1、行下标
前移」，比标题读起来大得多。我是跑了对比才发现的，不是读 changelog 读出来的。

建议在 `Changed` 段单列一条，并直接写「按行遍历的消费方注意行下标会前移」。

### 6.3 README 里给一个「从看日志改成读 ParseReport」的例子

karakara 现在把 `lemony_lrc_parser` 的日志整个静音（`karakara_runtime.logging` 里的
`THIRD_PARTY_NOISE`），理由是逐行内部动作太吵。代价是「这份输入有多少行被丢、多少个
逐字标记被忽略、哪条行尾推断被丢弃」对我们完全不可见。

`parse_with_report` 正好解决这个：把日志变成可编程检查的数据，在产物旁边报出来。建议
在 README 的解析报告一节加一个前后对照，比在 changelog 里描述 API 更有说服力。这条对
本仓库直接有用，因为我们正是那个把日志静音的消费方。karakara 侧是否采用另说。

### 6.4 可选：`dumps` 能否避免首词元的方括号歧义

根因是方括号写法的表达能力不足：`[行首][首词元起点]正文` 与「两个行标签」在文本上不可
区分。如果首词元起点与行首不同时改用尖括号（与「空正文行改用尖括号写出」是同一取向），
这个歧义就不存在了。代价是产物混用两种括号，某些播放器可能只认方括号。

这一条按需取舍，前三条不依赖它。

## 七、未验证与不确定的部分

- 没有在 llp 0.5.0b2 上重跑 karakara 的完整对齐链（需要 GPU、模型与分离）。做的是
  llp 层的读写对比，加一次真实端到端（`samples/spark_for_dream`，产物 270 个对齐单元、
  0 个零长度）。未覆盖的是「对齐器输出经过 llp 写出的那一小段」之外的一切。
- 语料以中日文曲目为主，英文只有少量；没有韩语、粤语等其它语言的文件。
- 「告警只在行无显式结尾时才对应真拆行」这条结论来自构造用例。5 个命中的真实文件都是
  尖括号来源、且都有显式结尾，所以真实语料里没找到会真拆的样本。
- 0.4.1 与 0.5.0b2 的行为一致性是在 karakara 的读写路径上验的（解析结构与文本不动点），
  没有覆盖 0.5.0 新增 API 的行为。
- 逐文件的签名对比只比结构，不比 metadata 的条目顺序。

## 八、复现

语料先取快照，再逐版本对比：

```bash
# 结构签名（每个版本跑一次）
uv run --no-project --with "lemony-lrc-parser==0.4.1" \
  python tmp/llp_signature_probe.py tmp/sig_0.4.1.json samples 'D:\MUSIC'
uv run --no-project --with "lemony-lrc-parser==0.5.0b2" \
  python tmp/llp_signature_probe.py tmp/sig_0.5.0b2.json samples 'D:\MUSIC'

# 文本不动点与告警计数
uv run --no-project --with "lemony-lrc-parser==0.5.0b2" \
  python tmp/llp_fixpoint_probe.py tmp/fp_0.5.0b2.json 400 samples 'D:\MUSIC'

# 那条告警的两种后果（构造用例，自带对照）
uv run --no-project --with "lemony-lrc-parser==0.5.0b2" python tmp/llp_warning_case.py

# 解析结构逐例对比
uv run --no-project --with "lemony-lrc-parser==0.4.1" \
  python tmp/llp_parse_case.py '[00:00.00]あ[00:00.00][00:01.00]い[00:01.00]'
uv run --no-project --with "lemony-lrc-parser==0.5.0b2" \
  python tmp/llp_parse_case.py '[00:00.00]あ[00:00.00][00:01.00]い[00:01.00]'
```

`uv run --no-project --with` 让两个版本可以并排跑，不碰项目自己的 `.venv`。探针脚本都在
仓库的 `tmp/` 下（该目录不进 git）。

## 附：karakara 侧为此做的适配

把 0.4.1 与 0.5.0b2 分成了两个提交，前者带行为变化与适配，后者只是跟上依赖。

适配本身在 `packages/karakara/src/karakara/core.py` 的 `_merge_zero_length_tokens`：
原来的判据只看**词元自带**的零时长（`start == end`，或 `start is None` 且 `end` 不晚于
前一个时间戳）。3.2 那条修复之后多出一种「**由行尾标签造出来**的零时长」：末词元的
`end` 缺省，而起点正好落在行尾，于是它被行尾标签收成零时长，产物里出现行内重复标签
（播放器无法单独高亮）。判据加上这一类，并把行尾时间在对齐与保留两条路径上都传下去。

第二条路径是构造用例时才发现的：行 `[00:00.00]あい [00:00.50]` 里对齐器只认了「あ」，
剩下的「い 」成为尾部词元，起点正好等于行尾，同样塌成零时长。

触及面实测很窄：6639 个文件里 34 个、共 121 行（参考行 0 处）。回归用例在
`packages/karakara/tests/test_zero_length.py`。
