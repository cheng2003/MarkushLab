"""Lifetime of a single private SDK runner, including its CLI descendant."""
from contextlib import ExitStack, suppress
from contextvars import copy_context
import json
import os
from queue import Empty, Queue
import signal
import subprocess
import threading
from time import monotonic

from markush.infrastructure import ai_preview


def _windows_job(process):
    """The kernel closes the entire job even if the Python host dies unexpectedly."""
    import ctypes as c
    from ctypes import wintypes as w

    class Basic(c.Structure):
        _fields_ = [("time", c.c_longlong * 2), ("flags", w.DWORD),
                    ("working_set", c.c_size_t * 2), ("active", w.DWORD),
                    ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]

    class Limits(c.Structure):
        _fields_ = [("basic", Basic), ("io", c.c_ulonglong * 6), ("memory", c.c_size_t * 4)]

    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = w.HANDLE
    limits = Limits()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    handle = w.HANDLE(kernel.CreateJobObjectW(None, None))
    if not handle:
        return None
    if (kernel.SetInformationJobObject(handle, 9, c.byref(limits), c.sizeof(limits))
            and kernel.AssignProcessToJobObject(handle, w.HANDLE(int(process._handle)))):
        return lambda: kernel.CloseHandle(handle)
    kernel.CloseHandle(handle)
    return None  # Some managed Windows hosts restrict nested jobs.


class Runner:
    """One reader, one bounded write per turn. No credentials or payloads in argv."""
    def __init__(self, node, script, environment, model, profile):
        self.stack = ExitStack()
        self.ready = threading.Event()
        self.inbox = Queue()
        self.writer = None
        self.job = None
        self.closed = False
        self.completed = False
        self.created = monotonic()
        self.profile = profile
        try:
            env = self.stack.enter_context(environment)
            env.update(MARKUSH_STAGE1_SDK_MODEL=model, MARKUSH_STAGE1_SDK_PROFILE=profile)
            self.process = subprocess.Popen(
                [node, str(script)], cwd=script.parent, env=env, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=os.name != "nt",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if os.name == "nt" and hasattr(self.process, "_handle"):
                self.job = _windows_job(self.process)
            self.reader = threading.Thread(target=self._read, name="workbuddy-replies", daemon=True)
            self.reader.start()
        except BaseException:
            if hasattr(self, "process"):
                self._kill()
                self.process.wait()
            self.stack.close()
            raise

    def _read(self):
        # Only metadata is emitted ahead of the final reply. Never expose stderr,
        # partial text, thought tokens or SDK error objects.
        try:
            limit = 65536 if self.profile == "chain" else 4 * 1024 * 1024
            for _ in range(16):  # ready + at most three turns of progress/result frames
                line = self.process.stdout.readline(limit + 1)
                if len(line) > limit or not line.endswith(b"\n"):
                    break
                value = json.loads(line)
                if not isinstance(value, dict) or "error" in value:
                    break
                if value.get("stage") == "ready":
                    self.ready.set()
                self.inbox.put(value)
        except (OSError, ValueError, RecursionError):
            pass
        finally:
            self.inbox.put(None)

    def _write(self, data):
        try:
            self.process.stdin.write(data)
            self.process.stdin.flush()
        except (OSError, ValueError):
            self.inbox.put(None)

    def receive(self, end):
        while True:
            ai_preview.checkpoint()
            left = end - monotonic()
            if left <= 0:
                raise TimeoutError
            try:
                value = self.inbox.get(timeout=min(0.08, left))
            except Empty:
                continue
            if isinstance(value, Exception):
                raise value
            if value is None:
                raise OSError("SDK closed")
            return value

    def initialize(self, end):
        ai_preview.set_stage("starting")
        if self.receive(end) != {"stage": "ready"}:
            raise OSError("SDK not ready")

    def _deliver(self, data, end, check):
        try:
            if check:
                check()
            ai_preview.checkpoint()
            if monotonic() >= end or getattr(self, "closed", False):
                raise TimeoutError
            self._write(data)
        except Exception as exc:
            self.inbox.put(exc)

    def exchange(self, prompt, images, end, check=None):
        ai_preview.checkpoint()
        self.completed = False
        left = int((end-monotonic())*1000)
        if left <= 0:
            raise TimeoutError
        data = json.dumps(dict(prompt=prompt, images=images, timeout_ms=left), ensure_ascii=False)
        self.writer = threading.Thread(target=copy_context().run,
                                       args=(self._deliver, (data+"\n").encode(), end, check),
                                       name="workbuddy-input", daemon=True)
        self.writer.start()
        while True:
            value = self.receive(end)
            if value.get("stage") in ("waiting", "analyzing"):
                ai_preview.set_stage(value["stage"])
                continue
            self.completed = True
            ai_preview.set_stage("verifying")
            return value

    def _kill(self):
        proc = self.process
        if self.job:
            self.job()
            self.job = None
        elif os.name == "nt":
            if proc.poll() is None:
                with suppress(OSError, subprocess.TimeoutExpired):
                    subprocess.run(["taskkill.exe", "/pid", str(proc.pid), "/T", "/F"], timeout=2,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW, check=False)
        else:
            with suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)
        if proc.poll() is None:
            proc.kill()

    def close(self):
        if self.closed:
            return
        self.closed = True
        proc = self.process
        try:
            if self.writer and self.writer.is_alive():
                self._kill()  # stdin.close itself can block behind a stuck pipe write
            with suppress(OSError):
                proc.stdin.close()
            try:
                proc.wait(timeout=0.7 if self.completed else 0.15)
            except subprocess.TimeoutExpired:
                self._kill()
                proc.wait(timeout=2)
        finally:
            if self.job:
                self.job()
                self.job = None
            if self.writer:
                self.writer.join(timeout=0.5)
            self.reader.join(timeout=0.5)
            proc.stdout.close()
            self.stack.close()
