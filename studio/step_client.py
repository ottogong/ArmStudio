"""纯标准库同步客户端。可将此文件单独复制到外部 Python 程序中。"""
from contextlib import contextmanager
from io import BufferedReader
import json
from math import isfinite
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import subprocess
from tempfile import TemporaryFile
from threading import Lock, RLock, Thread
from time import monotonic
from uuid import uuid4
from weakref import finalize

__all__ = ["StepClient","StepRequestError"]


class StepRequestError(ValueError):
    """服务端错误回复；invalid_request 后可继续使用同一会话。"""
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _command(runtime, app_dir):
    location = Path(runtime).expanduser().absolute()
    if location.is_dir():
        if (location/"runtime/python.exe").is_file():
            return [str(location/"runtime/python.exe"),"-B","-X","utf8","-m","studio.headless_stream"], location
        if os.name!="nt" and (location/"compute.sh").is_file():
            return ["sh",str(location/"compute.sh"),"stdio"], location
        raise ValueError("请选择 ArmStudio 安装根目录或服务端的 Python 解释器文件")
    if not location.is_file():
        raise FileNotFoundError(f"找不到服务端解释器：{location}")
    if app_dir is not None:
        root = Path(app_dir).expanduser().resolve(strict=True)
    elif (location.parent.parent/"studio/headless_stream.py").is_file():
        root = location.parent.parent
    else:
        raise ValueError("使用独立 Python 解释器时，请用 app_dir 指定包含 studio 的 ArmStudio 源码或安装目录")
    return [str(location),"-B","-X","utf8","-m","studio.headless_stream"],root


def _io_loop(process, jobs):
    with process.stdin as sink, BufferedReader(process.stdout) as source:
        while (job:=jobs.get()) is not None:
            packet,answer = job
            try:
                data = memoryview(packet)
                while data:
                    n = sink.write(data)
                    if not n:
                        raise BrokenPipeError("请求未完整写入")
                    data = data[n:]
                line = source.readline()
                if not line.endswith(b"\n"):
                    raise EOFError("服务已断开，未收到完整的回复行")
            except (OSError,EOFError,ValueError) as exc:
                answer.put((None,str(exc)))
                return
            answer.put((line,None))


