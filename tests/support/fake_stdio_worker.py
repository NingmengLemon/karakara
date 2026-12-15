"""只依赖标准库的假分离 worker（stdin/stdout 行分隔 JSON）。

用于在 CLI 与 engine 的端到端测试里绕过 torch 和真实模型：把输入音频直接复制成
vocals，协议形状与 `SubprocessStemSeparator` 期望的一致。
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path


def main() -> int:
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        request = json.loads(raw)
        request_id = request.get("id")
        cmd = request.get("cmd")
        if cmd == "shutdown":
            print(json.dumps({"id": request_id, "ok": True}), flush=True)
            break
        if cmd == "info":
            print(
                json.dumps(
                    {"id": request_id, "ok": True, "backend": "fake"},
                    ensure_ascii=False,
                ),
                flush=True,
            )
            continue
        if cmd != "separate":
            print(
                json.dumps(
                    {
                        "id": request_id,
                        "ok": False,
                        "error": f"unknown command: {cmd!r}",
                    }
                ),
                flush=True,
            )
            continue
        audio = Path(str(request["audio"]))
        dest = Path(str(request["dest_dir"]))
        dest.mkdir(parents=True, exist_ok=True)
        output = dest / f"vocals{audio.suffix or '.wav'}"
        shutil.copyfile(audio, output)
        print(
            json.dumps(
                {
                    "id": request_id,
                    "ok": True,
                    "stems": {"vocals": str(output)},
                    "samplerate": 44100,
                    "elapsed_s": 0.0,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
