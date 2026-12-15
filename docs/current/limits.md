# 已知限制

这一页只列**现在还成立**的限制与副作用。已经修好的东西在
[../archive/changelog.md](../archive/changelog.md)，某条限制的依据在 [../records/](../records/)。

## 会影响产物质量

- **零长度单元与精度下限取决于后端。** HubertFA 帧移 10ms，日文样本零长度单元 1.9%、
  行区间覆盖率 88.8%。处理方式见 [aligner.md](aligner.md)。
- **歌词错一个字的代价是「从错处往后全毁」。** 扰动点**之前**的边界漂移在日文上恒等于 0，
  错处**之后**的中位漂移 329 到 519ms、p90 约 2.1 秒。HubertFA 从左到右锚定，没有「只取最优
  连续子序列」那种容错，所以 VOCALOID 的错字与重复段落会命中这个坑，而且**产物上看不出
  异常**（覆盖率与单调性都正常）。遇到就手工修歌词，或用 `--target-lang` 跳过该行。
- **分离质量比片段边界重要得多。** 片段两端各加减 100ms 时行内边界中位只漂 1ms；把分离
  人声换成原始混音，中位漂 18.5ms、p90 398ms（日文）。想再提高质量就换更好的分离模型，
  不要调切段。
- **行尾可能拖进间奏。** 送给对齐器的片段是 `[本行起点, 本行行尾)`（没有显式行尾时
  用下一行起点），而 HubertFA 的输出是对整段的连续划分，最后一个单元会吃掉剩下的时间；
  产物的行尾就是它的结束时刻。所以当一行唱完之后还有长间奏时，这一行的高亮会一直拖到
  间奏结束。333 行里 5 行（1.5%）的行尾晚于人声结束 1 秒以上，最严重的一例晚了
  88 秒；没有显式行尾时，**最后一行**尤其容易（它的窗口右端是音频末尾，命中率是其余
  行的 30 倍）。
  `--trim-line-tail` 可以修掉这类情形（默认关闭，参数、守卫与效果见
  [aligner.md](aligner.md)；评估过程见
  [records/2026-09-23-line-tail-trimming.md](../records/2026-09-23-line-tail-trimming.md)）。
- **自动偏移估计不可靠，因此默认关闭。** 两条判据各自都会错且错在不同的歌上，所以它默认
  不动时间轴；要偏移请用 `--offset` 手动给，或在 app 里逐行微调，`--estimate-offset` 是显式承担
  误判风险的选择。见 [offset.md](offset.md)。
- **LRC 与音频版本不匹配时无解。** 歌词与音频属于不同剪辑时任何全局常量偏移都不成立，
  这类输入**需要人工发现**（`--offset` 或先看 `--dump-dir` 的产物）。
- **偏移估计存在可辨识性平台**：密集行首整体落在同一个长人声区间内时，区间内存在无法区分
  的平台，结果由平局规则决定。该估计器只有全局常量偏移一个自由度，处理不了逐行漂移。
- **同一首歌跑两次，结果不完全一样。** 分离（Demucs，CUDA）有 run-to-run 的浮点非确定性，
  两条人声轨相关 0.998、中段最大差 0.076（不是时间平移）。流水线本身是确定的：给同一份
  人声轨，产物逐字节一致；但真实跑动每次都重新分离，于是同一首歌两次跑出 221/304 个
  标签不同、最大差 12.4 秒（个别边缘行的切分翻了，之后的边界整体位移）。所以**单次产物的
  边界不该当精确值**，任何「改进了吗」的比较都要在同一份人声轨上做。见
  [records/2026-09-24-run-to-run-variance.md](../records/2026-09-24-run-to-run-variance.md)。

## 行为与副作用

- **元数据行仍然充当切段边界**，这是刻意的（摘掉它们反而会让切段变长、把器乐段圈进去）。
  见 [metadata-filter.md](metadata-filter.md)。
