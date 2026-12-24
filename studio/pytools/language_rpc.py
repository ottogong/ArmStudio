"""Local stdio transport for python-lsp-server. No socket backend or remote server."""

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from time import monotonic
from urllib.parse import urlsplit
from urllib.request import url2pathname

_exe = Path(sys.executable)
if os.name == "nt" and _exe.name.lower() == "pythonw.exe" and _exe.with_name("python.exe").is_file():
    _exe = _exe.with_name("python.exe")
PYTHON = [str(_exe), "-I", "-B", "-X", "utf8"]


def uri_path(uri):
    parts = urlsplit(uri)
    if parts.scheme != "file" or parts.netloc not in ("", "localhost"):
        return None
    return Path(url2pathname(parts.path))


class Process:
    def __init__(self, args, runtime):
        if os.name == "nt":
            from ..experiments.process_limits import processors, protect

            cpu = processors()[0]
        env = os.environ.copy()
        for key in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "CONDA_PREFIX"):
            env.pop(key, None)
        for key in ("APPDATA", "LOCALAPPDATA", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "HOME", "USERPROFILE"):
            env[key] = str(runtime)
        env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf8")
        self.proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=runtime,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            start_new_session=os.name != "nt",
        )
        self.guard = None
        if os.name == "nt":
            # Also close any interpreter Jedi starts for its own trusted builtins.
            try:
                self.guard = protect(self.proc, cpu, 1024)
            except BaseException:
                self.close()
                raise

    def close(self):
        proc = self.proc
        if self.guard:
            self.guard.close()
            self.guard = None
        if os.name != "nt":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=2)
        for pipe in (proc.stdin, proc.stdout):
            if not pipe.closed:
                try:
                    pipe.close()
                except OSError:
                    pass


def oneshot(args, runtime, source, timeout=10.0):
    job = Process(args, runtime)
    try:
        data, _ = job.proc.communicate(source.encode("utf8"), timeout=timeout)
        return job.proc.returncode, data.decode("utf8")
    finally:
        job.close()


def _reader(pipe, messages):
    try:
        while True:
            length = None
            while True:
                line = pipe.readline(8192)
                if not line:
                    return
                if line in (b"\r\n", b"\n"):
                    break
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":", 1)[1])
            if not length or length > 32 * 1024 * 1024:
                return
            body = pipe.read(length)
            if len(body) != length:
                return
            item = json.loads(body)
            if "id" in item:
                messages.put(item)
    except (ValueError, OSError):
        pass
    finally:
        messages.put(None)


class Server:
    """One sequential requester. Notifications are drained even between editor requests."""

    def __init__(self, workspace):
        self.workspace = workspace
        self.messages = Queue()
        self.version = 0
        self.active = {}
        self.request_id = 0
        self.job = Process([*PYTHON, "-m", "pylsp"], workspace.cwd)
        self.proc = self.job.proc
        self.reader = Thread(
            target=_reader, args=(self.proc.stdout, self.messages), name="armstudio-pylsp", daemon=True
        )
        self.reader.start()
        try:
            disabled = (
                "preload",
                "pycodestyle",
                "pydocstyle",
                "mccabe",
                "pyflakes",
                "flake8",
                "pylint",
                "black",
                "rope_autoimport",
                "yapf",
                "autopep8",
                "rope_completion",
            )
            plugins = {k: {"enabled": False} for k in disabled}
            plugins.update(
                jedi=dict(auto_import_modules=[], extra_paths=workspace.extra, prioritize_extra_paths=True),
                jedi_completion=dict(include_params=False, fuzzy=False, resolve_at_most=15),
            )
            settings = dict(pylsp=dict(plugins=plugins, configurationSources=[]))
            caps = dict(
                general=dict(positionEncodings=["utf-32"]),
                textDocument=dict(
                    hover=dict(contentFormat=["plaintext"]),
                    completion=dict(
                        completionItem=dict(snippetSupport=False, documentationFormat=["plaintext"])
                    ),
                ),
            )
            response = self.request(
                "initialize",
                dict(
                    processId=os.getpid(),
                    rootUri=workspace.mirror.as_uri(),
                    initializationOptions=settings,
                    capabilities=caps,
                ),
                timeout=12.0,
            )
            if not isinstance(response, dict) or "capabilities" not in response:
                raise RuntimeError("pylsp 初始化失败")
            self.notify("initialized", {})
            # pylsp merges repeated lists with set(), which would scramble import
            # precedence. Keep ordered extra_paths in initializationOptions only.
            self.notify(
                "workspace/didChangeConfiguration", dict(settings=dict(pylsp=dict(configurationSources=[])))
            )
        except BaseException:
            self.close(force=True)
            raise

    def _send(self, message):
        raw = json.dumps(dict(jsonrpc="2.0", **message), ensure_ascii=False).encode("utf8")
        self.proc.stdin.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
        self.proc.stdin.flush()

    def notify(self, method, params):
        self._send(dict(method=method, params=params))

    def request(self, method, params, timeout=9.0):
        self.request_id += 1
        self._send(dict(id=self.request_id, method=method, params=params))
        deadline = monotonic() + timeout
        while True:
            try:
                message = self.messages.get(timeout=max(0.0, deadline - monotonic()))
            except Empty as exc:
                raise TimeoutError("pylsp 请求超时") from exc
            if message is None:
                raise ConnectionError("pylsp 已结束")
            if "method" in message:
                self._send(dict(id=message["id"], result=None))
                continue
            if message.get("id") == self.request_id:
                if "error" in message:
                    raise RuntimeError(str(message["error"].get("message", "pylsp 请求失败")))
                return message.get("result")

    def update(self, files):
        workspace = self.workspace
        current = {workspace.paths[path].as_uri(): workspace.documents[path] for path in files}
        for uri in self.active.keys() - current.keys():
            self.notify("textDocument/didClose", dict(textDocument=dict(uri=uri)))
        for uri, source in current.items():
            if self.active.get(uri) == source:
                continue
            self.version += 1
            doc = dict(uri=uri, version=self.version)
            if uri in self.active:
                self.notify(
                    "textDocument/didChange", dict(textDocument=doc, contentChanges=[dict(text=source)])
                )
            else:
                self.notify(
                    "textDocument/didOpen", dict(textDocument=dict(doc, languageId="python", text=source))
                )
        self.active = current

    def close(self, force=False):
        if not force and self.proc.poll() is None:
            try:
                self.request("shutdown", {}, timeout=0.6)
                self.notify("exit", {})
                self.proc.wait(timeout=0.6)
            except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
                pass
        self.job.close()
        self.reader.join(timeout=1.0)
