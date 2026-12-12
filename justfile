# karakara 的常用命令。
#
# 直接 `just` 会列出全部。命令自己的选项**直接跟在命令名后面**（just 会把它们原样转给
# 那条命令）：
#
#     just run -l song.lrc -a song.flac
#     just gui song.lrc --audio song.flac
#
# 这里只是把 README 与 docs/current/ 里的那些命令原样记下来，不引入新逻辑：
# 「为什么是这条命令」看文档，「有哪些开关」看 `just run --help`。

# 用 sh（Git Bash）而不是 Windows 的 cmd：仓库只在 Windows 上跑（uv 的 environments
# 也这么限定了），而 sh 与文档里的命令写法一致，不必为 cmd 再写一套。
set shell := ["sh", "-cu"]
# 让 `*args` 以 "$@" 传给命令，这样引号与空格原样保留。
set positional-arguments

# 列出全部命令
default:
    @just --list

# ── 环境 ────────────────────────────────────────────────────────────────────

# 把五个工作区成员装进根 .venv（app、engine 与四个 worker 的环境由 uv 按需准备，各自一个 .venv）
sync:
    uv sync

# 改完某个 worker 的依赖后重新 lock：just lock aligner-qwen3
lock project:
    uv lock --project workers/{{project}}

# ── 跑 ──────────────────────────────────────────────────────────────────────

# CLI：just run -l song.lrc -a song.flac -o song.kara.lrc
run *args:
    uv run karakara "$@"

# 图形工具（对波形调偏移、原地写回）：just gui song.lrc --audio song.flac
gui *args:
    uv run --group gui karakara-gui "$@"

# 起 hfa 对齐服务（默认后端，127.0.0.1:8788）
aligner *args:
    uv --project workers/aligner-hfa run python -m karakara_align_hfa --preload "$@"

# 起 qwen3 对齐服务（127.0.0.1:8787）
aligner-qwen3 *args:
    uv --project workers/aligner-qwen3 run python -m karakara_align_qwen3 "$@"

# demucs 分离 worker 自检（看 device / torch / 可用模型，不加载模型）
sep-info:
    uv --project workers/separator-demucs run python -m karakara_sep_demucs --info

# audio-separator 的可用模型列表：just sep-models --list-filter vocals
sep-models *args:
    uv --project workers/separator-audio-separator run python -m karakara_sep_audio_separator --list-models "$@"

# 在某个 worker project 的环境里跑它的模块（上面几条之外的都用它）：
#     just worker aligner-hfa karakara_align_hfa --info
worker project module *args:
    uv --project workers/{{project}} run python -m {{module}} "$@"

# ── 闸门 ────────────────────────────────────────────────────────────────────

# 全部环境：ruff 全仓库 + 每个环境各自的 ty 与 pytest（16 步）
check:
    uv run python scripts/check_all.py

# 只跑包侧（core + cli + shim + 图形 + runtime）：改文档或核心时的快速循环
check-pkg:
    uv run python scripts/check_all.py --only packages

# 只跑 engine（独立 FastAPI project）
check-engine:
    uv run python scripts/check_all.py --only engine

# 只跑四个 worker project
check-workers:
    uv run python scripts/check_all.py --only workers

# 静态检查：ruff check + 格式检查（与 README 的「开发」一节一致）
lint:
    uv run ruff check .
    uv run ruff format --check .

# 自动格式化，并修掉可自动修的 lint
fmt:
    uv run ruff format .
    uv run ruff check --fix .

# 类型检查（根环境）。worker 的在自己环境里，用 check-workers
typecheck:
    uv run ty check

# 测试（根环境）：just test -q tests/test_docs.py
test *args:
    uv run pytest "$@"
