"""A project's command run by Studio: a bounded process tree, and one run shared by identical reads. Standard library
only.

A call is a tree: the project's client, and under it the unit's command and whatever that starts. A timeout ends all
of it; what the call detached on purpose (`api.detach`: a runner started from the page) is no part of it and lives:
  Windows  a Job object the client joins before its first instruction. `taskkill /T` follows parent pids: it would
           miss a child whose parent has ended and take a detached runner whose starter has not
  POSIX    a session of its own, ended as a process group; a detached process has its own session
The output goes to files, never pipes: whoever still holds it, the call ends when its client does."""
import os
import signal
import subprocess
import tempfile
import threading
from concurrent.futures import Future
from typing import Callable

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    CREATE_SUSPENDED = 0x4
    EXTENDED_LIMITS = 9  # JobObjectExtendedLimitInformation
    BREAKAWAY_OK, SILENT_BREAKAWAY_OK = 0x800, 0x1000

    class _Basic(ctypes.Structure):  # JOBOBJECT_BASIC_LIMIT_INFORMATION
        _fields_ = [("times", ctypes.c_int64 * 2), ("flags", wintypes.DWORD), ("working_set", ctypes.c_size_t * 2),
                    ("count", wintypes.DWORD), ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                    ("scheduling", wintypes.DWORD)]

    class _Limits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_ = [("basic", _Basic), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    _k = ctypes.WinDLL("kernel32", use_last_error=True)
    _k.CreateJobObjectW.argtypes, _k.CreateJobObjectW.restype = [ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE
    _k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _k.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                             ctypes.c_void_p]
    _k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k.GetCurrentProcess.restype = wintypes.HANDLE
    _k.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    _k.CloseHandle.argtypes = [wintypes.HANDLE]
    _nt = ctypes.WinDLL("ntdll")
    _nt.NtResumeProcess.argtypes = [wintypes.HANDLE]

    def _check(ok) -> None:
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())

    def _may_leave() -> bool:
        """This process's children may leave its own job (or it is in none)."""
        inside, limits = wintypes.BOOL(), _Limits()
        _check(_k.IsProcessInJob(_k.GetCurrentProcess(), None, ctypes.byref(inside)))
        if not inside.value:
            return True
        _check(_k.QueryInformationJobObject(None, EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits), None))
        return bool(limits.basic.flags & (BREAKAWAY_OK | SILENT_BREAKAWAY_OK))

    def _new_job() -> int:
        """A job a detached process may leave, only while it can leave Studio's own job too: else Windows would keep
        it in that one without a word, and `api.detach` must be refused to take its other way out (WMI)."""
        job = _k.CreateJobObjectW(None, None)
        _check(job)
        try:
            limits = _Limits(_Basic(flags=BREAKAWAY_OK if _may_leave() else 0))
            _check(_k.SetInformationJobObject(job, EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)))
        except BaseException:
            _k.CloseHandle(job)
            raise
        return job


class Tree:
    """`argv` started with everything it will start; `end` stops all of it but what was detached. `close` always."""

    def __init__(self, argv: list[str], **kw):
        self.job = None
        if os.name != "nt":
            self.p = subprocess.Popen(argv, start_new_session=True, **kw)
            return
        self.job = _new_job()
        try:
            self.p = subprocess.Popen(argv, creationflags=subprocess.CREATE_NO_WINDOW | CREATE_SUSPENDED, **kw)
            try:
                _check(_k.AssignProcessToJobObject(self.job, int(self.p._handle)))
                if _nt.NtResumeProcess(int(self.p._handle)) < 0:
                    raise OSError(f"{argv[0]}: could not be resumed")
            except BaseException:
                self.p.kill()
                self.p.wait()
                raise
        except BaseException:
            self.close()
            raise

    def wait(self, timeout: float) -> int:
        return self.p.wait(timeout=timeout)

    def end(self) -> None:
        if self.job:
            _check(_k.TerminateJobObject(self.job, 1))
        else:
            try:
                os.killpg(self.p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass  # all of it has ended
        self.p.wait()

    def close(self) -> None:
        if self.job:
            _k.CloseHandle(self.job)
            self.job = None


def run(argv: list[str], timeout: float, **kw) -> subprocess.CompletedProcess:
    """`argv` to its end, its output as text (UTF-8); at `timeout` its whole tree is ended: TimeoutExpired."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        tree = Tree(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err, **kw)
        try:
            code = tree.wait(timeout)
        except BaseException:
            tree.end()
            raise
        finally:
            tree.close()
        return subprocess.CompletedProcess(argv, code, _text(out), _text(err))


def _text(file) -> str:
    file.seek(0)
    return file.read().decode("utf-8", errors="replace").replace("\r\n", "\n")


class Reads:
    """Identical reads of a project in flight at once are one run: the first asker runs it, the others wait for its
    answer. `renew` where the project was changed: a read asked from then on never joins one begun before."""

    def __init__(self):
        self.lock = threading.Lock()
        self.flights: dict[tuple[str, tuple], Future] = {}

    def get(self, root: str, args: tuple, run: Callable[[], object]):
        key = (root, args)
        with self.lock:
            flight = self.flights.get(key)
            first = flight is None
            if first:
                flight = self.flights[key] = Future()
        if first:
            try:
                answer, error = run(), None
            except BaseException as e:  # noqa: BLE001 - every asker gets it
                answer, error = None, e
            with self.lock:
                if self.flights.get(key) is flight:
                    del self.flights[key]
            flight.set_exception(error) if error else flight.set_result(answer)
        return flight.result()

    def renew(self, root: str) -> None:
        with self.lock:
            for key in [k for k in self.flights if k[0] == root]:
                del self.flights[key]
