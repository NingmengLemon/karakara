"""后端登记表：分离与对齐各有哪些后端、默认地址、以及**语言能力**。

主程序只认**命令与地址**、不认后端：两侧都定义了后端无关的契约（分离是 HTTP
计算节点，对齐是 HTTP ``/v1/align``），所以"换后端"在代码路径上只是换个命令或
换个端口。

这张表放在包本体而不是 CLI 里，有两个理由：

* 测试不必再用 importlib 的绕法加载 CLI 就能检查它；
* "某个后端不支持某个语言"这类**能力**信息属于后端本身，不属于命令行——
  命令行只是把它呈现给用户。

能力信息是**必需**的：``--aligner-language`` 的选项集合来自当前登记的对齐后端，
没有这张表的话，选了 HFA 不支持的语言会一路跑到服务端才拿到 400——那时人声分离
已经白跑完了。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from karakara_runtime.paths import repo_root, venv_script_path

from .errors import InvalidOptions

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SeparatorBackend:
    """一个分离后端：worker 所在的 uv project + 模块名 + console script + 说明。"""

    name: str
    project: str
    module: str
    script: str
    description: str


@dataclass(frozen=True)
class AlignerBackend:
    """一个对齐后端：服务所在的 uv project + 模块名 + console script + 默认地址 + 语言与粒度。"""

    name: str
    project: str
    module: str
    script: str
    default_url: str
    #: 该后端能处理的语言代码。主程序据此在开跑前拦截不受支持的语言。
    languages: frozenset[str]
    #: 该后端能提供的日文片段粒度（``word`` / ``char``）。理由同 ``languages``。
    granularities: frozenset[str]
    #: 不指定粒度时该后端用哪个。逐字是产品目标，所以 HFA 的默认是 ``char``；
    #: 默认值按后端定，而不是一个全局常量，避免以后新增后端时被全局默认误伤。
    default_granularity: str
    description: str


#: 分离后端 → worker 所在的 project。两者使用同一套 HTTP 节点协议
#: （`karakara_runtime.node`），所以主程序只认命令、不认后端。
SEPARATOR_BACKENDS: dict[str, SeparatorBackend] = {
    "demucs": SeparatorBackend(
        name="demucs",
        project="workers/separator-demucs",
        module="karakara_sep_demucs",
        script="karakara-sep-demucs",
        description="Demucs（默认模型 UVR_Demucs_Model_1）",
    ),
    "audio-separator": SeparatorBackend(
        name="audio-separator",
        project="workers/separator-audio-separator",
        module="karakara_sep_audio_separator",
        script="karakara-sep-audio-separator",
        description=(
            "audio-separator（人声质量更好，环境更重；需配合 --separator-model 指定模型文件名）"
        ),
    ),
}

#: 对齐后端 → (服务所在的 project, 默认地址, 语言能力, 日文粒度能力)。HFA 提供
#: ``/v1/align`` 契约，主程序只认地址、不认后端：换后端 = 换个端口，代码路径完全一致。
#:
#: * ``hfa``  —— HubertFA（歌声专用，10ms 帧，逐字/逐词都有真实时长）。在
#:   歌词被压扁的行上也能给出真实时长，见
#:   docs/records/2026-09-18-aligner-choice-and-stability.md。
#:   语言来自它自带的三份词典（`ds-zh-pinyin-lite` / `japanese_dict_full` / `ds_cmudict-07b`）。
#:   粒度可调：模型给的是モーラ级区间，日文可以按 pykakasi 词聚合（``word``）或按字符
#:   聚合（``char``）。默认给 ``char``，依据是
#:   docs/records/2026-10-11-ja-granularity-default.md 的 25 首评估。
ALIGNER_BACKENDS: dict[str, AlignerBackend] = {
    "hfa": AlignerBackend(
        name="hfa",
        project="workers/aligner-hfa",
        module="karakara_align_hfa",
        script="karakara-align-hfa",
        default_url="http://127.0.0.1:8788",
        languages=frozenset({"zh", "ja", "en"}),
        granularities=frozenset({"word", "char"}),
        default_granularity="char",
        description="HubertFA（歌声专用，10ms 帧，逐字/逐词都有真实时长）",
    ),
}

DEFAULT_SEPARATOR_BACKEND = "demucs"
DEFAULT_ALIGNER_BACKEND = "hfa"

#: 分离模型名只允许模型文件名，不允许路径、URL scheme 或目录穿越。demucs 会把
#: ``hf://...`` 当作 HuggingFace 仓库并从 safetensors metadata 反序列化模型类；
#: 这不是文件名，不能从 HTTP 或工程配置直接放行。
_SEPARATOR_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,127}\Z")


def validate_separator_model(model: str | None) -> None:
    """校验分离模型名；``None`` / 空串表示用后端默认模型。

    只接受单个模型文件名（字母、数字、点、下划线、空格、连字符，首字符为字母或
    数字，最长 128 字符）。路径分隔符、``..``、URL scheme 与其它字符一律拒绝，
    避免把 ``hf://`` 或本地路径交给 demucs 的模型加载器。

    Raises:
        InvalidOptions: 模型名不是安全的单文件名。
    """
    if model is None or model == "":
        return
    if model != model.strip() or ".." in model:
        raise InvalidOptions(f"非法分离模型名: {model!r}")
    if not _SEPARATOR_MODEL_RE.fullmatch(model):
        raise InvalidOptions(
            f"非法分离模型名: {model!r}；只允许模型文件名，不能包含路径、"
            f"URL scheme 或其它特殊字符"
        )


class UnsupportedAlignerLanguage(ValueError):
    """所选对齐后端不支持请求的语言。"""


def aligner_backends_for(language: str) -> list[str]:
    """支持该语言的登记后端名，按名字排序。用来给出可执行的补救建议。"""
    return sorted(
        name
        for name, backend in ALIGNER_BACKENDS.items()
        if language in backend.languages
    )


def ensure_aligner_language(backend: str, language: str | None) -> None:
    """语言不受支持时**在开跑之前**报错。

    ``language`` 为 ``None`` 时不做检查，调用方用 ``None`` 表示 ``--aligner-language auto``：
    ``auto`` 由 :func:`karakara_core.utils.lang.detect_dominant_lang` 判定，值域只有
    ja/zh/en，是所有登记后端都支持的。这里刻意不去"猜"它会判成什么——猜错会把本来
    能跑的歌拦下来。

    Args:
        backend: ``--aligner-backend`` 的名字。
        language: 送给对齐器的语言代码；``None`` 表示由后端自行判定。

    Raises:
        UnsupportedAlignerLanguage: 该后端不支持这个语言。
    """
    if language is None:
        return
    supported = ALIGNER_BACKENDS[backend].languages
    if language in supported:
        return
    alternatives = aligner_backends_for(language)
    hint = (
        f"可用 --aligner-backend {' 或 '.join(alternatives)} 处理该语言"
        if alternatives
        else "没有任何登记后端支持该语言"
    )
    raise UnsupportedAlignerLanguage(
        f"对齐后端 {backend!r} 不支持语言 {language!r}"
        f"（支持: {', '.join(sorted(supported))}）。{hint}"
    )


class UnsupportedAlignerGranularity(ValueError):
    """所选对齐后端不支持请求的日文片段粒度。"""


def aligner_backends_for_granularity(granularity: str) -> list[str]:
    """支持该粒度的登记后端名，按名字排序。用来给出可执行的补救建议。"""
    return sorted(
        name
        for name, backend in ALIGNER_BACKENDS.items()
        if granularity in backend.granularities
    )


def resolve_granularity(backend: str, explicit: str | None) -> str:
    """实际要用的粒度：显式指定的优先，否则用该后端自己的默认值。

    默认值按后端定（HFA 给逐字），不是一个全局常量：逐字是产品目标，而默认值必须
    属于具体后端，不能靠调用方猜。

    ``None`` 表示用户没有指定，不是一个取值。调用方拿到的永远是具体值，因此这一层之后
    不必再判空。
    """
    if explicit is not None:
        return explicit
    return ALIGNER_BACKENDS[backend].default_granularity


def ensure_aligner_granularity(backend: str, granularity: str) -> None:
    """粒度不受支持时**在开跑之前**报错。

    与 :func:`ensure_aligner_language` 同样的理由：留到服务端才报 400 的话，人声分离
    已经白跑完了。调用方应当传 :func:`resolve_granularity` 的结果，也就是实际会用的那个
    值，而不是命令行上的原始值（原始值可能是 ``None``）。

    Args:
        backend: ``--aligner-backend`` 的名字。
        granularity: 实际会让该后端执行的粒度。

    Raises:
        UnsupportedAlignerGranularity: 该后端不支持这个粒度。
    """
    supported = ALIGNER_BACKENDS[backend].granularities
    if granularity in supported:
        return
    alternatives = aligner_backends_for_granularity(granularity)
    hint = (
        f"可用 --aligner-backend {' 或 '.join(alternatives)} 拿到该粒度"
        if alternatives
        else "没有任何登记后端支持该粒度"
    )
    raise UnsupportedAlignerGranularity(
        f"对齐后端 {backend!r} 不支持日文粒度 {granularity!r}"
        f"（支持: {', '.join(sorted(supported))}）。{hint}"
    )


def resolve_aligner_url(backend: str, explicit_url: str | None = None) -> str:
    """对齐服务地址：显式地址优先，否则按后端取默认值。"""
    if explicit_url:
        return explicit_url
    return ALIGNER_BACKENDS[backend].default_url


def resolve_timeout(value: float | None) -> float | None:
    """把 CLI 的超时值转成 ``requests``/``Popen`` 语义：``<=0`` 表示不超时。"""
    if value is None or value <= 0:
        return None
    return value


def worker_command(project: str, script: str) -> list[str]:
    """worker 的默认启动命令：已同步 venv 里的 console script。"""
    return [str(venv_script_path(project, script))]


def default_model_dir(
    capability: Literal["separator", "aligner"], backend: str
) -> Path:
    """按能力与后端返回仓库内的默认本地模型目录。"""
    root = repo_root()
    if capability == "separator":
        if backend == "demucs":
            return root / "models" / "sep" / "Demucs_Models" / "v3_v4_repo"
        if backend == "audio-separator":
            return root / "models" / "sep-audio-separator"
        raise InvalidOptions(f"未登记的分离后端: {backend!r}")
    if capability == "aligner":
        if backend == "hfa":
            return root / "models" / "aligner" / "HubertFA"
        raise InvalidOptions(f"未登记的对齐后端: {backend!r}")
    raise InvalidOptions(f"未知能力: {capability!r}")


_YAML_ITEM_RE = re.compile(r"['\"]?([A-Za-z0-9_.-]+)['\"]?")
_AUDIO_SEPARATOR_MODEL_SUFFIXES = frozenset({".onnx", ".ckpt", ".pth", ".th"})


def _is_valid_separator_model(name: str) -> bool:
    try:
        validate_separator_model(name)
    except InvalidOptions:
        logger.debug("模型扫描忽略不符合安全文件名规则的条目: %r", name)
        return False
    return True


def _extract_flow_items(fragment: str) -> set[str]:
    members: set[str] = set()
    for item in fragment.split(","):
        match = _YAML_ITEM_RE.fullmatch(item.strip())
        if match:
            members.add(match.group(1).lower())
    return members


def _demucs_bag_members(yaml_path: Path) -> set[str]:
    """从 Demucs bag `.yaml` 提取它引用的 `.th` 成员签名（小写），避免内部碎片污染下拉列表。"""
    try:
        text = yaml_path.read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        logger.warning(
            "读取 Demucs bag 配置失败，跳过成员过滤: %s (%s)", yaml_path, exc
        )
        return set()
    members: set[str] = set()
    mode: Literal["none", "block", "flow"] = "none"
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if mode == "flow":
            if "]" in line:
                before, _ = line.split("]", 1)
                members.update(_extract_flow_items(before))
                mode = "none"
            else:
                members.update(_extract_flow_items(line))
            continue
        if line.startswith("models:"):
            rest = line.split(":", 1)[1].strip()
            if rest.startswith("["):
                inner = rest[1:]
                if "]" in inner:
                    before, _ = inner.split("]", 1)
                    members.update(_extract_flow_items(before))
                    mode = "none"
                else:
                    members.update(_extract_flow_items(inner))
                    mode = "flow"
            else:
                mode = "block"
            continue
        if mode == "block":
            if line.startswith("- "):
                match = _YAML_ITEM_RE.fullmatch(line[2:].strip())
                if match:
                    members.add(match.group(1).lower())
            else:
                mode = "none"
    return members


def _safe_iterdir(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    try:
        return list(directory.iterdir())
    except OSError as exc:
        logger.warning("扫描模型目录失败，返回空列表: %s (%s)", directory, exc)
        return []


def scan_local_models(
    capability: Literal["separator", "aligner"],
    backend: str,
    model_dir: Path | None = None,
) -> tuple[Path, list[str], str | None]:
    """只做本地目录毫秒级扫描，返回 ``(resolved_dir, models, default_model)``。"""
    resolved = (
        model_dir if model_dir is not None else default_model_dir(capability, backend)
    )
    if capability == "separator" and backend == "demucs":
        bag: list[str] = []
        bag_members: set[str] = set()
        single: set[str] = set()
        for entry in _safe_iterdir(resolved):
            if not entry.is_file():
                continue
            suffix = entry.suffix.lower()
            if suffix == ".yaml":
                bag.append(entry.stem)
                bag_members.update(_demucs_bag_members(entry))
            elif suffix == ".th":
                single.add(entry.stem.split("-", 1)[0])
        bag_sorted = sorted(
            name for name in set(bag) if _is_valid_separator_model(name)
        )
        bag_lower = {name.lower() for name in bag_sorted}
        single_sorted = sorted(
            name
            for name in single
            if name.lower() not in bag_lower
            and name.lower() not in bag_members
            and _is_valid_separator_model(name)
        )
        models = [*bag_sorted, *single_sorted]
        preferred = "UVR_Demucs_Model_1"
        default_model = (
            preferred if preferred in models else (models[0] if models else preferred)
        )
        return resolved, models, default_model
    if capability == "separator" and backend == "audio-separator":
        models = sorted(
            entry.name
            for entry in _safe_iterdir(resolved)
            if entry.is_file()
            and entry.suffix.lower() in _AUDIO_SEPARATOR_MODEL_SUFFIXES
            and _is_valid_separator_model(entry.name)
        )
        return resolved, models, (models[0] if models else None)
    if capability == "aligner" and backend == "hfa":
        has_model = (resolved / "model.onnx").is_file()
        return (
            resolved,
            (["model.onnx"] if has_model else []),
            ("model.onnx" if has_model else None),
        )
    raise InvalidOptions(f"不支持的模型扫描组合: {capability}/{backend}")
