"""G2P：行文本 → 音节序列，并记住每个音节来自原文的哪一段。

这一层是**纯函数**（除了 pykakasi / pypinyin 这两个库本身），不碰模型、不碰 HTTP，
所以它可以在没有 GPU、没有 ONNX 的环境里被完整测到（见 tests/test_languages.py）。

为什么需要「来自原文的哪一段」：上游 HubertFA 会静默丢掉它不认识的音节，只有在送进
模型**之前**按词典过滤、并且把存活下来的音节归回原文片段，主程序的
``_build_aligned_content`` 才能把单元时间映射回原行文本。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException
from pykakasi import kakasi
from pypinyin import Style
from pypinyin import pinyin as pypinyin_pinyin

from karakara_align_hfa.paths import HUBERTFA_ROOT

logger = logging.getLogger("karakara.align_hfa.languages")

#: 与 Qwen 客户端一致的默认语言名 → HubertFA 的词典 key。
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


@dataclass
class G2PChunk:
    """一段原文（连续子串）与它对应的音节序列。"""

    text: str
    syllables: list[str]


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
        if 0x30A1 <= code <= 0x30F6:
            out.append(chr(code - 0x60))
        else:
            out.append(ch)
    return "".join(out)


def kana_to_syllables(kana: str) -> list[str]:
    """（平/片假名）读音 → HubertFA 的音节键序列。

    ``っ``（促音）**刻意丢弃**：上游 `tools/g2p.py` 的 ``BaseG2P.__call__`` 会把除 ``SP``
    以外的音素一律加上 ``{language}/`` 前缀，而 ``cl`` 在 vocab 里属于无前缀的静音组，
    于是会拼出不存在的 ``ja/cl`` 并 KeyError（上游 bug，本文件不改它的代码）。
    """
    out: list[str] = []
    index = 0
    kana = _to_hiragana(kana)
    while index < len(kana):
        ch = kana[index]
        if ch in _YOON:
            vowel = _YOON[ch]
            if out and out[-1] and out[-1][-1] in _VOWELS:
                head = out[-1][:-1]
                out[-1] = head + (vowel if head in _YOON_NO_Y else "y" + vowel)
            else:
                out.append(vowel)
        elif ch in _SMALL_VOWEL:
            # 外来语的小写元音：与前一音节合并（ヴァ→va、ティ→ti、ウィ→wi）
            vowel = _SMALL_VOWEL[ch]
            if out and out[-1] and out[-1][-1] in _VOWELS:
                head = out[-1][:-1]
                if head:
                    out[-1] = head + vowel
                else:
                    out[-1] = "w" + vowel if vowel in "ieo" else vowel
            else:
                out.append(vowel)
        elif ch in ("っ", "ッ"):
            pass
        elif ch in ("ー", "―", "‐", "‑", "−"):
            if out and out[-1] and out[-1][-1] in _VOWELS:
                out.append(out[-1][-1])  # 长音 → 重复前一个元音
        elif ch in _KANA_BASE:
            out.append(_KANA_BASE[ch])
        index += 1
    return out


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
            chunks.append(G2PChunk(text=original, syllables=syllables))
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


def g2p(text: str, language: str) -> list[G2PChunk]:
    """文本 → 片段列表（**已按词典过滤**）。

    必须过滤：上游 G2P 对不在词典里的词只打一条 warning 然后**丢弃**，那样送进模型的
    音节数就与我这里的片段对不上，后面「按顺序把音节归回片段」会整体错位。宁可在这里
    明确丢掉（并记日志），也不要在产物里给出错位的时间。
    """
    if language == "ja":
        chunks = split_ja(text)
    elif language == "zh":
        chunks = split_zh(text)
    elif language == "en":
        chunks = split_en(text)
    else:
        raise HTTPException(
            status_code=400, detail=f"HubertFA 不支持的语言: {language}"
        )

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
            raise HTTPException(status_code=503, detail=f"HubertFA 词典缺失: {path}")
        cached = {
            line.split("\t")[0].strip()
            for line in path.read_text(encoding="utf-8").strip().split("\n")
            if "\t" in line
        }
        _DICTIONARY_KEYS[language] = cached
    return cached
