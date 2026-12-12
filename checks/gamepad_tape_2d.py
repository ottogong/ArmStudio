"""Use the bundled input take to move both joints in the real pygame three-block loop."""
import json
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

import pygame

APP = Path(__file__).resolve().parents[1]
OLDER = APP.parent/"状态机/block_sandbox"
sys.path.insert(0,str(OLDER/"checks"))
from gamepad_three import key, run_loop


def run(screen=False):
    take = APP/("evidence/screen-pad.pad.json" if screen else "examples/bench/input/recordings/keyboard-demo.pad.json")
    report = {"take":str(take.relative_to(APP)), "source":"Qt 鼠标拖动屏幕摇杆" if screen else "Qt 键盘模拟手柄"}
    if screen:
        report["take_sha256"]=sha256(take.read_bytes()).hexdigest()
    with TemporaryDirectory() as tmp:
        out = Path(tmp)/"replay.json"

        def exercise(state):
            assert state["scene"]=="three" and state["vision_process"] is None
            cmd = [sys.executable,"-I","-S",str(APP/"studio/gamepad_tape.py"),str(take),str(out),"--lead",".5"]
            with subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as child:
                started = json.loads(child.stdout.readline())
                assert started["event"]=="started"
                key(pygame.K_F6)
                pygame.event.post(pygame.event.Event(pygame.WINDOWFOCUSGAINED))
                yield
                pad = state["pad"]
                assert pad.ready,pad.status
                start = monotonic()
                while child.poll() is None or pad.enabled:
                    assert monotonic()-start<6, pad.status
                    yield
                assert child.returncode==0,child.stderr.read()
                j1,j2=state["j1_deg"],state["j2_deg"]
                assert j1>(5 if screen else 10) and j2<-5,(j1,j2)
                report.update(final_joints_deg=[j1,j2], stopped_on_stale=True, session=started["session"],
                              pocket3_started=state["vision_process"] is not None)
            pygame.event.post(pygame.event.Event(pygame.QUIT))
        run_loop(["--three","--gamepad-json",str(out)],exercise)
    result="screen-pad-2d.json" if screen else "gamepad-tape-2d.json"
    (APP/"evidence"/result).write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps(report,ensure_ascii=True))


if __name__=="__main__":
    run("--screen" in sys.argv[1:])
