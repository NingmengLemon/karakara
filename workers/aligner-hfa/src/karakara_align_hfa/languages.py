"""G2P：行文本 → 音节序列，并记住每个音节来自原文的哪一段。

这一层是**纯函数**（除了 pykakasi / pypinyin 这两个库本身），不碰模型、不碰 HTTP，
所以它可以在没有 GPU、没有 ONNX 的环境里被完整测到（见 workers/aligner-hfa/tests/test_server.py）。

为什么需要「来自原文的哪一段」：上游 HubertFA 会静默丢掉它不认识的音节，只有在送进
模型**之前**按词典过滤、并且把存活下来的音节归回原文片段，主程序的
``_build_aligned_content`` 才能把单元时间映射回原行文本。
"""

from __future__ import annotations

import difflib
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from pykakasi import kakasi
from pypinyin import Style
from pypinyin import pinyin as pypinyin_pinyin

from karakara_align_hfa.paths import HUBERTFA_ROOT

logger = logging.getLogger("karakara.align_hfa.languages")


class LanguageError(Exception):
    """语言、粒度或词典问题；由 HTTP 层映射成状态码。"""

    status_code = 400


class DictionaryMissingError(LanguageError):
    status_code = 503


#: 片假名 Unicode 区间（ァ 到 ヶ）与到平假名的码位偏移。
KATAKANA_START = 0x30A1
KATAKANA_END = 0x30F6
HIRAGANA_OFFSET = 0x60

#: 语言名到 HubertFA 词典 key（短代码）的别名。
LANGUAGE_ALIASES = {
    "chinese": "zh",
    "zh": "zh",
    "mandarin": "zh",
    "japanese": "ja",
    "ja": "ja",
    "jp": "ja",
    "english": "en",
    "en": "en",
}


# --------------------------------------------------------------------------
# G2P：文本 → 音节序列 + 每个音节来自原文的哪一段
# --------------------------------------------------------------------------


#: 日文的片段粒度。``word`` 用 pykakasi 的分词，``char`` 细到字符（见
#: :func:`_expand_to_chars`）。中文本来就是逐字，英文的词典键是单词，所以这个开关
#: 只对日文有意义。
JA_GRANULARITIES = ("word", "char")
#: 不指定粒度时用哪个。逐字是这个工具的产品目标，25 首样本下单元数中位 202 -> 423、
#: 零长度单元仍是 0、短于 30ms 的占比中位 1.0% -> 5.9%（见 karakara 仓库的
#: docs/records/2026-10-11-ja-granularity-default.md），所以默认给逐字。
DEFAULT_JA_GRANULARITY = "char"


@dataclass
class G2PChunk:
    """一段原文（连续子串）与它对应的音节序列。

    ``reading`` 是这段原文的假名读音，只有日文有。逐字粒度靠它把音节归到每个字符
    （见 :func:`_expand_to_chars`），所以它必须跟着片段一起传下去。
    """

    text: str
    syllables: list[str]
    reading: str | None = None


#: 五十音 → HubertFA 的日文词典键（`japanese_dict_full.txt`）。
_KANA_BASE: dict[str, str] = {
    "あ": "a",
    "い": "i",
    "う": "u",
    "え": "e",
    "お": "o",
    "か": "ka",
    "き": "ki",
    "く": "ku",
    "け": "ke",
    "こ": "ko",
    "が": "ga",
    "ぎ": "gi",
    "ぐ": "gu",
    "げ": "ge",
    "ご": "go",
    "さ": "sa",
    "し": "shi",
    "す": "su",
    "せ": "se",
    "そ": "so",
    "ざ": "za",
    "じ": "ji",
    "ず": "zu",
    "ぜ": "ze",
    "ぞ": "zo",
    "た": "ta",
    "ち": "chi",
    "つ": "tsu",
    "て": "te",
    "と": "to",
    "だ": "da",
    "ぢ": "ji",
    "づ": "zu",
    "で": "de",
    "ど": "do",
    "な": "na",
    "に": "ni",
    "ぬ": "nu",
    "ね": "ne",
    "の": "no",
    "は": "ha",
    "ひ": "hi",
    "ふ": "fu",
    "へ": "he",
    "ほ": "ho",
    "ば": "ba",
    "び": "bi",
    "ぶ": "bu",
    "べ": "be",
    "ぼ": "bo",
    "ぱ": "pa",
    "ぴ": "pi",
    "ぷ": "pu",
    "ぺ": "pe",
    "ぽ": "po",
    "ま": "ma",
    "み": "mi",
    "む": "mu",
    "め": "me",
    "も": "mo",
    "や": "ya",
    "ゆ": "yu",
    "よ": "yo",
    "ら": "ra",
    "り": "ri",
    "る": "ru",
    "れ": "re",
    "ろ": "ro",
    "わ": "wa",
    "ゐ": "i",
    "ゑ": "e",
    "を": "wo",
    "ゔ": "vu",
    "ぁ": "a",
    "ぃ": "i",
    "ぅ": "u",
    "ぇ": "e",
    "ぉ": "o",
    "ゎ": "wa",
    "ゕ": "ka",
    "ゖ": "ke",
    "ん": "n",
}
_YOON: dict[str, str] = {"ゃ": "a", "ゅ": "u", "ょ": "o"}
#: 小写元音：与前一音节合成**一个**モーラ（外来语：ヴァ=va、ファ=fa、ティ=ti、ウィ=wi…）。
_SMALL_VOWEL: dict[str, str] = {"ぁ": "a", "ぃ": "i", "ぅ": "u", "ぇ": "e", "ぉ": "o"}
#: 这些声母的拗音不再写 ``y``（ヘボン式：sha / cha / ja）。
_YOON_NO_Y = {"sh", "ch", "j"}
_VOWELS = "aiueo"