- **`--dump-dir` 会为每一行歌词导出一个 WAV**（`05_line_<i>.wav`），一首歌几百个文件。
- **`--min-vocal-activity` 是相对阈值**：它用的是按峰值归一化到 1 的能量曲线，所以一首歌
  只要有一个响的副歌，安静的主歌就可能整段被跳过。
- **「X by Y」这条自定义模式有理论上的误伤面**：英文歌词 `Sound by the sea` 这类会被判成
  署名。本库暂无命中，真遇到就删掉 `[custom] patterns` 里那一条。

## 工程

- **app 的计算全部经 engine HTTP；engine 可由 app 拉起或外部启动。** 纯手动编辑/打轴
  不依赖 engine；对齐与显式分离用 job 轮询而不是 SSE。失败报告不会保存，逐词生成仍受
  core 的 “没有词级时间就报错” 约束。见 [app/README.md](../../app/README.md)。
- **app 多轨已能混音，但还没有按歌手拆 stem。** 歌词轨/参考音频轨可增删、排序、改颜色/
  高度、启用/独奏、改 gain，并绑定歌手/语言；还没有专门的多歌手路由。Align 只针对当前
  活动歌词轨。
- **engine 有 align/separate job、实例接口与 `/v1/shutdown`，`analyze` 尚未实现。**
  `only_lines` 与 align 时上传已分离 `vocals` 跳过分离已支持。取消本地受管分离节点会强停
  进程树；非受管远程节点只能取消等待与断开调用，不能停止其服务进程，单次对齐请求仍只能等
  返回或超时。job 表在内存里，重启或 TTL 过期后旧 job 会丢。
  控制面只能绑定回环地址；远程节点通过显式开启的节点面和预共享令牌注册，app 不接触
  pid/argv/端口。对齐节点默认仍连接外部服务，显式给 `--aligner-cmd` 或
  `KARAKARA_ALIGNER_CMD` 时才由池拉起受管本地对齐节点。见
  [engine README](../../packages/karakara-engine/README.md)。
- **app 支持 owned 与 attached 两种 engine。** 目标 URL 已有健康 engine 时按 attached
  连接、退出保留；本机回环地址没有 engine 时 app 直接拉起已同步 venv 的
  `karakara-engine` 作为 owned 子进程，退出时请求 `/v1/shutdown` 并等待/清理进程树；
  非回环地址只连接不启动。同机多实例只靠健康探测与端口占用避免重复，没有额外单实例锁；owned
  engine 默认继承 app 的 stderr（GUI 无控制台时需自行配置日志）。
- **本地节点直接执行已同步 venv 的 console script 或显式 command，运行时不同步 uv 环境。**
  缺少入口会报 `executable_missing`；Windows 用 Job Object（失败回退 taskkill）清理进程树，
  POSIX 用独立进程组。worker 环境要在安装/开发阶段手动 `uv sync --project ...`，见
  [environments.md](environments.md)。
- **CLI 已收缩为 `align` / `batch` / `doctor` / `version`。** 入口是 `karakara` 或
  `python -m karakara_core.cli`；旧的无子命令调用仍是 `align` 的迁移期别名。
  旧 `karakara-gui` 已删除，当前唯一桌面端是 `app/`。
- **没有 CI。** `ruff` / `ty` / `pytest` 都配好了，一次跑完用 `just check`（它调
  `scripts/check_all.py`，覆盖根环境与三个 worker 共 10 步），但仓库里没有 workflow，
  所以每次都得手动触发。
- **`samples/` 下有音频二进制入库**（约 19MB），版权归各自的原始创作者所有。
- **`audio-separator` 后端的模型清单查询要联网**：`--list-models` 需要访问
  `raw.githubusercontent.com`，被墙时只能直接给 `--separator-model`。
- **第三方代码与模型不进仓库**：`third_party/HubertFA` 是 submodule（首次使用要
  `git submodule update --init`），`models/` 被 gitignore。换台机器要各自准备。
