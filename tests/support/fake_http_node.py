"""只依赖标准库的假 HTTP 计算节点，用来测试真实 HTTP 链路与进程生命周期。

启动后先向 stdout 写一行握手 JSON，然后所有请求都走 HTTP；stdout 不再输出别的内容，
日志写 stderr。可配置慢启动、请求延迟、启动/请求时崩溃、派生孙进程与 Bearer token。

这是测试工具，不是生产节点：对齐接口只返回一个占位词，不解析音频内容。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

PROTOCOL = 1


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    capability: str
    backend: str
    startup_delay: float
    request_delay: float
    crash_on_start: bool
    crash_on_request: bool
    exit_code: int
    token: str | None
    spawn_grandchild: bool
    grandchild_pid_file: Path | None
    pid_file: Path | None
    separate_stem: str
    fail_separate: bool
    fail_message: str
    record_file: Path | None
    env_dump_file: Path | None
    missing_model: bool = False


class FakeServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        config: Config,
    ) -> None:
        super().__init__(address, FakeHandler)
        self.config = config
        self.lock = threading.Lock()
        self.requests: dict[str, dict[str, tuple[str, bytes]]] = {}


def _parse_multipart(
    body: bytes, content_type: str
) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    """把 multipart 拆成普通字段与文件（文件名, 字节）。"""
    header = (f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n").encode()
    message = BytesParser(policy=email_policy).parsebytes(header + body)
    fields: dict[str, str] = {}
    files: dict[str, tuple[str, bytes]] = {}
    if not message.is_multipart():
        return fields, files
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not isinstance(name, str):
            continue
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            continue
        filename = part.get_filename()
        if filename is not None:
            files[name] = (filename, payload)
        else:
            fields[name] = payload.decode("utf-8")
    return fields, files


class FakeHandler(BaseHTTPRequestHandler):
    server: FakeServer
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        print(f"[fake-node] {format % args}", file=sys.stderr, flush=True)

    def _authorized(self) -> bool:
        token = self.server.config.token
        if token is None:
            return True
        return self.headers.get("Authorization") == f"Bearer {token}"

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0") or "0")
        return self.rfile.read(length) if length else b""

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_bytes(self, status: int, data: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _reject_if_unauthorized(self) -> bool:
        if self._authorized():
            return False
        self._send_json(
            401,
            {
                "error": {
                    "code": "invalid_request",
                    "message": "unauthorized",
                    "retryable": False,
                }
            },
        )
        return True

    def _maybe_delay(self) -> None:
        delay = self.server.config.request_delay
        if delay > 0:
            time.sleep(delay)

    def _maybe_crash(self) -> None:
        if self.server.config.crash_on_request:
            os._exit(self.server.config.exit_code)

    def do_GET(self) -> None:
        if self._reject_if_unauthorized():
            return
        self._maybe_delay()
        if self.path in ("/health", "/v1/health"):
            self._send_json(
                200,
                {
                    "status": "ok",
                    "capability": self.server.config.capability,
                    "backend": self.server.config.backend,
                    "pid": os.getpid(),
                },
            )
            return
        artifacts = self._artifact_response()
        if artifacts is not None:
            return
        self._send_json(
            404,
            {
                "error": {
                    "code": "invalid_request",
                    "message": "not found",
                    "retryable": False,
                }
            },
        )

    def do_POST(self) -> None:
        if self._reject_if_unauthorized():
            return
        body = self._read_body()
        if self.path in ("/v1/info", "/info"):
            request = self._json_or_empty(body)
            missing = ["model:missing"] if self.server.config.missing_model else []
            self._send_json(
                200,
                {
                    "protocol": PROTOCOL,
                    "capability": self.server.config.capability,
                    "backend": self.server.config.backend,
                    "model": request.get("model"),
                    "device": request.get("device"),
                    "model_available": not missing,
                    "missing": missing,
                },
            )
            return
        if self.path in ("/align", "/v1/align"):
            self._maybe_delay()
            self._maybe_crash()
            content_type = self.headers.get("Content-Type", "")
            fields, _files = _parse_multipart(body, content_type)
            text = fields.get("text")
            if text is None:
                self._send_json(
                    400,
                    {
                        "error": {
                            "code": "invalid_request",
                            "message": "text required",
                            "retryable": False,
                        }
                    },
                )
                return
            self._send_json(
                200,
                {
                    "words": [
                        {
                            "text": text,
                            "start_time": 0.0,
                            "end_time": 0.5,
                        }
                    ]
                },
            )
            return
        if self.path == "/v1/separate":
            self._maybe_delay()
            self._maybe_crash()
            content_type = self.headers.get("Content-Type", "")
            fields, files = _parse_multipart(body, content_type)
            if self.server.config.record_file is not None:
                with self.server.lock:
                    with self.server.config.record_file.open(
                        "a", encoding="utf-8"
                    ) as sink:
                        sink.write(
                            json.dumps(
                                {"fields": fields, "files": sorted(files)},
                                ensure_ascii=False,
                            )
                            + "\n"
                        )
            if self.server.config.fail_separate:
                self._send_json(
                    500,
                    {
                        "error": {
                            "code": "request_failed",
                            "message": self.server.config.fail_message,
                            "retryable": False,
                        }
                    },
                )
                return
            audio = files.get("audio")
            if audio is None:
                self._send_json(
                    400,
                    {
                        "error": {
                            "code": "invalid_request",
                            "message": "audio required",
                            "retryable": False,
                        }
                    },
                )
                return
            request_id = self.headers.get("x-karakara-request-id") or uuid.uuid4().hex
            filename = Path(audio[0]).name or "audio.bin"
            suffix = Path(filename).suffix or ".bin"
            stem = self.server.config.separate_stem
            artifact_name = f"{stem}{suffix}"
            with self.server.lock:
                self.server.requests[request_id] = {stem: (artifact_name, audio[1])}
            self._send_json(
                200,
                {
                    "request_id": request_id,
                    "stems": {
                        stem: {
                            "filename": artifact_name,
                            "size": len(audio[1]),
                        }
                    },
                    "samplerate": 44100,
                    "elapsed_s": 0.0,
                    "model": fields.get("model"),
                    "device": fields.get("device"),
                },
            )
            return
        if self.path == "/v1/shutdown":
            self._send_json(200, {"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        self._send_json(
            404,
            {
                "error": {
                    "code": "invalid_request",
                    "message": "not found",
                    "retryable": False,
                }
            },
        )

    def _artifact_response(self) -> bool:
        parts = self.path.split("/")
        if (
            len(parts) == 6
            and parts[1:3] == ["v1", "requests"]
            and parts[4] == "artifacts"
        ):
            request_id, name = parts[3], parts[5]
            with self.server.lock:
                artifacts = self.server.requests.get(request_id, {})
            artifact = artifacts.get(name)
            if artifact is not None:
                self._send_bytes(200, artifact[1])
                return True
        return False

    def do_DELETE(self) -> None:
        if self._reject_if_unauthorized():
            return
        self._maybe_delay()
        if self.path.startswith("/v1/requests/"):
            request_id = self.path.split("/", 3)[3]
            with self.server.lock:
                existed = self.server.requests.pop(request_id, None) is not None
            self._send_json(200, {"ok": True, "released": existed})
            return
        self._send_json(
            404,
            {
                "error": {
                    "code": "invalid_request",
                    "message": "not found",
                    "retryable": False,
                }
            },
        )

    @staticmethod
    def _json_or_empty(body: bytes) -> dict[str, Any]:
        if not body:
            return {}
        parsed = json.loads(body.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="stdlib-only fake HTTP compute node")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument(
        "--capability", choices=("separator", "aligner"), default="aligner"
    )
    parser.add_argument("--backend", default="fake")
    parser.add_argument("--startup-delay", type=float, default=0.0)
    parser.add_argument("--request-delay", type=float, default=0.0)
    parser.add_argument("--crash-on-start", action="store_true")
    parser.add_argument("--crash-on-request", action="store_true")
    parser.add_argument("--exit-code", type=int, default=7)
    parser.add_argument("--token", default=None)
    parser.add_argument("--spawn-grandchild", action="store_true")
    parser.add_argument("--grandchild-pid-file", type=Path, default=None)
    parser.add_argument("--pid-file", type=Path, default=None)
    parser.add_argument("--separate-stem", default="vocals")
    parser.add_argument("--fail-separate", action="store_true")
    parser.add_argument("--fail-message", default="模型不存在")
    parser.add_argument("--record-file", type=Path, default=None)
    parser.add_argument("--env-dump-file", type=Path, default=None)
    parser.add_argument("--missing-model", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = Config(
        host=args.host,
        port=args.port,
        capability=args.capability,
        backend=args.backend,
        startup_delay=args.startup_delay,
        request_delay=args.request_delay,
        crash_on_start=args.crash_on_start,
        crash_on_request=args.crash_on_request,
        exit_code=args.exit_code,
        token=args.token
        if args.token is not None
        else os.environ.get("KARAKARA_NODE_TOKEN"),
        spawn_grandchild=args.spawn_grandchild,
        grandchild_pid_file=args.grandchild_pid_file,
        pid_file=args.pid_file,
        separate_stem=args.separate_stem,
        fail_separate=args.fail_separate,
        fail_message=args.fail_message,
        record_file=args.record_file,
        env_dump_file=args.env_dump_file,
        missing_model=args.missing_model,
    )
    if config.pid_file is not None:
        config.pid_file.write_text(str(os.getpid()), encoding="utf-8")
    if config.env_dump_file is not None:
        config.env_dump_file.write_text(
            json.dumps(
                {
                    "log_level": os.environ.get("KARAKARA_LOG_LEVEL", ""),
                    "log_file": os.environ.get("KARAKARA_LOG_FILE", ""),
                    "worker_tag": os.environ.get("KARAKARA_WORKER_TAG", ""),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    if config.startup_delay > 0:
        time.sleep(config.startup_delay)
    if config.crash_on_start:
        return config.exit_code
    if config.spawn_grandchild:
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if config.grandchild_pid_file is not None:
            config.grandchild_pid_file.write_text(str(child.pid), encoding="utf-8")
    server = FakeServer((config.host, config.port), config)
    handshake = {
        "protocol": PROTOCOL,
        "capability": config.capability,
        "backend": config.backend,
        "port": server.server_address[1],
        "pid": os.getpid(),
    }
    print(json.dumps(handshake, ensure_ascii=False), flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
