"""跨平台进程树绑定与跨进程文件锁（仅使用 Python 标准库）。

供 ``karakara_core``、``karakara_engine`` 与 ``karakara_app`` 共用：
- Windows Job Object（``KILL_ON_JOB_CLOSE``，不设禁止嵌套标志）与 ``taskkill`` 兜底；
- POSIX 进程组信号终止；
- 跨进程排他文件锁（Windows ``CreateFileW`` + ``LockFileEx`` 显式禁止句柄继承，
  POSIX ``O_CLOEXEC`` + ``fcntl.flock``）。
"""

from __future__ import annotations

import ctypes
import logging
import os
import shlex
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Self, cast

logger = logging.getLogger(__name__)

#: Windows 下不弹控制台窗口；它本身不创建进程组。
CREATE_NO_WINDOW = 0x08000000

_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_FILE_SHARE_DELETE = 0x00000004
_OPEN_ALWAYS = 4
_FILE_ATTRIBUTE_NORMAL = 0x00000080
_LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
_LOCKFILE_EXCLUSIVE_LOCK = 0x00000002
_ERROR_LOCK_VIOLATION = 33
_ERROR_SHARING_VIOLATION = 32
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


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


class _Overlapped(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_size_t),
        ("InternalHigh", ctypes.c_size_t),
        ("Offset", ctypes.c_ulong),
        ("OffsetHigh", ctypes.c_ulong),
        ("hEvent", ctypes.c_void_p),
    ]


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [
        ("nLength", ctypes.c_ulong),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", ctypes.c_int),
    ]


class WindowsJob:
    """包装一个启用 ``KILL_ON_JOB_CLOSE`` 的 Windows Job Object（允许嵌套）。"""

    def __init__(self, handle: int) -> None:
        self._handle: int | None = handle

    @classmethod
    def attach(cls, pid: int) -> WindowsJob | None:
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
                raise ctypes.WinError(ctypes.get_last_error())
            access = (
                _PROCESS_SET_QUOTA
                | _PROCESS_TERMINATE
                | _PROCESS_QUERY_LIMITED_INFORMATION
            )
            process_handle = kernel32.OpenProcess(access, 0, pid)
            if not process_handle:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                if not kernel32.AssignProcessToJobObject(job_handle, process_handle):
                    raise ctypes.WinError(ctypes.get_last_error())
            finally:
                kernel32.CloseHandle(process_handle)
        except OSError as exc:
            kernel32.CloseHandle(job_handle)
            logger.warning("进程加入 Job Object 失败，将回退 taskkill: %s", exc)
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


def taskkill_tree(pid: int) -> None:
    """没有 Job Object 时的 Windows 进程树兜底。"""
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        logger.debug("taskkill 失败", exc_info=True)


def kill_posix_group(pid: int, sig: int) -> None:
    killpg = getattr(os, "killpg", None)
    if not callable(killpg):
        return
    try:
        killpg(pid, sig)
    except ProcessLookupError:
        pass
    except OSError:
        logger.debug("向进程组 %d 发送信号 %d 失败", pid, sig, exc_info=True)


