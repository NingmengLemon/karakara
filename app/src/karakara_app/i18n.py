"""app 的最小 i18n 骨架。

英文源串作为 key；`zh` 里只收当前已经迁移的界面文字。新文案先走 :func:`tr`，
以后再补其他语言不需要改调用点。翻译缺失时回退到英文源串。
"""

from __future__ import annotations

import os

DEFAULT_LANGUAGE = "en"
LANGUAGES = ("en", "zh")

_TRANSLATIONS: dict[str, dict[str, str]] = {
    "zh": {
        "&File": "文件(&F)",
        "&Edit": "编辑(&E)",
        "&Timing": "时间(&T)",
        "&View": "视图(&V)",
        "&Track": "轨道(&K)",
        "Add Lyric Track": "添加歌词轨",
        "Remove Lyric Track": "删除歌词轨",
        "Remove Track": "删除轨道",
        "Move Track Up": "上移轨道",
        "Move Track Down": "下移轨道",
        "Track Properties": "轨道属性",
        "Track Properties...": "轨道属性...",
        "Name": "名称",
        "Singer": "歌手",
        "Language": "语言",
        "Gain": "增益",
        "Offset": "偏移",
        "Color": "颜色",
        "Time": "时间",
        "audio": "音频",
        "lines": "行",
        "No audio loaded": "未加载音频",
        "Muted": "已静音",
        "PREVIEW": "预览",
        "No lyrics loaded": "未加载歌词",
        "gap": "间隙",
        "before first line": "第一行之前",
        "after last line": "最后一行之后",
        "Word": "词",
        "Split": "拆分",
        "Merge": "合并",
        "Delete": "删除",
        "Edit Text...": "编辑文本...",
        "Open Project...": "打开工程...",
        "Open Audio...": "打开音频...",
        "Add Reference Audio...": "添加参考音频...",
        "Open LRC...": "打开 LRC...",
        "Save Project": "保存工程",
        "Save Project As...": "工程另存为...",
        "Export LRC...": "导出 LRC...",
        "Export All Lyric Tracks...": "导出所有歌词轨...",
        "Quit": "退出",
        "Undo": "撤销",
        "Redo": "重做",
        "Play": "播放",
        "Pause": "暂停",
        "Stop": "停止",
        "Fit": "适应窗口",
        "Set Start": "设起点",
        "Set End": "设终点",
        "Lock": "锁定",
        "Split Line into Words": "按文本拆词",
        "Split Word": "拆分词",
        "Merge Word": "合并词",
        "Delete Word": "删除词",
        "Edit Word Text...": "编辑词文本...",
        "Align All...": "对齐全部...",
        "Align Selected...": "对齐选中行...",
        "Show Last Report...": "查看上次报告...",
        "Transport": "传输控制",
        "Inspector": "检查器",
        "Words": "词",
        "Output": "输出设备",
        "No line selected": "未选中行",
        "Open an audio file and an LRC to start.": "打开音频和 LRC 开始。",
        "Select a line first.": "请先选择一行。",
        "Open audio first.": "请先打开音频。",
        "Target is locked.": "目标已锁定。",
    }
}

_language = DEFAULT_LANGUAGE


def normalize_language(language: str | None) -> str:
    if not language:
        return DEFAULT_LANGUAGE
    base = language.replace("_", "-").split("-", 1)[0].lower()
    return base if base in LANGUAGES else DEFAULT_LANGUAGE


def set_language(language: str | None) -> str:
    global _language
    _language = normalize_language(language)
    return _language


def current_language() -> str:
    return _language


def language_from_environment() -> str:
    return normalize_language(os.environ.get("KARAKARA_APP_LANG"))


def tr(text: str, **kwargs: object) -> str:
    translated = _TRANSLATIONS.get(_language, {}).get(text, text)
    if kwargs:
        return translated.format(**kwargs)
    return translated