def _to_hiragana(text: str) -> str:
    """片假名 → 平假名（同区偏移 0x60；长音符 ``ー`` 原样保留）。"""
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if KATAKANA_START <= code <= KATAKANA_END:
            out.append(chr(code - HIRAGANA_OFFSET))
        else:
            out.append(ch)
    return "".join(out)


def morae_with_spans(kana: str) -> list[tuple[int, int, str]]:
    """（平/片假名）读音 → ``[(起点, 终点, 音节键)]``，区间是**读音里**的字符下标。

    与 :func:`kana_to_syllables` 是同一套规则，多出来的只有区间。逐字粒度需要它：
    拗音（``きょ``）与外来语小写元音（``ヴァ``）会把两个字符合成一个モーラ，促音
    （``っ``）不产出モーラ，长音（``ー``）产出一个只占自己那一格的新モーラ。所以要
    把モーラ归回字符，必须知道每个モーラ占了哪几格。
    """
    out: list[tuple[int, int, str]] = []
    index = 0
    kana = _to_hiragana(kana)
    while index < len(kana):
        ch = kana[index]
        if ch in _YOON:
            vowel = _YOON[ch]
            if out and out[-1][2] and out[-1][2][-1] in _VOWELS:
                head = out[-1][2][:-1]
                out[-1] = (
                    out[-1][0],
                    index + 1,
                    head + (vowel if head in _YOON_NO_Y else "y" + vowel),
                )
            else:
                out.append((index, index + 1, vowel))
        elif ch in _SMALL_VOWEL:
            # 外来语的小写元音：与前一音节合并（ヴァ→va、ティ→ti、ウィ→wi）
            vowel = _SMALL_VOWEL[ch]
            if out and out[-1][2] and out[-1][2][-1] in _VOWELS:
                head = out[-1][2][:-1]
                if head:
                    out[-1] = (out[-1][0], index + 1, head + vowel)
                else:
                    out[-1] = (
                        out[-1][0],
                        index + 1,
                        "w" + vowel if vowel in "ieo" else vowel,
                    )
            else:
                out.append((index, index + 1, vowel))
        elif ch in ("っ", "ッ"):
            pass
        elif ch in ("ー", "―", "‐", "‑", "−"):
            if out and out[-1][2] and out[-1][2][-1] in _VOWELS:
                out.append((index, index + 1, out[-1][2][-1]))  # 长音 → 重复前一个元音
        elif ch in _KANA_BASE:
            out.append((index, index + 1, _KANA_BASE[ch]))
        index += 1
    return out


def kana_to_syllables(kana: str) -> list[str]:
    """（平/片假名）读音 → HubertFA 的音节键序列。

    ``っ``（促音）**刻意丢弃**：上游 `tools/g2p.py` 的 ``BaseG2P.__call__`` 会把除 ``SP``
    以外的音素一律加上 ``{language}/`` 前缀，而 ``cl`` 在 vocab 里属于无前缀的静音组，
    于是会拼出不存在的 ``ja/cl`` 并 KeyError（上游 bug，本文件不改它的代码）。
    """
    return [syllable for _, _, syllable in morae_with_spans(kana)]


