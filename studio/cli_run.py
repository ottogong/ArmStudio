"""普通 Python 终端入口，以及与 F5 共用运行器的可回放试验。"""
from contextlib import ExitStack, nullcontext
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import signal
import sys
from threading import Thread

from .control import Session
from .script_pump import run_to_end
from .scripting import ScriptRunner, execute_script


class ConsoleInput:
    def __init__(self):
        self.requests = SimpleQueue()
        self.replies = SimpleQueue()
        self.thread = None
        self.pending = None

    def _reader(self, resource):
        with resource as stream:
            while (token:=self.requests.get()) is not None:
                try:
                    line=stream.readline()
                except (OSError,UnicodeError) as exc:
                    self.replies.put((token,None,exc))
                else:
                    self.replies.put((token,line.removesuffix("\n") if line else None,None))

    def check(self, runner):
        request=runner.input_request
        if not request:
            return
        token,_=request
        if token!=self.pending:
            self.pending=token
            if sys.stdin is None:
                runner.send_input(token,None)
                return
            if self.thread is None:
                # Use a private OS stream so interrupting a blocking console read
                # never leaves the interpreter's stdin lock held during shutdown.
                try:
                    fd=sys.stdin.fileno()
                except (OSError,AttributeError):
                    stream=nullcontext(sys.stdin)
                else:
                    stream=os.fdopen(os.dup(fd),"r",encoding=sys.stdin.encoding,errors=sys.stdin.errors)
                self.thread=Thread(target=self._reader,args=(stream,),daemon=True,name="ArmStudio terminal input")
                self.thread.start()
            self.requests.put(token)
        try:
            token,line,error=self.replies.get_nowait()
        except Empty:
            return
        if error:
            raise error
        runner.send_input(token,line)

    def close(self):
        if self.thread is not None:
            self.requests.put(None)
            self.thread.join(.05)


class ExampleSelectionError(ValueError):
    """Choosing a template workspace failed before user code was started."""


def _script_project(source,script,dest):
    from .example_workspace import INSTALL, bundled_template, copy_template, ensure_example_workspace
    installed=(INSTALL/"portable-manifest.json").is_file()
    if not installed and dest is None:
        return source
    template=bundled_template(source)
    if template is None:
        if dest is not None:
            raise ExampleSelectionError("--example-copy 需要选择内置示例的目录或 project.json")
        return source
    try:
        if dest is not None:
            if installed and Path(dest).resolve().is_relative_to(INSTALL):
                raise ValueError("请选择软件目录以外的新目录或空目录")
            selected=copy_template(template,dest).root/"project.json"
        else:
            selected=ensure_example_workspace(template)
    except (ValueError,OSError) as exc:
        raise ExampleSelectionError(str(exc)) from exc
    # Absolute script paths keep normal Python semantics. Relative names use the selected project.
    relative=Path(script)
    if (dest is None and not relative.is_absolute() and not (selected.parent/relative).is_file()
            and (template.parent/relative).is_file()):
        raise ExampleSelectionError(f"已有个人工程 {selected.parent} 缺少 {script}。"
                                "请加 --example-copy 并指定一个新的空目录，以当前安装模板建立独立实验；"
                                "也可在桌面的“新建实验”中创建。")
    print(f"EXAMPLE_PROJECT={selected.parent}",file=sys.stderr,flush=True)
    return selected


def run(source, script, *, record=False, checkpoint=None, example_copy=None):
    source=_script_project(source,script,example_copy)
    with ExitStack() as resources:
        session=resources.enter_context(Session.load(source))
        if checkpoint:
            from .checkpoint import open_checkpoint
            session=resources.enter_context(open_checkpoint(session,session.project.root/checkpoint))
        path=(session.project.root/script).resolve(strict=True)
        if not record:
            execute_script(path,session,session.project.root)
            return 0
        console=ConsoleInput()
        runner=ScriptRunner(session,lambda value:print(value,flush=True),input_changed=lambda:None)
        if hasattr(signal,"SIGBREAK"):
            previous=signal.signal(signal.SIGBREAK,signal.default_int_handler)
            resources.callback(signal.signal,signal.SIGBREAK,previous)
        try:
            runner.start(path,command_clock=True)
            print(f"RUN_RECORD={runner.last_record}",flush=True)
            run_to_end(runner,lambda:console.check(runner))
        except KeyboardInterrupt:
            return 130
        finally:
            try:
                runner.stop()
            finally:
                console.close()
        return 0 if runner.last_result=="脚本完成" else 1
