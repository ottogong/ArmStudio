"""ArmStudio gamepad snapshot v1. This file can be copied into a stdlib-only publisher."""
from dataclasses import asdict, dataclass
from contextlib import contextmanager
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import get_clock_info, monotonic_ns, sleep
from uuid import uuid4

AXES = ("LX", "LY", "RX", "RY", "RT-LT")
SCHEMA = "armstudio.gamepad/v1"
MAX_AGE_NS = 250_000_000
MAX_BYTES = 4096


def _wire_clock():
    # v1 uses the original Windows Python 3.12 time base. Since Python 3.13
    # monotonic_ns may use QPC, whose origin can be seconds apart after sleep.
    if os.name == "nt" and not get_clock_info("monotonic").implementation.startswith("GetTickCount64"):
        import ctypes
        tick = ctypes.WinDLL("kernel32").GetTickCount64
        tick.argtypes = []
        tick.restype = ctypes.c_ulonglong
        return lambda: tick()*1_000_000
    return monotonic_ns


snapshot_time_ns = _wire_clock()
_NATIVE_WIRE = snapshot_time_ns is monotonic_ns


@dataclass(frozen=True)
class Snapshot:
    schema: str
    session: str
    seq: int
    mono_ns: int
    axes: dict
    enable: bool


def _axes(values):
    if type(values) is not dict or not values.keys() <= set(AXES):
        raise ValueError("axes 须为已知输入轴的对象")
    for value in values.values():
        if type(value) not in (float, int) or not -1 <= value <= 1 or not isfinite(value):
            raise ValueError("轴值须为 [-1, 1] 内的有限数")
    return {key: values.get(key, 0.) for key in AXES}


def _path(path):
    path = Path(path)
    if path.drive.startswith("\\\\"):
        raise ValueError("请选择同一电脑本地磁盘上的快照文件")
    return path


if os.name == "nt":
    import ctypes as _ct
    from ctypes import wintypes as _wt
    import msvcrt as _crt

    _kernel = _ct.WinDLL("kernel32", use_last_error=True)
    _kernel.CreateMutexW.argtypes = [_ct.c_void_p, _wt.BOOL, _wt.LPCWSTR]
    _kernel.CreateMutexW.restype = _wt.HANDLE
    _kernel.WaitForSingleObject.argtypes = [_wt.HANDLE, _wt.DWORD]
    _kernel.ReleaseMutex.argtypes = [_wt.HANDLE]
    _kernel.CloseHandle.argtypes = [_wt.HANDLE]
    _kernel.CreateFileW.argtypes = [_wt.LPCWSTR, _wt.DWORD, _wt.DWORD, _wt.LPVOID, _wt.DWORD, _wt.DWORD, _wt.HANDLE]
    _kernel.CreateFileW.restype = _wt.HANDLE
    _kernel.SetFileInformationByHandle.argtypes = [_wt.HANDLE, _ct.c_int, _wt.LPVOID, _wt.DWORD]

    class _RenameInfo(_ct.Structure):
        _fields_ = [("flags", _wt.DWORD), ("directory", _wt.HANDLE), ("length", _wt.DWORD), ("name", _wt.WCHAR * 1)]

    def _shared_handle(path, access):
        # OPEN_EXISTING with FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE.
        handle = _kernel.CreateFileW(os.fspath(path), access, 7, None, 3, 0x80, None)
        if handle == _ct.c_void_p(-1).value:
            raise _ct.WinError(_ct.get_last_error())
        return handle


def open_snapshot(path):
    """只读打开一个完整版本。另一个进程可以原子地发布后续版本。"""
    if os.name != "nt":
        return open(path, "rb")
    handle = _shared_handle(path, 0x80000000)  # GENERIC_READ
    try:
        fd = _crt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY | os.O_NOINHERIT)
    except BaseException:
        _kernel.CloseHandle(handle)
        raise
    try:
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def read_snapshot_bytes(path, limit, *, live=False):
    """读取同一个打开句柄；Windows 上可短暂重试正在切换的活动文件名。"""
    for attempt in range(5):
        try:
            with open_snapshot(path) as stream:
                return stream.read(limit + 1)
        except (PermissionError, FileNotFoundError) as exc:
            if attempt == 4 or isinstance(exc, FileNotFoundError) and not (live and os.name == "nt"):
                raise
            sleep(.002)


