"""One bounded WorkBuddy conversation per explicitly requested comparison."""
from contextlib import contextmanager, ExitStack
import json
import os
from queue import Empty, Queue
import shutil
import subprocess
import threading
from time import monotonic

from . import workbuddy_sdk as sdk

RUNNER = sdk.RUNNER.with_name("chain-session.mjs")


class _Channel:
    def __init__(self, stack, keys):
        self._stack, self._keys = stack, keys
        self.process = self._thread = None
        self.turn = self.queue_ms = 0
        self._writing = threading.Event()

    def start(self, deadline):
        began = monotonic()
        try:
            self._stack.enter_context(sdk.GATE.slot(deadline=deadline))
        finally:
            self.queue_ms += round(1000*(monotonic()-began))
        env = self._stack.enter_context(sdk.runner_environment(sdk._next_key(self._keys)))
        env["MARKUSH_STAGE1_SDK_MODEL"] = sdk.MODEL
        self.process = subprocess.Popen(
            [shutil.which("node") or "node", str(RUNNER)], cwd=RUNNER.parent, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        self._stack.callback(self.close)

    def _exchange(self, request, result):
        # A stuck child can also block writes to a full pipe. The caller bounds both directions.
        try:
            self.process.stdin.write(request)
            self.process.stdin.flush()
            self._writing.clear()
            line = self.process.stdout.readline(65537)
            result.put(line if len(line)<=65536 and line.endswith(b"\n") else None)
        except (OSError, ValueError):
            result.put(None)
        finally:
            self._writing.clear()

    def complete(self, prompt, *, deadline, timeout, **_):
        end = min(monotonic()+timeout,deadline)
        if self.turn>=3 or end-monotonic()<0.1:
            raise sdk.WorkBuddySDKError("已达到对话上限。")
        self.turn += 1
        try:
            if not self.process:
                self.start(end)
            left = end-monotonic()
            if left<0.1:
                raise Empty
            raw = json.dumps({"prompt":prompt, "timeout_ms":int(left*1000)}, ensure_ascii=False)
            result = Queue(maxsize=1)
            self._writing.set()
            self._thread = threading.Thread(target=self._exchange, args=((raw+"\n").encode(),result),
                                            name="cut-comparison-io", daemon=True)
            self._thread.start()
            reply = json.loads(result.get(timeout=max(0,end-monotonic())) or b"null")
            if monotonic()>=end:
                raise Empty
        except (Empty, OSError, ValueError, RecursionError):
            raise sdk.WorkBuddySDKError("当前轮次未在时限内完成。") from None
        if (not isinstance(reply,dict) or reply.get("model")!=sdk.MODEL or type(reply.get("turn")) is not int
                or reply["turn"]!=self.turn or not isinstance(reply.get("output"),str)):
            raise sdk.WorkBuddySDKError("未收到当前轮次的有效回复。")
        return reply["output"], {**reply,"queue_ms":self.queue_ms if self.turn==1 else 0}

    def _terminate(self):
        if os.name=="nt" and self.process.poll() is None:
            # Only the tree rooted at this request's private, still-running Node process.
            try:
                subprocess.run(["taskkill.exe","/pid",str(self.process.pid),"/T","/F"],timeout=2,
                               stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW, check=False)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if self.process.poll() is None:
            self.process.kill()

    def close(self):
        if self._writing.is_set():
            self._terminate()
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            self._terminate()
            self.process.wait(timeout=2)
        if self._thread:
            self._thread.join(timeout=1)
        self.process.stdout.close()


@contextmanager
def comparison_channel(enabled, deadline):
    """Start early only on a free slot. A busy session queues once, after local checks."""
    with ExitStack() as stack:
        channel = None
        if enabled and RUNNER.is_file() and sdk.available() and (keys:=sdk.api_keys()):
            channel = _Channel(stack,keys)
            try:
                channel.start(min(deadline,monotonic()+0.01))
            except sdk.WorkBuddySDKError:
                pass  # Keep the same conversation for every follow-up, even after contention.
            except OSError:
                stack.close()
                channel = None
        yield channel
