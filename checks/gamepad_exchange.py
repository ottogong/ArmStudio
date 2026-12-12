"""A stdlib-only publisher in another process drives the normal gamepad window and real MuJoCo."""
from contextlib import contextmanager
from dataclasses import asdict
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic_ns, sleep

from PySide6 import QtGui as G, QtWidgets as W

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from studio.gamepad_exchange import MAX_AGE_NS, Publisher, SnapshotReader
from studio.project import Project, atomic_write
from studio.ui import MainWindow


CHILD = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from gamepad_exchange import Publisher
p = Publisher(Path(sys.argv[2]))
for line in sys.stdin:
    cmd = json.loads(line)
    if cmd.get("new_session"):
        p = Publisher(p.path)
    s = p.publish(cmd["axes"], cmd["enable"])
    print(json.dumps({"session":s.session, "seq": s.seq}), flush=True)
"""


@contextmanager
def publisher_process(directory, path):
    # -I -S disables site packages and the calling project's Python path.
    proc = subprocess.Popen([sys.executable, "-I", "-S", "-u", "-c", CHILD, str(directory), str(path)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        def send(axes=None, enable=False, new_session=False):
            proc.stdin.write(json.dumps(dict(axes=axes or {}, enable=enable, new_session=new_session))+"\n")
            proc.stdin.flush()
            return json.loads(proc.stdout.readline())
        yield send
    finally:
        proc.stdin.close()
        proc.wait(timeout=5)
        proc.stdout.close()
        assert proc.returncode == 0


def main():
    app = W.QApplication.instance() or W.QApplication([])
    report = {}
    with TemporaryDirectory(prefix="arm-gamepad-exchange-") as directory:
        tmp = Path(directory)
        external = tmp / "外部设备端"
        external.mkdir()
        shutil.copy2(APP / "studio/gamepad_exchange.py", external)
        project = Project.open(APP / "examples/bench").save_as(tmp / "教学工程")
        host = MainWindow(project)
        host.show()
        app.processEvents()
        host.physics_timer.stop()
        host.display_timer.stop()
        host.findChild(G.QAction, "action_gamepad").trigger()
        app.processEvents()
        window = host.workbenches["gamepad"]
        window.source.setCurrentIndex(window.source.findData("snapshot"))
        assert window.file_controls.isVisible() and window.file_path.text() == str(project.root / "input/gamepad-state.json")
        input_path = external / "当前手柄.json"
        window.set_input_file(input_path)
        window.start_button.click()
        assert window.jog.phase == "off" and "不存在" in window.status.text()
        s = host.session

        def arm():
            window.start_button.click()
            window.frequency.stop()

        def tick():
            s.advance(10)
            window.poll()

        def stopped(reason):
            assert window.jog.phase == "off" and reason in window.status.text(), window.status.text()

        with publisher_process(external, input_path) as send:
            first = send()
            arm()
            assert window.jog.phase == "ready", window.status.text()
            initial = s.joints()["shoulder"]["value"]
            for _ in range(15):
                send({"LX": .75}, True)
                tick()
            moved = s.joints()["shoulder"]
            assert moved["target"] > initial + .12 and moved["value"] > initial + .08
            report["cross_process"] = dict(external_python_flags=["-I","-S"], source_session=first["session"],
                                           before_rad=initial, feedback_rad=moved["value"], target_rad=moved["target"])
            assert window.grab().save(str(APP / "evidence/gamepad-exchange.png"))
            sleep(MAX_AGE_NS/1e9 + .04)
            tick()
            stopped("过期")
            held = s.joints()["shoulder"]
            assert abs(held["value"] - held["target"]) < 1e-9
            stamp = s.command_timestamp
            send({"LX":1.}, True)
            tick()
            assert s.command_timestamp == stamp
            arm()
            assert window.jog.phase == "neutral"
            tick()
            assert s.command_timestamp == stamp
            send()
            tick()
            assert window.jog.phase == "ready"
            send({"LX":-.75}, True)
            tick()
            assert s.command_timestamp != stamp
            second = send(new_session=True)
            assert second["session"] != first["session"]
            tick()
            stopped("会话已切换")
            arm()
            assert window.jog.phase == "ready"
            send({"LX":-.8}, True)
            tick()
            base = json.loads(input_path.read_text(encoding="utf8"))
            replay = dict(base, seq=1, mono_ns=monotonic_ns())
            atomic_write(input_path, json.dumps(replay).encode())
            tick()
            stopped("未严格递增")
            arm()
            stopped("未严格递增")
            send()
            arm()
            assert window.jog.phase == "ready"
            atomic_write(input_path, b"{")
            tick()
            stopped("无法读取")
            send()
            arm()
            assert window.jog.phase == "ready"
            input_path.unlink()
            tick()
            stopped("不存在")
            send()
            arm()
            assert window.jog.phase == "ready"
            input_path.write_bytes(b"x"*4097)
            tick()
            stopped("4096")
        s.advance(10)
        assert window.jog.phase == "off"
        report["verified_faults"] = ["stale_250ms", "holders_need_new_neutral", "source_change",
                                     "lower_sequence", "partial_json", "missing_file", "oversized_file"]
        # Same-sequence heartbeat tampering, invalid values and timestamp regression.
        path = tmp / "reader.json"
        native = Publisher(path)
        reader = SnapshotReader(path)
        original = asdict(native.publish({}, False))
        assert reader.read().seq == reader.read().seq == 1
        cases = {"changed_duplicate": dict(original, enable=True),
                 "time_regression": dict(original, seq=2, mono_ns=original["mono_ns"]-1),
                 "future_timestamp": dict(original, seq=2, mono_ns=monotonic_ns()+2_000_000_000),
                 "nonboolean_enable": dict(original, enable=1),
                 "axis_out_of_range": dict(original, axes={"LX": 1.5}),
                 "unknown_axis": dict(original, axes={"L":0}),
                 "stalled_heartbeat": dict(original, seq=3, mono_ns=original["mono_ns"]+MAX_AGE_NS+1)}
        for name, invalid in cases.items():
            if name == "stalled_heartbeat":
                sleep(MAX_AGE_NS/1e9+.01)
            atomic_write(path, json.dumps(invalid).encode())
            try:
                reader.read()
            except ValueError:
                report["verified_faults"].append(name)
            else:
                raise AssertionError(name)
        atomic_write(path, b'{"seq":1,"seq":2}')
        try:
            reader.read()
        except ValueError as exc:
            assert "字段重复" in str(exc)
            report["verified_faults"].append("duplicate_json_field")
        else:
            raise AssertionError("duplicate_json_field")
        valid = native.publish({}, False, sampled_ns=monotonic_ns())
        assert reader.previous.seq < valid.seq
        try:
            native.publish({}, False, sampled_ns=valid.mono_ns)
        except ValueError:
            report["verified_faults"].append("publisher_rejects_cached_sample")
        else:
            raise AssertionError("publisher_rejects_cached_sample")
        demo_file = tmp / "demo.json"
        subprocess.run([sys.executable, "-I", "-S", str(external/"gamepad_exchange.py"),
                        str(demo_file), "--seconds", ".09"], check=True)
        assert json.loads(demo_file.read_text())["enable"] is False
        host.close()
    (APP/"evidence/gamepad-exchange.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
