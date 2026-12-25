import json
import os
import subprocess
import sys
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

from echo import detach
from echo.testkit import TestCase

HERE = Path(detach.__file__).resolve().parent  # detach.py is standalone: the job script imports it from here


# A process started by detach: writes its pid, whether a console window came to a console child of it, then sleeps.
SLEEPER = textwrap.dedent("""
    import ctypes, json, os, subprocess, sys, time
    child = "import ctypes; print(ctypes.WinDLL('kernel32').GetConsoleWindow())"
    hwnd = int(subprocess.run([sys.executable, "-c", child], capture_output=True, text=True).stdout or -1)
    open(sys.argv[1] + ".tmp", "w").write(json.dumps({"pid": os.getpid(), "hwnd": hwnd, "cwd": os.getcwd(),
                                                     "env": os.environ.get("ECHO_DETACH_TEST")}))
    os.replace(sys.argv[1] + ".tmp", sys.argv[1])
    print("to the log", flush=True)
    time.sleep(120)
""")

# join(flags): the process puts itself into a new job, inside those it is in already
JOIN = textwrap.dedent("""
    import ctypes, ctypes.wintypes as w
    KILL_ON_JOB_CLOSE, BREAKAWAY_OK = 0x2000, 0x800
    def join(flags):
        k = ctypes.WinDLL("kernel32")
        k.CreateJobObjectW.restype = w.HANDLE
        job = w.HANDLE(k.CreateJobObjectW(None, None))
        info = (ctypes.c_byte * 144)()
        info[16:20] = flags.to_bytes(4, "little")
        assert k.SetInformationJobObject(job, 9, info, 144)
        assert k.AssignProcessToJobObject(job, w.HANDLE(-1))
""")

# Like an agent's terminal: puts itself into a job that kills every process in it when closed and allows no
# breakaway, starts the sleeper through detach, exits once the sleeper has written its file.
IN_JOB = JOIN + textwrap.dedent("""
    import sys, time
    from pathlib import Path
    import os
    sys.path.insert(0, sys.argv[1])
    import detach
    join(KILL_ON_JOB_CLOSE)
    if "nested" in sys.argv:  # a call's own job inside the session's: this one lets a breakaway go
        join(BREAKAWAY_OK)
    out, sleeper, log = sys.argv[2], sys.argv[3], sys.argv[4]
    print(detach.start([sys.executable, sleeper, out], cwd=Path(log).parent, log=Path(log),
                       env={**os.environ, "ECHO_DETACH_TEST": "yes"}))
    end = time.time() + 60
    while time.time() < end and not Path(out).exists():
        time.sleep(0.1)
""")

# Held where it looks at the helper that broke away: writes the helper's pid and stays there until it is killed. In a
# job that lets a breakaway go, as a call's: in one that lets none (the tests' own may be such) there is no helper.
HELD = JOIN + textwrap.dedent("""
    import os, sys, time
    sys.path.insert(0, sys.argv[1])
    import detach
    def look(p):
        open(sys.argv[2] + ".tmp", "w").write(str(p.pid))
        os.replace(sys.argv[2] + ".tmp", sys.argv[2])
        time.sleep(120)
    detach._in_job = look
    join(BREAKAWAY_OK)
    detach.start([sys.executable, "-c", ""], cwd=os.path.dirname(sys.argv[2]))
""")


def alive(pid: int) -> bool:
    import ctypes
    import ctypes.wintypes as w
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = w.HANDLE
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = w.DWORD()
    k.GetExitCodeProcess(w.HANDLE(h), ctypes.byref(code))
    k.CloseHandle(w.HANDLE(h))
    return code.value == 259  # STILL_ACTIVE


def wait_file(path: Path, seconds: float = 60) -> dict:
    end = time.time() + seconds
    while time.time() < end:
        if path.exists():
            return json.loads(path.read_text())
        time.sleep(0.1)
    raise AssertionError(f"{path.name} never appeared")