class _Transport:
    def __init__(self, command, cwd):
        self.jobs = Queue()
        self.lock = RLock()
        self.stopped = False
        self.stderr = TemporaryFile()
        env = dict(os.environ)
        for k in ("PYTHONHOME","PYTHONPATH"):
            env.pop(k,None)
        try:
            self.process = subprocess.Popen(command,cwd=cwd,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                stderr=self.stderr,bufsize=0,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        except BaseException:
            self.stderr.close()
            raise
        self.thread = Thread(target=_io_loop,args=(self.process,self.jobs),name="ArmStudio step pipes",daemon=True)
        try:
            self.thread.start()
        except BaseException:
            self.process.kill()
            self.process.wait()
            self.process.stdin.close()
            self.process.stdout.close()
            self.stderr.close()
            raise

    def stop(self):
        with self.lock:
            if self.stopped:
                return
            self.stopped = True
            self.jobs.put(None)
            try:
                if self.process.poll() is None:
                    self.process.kill()
                self.process.stdin.close()
                self.process.wait(timeout=3)
            finally:
                self.thread.join(1)
                self.stderr.close()

    def diagnostic(self):
        with self.lock:
            if self.stderr.closed:
                return ""
            end = self.stderr.seek(0,os.SEEK_END)
            self.stderr.seek(max(0,end-4096))
            return self.stderr.read().decode("utf8","replace").strip()


class StepClient:
    """一个客户端持有一个模拟现场。正常退出 with 时确认并发布新的输出现场。"""
    def __init__(self, project, *, runtime, app_dir=None, from_checkpoint=None, checkpoint_out=None, timeout=15.0):
        if isinstance(timeout,bool) or not isfinite(timeout) or timeout<=0:
            raise ValueError("timeout 必须是有限正秒数")
        self.timeout = float(timeout)
        command,cwd = _command(runtime,app_dir)
        command.append(str(Path(project).expanduser().resolve(strict=True)))
        if from_checkpoint is not None:
            command.extend(("--from-checkpoint",str(Path(from_checkpoint).expanduser().resolve(strict=True))))
        self._output = None if checkpoint_out is None else Path(checkpoint_out).expanduser().absolute()
        self._stage = None
        if self._output is not None:
            if os.path.lexists(self._output):
                raise FileExistsError(f"目标已存在：{self._output}")
            # This private directory is only created when close is requested.
            self._stage = self._output.parent/(".armstudio-step-"+uuid4().hex)/"pending.armstate"
            command.extend(("--checkpoint-out",str(self._stage)))
        self._gate = Lock()
        self._sequence = 0
        self._closed_result = None
        self._link = _Transport(command,cwd)
        self._cleanup = finalize(self,self._link.stop)
        try:
            if self.describe().get("format")!="armstudio.steps/v1":
                raise ConnectionError("服务端使用不兼容的步进协议")
        except BaseException:
            self.abort()
            raise

    @contextmanager
    def _turn(self):
        deadline = monotonic()+self.timeout
        gate = self._gate
        if gate is None:
            yield deadline
            return
        if not gate.acquire(timeout=self.timeout):
            raise TimeoutError("等待其他调用超时，本条请求尚未发送")
        try:
            yield deadline
        finally:
            gate.release()

    def _exchange(self, op, fields, deadline):
        link = self._link
        if link is None:
            raise ConnectionError("步进会话已结束")
        self._sequence += 1
        ident = self._sequence
        packet = (json.dumps(dict(id=ident,op=op,**fields),ensure_ascii=False,allow_nan=False,
                             separators=(",",":"))+"\n").encode("utf8")
        if len(packet)>65536:
            raise ValueError("请求连同换行最多 65536 字节")
        answer = Queue(maxsize=1)
        with link.lock:
            if link.stopped:
                raise ConnectionError("步进会话已结束")
            if monotonic()>=deadline:
                raise TimeoutError("等待超时，本条请求尚未发送")
            link.jobs.put((packet,answer))
        try:
            try:
                line,error = answer.get(timeout=max(0.,deadline-monotonic()))
            except Empty:
                raise TimeoutError(f"{op} 请求 {ident} 超时，无法确认执行结果，会话已中止") from None
            if error is not None:
                detail = link.diagnostic()
                raise ConnectionError(f"{op} 请求 {ident} 未获确认：{detail or error}")
            try:
                msg = json.loads(line.decode("utf-8-sig"))
            except (ValueError,RecursionError) as exc:
                raise ConnectionError("服务端回复不是完整 JSON") from exc
            if not isinstance(msg,dict) or type(msg.get("id")) is not int or msg["id"]!=ident:
                raise ConnectionError("服务端回复的请求编号不匹配")
            if msg.get("ok") is True and isinstance(msg.get("result"),dict):
                return msg["result"]
            err = msg.get("error")
            if msg.get("ok") is not False or not isinstance(err,dict) or not isinstance(err.get("code"),str):
                raise ConnectionError("服务端回复缺少结果或错误代码")
            if err["code"]!="invalid_request":
                self.abort()
            raise StepRequestError(err["code"],str(err.get("message",err["code"])))
        except StepRequestError:
            raise
        except BaseException:
            self.abort()
            raise

    def _request(self, op, **fields):
        with self._turn() as deadline:
            return self._exchange(op,fields,deadline)

    def describe(self):
        return self._request("describe")

    def observe(self):
        return self._request("observe")

    def step(self, count, target_rad=None):
        fields = {} if target_rad is None else {"target_rad":target_rad}
        return self._request("step",count=count,**fields)

    def probe(self, q_rad=None, *, differential=False):
        fields = {} if q_rad is None else {"q_rad":q_rad}
        return self._request("probe",differential=differential,**fields)

    def probe_many(self, poses_rad, *, differential=False):
        """在同一冻结现场按输入顺序试算一批候选角；不步进，不下发目标。"""
        return self._request("probe_many",poses_rad=poses_rad,differential=differential)

    def reset(self):
        return self._request("reset")

    def close(self):
        with self._turn() as deadline:
            if self._closed_result is not None:
                return dict(self._closed_result)
            link = self._link
            if link is None or link.stopped:
                raise ConnectionError("步进会话已中止")
            owned = False
            try:
                if self._stage is not None:
                    self._stage.parent.mkdir(mode=0o700,parents=True,exist_ok=False)
                    owned = True
                result = self._exchange("close",{},deadline)
                if result.get("closed") is not True:
                    raise ConnectionError("服务未确认关闭")
                try:
                    code = link.process.wait(timeout=max(0.,deadline-monotonic()))
                except subprocess.TimeoutExpired:
                    raise TimeoutError("等待服务退出超时，未发布现场") from None
                if code!=0:
                    raise ConnectionError(f"服务退出码 {code}，未发布现场")
                with link.lock:
                    if link.stopped:
                        raise ConnectionError("会话已中止")
                    if self._stage is not None:
                        if result.get("checkpoint")!=str(self._stage):
                            raise ConnectionError("现场保存回执路径不匹配")
                        identity = self._stage.stat()
                        try:
                            if os.name=="nt":
                                os.rename(self._stage,self._output)
                            else:
                                os.link(self._stage,self._output)
                        except FileExistsError:
                            raise
                        except BaseException:
                            # A signal can arrive after the OS completed the rename/link.
                            if self._output.exists() and os.path.samestat(self._output.stat(),identity):
                                self._output.unlink()
                            raise
                        result["checkpoint"] = str(self._output)
                    self._closed_result = dict(result)
                return result
            finally:
                self.abort()
                if owned:
                    shutil.rmtree(self._stage.parent)

    def abort(self):
        """结束服务，放弃未发布的现场。不会补发 close 或任何控制命令。"""
        link = self._link
        if link is not None:
            try:
                link.stop()
            finally:
                self._cleanup.detach()
                self._link = None
                self._gate = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            self.abort()
        elif self._link is not None:
            try:
                self.close()
            finally:
                self.abort()
