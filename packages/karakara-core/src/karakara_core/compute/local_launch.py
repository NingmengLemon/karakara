"""受管本地节点的进程启动与进程树清理。

这一层只做两件事：执行配置好的可执行入口、读出启动握手；以及按平台终止整棵进程树。
它不理解业务请求，也不调用 uv 或其它包管理器。
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from queue import Empty, Queue
from typing import Any

from karakara_runtime.node import Handshake

from karakara_core.compute.errors import (
    ExecutableMissing,
    SpawnFailed,
    StartError,
    StopFailed,
)

logger = logging.getLogger(__name__)

#: worker 在 argv 与 HTTP 中都使用 UTF-8；Windows 上必须显式指定，否则默认走
#: locale 编码（GBK/CP932），中文路径与日志都会出问题。
_ENCODING = "utf-8"

#: 启动握手的默认等待上限（秒）。
DEFAULT_HANDSHAKE_TIMEOUT_S = 120.0

#: Windows 下不弹控制台窗口；它本身不创建进程组。
_CREATE_NO_WINDOW = 0x08000000

#: Job Object 信息类别与标志。
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class _JobBasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", ctypes.c_ulong),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_ulong),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_ulong),
        ("SchedulingClass", ctypes.c_ulong),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _JobExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobBasicLimits),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _WindowsJob:
    """包装一个启用 KILL_ON_JOB_CLOSE 的 Windows Job Object。"""

    def __init__(self, handle: int) -> None:
        self._handle: int | None = handle

    @classmethod
    def attach(cls, pid: int) -> _WindowsJob | None:
        if os.name != "nt":
            return None
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        except (AttributeError, OSError):
            return None

        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.SetInformationJobObject.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_ulong,
        ]
        kernel32.SetInformationJobObject.restype = ctypes.c_int
        kernel32.OpenProcess.argtypes = [
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_ulong,
        ]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.AssignProcessToJobObject.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel32.TerminateJobObject.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int

        job_handle = kernel32.CreateJobObjectW(None, None)
        if not job_handle:
            return None
        try:
            limits = _JobExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = (
                _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            if not kernel32.SetInformationJobObject(
                job_handle,
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(limits),
                ctypes.sizeof(limits),
            ):
                raise OSError(ctypes.get_last_error(), "SetInformationJobObject failed")
            access = (
                _PROCESS_SET_QUOTA
                | _PROCESS_TERMINATE
                | _PROCESS_QUERY_LIMITED_INFORMATION
            )
            process_handle = kernel32.OpenProcess(access, 0, pid)
            if not process_handle:
                raise OSError(ctypes.get_last_error(), "OpenProcess failed")
            try:
                if not kernel32.AssignProcessToJobObject(job_handle, process_handle):
                    raise OSError(
                        ctypes.get_last_error(), "AssignProcessToJobObject failed"
                    )
            finally:
                kernel32.CloseHandle(process_handle)
        except OSError as exc:
            kernel32.CloseHandle(job_handle)
            logger.debug(f"窗口节点加入 Job Object 失败，回退 taskkill: {exc}")
            return None
        return cls(int(job_handle))

    def terminate(self) -> None:
        if self._handle is None or os.name != "nt":
            return
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            kernel32.TerminateJobObject.restype = ctypes.c_int
            kernel32.TerminateJobObject(self._handle, 1)
        except (AttributeError, OSError):
            logger.debug("TerminateJobObject 失败", exc_info=True)

    def close(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None or os.name != "nt":
            return
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int
            kernel32.CloseHandle(handle)
        except (AttributeError, OSError):
            logger.debug("关闭 Job Object 句柄失败", exc_info=True)


def _taskkill_tree(pid: int) -> None:
    """没有 Job Object 时的 Windows 进程树兜底。"""
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        logger.debug("taskkill 失败", exc_info=True)


def _kill_posix_group(pid: int, sig: int) -> None:
    killpg = getattr(os, "killpg", None)
    if not callable(killpg):
        return
    try:
        killpg(pid, sig)
    except ProcessLookupError:
        pass
    except OSError:
        logger.debug(f"向进程组 {pid} 发送信号 {sig} 失败", exc_info=True)


def _read_handshake_line(stream: Any, timeout: float) -> str | None:
    """在读线程里等一行启动握手，避免阻塞主线程拿不到超时。"""
    lines: Queue[str | None] = Queue(maxsize=1)

    def _read() -> None:
        try:
            text = stream.readline()
            lines.put(text if text else None)
        except Exception as exc:  # noqa: BLE001 - 读线程不能把异常抛给解释器
            logger.debug(f"读取 worker 启动握手失败: {exc}")
            lines.put(None)

    threading.Thread(target=_read, name="karakara-node-handshake", daemon=True).start()
    try:
        return lines.get(timeout=timeout)
    except Empty:
        raise TimeoutError("等待节点启动握手超时") from None


class LocalNodeProcess:
    """一个受管本地节点进程及其进程树。"""

    def __init__(
        self,
        command: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        startup_timeout_s: float = DEFAULT_HANDSHAKE_TIMEOUT_S,
        cwd: str | Path | None = None,
        label: str = "node",
    ) -> None:
        if not command:
            raise ValueError("启动命令不能为空")
        self._command = list(command)
        self._env = dict(env or {})
        self._startup_timeout_s = startup_timeout_s
        self._cwd = str(cwd) if cwd is not None else None
        self._label = label
        self._process: subprocess.Popen[str] | None = None
        self._job: _WindowsJob | None = None
        self._lock = threading.RLock()

    @property
    def command(self) -> list[str]:
        return list(self._command)

    @property
    def pid(self) -> int | None:
        process = self._process
        return None if process is None else process.pid

    @property
    def process(self) -> subprocess.Popen[str] | None:
        return self._process

    @property
    def returncode(self) -> int | None:
        process = self._process
        return None if process is None else process.poll()

    def is_running(self) -> bool:
        process = self._process
        return process is not None and process.poll() is None

    def start(self) -> Handshake:
        """启动进程并读出一行启动握手。"""
        with self._lock:
            if self._process is not None:
                raise RuntimeError("节点进程已经启动过")
            executable = self._command[0]
            if shutil.which(executable) is None and not Path(executable).is_file():
                raise ExecutableMissing(
                    f"找不到计算节点可执行文件 {executable!r}；请先同步 worker 环境"
                    f"（uv sync --project ...），或用 --separator-cmd / 显式 command 指定"
                )
            env = os.environ.copy()
            env.update(self._env)
            env.setdefault("PYTHONIOENCODING", _ENCODING)
            env.setdefault("PYTHONUTF8", "1")
            kwargs: dict[str, Any] = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.PIPE,
                "stderr": None,
                "text": True,
                "encoding": _ENCODING,
                "bufsize": 1,
                "env": env,
                "cwd": self._cwd,
            }
            if os.name == "nt":
                kwargs["creationflags"] = _CREATE_NO_WINDOW
            else:
                kwargs["start_new_session"] = True
            logger.info(f"starting {self._label} node: {' '.join(self._command)}")
            try:
                process = subprocess.Popen(self._command, **kwargs)
            except OSError as exc:
                raise SpawnFailed(f"启动 {self._label} 节点失败: {exc}") from exc
            self._process = process
            if os.name == "nt":
                self._job = _WindowsJob.attach(process.pid)
            assert process.stdout is not None
            try:
                line = _read_handshake_line(process.stdout, self._startup_timeout_s)
            except TimeoutError as exc:
                code = self._reap_exit(process)
                self._abort_start()
                raise StartError(
                    f"{exc}（returncode={code}），启动命令: {' '.join(self._command)}",
                    code="timeout",
                ) from None
            if line is None:
                code = self._reap_exit(process)
                self._abort_start()
                raise StartError(
                    f"{self._label} 节点提前退出（returncode={code}），未返回启动握手。"
                    f"启动命令: {' '.join(self._command)}；当前工作目录: {Path.cwd()}。"
                    f"节点自己的报错就在上面它继承的 stderr 里",
                    code="node_exited",
                )
            try:
                handshake = Handshake.from_dict(json.loads(line))
            except (json.JSONDecodeError, ValueError) as exc:
                self._abort_start()
                raise StartError(
                    f"节点启动握手无效: {exc}；收到 {line.strip()[:200]!r}",
                    code="protocol_mismatch",
                ) from exc
            # stdout 只用于这一行握手；之后的日志走 stderr，关掉读端避免管道堆满。
            try:
                process.stdout.close()
            except OSError:
                pass
            return handshake

    @staticmethod
    def _reap_exit(process: subprocess.Popen[str]) -> int | None:
        """给刚关闭 stdout 的子进程一点时间落定退出码。"""
        try:
            return process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            return process.poll()

    def _abort_start(self) -> None:
        try:
            self.terminate_force()
        except StopFailed:
            logger.debug("启动失败后强停节点仍未退出", exc_info=True)
        self.release()

    def wait(self, timeout_s: float) -> bool:
        """等待进程退出；超时返回 ``False``。"""
        process = self._process
        if process is None:
            return True
        try:
            process.wait(timeout=max(0.0, timeout_s))
            return True
        except subprocess.TimeoutExpired:
            return process.poll() is not None

    def terminate_force(self) -> None:
        """立刻终止整棵进程树并等待它退出。"""
        with self._lock:
            process = self._process
            if process is None:
                return
            if process.poll() is None:
                if os.name == "nt":
                    if self._job is not None:
                        self._job.terminate()
                    else:
                        _taskkill_tree(process.pid)
                else:
                    _kill_posix_group(process.pid, signal.SIGKILL)
            if not self.wait(3.0):
                raise StopFailed(f"{self._label} 节点 pid={process.pid} 强停后仍未退出")

    def terminate_fallback(self) -> None:
        """grace 预算用完后按平台分级终止进程树。"""
        with self._lock:
            process = self._process
            if process is None or process.poll() is not None:
                return
            if os.name == "nt":
                if self._job is not None:
                    self._job.terminate()
                else:
                    _taskkill_tree(process.pid)
                if not self.wait(1.0):
                    raise StopFailed(
                        f"{self._label} 节点 pid={process.pid} 终止后仍未退出"
                    )
                return
            _kill_posix_group(process.pid, signal.SIGTERM)
            if self.wait(2.0):
                return
            _kill_posix_group(process.pid, signal.SIGKILL)
            if not self.wait(1.0):
                raise StopFailed(f"{self._label} 节点 pid={process.pid} 终止后仍未退出")

    def release(self) -> None:
        """进程已退出后释放 Job 句柄与管道。"""
        with self._lock:
            process, self._process = self._process, None
            job, self._job = self._job, None
            if process is not None:
                if process.stdout is not None:
                    try:
                        process.stdout.close()
                    except OSError:
                        pass
                if process.poll() is None:
                    # 不应在进程还活着时静默释放句柄；先尝试强停。
                    if os.name == "nt":
                        if job is not None:
                            job.terminate()
                        else:
                            _taskkill_tree(process.pid)
                    else:
                        _kill_posix_group(process.pid, signal.SIGKILL)
                    try:
                        process.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        pass
            if job is not None:
                job.close()

    def await_exit(self, deadline: float) -> bool:
        """等待到 ``deadline``（monotonic）；返回进程是否已退出。"""
        remaining = max(0.0, deadline - time.monotonic())
        return self.wait(remaining)
