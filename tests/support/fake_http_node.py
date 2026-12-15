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


def _read_text_field(body: bytes, content_type: str) -> str | None:
    """从 multipart/form-data 里取出名为 ``text`` 的文本字段。"""
    header = (f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n").encode()
    message = BytesParser(policy=email_policy).parsebytes(header + body)
    if not message.is_multipart():
        return None
    for part in message.iter_parts():
        if part.get_param("name", header="content-disposition") != "text":
            continue
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            return None
        return payload.decode("utf-8")
    return None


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
            self._maybe_delay()
            request = self._json_or_empty(body)
            self._send_json(
                200,
                {
                    "protocol": PROTOCOL,
                    "capability": self.server.config.capability,
                    "backend": self.server.config.backend,
                    "model": request.get("model"),
                    "device": request.get("device"),
                    "model_available": True,
                    "missing": [],
                },
            )
            return
        if self.path in ("/align", "/v1/align"):
            self._maybe_delay()
            self._maybe_crash()
            content_type = self.headers.get("Content-Type", "")
            text = _read_text_field(body, content_type)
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

    def do_DELETE(self) -> None:
        if self._reject_if_unauthorized():
            return
        self._maybe_delay()
        if self.path.startswith("/v1/requests/"):
            self._send_json(200, {"ok": True, "cancelled": True})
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
        token=args.token,
        spawn_grandchild=args.spawn_grandchild,
        grandchild_pid_file=args.grandchild_pid_file,
        pid_file=args.pid_file,
    )
    if config.pid_file is not None:
        config.pid_file.write_text(str(os.getpid()), encoding="utf-8")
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