def _char_hira_ranges(orig: str, reading: str) -> list[tuple[int, int]]:
    """原文每个字符对应读音的哪一段（单调、覆盖全部字符）。

    汉字与假名的读音长度常常对不上（``笑っ`` = ``わらっ``、``殺す`` = ``ころす``），
    所以不能按下标硬对。用 :class:`difflib.SequenceMatcher` 求出单调对齐，再把
    ``replace`` 段按比例分给其中的字符；读音里多出来的字符（促音等）归给前一个字符，
    开头则归给后一个。这样至少能保证：每个读音字符都被某个原文字符认领，且顺序不变。
    """
    ranges = [(0, 0)] * len(orig)
    if not orig:
        return ranges
    matcher = difflib.SequenceMatcher(a=orig, b=reading, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                ranges[i1 + offset] = (j1 + offset, j1 + offset + 1)
        elif tag == "replace":
            count = i2 - i1
            span = j2 - j1
            for offset in range(count):
                ranges[i1 + offset] = (
                    j1 + span * offset // count,
                    j1 + span * (offset + 1) // count,
                )
        elif tag == "delete":
            for offset in range(i2 - i1):
                ranges[i1 + offset] = (j1, j1)
        elif i1 > 0:
            low, high = ranges[i1 - 1]
            ranges[i1 - 1] = (low, max(high, j2))
        else:
            low, high = ranges[0]
            ranges[0] = (min(low, j1), max(high, j2))
    return ranges


def _split_to_chars(orig: str, reading: str) -> list[G2PChunk]:
    """一个片段 → 按字符切开的片段列表，每个字符带上它占的モーラ。

    切点只取「有モーラ的字符的开头」，因此不存在的边界不会被造出来：拗音 ``きょ``
    仍然是一块（``ょ`` 没有自己的モーラ），促音 ``っ`` 并进相邻字符，一个汉字覆盖
    两个モーラ时（``殺`` = ``ko``+``ro``）也仍然是一块，因为它的文本切不开。
    """
    morae = morae_with_spans(reading)
    ranges = _char_hira_ranges(orig, reading)
    pieces: list[G2PChunk] = []
    text_buffer: list[str] = []
    mora_buffer: list[str] = []
    for char, (low, high) in zip(orig, ranges, strict=True):
        char_morae = (
            [mora for start, _, mora in morae if low <= start < high]
            if high > low
            else []
        )
        if char_morae and mora_buffer:
            pieces.append(G2PChunk(text="".join(text_buffer), syllables=mora_buffer))
            text_buffer, mora_buffer = [], []
        text_buffer.append(char)
        mora_buffer.extend(char_morae)
    if text_buffer:
        pieces.append(G2PChunk(text="".join(text_buffer), syllables=mora_buffer))
    # 尾段没有モーラ（理论上到不了这里）时并回前一段，避免出现无モーラ的片段
    if len(pieces) > 1 and not pieces[-1].syllables:
        tail = pieces.pop()
        head = pieces.pop()
        pieces.append(G2PChunk(text=head.text + tail.text, syllables=head.syllables))
    return [piece for piece in pieces if piece.syllables]


def _expand_to_chars(chunk: G2PChunk) -> list[G2PChunk]:
    """把一个片段细到字符；任何一条不变量不成立就退回原片段。

    两条不变量缺一不可，它们是「细化不影响别处」的全部依据：

    * 片段文本按序拼起来仍是原文（主程序 ``_build_aligned_content`` 靠 ``text.find``
      把单元映射回原行文本）；
    * 音节按序拼起来仍是原音节序列（送进模型的 ``.lab`` 因此一个字节都不变，模型的
      工作量与对齐质量不受影响，变的只是把モーラ归回哪一段）。

    宁可整块保留，也不要交出一个会错位的产物。
    """
    if not chunk.reading:
        return [chunk]
    pieces = _split_to_chars(chunk.text, chunk.reading)
    if not pieces:
        return [chunk]
    if "".join(piece.text for piece in pieces) != chunk.text:
        logger.warning("逐字切分改变了文本，退回整块: %r", chunk.text)
        return [chunk]
    if [s for piece in pieces for s in piece.syllables] != chunk.syllables:
        logger.warning("逐字切分改变了音节序列，退回整块: %r", chunk.text)
        return [chunk]
    return pieces


def split_ja(text: str) -> list[G2PChunk]:
    """日文：按 pykakasi 的分块给出「原文片段 → 音节」，片段是原文的连续子串。"""
    chunks: list[G2PChunk] = []
    for item in kakasi().convert(text):
        original = item["orig"]
        hira = item["hira"]
        # 助词的歌唱发音（单独成块的 は/へ/を）
        if len(hira) == 1 and hira in ("は", "へ", "を"):
            hira = {"は": "わ", "へ": "え", "を": "お"}[hira]
        syllables = kana_to_syllables(hira)
        if original and syllables:
            chunks.append(G2PChunk(text=original, syllables=syllables, reading=hira))
    return chunks


def split_zh(text: str) -> list[G2PChunk]:
    """中文：逐字给拼音（`pypinyin` 的逐字结果天然带原文位置）。"""
    chunks: list[G2PChunk] = []
    for char, readings in zip(
        text, pypinyin_pinyin(text, style=Style.NORMAL), strict=False
    ):
        if not char.strip():
            continue
        syllable = readings[0] if readings else ""
        if not syllable:
            continue
        chunks.append(G2PChunk(text=char, syllables=[syllable]))
    return chunks


def split_en(text: str) -> list[G2PChunk]:
    """英文：按词切；HubertFA 的英文词典（CMUdict）键是单词本身。"""
    chunks: list[G2PChunk] = []
    for match in re.finditer(r"[A-Za-z']+", text):
        chunks.append(G2PChunk(text=match.group(0), syllables=[match.group(0).lower()]))
    return chunks


def g2p(
    text: str, language: str, *, ja_granularity: str = DEFAULT_JA_GRANULARITY
) -> list[G2PChunk]:
    """文本 → 片段列表（**已按词典过滤**）。

    必须过滤：上游 G2P 对不在词典里的词只打一条 warning 然后**丢弃**，那样送进模型的
    音节数就与我这里的片段对不上，后面「按顺序把音节归回片段」会整体错位。宁可在这里
    明确丢掉（并记日志），也不要在产物里给出错位的时间。

    过滤在**词级**做完之后再细化到字符（``ja_granularity="char"``）：这样日志里报的
    仍是「哪个词不在词典里」，而不是散成一堆单字。两种粒度下的音节序列完全相同，
    所以 ``.lab`` 与模型看到的东西一模一样。
    """
    if ja_granularity not in JA_GRANULARITIES:
        raise LanguageError(
            f"未知的日文粒度 {ja_granularity!r}；可用: {list(JA_GRANULARITIES)}"
        )
    if language == "ja":
        chunks = split_ja(text)
    elif language == "zh":
        chunks = split_zh(text)
    elif language == "en":
        chunks = split_en(text)
    else:
        raise LanguageError(f"HubertFA 不支持的语言: {language}")

    keys = _dictionary_keys(language)
    kept: list[G2PChunk] = []
    dropped: list[str] = []
    for chunk in chunks:
        if all(syllable in keys for syllable in chunk.syllables):
            kept.append(chunk)
        else:
            dropped.append(chunk.text)
    if dropped:
        logger.warning(
            "以下片段不在 HubertFA 的 %s 词典里，已跳过（不会出现在结果中）: %s",
            language,
            dropped[:10],
        )
    if language == "ja" and ja_granularity == "char":
        kept = [piece for chunk in kept for piece in _expand_to_chars(chunk)]
    return kept


def dictionary_for(language: str) -> Path:
    name = {
        "zh": "ds-zh-pinyin-lite.txt",
        "ja": "japanese_dict_full.txt",
        "en": "ds_cmudict-07b.txt",
    }[language]
    return HUBERTFA_ROOT / name


_DICTIONARY_KEYS: dict[str, set[str]] = {}


def _dictionary_keys(language: str) -> set[str]:
    """词典的键集合（音节/词）。用来在送模型之前把不认识的部分剔掉。"""
    cached = _DICTIONARY_KEYS.get(language)
    if cached is None:
        path = dictionary_for(language)
        if not path.is_file():
            raise DictionaryMissingError(f"HubertFA 词典缺失: {path}")
        cached = {
            line.split("\t")[0].strip()
            for line in path.read_text(encoding="utf-8").strip().split("\n")
            if "\t" in line
        }
        _DICTIONARY_KEYS[language] = cached
    return cached
