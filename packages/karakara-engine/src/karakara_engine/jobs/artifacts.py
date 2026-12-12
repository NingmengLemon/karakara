"""job 产物的写出与读取。

产物只落在 job 自己的临时目录里，``artifacts`` 表用固定的逻辑名（``lyrics.lrc`` /
``report.json``）索引真实路径；下载接口只认这张表，不接受任意文件名，因此不存在
路径穿越面。LRC 用 core 的 llp 序列化选项，保证与 CLI 产物的方言一致。
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from karakara_core.service import AlignResult
from karakara_core.utils.lrc import save_lyrics

LRC_ARTIFACT = "lyrics.lrc"
REPORT_ARTIFACT = "report.json"

#: 下载接口允许的 artifact 名 -> media type。
ARTIFACT_MEDIA_TYPES: dict[str, str] = {
    LRC_ARTIFACT: "text/plain; charset=utf-8",
    REPORT_ARTIFACT: "application/json",
}


def write_align_artifacts(
    result: AlignResult,
    work_dir: Path,
) -> tuple[dict[str, Path], str, dict[str, Any]]:
    """写出 ``lyrics.lrc`` 与 ``report.json``。

    Returns:
        ``(artifacts, lrc_text, report_dict)``。``lrc_text`` 从刚写出的文件读回，
        保证接口返回的文本与下载到的字节一致。
    """
    work_dir.mkdir(parents=True, exist_ok=True)

    lrc_path = work_dir / LRC_ARTIFACT
    save_lyrics(result.lyrics, lrc_path)
    lrc_text = lrc_path.read_text(encoding="utf-8")

    report = asdict(result.report)
    report_path = work_dir / REPORT_ARTIFACT
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    return {LRC_ARTIFACT: lrc_path, REPORT_ARTIFACT: report_path}, lrc_text, report