def terminate_process_tree(
    process: subprocess.Popen[Any],
    job: WindowsJob | None = None,
) -> None:
    """跨平台终止子进程及整棵进程树。"""
    if process.poll() is not None:
        if job is not None:
            job.close()
        return
    if os.name == "nt":
        if job is not None:
            job.terminate()
            job.close()
        else:
            taskkill_tree(process.pid)
    else:
        kill_posix_group(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            pass
        if process.poll() is None:
            kill_posix_group(process.pid, signal.SIGKILL)
    try:
        process.wait(timeout=3.0)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
            process.wait(timeout=2.0)
        except (OSError, subprocess.TimeoutExpired):
            pass


class FileLockTimeout(TimeoutError):
    """等待跨进程文件锁超时。"""


class FileLockCancelled(RuntimeError):
    """等待跨进程文件锁期间被取消。"""


class FileLock:
    """跨进程排他文件锁；进程退出或崩溃后由操作系统自动释放。

    Windows 使用 ``CreateFileW(bInheritHandle=False)`` + ``LockFileEx``，保证子进程
    不会继承锁句柄；POSIX 使用 ``O_CLOEXEC`` + ``fcntl.flock``。
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._handle: int | None = None

    @property
    def acquired(self) -> bool:
        return self._handle is not None

    def try_acquire(self) -> bool:
        """非阻塞尝试获取排他锁；成功返回 True，已被占用返回 False。"""
        if self._handle is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            return self._try_acquire_windows()
        return self._try_acquire_posix()

    def _try_acquire_windows(self) -> bool:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_void_p,
        ]
        kernel32.CreateFileW.restype = ctypes.c_void_p
        kernel32.LockFileEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_void_p,
        ]
        kernel32.LockFileEx.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int

        sec = _SecurityAttributes(
            nLength=ctypes.sizeof(_SecurityAttributes),
            lpSecurityDescriptor=None,
            bInheritHandle=0,
        )
        share = _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE
        handle = kernel32.CreateFileW(
            str(self.path),
            _GENERIC_READ | _GENERIC_WRITE,
            share,
            ctypes.byref(sec),
            _OPEN_ALWAYS,
            _FILE_ATTRIBUTE_NORMAL,
            None,
        )
        if not handle or handle == _INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            if err in (_ERROR_SHARING_VIOLATION, _ERROR_LOCK_VIOLATION):
                return False
            raise ctypes.WinError(err)

        overlapped = _Overlapped()
        ok = kernel32.LockFileEx(
            handle,
            _LOCKFILE_EXCLUSIVE_LOCK | _LOCKFILE_FAIL_IMMEDIATELY,
            0,
            1,
            0,
            ctypes.byref(overlapped),
        )
        if not ok:
            err = ctypes.get_last_error()
            kernel32.CloseHandle(handle)
            if err in (_ERROR_LOCK_VIOLATION, _ERROR_SHARING_VIOLATION):
                return False
            raise ctypes.WinError(err)
        self._handle = int(handle)
        return True

    def _try_acquire_posix(self) -> bool:
        import fcntl as _fcntl

        fcntl = cast(Any, _fcntl)
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0)
        fd = os.open(str(self.path), flags, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return False
        except BaseException:
            os.close(fd)
            raise
        self._handle = fd
        return True

    def acquire(
        self,
        *,
        timeout_s: float | None = None,
        poll_interval_s: float = 0.05,
        cancel: Any = None,
    ) -> None:
        """等待并获取排他锁；支持超时与取消令牌。"""
        deadline = None if timeout_s is None else time.monotonic() + max(0.0, timeout_s)
        while True:
            if cancel is not None and cancel.is_cancelled():
                raise FileLockCancelled(f"等待文件锁 {self.path} 时已取消")
            if self.try_acquire():
                return
            if deadline is not None and time.monotonic() >= deadline:
                raise FileLockTimeout(f"等待文件锁 {self.path} 超时")
            sleep_for = poll_interval_s
            if deadline is not None:
                sleep_for = min(sleep_for, max(0.0, deadline - time.monotonic()))
            if sleep_for > 0:
                time.sleep(sleep_for)

    def release(self) -> None:
        """释放锁；幂等。"""
        handle, self._handle = self._handle, None
        if handle is None:
            return
        if os.name == "nt":
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.UnlockFileEx.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_ulong,
                    ctypes.c_ulong,
                    ctypes.c_ulong,
                    ctypes.c_void_p,
                ]
                kernel32.UnlockFileEx.restype = ctypes.c_int
                kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
                kernel32.CloseHandle.restype = ctypes.c_int
                overlapped = _Overlapped()
                try:
                    kernel32.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(overlapped))
                finally:
                    kernel32.CloseHandle(handle)
            except (AttributeError, OSError):
                logger.debug("释放 Windows 文件锁失败: %s", self.path, exc_info=True)
        else:
            import fcntl as _fcntl

            fcntl = cast(Any, _fcntl)
            try:
                fcntl.flock(handle, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(handle)
            except OSError:
                pass

    def __enter__(self) -> Self:
        self.acquire()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


def split_command(raw: str) -> tuple[str, ...]:
    """按平台语义把命令字符串拆成 argv 元组；空白或仅空引号返回空元组。

    Windows 使用 ``CommandLineToArgvW``（与 ``subprocess.list2cmdline`` 严格互逆），
    POSIX 使用 ``shlex.split(..., posix=True)``。
    """
    text = raw.strip()
    if not text:
        return ()
    if os.name == "nt":
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        shell32.CommandLineToArgvW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_int),
        ]
        shell32.CommandLineToArgvW.restype = ctypes.POINTER(ctypes.c_wchar_p)
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

        argc = ctypes.c_int(0)
        argv_ptr = shell32.CommandLineToArgvW(text, ctypes.byref(argc))
        if not argv_ptr:
            err = ctypes.get_last_error()
            raise ValueError(f"无法解析 Windows 命令行（winerror={err}）")
        try:
            tokens = [argv_ptr[i] or "" for i in range(argc.value)]
        finally:
            kernel32.LocalFree(argv_ptr)
    else:
        tokens = shlex.split(text, posix=True)
    if not tokens or not tokens[0].strip():
        return ()
    return tuple(tokens)