def replace_snapshot(source, destination, *, before_shared_replace=None):
    """在同目录发布已写完的文件。仍持有旧版本的共享读者可以继续读完。"""
    try:
        os.replace(source, destination)
        return
    except PermissionError:
        if os.name != "nt":
            raise
    # MoveFileExW can deny replacement even when all open readers share DELETE.
    # FileRenameInfoEx permits that replacement, but still respects a reader denying DELETE.
    handle = _shared_handle(source, 0x10000)  # DELETE
    try:
        name = os.path.abspath(destination).encode("utf-16-le", "surrogatepass")
        buffer = _ct.create_string_buffer(_ct.sizeof(_RenameInfo) + len(name))
        info = _RenameInfo.from_buffer(buffer)
        info.flags = 3  # FILE_RENAME_FLAG_REPLACE_IF_EXISTS | FILE_RENAME_FLAG_POSIX_SEMANTICS
        info.length = len(name)
        _ct.memmove(_ct.addressof(buffer) + _RenameInfo.name.offset, name, len(name))
        if before_shared_replace is not None:
            before_shared_replace()
        if not _kernel.SetFileInformationByHandle(handle, 22, buffer, len(buffer)):
            error = _ct.get_last_error()
            if error in (1, 50, 87, 120):  # This Windows version or filesystem lacks FileRenameInfoEx.
                raise PermissionError("快照仍被占用，当前文件系统不支持保留共享读句柄的原子替换")
            raise _ct.WinError(error)
    finally:
        _kernel.CloseHandle(handle)


@contextmanager
def snapshot_write_lock(path):
    """互斥区只包含快照归属检查和最终替换。进程退出时由操作系统释放。"""
    if os.name == "nt":
        key = os.path.normcase(str(_path(path).resolve())).encode("utf-8")
        name = "Local\\ArmStudio.GamepadWrite." + sha256(key).hexdigest()
        handle = _kernel.CreateMutexW(None, False, name)
        if not handle:
            raise _ct.WinError(_ct.get_last_error())
        try:
            result = _kernel.WaitForSingleObject(handle, 120)
            if result == 258:  # WAIT_TIMEOUT
                raise ValueError("其他进程正在写入手柄快照，本帧未发布")
            if result not in (0, 0x80):  # An abandoned mutex is now held by this process.
                raise _ct.WinError(_ct.get_last_error())
            try:
                yield
            finally:
                _kernel.ReleaseMutex(handle)
        finally:
            _kernel.CloseHandle(handle)
    else:
        import fcntl
        # Lock the existing directory, so replacing the JSON never swaps out the locked inode.
        fd = os.open(_path(path).resolve().parent, os.O_RDONLY)
        try:
            deadline = monotonic_ns() + 120_000_000
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if monotonic_ns() >= deadline:
                        raise ValueError("其他进程正在写入手柄快照，本帧未发布")
                    sleep(.002)
            yield
        finally:
            os.close(fd)


class Publisher:
    """每个采集进程创建一个实例，定期发布最新状态；停止采集时停止心跳。"""
    def __init__(self, path):
        self.path = _path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.session = uuid4().hex
        self.seq = 0
        self.stamp = 0
        self.sampled_at = 0

    def publish(self, axes, enable, *, sampled_ns=None, before_replace=None, on_failure=None):
        if type(enable) is not bool:
            raise ValueError("enable 须为布尔值")
        now = snapshot_time_ns()
        # Do not invent a future timestamp for a second write in one Windows tick.
        # A separately acquired sample must retain its age, including time in a queue.
        if sampled_ns is None:
            deadline = monotonic_ns() + MAX_AGE_NS
            while now <= self.stamp:
                if monotonic_ns() >= deadline:
                    raise ValueError("输入时钟未推进")
                sleep(.001)
                now = snapshot_time_ns()
            if monotonic_ns() >= deadline:
                raise ValueError("发布等待超过 250 ms，请重新采样")
            stamp = now
            sampled_ns = monotonic_ns()
        else:
            local = monotonic_ns()
            if (type(sampled_ns) is not int or not 0 <= local-sampled_ns <= MAX_AGE_NS
                    or sampled_ns <= self.sampled_at):
                raise ValueError("采样时标须来自本机、严格递增且不超过 250 ms")
            # Native 3.12 uses this exact clock, so avoid a one-tick race on conversion.
            stamp = sampled_ns if _NATIVE_WIRE else now-(local-sampled_ns)
            if stamp <= self.stamp or stamp > snapshot_time_ns():
                raise ValueError("采样时标未严格递增")
        sample = Snapshot(SCHEMA, self.session, self.seq + 1, stamp, _axes(axes), enable)
        data = json.dumps(asdict(sample), separators=(",", ":"), allow_nan=False).encode("utf-8")
        with NamedTemporaryFile(dir=self.path.parent, delete=False) as f:
            tmp = Path(f.name)
            try:
                f.write(data)
            except BaseException:
                f.close()
                tmp.unlink(missing_ok=True)
                raise
        try:
            def check_fresh():
                if not 0 <= snapshot_time_ns()-stamp <= MAX_AGE_NS:
                    raise ValueError("发布等待超过 250 ms，请重新采样")
            with snapshot_write_lock(self.path):
                try:
                    for attempt in range(5):
                        if before_replace is not None:
                            before_replace()
                        check_fresh()
                        try:
                            replace_snapshot(tmp, self.path, before_shared_replace=check_fresh)
                            break
                        except PermissionError:  # Third-party handle denying replacement.
                            if attempt == 4:
                                raise
                            sleep(.002)
                except BaseException:
                    if on_failure is not None:
                        on_failure()  # Undo the provisional claim while still holding this path's mutex.
                    raise
        finally:
            tmp.unlink(missing_ok=True)
        self.seq, self.stamp = sample.seq, sample.mono_ns
        self.sampled_at = sampled_ns
        return sample


