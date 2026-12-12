"""实测 Linux 匿名管道的读端消失、半关闭、慢读、重定向及在途步骤 CPU。"""
import argparse
from contextlib import contextmanager
import fcntl
import io
import json
import os
from pathlib import Path
import select
import subprocess
import sys
from time import monotonic, sleep


def packet(**fields):
    return json.dumps(fields, separators=(",", ":")).encode() + b"\n"


@contextmanager
def service(app, folder, name, stdout=subprocess.PIPE):
    checkpoint = folder/(name + ".armstate")
    p = subprocess.Popen([sys.executable,"-B","-X","utf8","-m","studio.headless_stream",
                          app/"examples/V2_J1_J2", "--checkpoint-out", checkpoint],
                         cwd=app, stdin=subprocess.PIPE, stdout=stdout, stderr=subprocess.PIPE, bufsize=0)
    try:
        yield p, checkpoint
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(10)
        for stream in (p.stdin, p.stdout, p.stderr):
            if stream:
                stream.close()


def wait_for(condition, seconds):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        if condition():
            return
        sleep(.01)
    raise TimeoutError("等待临时标准管道状态超时")


def send(p, *rows):
    data = memoryview(b"".join(rows))
    while data:
        data = data[p.stdin.write(data):]


def ready(p):
    send(p, packet(op="observe"))
    assert json.loads(p.stdout.readline())["result"]["step_index"] == 0


def ticks(pid):
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[11]) + int(fields[12])


def drained(fd, seconds=100):
    poll = select.poll()
    poll.register(fd, select.POLLIN)
    end = monotonic() + seconds
    result = bytearray()
    while monotonic() < end and poll.poll(max(1, int((end-monotonic())*1000))):
        chunk = os.read(fd, 65536)
        if not chunk:
            return [json.loads(row) for row in result.splitlines()]
        result.extend(chunk)
    raise TimeoutError("回复流没有及时结束")


def abandoned(app, folder, label):
    with service(app, folder, label) as (p, checkpoint):
        ready(p)
        start_ticks = ticks(p.pid)
        send(p, packet(op="step", count=600))
        wait_for(lambda: ticks(p.pid) >= start_ticks+6, 15)
        # No reply is readable. The real child is already using CPU inside this request.
        assert not select.select([p.stdout], [], [], 0)[0]
        initial = ticks(p.pid) / os.sysconf("SC_CLK_TCK")
        fd = os.pidfd_open(p.pid)
        try:
            poll = select.poll()
            poll.register(fd, select.POLLIN)
            start = monotonic()
            p.stdout.close()  # Keep the request writer open deliberately.
            assert poll.poll(110000)
            _, status, usage = os.wait4(p.pid, 0)
            p.returncode = os.waitstatus_to_exitcode(status)
            elapsed = monotonic() - start
        finally:
            os.close(fd)
        assert p.returncode == 0 and not checkpoint.exists() and not p.stderr.read()
        return dict(requested_steps=600, exit=p.returncode, after_close_wall_s=round(elapsed,4),
                    after_close_cpu_s=round(usage.ru_utime+usage.ru_stime-initial,4),
                    request_writer_open_at_exit=True, checkpoint_published=False)


def half_close(app, folder):
    with service(app, folder, "半关闭") as (p, checkpoint):
        ready(p)
        read_copy = os.dup(p.stdout.fileno())
        try:
            p.stdout.close()  # The second descriptor remains a real reader.
            send(p, packet(op="step", count=321))
            p.stdin.close()
            reply, = drained(read_copy)
        finally:
            os.close(read_copy)
        result = reply["result"]
        assert result["step_index"] == 321 and abs(result["time_s"]-.642) < 1e-10
        assert p.wait(10) == 0 and not checkpoint.exists()
        return dict(steps=321, time_s=result["time_s"], duplicate_reader=True, checkpoint_published=False)


def blocked_reply(app, folder, lose_reader):
    with service(app, folder, "阻塞断开" if lose_reader else "保留慢读端") as (p, checkpoint):
        ready(p)
        capacity = fcntl.fcntl(p.stdout.fileno(), fcntl.F_SETPIPE_SZ, 4096)
        ident = "x"*60000
        send(p, packet(op="step", count=70, id=ident), packet(op="close"))
        p.stdin.close()
        def writing():
            wchan = Path(f"/proc/{p.pid}/wchan").read_text()
            if "pipe_write" in wchan:
                return True
            try:
                syscall = Path(f"/proc/{p.pid}/syscall").read_text().split()
            except PermissionError:
                return False
            return syscall[:2] == ["1", "0x1"]  # x86-64 write(STDOUT_FILENO, ...)
        wait_for(writing, 45)
        sleep(.1)
        assert writing() and not checkpoint.exists()
        assert p.poll() is None
        if lose_reader:
            p.stdout.close()
            assert p.wait(15) == 0 and not checkpoint.exists()
        else:
            first, final = drained(p.stdout.fileno())
            assert first["id"] == ident and first["result"]["step_index"] == 70
            assert final["result"]["closed"] and p.wait(15) == 0 and checkpoint.exists()
        return dict(capacity_bytes=capacity, id_bytes=len(ident), blocked_in_kernel=True,
                    reader_closed=lose_reader, checkpoint_published=checkpoint.exists(), exit=p.returncode)


def file_and_python(app, folder):
    output = folder/"回复.jsonl"
    with output.open("wb") as destination, service(app, folder, "正常重定向", destination) as (p, checkpoint):
        send(p, packet(op="step", count=65), packet(op="close"))
        p.stdin.close()
        assert p.wait(100) == 0 and checkpoint.exists()
    rows = [json.loads(row) for row in output.read_bytes().splitlines()]
    assert rows[0]["result"]["step_index"] == 65 and rows[1]["result"]["closed"]
    sys.path.insert(0, str(app))
    from studio.headless import open_project
    from studio.headless_stream import _linux_pipe_reader_gone, serve
    target = io.BytesIO()
    with open_project(app/"examples/V2_J1_J2") as arm:
        assert _linux_pipe_reader_gone(target) is None
        assert serve(arm, io.BytesIO(packet(op="step", count=66)), target) == 0
    assert json.loads(target.getvalue())["result"]["step_index"] == 66
    return dict(file_steps=65, file_close_checkpoint=True, python_bytesio_steps=66)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("before", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    app, old, out = args.app.resolve(), args.before.resolve(), args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    before = abandoned(old, out, "先前的读端消失")
    after = abandoned(app, out, "当前的读端消失")
    assert after["after_close_cpu_s"] < .5*before["after_close_cpu_s"], (before, after)
    report = dict(uid=os.getuid(), baseline_revision="141185d", before=before, after=after, half_close=half_close(app, out),
                  slow_reader=blocked_reply(app, out, False), blocked_disconnect=blocked_reply(app, out, True),
                  other_outputs=file_and_python(app, out))
    print(json.dumps(report))
