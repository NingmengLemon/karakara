"""``karakara`` 命令行入口。

命令集刻意收窄为 ``align`` / ``batch`` / ``doctor`` / ``version``：把行级 LRC
加上音频跑成逐字 LRC，或在本地检查环境。文件选择与时间轴编辑属于 app，不在这里。
旧调用 ``karakara -l ... -a ...`` 在迁移期保留为 ``align`` 的别名。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable
from dataclasses import asdict, replace
from importlib.metadata import PackageNotFoundError, version
from logging import DEBUG, getLogger
from pathlib import Path

from karakara_runtime.logging import add_logging_arguments, setup_logging
from karakara_runtime.paths import REPO_ROOT, repo_file, venv_script_path

from karakara_core import backends
from karakara_core.adapters import DefaultRegistry
from karakara_core.backends import (
    ALIGNER_BACKENDS,
    DEFAULT_ALIGNER_BACKEND,
    DEFAULT_SEPARATOR_BACKEND,
    SEPARATOR_BACKENDS,
    UnsupportedAlignerGranularity,
    UnsupportedAlignerLanguage,
)
from karakara_core.cli.batch import (
    BatchJob,
    discover_batch_jobs,
    process_job,
    release_item_resources,
)
from karakara_core.compute import EndpointSpec, Pool
from karakara_core.errors import InvalidOptions
from karakara_core.preprocess import AudioPreprocessConfig
from karakara_core.reports import RunReport
from karakara_core.service import AlignOptions, KaraokeService
from karakara_core.trim import TailTrimConfig
from karakara_core.utils.metadata import MetadataFilter

logger = getLogger(__name__)

#: 仓库自带的元数据过滤配置。它是**仓库里的可编辑配置**，不是包数据，所以按仓库根
#: 定位（走 `paths.repo_file`），而不是 CWD，也不是包目录。
_DEFAULT_METADATA_FILTER = repo_file("metadata_filter.toml")
_SKIPPED_PREVIEW_LIMIT = 10
_COMMANDS = ("align", "batch", "doctor", "version")


def _describe(descriptions: Iterable[str]) -> str:
    """把登记表里的描述渲染成 argparse 的 help 片段（同一段话只写一遍）。"""
    return "；".join(descriptions)


def _add_alignment_options(
    parser: argparse.ArgumentParser, *, json_output: bool
) -> None:
    """align 与 batch 共用的对齐/分离选项。"""
    parser.add_argument(
        "--dump-dir",
        "-d",
        type=Path,
        default=None,
        help="调试音频导出目录（批处理时在其下按相对路径创建子目录）",
    )
    offset_group = parser.add_mutually_exclusive_group()
    offset_group.add_argument(
        "--offset",
        type=float,
        default=None,
        help=(
            "手动指定全局时间偏移（ms）。正值=LRC偏早需延迟, 负值=LRC偏晚需提前。"
            "默认不偏移；这是拿到正确偏移的推荐方式（可在 app 里逐行微调）"
        ),
    )
    offset_group.add_argument(
        "--estimate-offset",
        action="store_true",
        help="显式要求自动估计全局偏移（默认关闭）。估计值还要过两道校验",
    )
    parser.add_argument(
        "--aligner-backend",
        choices=tuple(ALIGNER_BACKENDS),
        default=DEFAULT_ALIGNER_BACKEND,
        help=(
            f"对齐后端（默认: {DEFAULT_ALIGNER_BACKEND}）。各后端是独立服务、共用同一套 "
            f"/v1/align 契约：{_describe(b.description for b in ALIGNER_BACKENDS.values())}"
        ),
    )
    parser.add_argument(
        "--aligner-url",
        default=None,
        help=(
            "对齐服务地址；缺省按 --aligner-backend 选（"
            + "，".join(f"{n} → {b.default_url}" for n, b in ALIGNER_BACKENDS.items())
            + "）"
        ),
    )
    parser.add_argument(
        "--aligner-cmd",
        nargs="+",
        default=None,
        help=(
            "显式本地对齐节点启动命令（拉起受管进程并读取启动握手）；"
            "与 --aligner-url 互斥，缺省连接 --aligner-url 或后端默认地址"
        ),
    )
    parser.add_argument(
        "--aligner-timeout",
        type=float,
        default=120.0,
        help="单次对齐请求超时秒数（默认: 120；0 或负数表示不超时）",
    )
    parser.add_argument(
        "--metadata-filter",
        type=Path,
        default=_DEFAULT_METADATA_FILTER,
        help=f"元数据行过滤配置（默认: {_DEFAULT_METADATA_FILTER.name}，随仓库定位）",
    )
    parser.add_argument(
        "--aligner-language",
        choices=("auto", "zh", "ja", "en"),
        default="auto",
        help=(
            "送给对齐器的语言；auto=按整首歌判定（有假名判日语，否则有汉字判中文，"
            "否则有拉丁字母判英语）（默认: auto）"
        ),
    )
    parser.add_argument(
        "--aligner-ja-granularity",
        choices=("word", "char"),
        default=None,
        help=(
            "日文片段的粒度：word=按 pykakasi 的分词，char=细到字符。不指定时用后端自己的"
            "默认值（hfa 是 char）。只对日文有效"
        ),
    )
    parser.add_argument(
        "--target-lang",
        choices=("zh", "ja", "en"),
        default=None,
        help="只对齐该语言的行，其余行原样保留（默认: 不限制）",
    )
    parser.add_argument(
        "--no-normalize",
        action="store_true",
        help="禁用响度归一化",
    )
    parser.add_argument(
        "--no-vibrato-suppress",
        action="store_true",
        help="禁用颤音抑制",
    )
    parser.add_argument(
        "--compress",
        action="store_true",
        help="启用动态范围压缩（默认关闭）",
    )
    parser.add_argument(
        "--min-vocal-activity",
        type=float,
        default=0.01,
        help="低于该归一化人声活动度的行不对齐（默认: 0.01；0=关闭）",
    )
    parser.add_argument(
        "--refine-collapsed-words",
        action="store_true",
        help="把对齐器返回的零长度词摊进其后的空隙（默认关闭，属于推断值）",
    )
    parser.add_argument(
        "--trim-line-tail",
        action="store_true",
        help="把每行音频窗口右端提前到「人声结束 + 300ms」（默认关闭）",
    )
    parser.add_argument(
        "--existing-byword-policy",
        choices=("realign", "preserve"),
        default="realign",
        help="已有逐字时间标签的处理方式（默认: realign；preserve=原样保留）",
    )
    parser.add_argument(
        "--separator-backend",
        choices=tuple(SEPARATOR_BACKENDS),
        default=DEFAULT_SEPARATOR_BACKEND,
        help=(
            f"分离后端（默认: {DEFAULT_SEPARATOR_BACKEND}）。两者都通过 HTTP 节点执行，"
            f"主环境不需要 torch："
            f"{_describe(b.description for b in SEPARATOR_BACKENDS.values())}"
        ),
    )
    parser.add_argument(
        "--separator-cmd",
        nargs="+",
        default=None,
        help="自定义 worker 启动命令，优先级最高（缺省按 --separator-backend 选择）",
    )
    parser.add_argument(
        "--separator-model",
        default=None,
        help="分离模型名（默认交给 worker；可用 worker 的 --info 查看本地模型）",
    )
    parser.add_argument(
        "--separator-device",
        default=None,
        help="分离设备，如 cuda:0 / cpu（默认交给 worker 自动选择）",
    )
    parser.add_argument(
        "--separator-model-dir",
        type=Path,
        default=None,
        help="分离模型仓库目录（默认交给 worker 自带的路径）",
    )
    parser.add_argument(
        "--separator-timeout",
        type=float,
        default=900.0,
        help="单次分离请求超时秒数（默认: 900；0 或负数表示不超时）",
    )
    parser.add_argument(
        "--sep-work-dir",
        type=Path,
        default=None,
        help="分离中间产物目录（默认用系统临时目录；每首歌用完即删）",
    )
    if json_output:
        parser.add_argument(
            "--json",
            action="store_true",
            help="把运行报告按 JSON 输出到 stdout（批次每项一行 JSON）",
        )
    add_logging_arguments(parser)


def _add_io_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--lyrics",
        "-l",
        required=True,
        help="行级 LRC 歌词文件路径",
    )
    parser.add_argument(
        "--audio",
        "-a",
        required=True,
        help="音频文件路径（支持 wav/mp3/flac/m4a）",
    )
    parser.add_argument(
        "--output",
        "-o",
        default=None,
        help="输出 .lrc 路径（默认为输入歌词同目录下的 <名字>.kara.lrc）",
    )


def _add_batch_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "patterns",
        nargs="+",
        metavar="GLOB",
        help='输入 glob 模式（程序自己递归展开，如 "songs/**/*.lrc"）',
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="输出根目录；默认与每个输入 LRC 同目录（给出时保留相对目录结构）",
    )
    parser.add_argument(
        "--strict-pairs",
        action="store_true",
        help="遇到无法配对的 LRC 立即失败（默认跳过并汇总）",
    )
    parser.add_argument(
        "--fail-fast",
        action="store_true",
        help="批处理时遇到第一个失败任务立即停止",
    )


def build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="karakara",
        description="Karaoke lyrics alignment tool — 根据音频和行级 LRC 歌词生成逐字歌词",
    )
    subparsers = parser.add_subparsers(
        dest="command", metavar="{align,batch,doctor,version}"
    )

    align_parser = subparsers.add_parser(
        "align",
        help="单文件：LRC + 音频 -> 逐字 LRC",
        description="对单个音频与行级 LRC 做逐字对齐。",
    )
    _add_io_options(align_parser)
    _add_alignment_options(align_parser, json_output=True)

    batch_parser = subparsers.add_parser(
        "batch",
        help="批处理：按 input glob 配对 LRC 与同名音频",
        description="展开 input glob，按同目录同 stem 配对 LRC 与音频并逐项对齐。",
    )
    _add_batch_options(batch_parser)
    _add_alignment_options(batch_parser, json_output=True)

    subparsers.add_parser("doctor", help="检查模型、worker 项目与配置路径")
    subparsers.add_parser("version", help="打印 core/CLI 版本")
    return parser


def build_separator_spec(args: argparse.Namespace) -> EndpointSpec:
    """按 CLI 选项构造分离节点规格；显式命令优先，缺省由登记表补全。"""
    return EndpointSpec(
        capability="separator",
        backend=args.separator_backend,
        model=args.separator_model,
        device=args.separator_device,
        model_dir=args.separator_model_dir,
        command=tuple(args.separator_cmd) if args.separator_cmd is not None else None,
        request_timeout_s=backends.resolve_timeout(args.separator_timeout),
    )


def build_aligner_spec(args: argparse.Namespace) -> EndpointSpec:
    """按 CLI 选项构造对齐节点规格（本地命令优先；超时 ``<=0`` 视为不限）。"""
    if args.aligner_cmd is not None:
        return EndpointSpec(
            capability="aligner",
            backend=args.aligner_backend,
            command=tuple(args.aligner_cmd),
            request_timeout_s=backends.resolve_timeout(args.aligner_timeout),
        )
    return EndpointSpec(
        capability="aligner",
        backend=args.aligner_backend,
        url=backends.resolve_aligner_url(args.aligner_backend, args.aligner_url),
        request_timeout_s=backends.resolve_timeout(args.aligner_timeout),
    )


def build_preprocess_config(args: argparse.Namespace) -> AudioPreprocessConfig:
    """按 CLI 选项构造预处理配置。"""
    return AudioPreprocessConfig(
        normalize=not args.no_normalize,
        suppress_vibrato=not args.no_vibrato_suppress,
        compress=args.compress,
    )


def build_trim_config(args: argparse.Namespace) -> TailTrimConfig | None:
    """按 CLI 选项构造行尾裁剪配置（``--trim-line-tail`` 关闭时为 ``None``）。"""
    return TailTrimConfig() if args.trim_line_tail else None


def resolve_offset(args: argparse.Namespace) -> float | None:
    """CLI 的**手动**偏移；没给就是 ``None``（表示不偏移）。"""
    offset = args.offset
    return offset if isinstance(offset, float) else None


def resolve_ja_granularity(args: argparse.Namespace) -> str:
    """实际要送给对齐器的日文粒度。"""
    return backends.resolve_granularity(
        args.aligner_backend, args.aligner_ja_granularity
    )


def build_align_options(args: argparse.Namespace) -> AlignOptions:
    """把命令行上的对齐相关选项收成一个 :class:`AlignOptions`。"""
    return AlignOptions(
        aligner_language=args.aligner_language,
        target_lang=args.target_lang,
        ja_granularity=resolve_ja_granularity(args),
        offset_ms=resolve_offset(args),
        estimate_offset=args.estimate_offset,
        min_vocal_activity=args.min_vocal_activity,
        existing_byword_policy=args.existing_byword_policy,
        refine_collapsed_words=args.refine_collapsed_words,
        trim_line_tail=build_trim_config(args),
        preprocess=build_preprocess_config(args),
        metadata_filter=MetadataFilter.from_file(args.metadata_filter),
        dump_dir=args.dump_dir,
        separate_work_dir=args.sep_work_dir,
        aligner_backend=args.aligner_backend,
        separator_backend=args.separator_backend,
        separator_model=args.separator_model,
    )


def _report_json(report: RunReport) -> str:
    return json.dumps(asdict(report), ensure_ascii=False)


def run_batch(args: argparse.Namespace) -> int:
    """展开 input glob 并批量执行，共享模型、客户端与连接池。"""
    output_dir = args.output_dir.resolve() if args.output_dir is not None else None
    try:
        discovery = discover_batch_jobs(
            args.patterns, output_dir, strict=args.strict_pairs
        )
    except ValueError as exc:
        print(f"batch discovery failed: {exc}", file=sys.stderr)
        return 1
    jobs = discovery.jobs
    json_mode = bool(getattr(args, "json", False))
    if discovery.skipped and not json_mode:
        print(
            f"Skipped {len(discovery.skipped)} LRC file(s) without a unique "
            f"same-name audio (use --strict-pairs to fail instead):"
        )
        for item in discovery.skipped[:_SKIPPED_PREVIEW_LIMIT]:
            print(f"  - {item.lyrics_path} (found: {item.reason})")
        if len(discovery.skipped) > _SKIPPED_PREVIEW_LIMIT:
            print(f"  ... and {len(discovery.skipped) - _SKIPPED_PREVIEW_LIMIT} more")
    if not jobs:
        if not json_mode:
            print(f"No matching LRC/audio pairs found for: {' '.join(args.patterns)}")
            print(
                f"Batch finished: 0 succeeded, 0 failed, "
                f"{len(discovery.skipped)} skipped"
            )
        return 1

    options = build_align_options(args)
    aligner_spec = build_aligner_spec(args)
    separator_spec = build_separator_spec(args)
    pool = Pool(registry=DefaultRegistry())
    failures = 0
    try:
        for index, job in enumerate(jobs, start=1):
            item_dump_dir = (
                args.dump_dir / job.lyrics_path.stem if args.dump_dir else None
            )
            if not json_mode:
                print(f"[{index}/{len(jobs)}] {job.lyrics_path}")
            try:
                with (
                    pool.acquire(aligner_spec) as aligner_lease,
                    pool.acquire(separator_spec) as separator_lease,
                ):
                    service = KaraokeService(
                        aligner=aligner_lease.capability,
                        separator=separator_lease.capability,
                    )
                    result = process_job(
                        job,
                        service=service,
                        options=replace(options, dump_dir=item_dump_dir),
                    )
            except Exception as exc:
                failures += 1
                # 逐项失败是**诊断**，不是结果：走日志（stderr + --log-file），
                # 不 print。这样 `--log-level debug` 时还能拿到完整回溯。
                logger.error(
                    f"FAILED {job.lyrics_path}: {exc}",
                    exc_info=logger.isEnabledFor(DEBUG),
                )
                if args.fail_fast:
                    raise
            else:
                if json_mode:
                    print(
                        json.dumps(
                            {
                                "lyrics": str(job.lyrics_path),
                                "audio": str(job.audio_path),
                                "output": str(job.output_path),
                                "report": asdict(result.report),
                            },
                            ensure_ascii=False,
                        )
                    )
                else:
                    print(f"saved: {job.output_path}")
            finally:
                release_item_resources()
    finally:
        pool.close()

    if not json_mode:
        print(f"Batch finished: {len(jobs) - failures} succeeded, {failures} failed")
    return 1 if failures else 0


def run_single(args: argparse.Namespace) -> int:
    """执行单个 LRC + 音频的对齐并写出产物。"""
    lyrics_src = getattr(args, "lyrics", None)
    audio_src = getattr(args, "audio", None)
    if not lyrics_src or not audio_src:
        print("align requires both --lyrics and --audio.", file=sys.stderr)
        return 1
    output_src = args.output or str(Path(lyrics_src).with_suffix(".kara.lrc"))
    if Path(output_src).resolve() == Path(lyrics_src).resolve():
        print("Output path must differ from the input LRC.", file=sys.stderr)
        return 1

    job = BatchJob(Path(lyrics_src), Path(audio_src), Path(output_src))
    options = build_align_options(args)
    aligner_spec = build_aligner_spec(args)
    separator_spec = build_separator_spec(args)
    pool = Pool(registry=DefaultRegistry())
    try:
        with (
            pool.acquire(aligner_spec) as aligner_lease,
            pool.acquire(separator_spec) as separator_lease,
        ):
            service = KaraokeService(
                aligner=aligner_lease.capability,
                separator=separator_lease.capability,
            )
            result = process_job(job, service=service, options=options)
    finally:
        pool.close()
    if getattr(args, "json", False):
        print(_report_json(result.report))
    else:
        print(f"saved: {job.output_path}")
    return 0


def _doctor_checks() -> list[tuple[str, bool, str]]:
    """返回 (检查项, 是否通过, 缺失时的提示) 列表。"""
    checks: list[tuple[str, bool, str]] = []
    metadata = _DEFAULT_METADATA_FILTER
    checks.append(
        (
            f"metadata filter: {metadata}",
            metadata.is_file(),
            "检查仓库里的 metadata_filter.toml",
        )
    )
    for name, entry in SEPARATOR_BACKENDS.items():
        script = venv_script_path(entry.project, entry.script)
        checks.append(
            (
                f"separator worker {name}: {script}",
                script.is_file(),
                f"先在安装/开发阶段同步环境: uv sync --project {entry.project}",
            )
        )
    for name, entry in ALIGNER_BACKENDS.items():
        script = venv_script_path(entry.project, entry.script)
        checks.append(
            (
                f"aligner worker {name}: {script}",
                script.is_file(),
                f"先在安装/开发阶段同步环境: uv sync --project {entry.project}",
            )
        )
    model = REPO_ROOT / "models" / "aligner" / "HubertFA" / "model.onnx"
    checks.append(
        (
            f"HFA model: {model}",
            model.is_file(),
            "模型下载与目录说明见 models/aligner/HubertFA/SOURCE.md",
        )
    )
    upstream = REPO_ROOT / "third_party" / "HubertFA"
    checks.append(
        (
            f"HFA upstream code: {upstream}",
            upstream.is_dir(),
            "git submodule update --init third_party/HubertFA",
        )
    )
    return checks


def run_doctor(args: argparse.Namespace) -> int:
    """检查模型、worker 项目与配置路径；不自动安装任何东西。"""
    del args
    results = _doctor_checks()
    for label, ok, hint in results:
        if ok:
            print(f"[ok] {label}")
        else:
            print(f"[missing] {label}；{hint}")
    return 0 if all(ok for _, ok, _ in results) else 1


def run_version(args: argparse.Namespace) -> int:
    """打印唯一的 core/CLI 版本。"""
    del args
    try:
        package_version = version("karakara-core")
    except PackageNotFoundError:
        package_version = "unknown"
    print(f"karakara {package_version}")
    return 0


def _validate_alignment_arguments(
    parser: argparse.ArgumentParser, args: argparse.Namespace
) -> None:
    if args.aligner_cmd is not None and args.aligner_url:
        parser.error("--aligner-cmd 与 --aligner-url 不能同时给出")
    try:
        backends.validate_separator_model(args.separator_model)
    except InvalidOptions as exc:
        parser.error(str(exc))
    # 语言与粒度能力都在**开跑之前**检查：不受支持的值若留到服务端才报 400，
    # 人声分离（几十秒）已经白跑完了。
    try:
        backends.ensure_aligner_language(
            args.aligner_backend,
            None if args.aligner_language == "auto" else args.aligner_language,
        )
        backends.ensure_aligner_granularity(
            args.aligner_backend, resolve_ja_granularity(args)
        )
    except (UnsupportedAlignerLanguage, UnsupportedAlignerGranularity) as exc:
        parser.error(str(exc))


def main(argv: list[str] | None = None) -> None:
    """解析子命令并执行；无参数时只打印帮助。"""
    parser = build_parser()
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw:
        parser.print_help()
        raise SystemExit(0)
    if (
        raw[0] not in _COMMANDS
        and raw[0].startswith("-")
        and raw[0]
        not in (
            "-h",
            "--help",
        )
    ):
        print(
            "Warning: bare `karakara -l ... -a ...` is deprecated; use `karakara align ...`.",
            file=sys.stderr,
        )
        raw = ["align", *raw]
    args = parser.parse_args(raw)
    command = getattr(args, "command", None)
    if command in ("align", "batch"):
        setup_logging(args.log_level, log_file=args.log_file)
        _validate_alignment_arguments(parser, args)
        raise SystemExit(run_single(args) if command == "align" else run_batch(args))
    if command == "doctor":
        raise SystemExit(run_doctor(args))
    if command == "version":
        raise SystemExit(run_version(args))
    parser.print_help()
    raise SystemExit(0)