def _unique_fields(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError(f"快照字段重复：{key}")
        row[key] = value
    return row


class SnapshotReader:
    def __init__(self, path):
        self.path = _path(path)
        self.previous = None
        self.begin()

    def begin(self):
        """用户明确重新启用后，允许接入新发布源。"""
        self.observing = False
        self.last_read_ns = None

    def read(self):
        try:
            try:
                data = read_snapshot_bytes(self.path, MAX_BYTES, live=True)
            except FileNotFoundError as exc:
                raise ValueError("快照文件不存在") from exc
            if len(data) > MAX_BYTES:
                raise ValueError("快照超过 4096 字节")
            row = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_fields)
            sample = Snapshot(**row)
            if sample.schema != SCHEMA:
                raise ValueError("不支持的快照协议版本")
            if (type(sample.session) is not str or len(sample.session) != 32
                    or any(c not in "0123456789abcdef" for c in sample.session)):
                raise ValueError("发布会话须为 32 位小写十六进制")
            if type(sample.seq) is not int or not 1 <= sample.seq < 2**63:
                raise ValueError("序号无效")
            if type(sample.mono_ns) is not int or sample.mono_ns <= 0 or type(sample.enable) is not bool:
                raise ValueError("时标或使能类型无效")
            _axes(sample.axes)
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            raise ValueError(f"无法读取手柄快照：{exc}") from exc
        now = snapshot_time_ns()
        age = now - sample.mono_ns
        if age < 0:
            raise ValueError(f"快照时标超前 {-age/1e6:.0f} ms，源 {sample.session} 序号 {sample.seq}")
        if age > MAX_AGE_NS:
            raise ValueError(f"快照已过期，源 {sample.session} 序号 {sample.seq} 已有 {age/1e6:.0f} ms（上限 250 ms）")
        old = self.previous
        if old and self.observing and sample.session != old.session:
            raise ValueError("发布会话已切换")
        if old and sample.session == old.session and sample != old:
            if sample.seq <= old.seq or sample.mono_ns <= old.mono_ns:
                raise ValueError("快照序号或时标未严格递增")
            if self.observing and sample.mono_ns - old.mono_ns > MAX_AGE_NS:
                skipped = sample.seq - old.seq - 1
                source_ms = (sample.mono_ns - old.mono_ns)/1e6
                read_ms = (now - self.last_read_ns)/1e6
                detail = (f"中间 {skipped} 帧未观察，无法核实其发布间隔" if skipped
                          else "两帧序号相邻，源采样确有间隔")
                raise ValueError(f"观察到的心跳间隔超过 250 ms，源 {sample.session} 序号 {old.seq}→{sample.seq}，"
                                 f"源时标间距 {source_ms:.0f} ms，距上次成功读取 {read_ms:.0f} ms，"
                                 f"最新帧年龄 {age/1e6:.0f} ms。{detail}")
        self.previous = sample
        self.observing = True
        self.last_read_ns = now
        return sample


def demo():
    """循环发布两段相反的小幅 LX 输入，间隔留出中立重新使能时间。"""
    import argparse
    from time import monotonic
    parser = argparse.ArgumentParser(description="在同一电脑上为 ArmStudio 仿真发布示范手柄输入")
    parser.add_argument("path", type=Path, help="专用 JSON 快照路径")
    parser.add_argument("--seconds", type=float, default=30., help="演示时长，默认 30 秒")
    args = parser.parse_args()
    if not isfinite(args.seconds) or args.seconds <= 0:
        parser.error("时长必须为有限正数")
    writer = Publisher(args.path)
    print(f"正在发布至 {writer.path.resolve()}，请在手柄窗口选择外部程序并启用。", flush=True)
    start = monotonic()
    try:
        while (elapsed := monotonic() - start) < args.seconds:
            phase = elapsed % 4.
            lx = .45 if 1. <= phase < 1.6 else -.45 if 3. <= phase < 3.6 else 0.
            writer.publish({"LX": lx}, lx != 0.)
            sleep(.04)
    except KeyboardInterrupt:
        pass
    finally:
        writer.publish({}, False)


if __name__ == "__main__":
    demo()