@unittest.skipUnless(os.name == "nt", "Windows jobs")
class DetachWindowsTests(TestCase):
    def setUp(self):
        self.tmp = self.temp_root()
        (self.tmp / "sleeper.py").write_text(SLEEPER, encoding="utf-8")
        (self.tmp / "in_job.py").write_text(IN_JOB, encoding="utf-8")

    def kill_later(self, pid: int) -> None:
        self.addCleanup(lambda: subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True))

    def test_outlives_the_session_that_started_it(self):
        self.outlives()

    def test_outlives_the_session_from_a_job_nested_in_its_job(self):
        """The inner job lets a breakaway go, the session's keeps it without an error: seen, and WMI taken."""
        self.outlives("nested")

    def outlives(self, *jobs):
        out, log = self.tmp / "sleeper.json", self.tmp / "sleeper.log"
        r = subprocess.run([sys.executable, str(self.tmp / "in_job.py"), str(HERE), str(out),
                            str(self.tmp / "sleeper.py"), str(log), *jobs], capture_output=True, text=True, timeout=90)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "")  # left the job: nothing to warn about
        s = wait_file(out)
        self.kill_later(s["pid"])
        time.sleep(0.5)  # the job closed with in_job.py: the kill, if any, is done by now
        self.assertTrue(alive(s["pid"]), "the detached process died with the job of its starter")
        self.assertEqual(s["hwnd"], 0, "a console child of the detached process got a console window")
        self.assertEqual((Path(s["cwd"]), s["env"]), (self.tmp, "yes"))
        end = time.time() + 10
        while time.time() < end and "to the log" not in log.read_text(encoding="utf-8", errors="replace"):
            time.sleep(0.1)
        self.assertIn("to the log", log.read_text(encoding="utf-8", errors="replace"))

    def test_a_starter_killed_while_it_looks_leaves_nothing_behind(self):
        """The helper is out of the starter's job by then: nobody but itself can end it."""
        out = self.tmp / "helper"
        starter = subprocess.Popen([sys.executable, "-c", HELD, str(HERE), str(out)])
        self.addCleanup(starter.wait)
        self.addCleanup(starter.kill)
        helper = wait_file(out)
        self.kill_later(helper)
        self.assertTrue(alive(helper))
        starter.kill()
        end = time.time() + 20
        while time.time() < end and alive(helper):
            time.sleep(0.1)
        self.assertFalse(alive(helper), "the helper outlived its starter")

    def test_console_children_get_no_window(self):
        out = self.tmp / "sleeper.json"
        detach.start([sys.executable, str(self.tmp / "sleeper.py"), str(out)], cwd=self.tmp)
        s = wait_file(out)
        self.kill_later(s["pid"])
        self.assertEqual(s["hwnd"], 0)

    def test_a_wmi_error_is_no_start_and_leaves_no_spec(self):
        """PowerShell itself on a CIM error (a class that is not there): refused, the environment's file removed."""
        broken = detach.WMI_CREATE.replace("Win32_Process", "Win32_EchoNoSuchClass")
        self.assertNotEqual(broken, detach.WMI_CREATE)
        with mock.patch.object(detach, "WMI_CREATE", broken), mock.patch.object(detach.tempfile, "tempdir",
                                                                                str(self.tmp)):
            self.assertFalse(detach.via_wmi([sys.executable, "-c", ""], self.tmp, None, dict(os.environ)))
        self.assertEqual(list(self.tmp.glob("echo-detach-*")), [])

    def test_says_when_it_cannot_leave_the_job(self):
        real = subprocess.Popen

        def popen(args, **kw):
            if kw.get("creationflags", 0) & subprocess.CREATE_BREAKAWAY_FROM_JOB:
                raise PermissionError(5, "Access is denied")
            return real(args, **kw)

        out = self.tmp / "sleeper.json"
        with mock.patch.object(detach.subprocess, "Popen", popen), mock.patch.object(detach, "via_wmi",
                                                                                      return_value=False):
            note = detach.start([sys.executable, str(self.tmp / "sleeper.py"), str(out)], cwd=self.tmp)
        self.kill_later(wait_file(out)["pid"])
        self.assertIn("dies with the session", note)


if __name__ == "__main__":
    unittest.main()
