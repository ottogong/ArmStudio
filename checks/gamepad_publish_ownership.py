"""复现回放在归属检查与原子替换之间被接管，并验证跨进程互斥、持锁者退出与旧附包。"""
import argparse
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Timer
from time import monotonic, monotonic_ns, perf_counter, sleep
from zipfile import ZipFile

ROOT=Path(__file__).resolve().parents[1]
HERE=Path(__file__).resolve()
sys.path.insert(0,str(ROOT/"studio"))
from gamepad_exchange import Publisher, SnapshotReader, snapshot_write_lock
import gamepad_tape

OLD_MEMBER="ArmStudio/sandbox-addon/sandbox/gamepad_exchange.py"


def emit(path,doc):
    tmp=path.with_suffix(".writing")
    tmp.write_text(json.dumps(doc,ensure_ascii=False),encoding="utf8")
    os.replace(tmp,path)


def wait(path,timeout=8):
    end=monotonic()+timeout
    while not path.exists():
        if monotonic()>end:
            raise TimeoutError(path)
        sleep(.001)
    return json.loads(path.read_bytes())


def spawn(python,*args,**kwargs):
    return subprocess.Popen([str(python),"-I","-S","-X","utf8",*map(str,args)],
                            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),**kwargs)


def agent(role,base):
    output=base/"交互.json"
    if role=="hold":
        with snapshot_write_lock(output):
            emit(base/"held.json",True)
            sleep(15)
    elif role=="peer":
        writer=Publisher(output)
        emit(base/"peer-ready.json",True)
        wait(base/"checked.json")
        emit(base/"attempt.json",True)
        peer=writer.publish({"RX":.73},True)
        emit(base/"replaced.json",asdict(peer))
    elif role=="claim":
        emit(base/"peer-ready.json",True)
        wait(base/"checked.json")
        emit(base/"attempt.json",True)
        try:
            gamepad_tape.play(ROOT/"examples/bench/input/recordings/keyboard-demo.pad.json",output,lead_s=.15)
        except ValueError as exc:
            emit(base/"refused.json",str(exc))
    elif role=="tape":
        original=os.replace
        count=0
        def switch(a,b):
            nonlocal count
            if Path(b)==output:
                count+=1
                first_claim=(base/"claim.json").exists()
                if count==(1 if first_claim else 2):
                    # Both processes are ready before this pause, inside a real heartbeat's commit.
                    emit(base/"checked.json",True)
                    wait(base/"attempt.json")
                    sleep(.035)
                    emit(base/"window.json",{"peer_completed_before_replace":(base/"replaced.json").exists()})
            return original(a,b)
        gamepad_tape.os.replace=switch
        try:
            gamepad_tape.play(ROOT/"examples/bench/input/recordings/keyboard-demo.pad.json",output,lead_s=.15)
        except ValueError as exc:
            emit(base/"stopped.json",str(exc))
    else:
        raise ValueError(role)


def process_tests(folder):
    output=folder/"交互.json"
    args=lambda role:[HERE,"--child",role,folder]
    with spawn(sys.executable,*args("peer")) as peer:
        wait(folder/"peer-ready.json")
        with spawn(sys.executable,*args("tape"),stdout=subprocess.DEVNULL) as player:
            assert player.wait(7)==peer.wait(5)==0
    shot=wait(folder/"replaced.json")
    assert not wait(folder/"window.json")["peer_completed_before_replace"]
    reason=wait(folder/"stopped.json")
    assert "其他发布源" in reason and json.loads(output.read_bytes())==shot
    original=output.read_bytes()
    sender=Publisher(output)
    with spawn(sys.executable,*args("hold")) as holder:
        try:
            wait(folder/"held.json")
            start=perf_counter()
            try:
                sender.publish({},False)
            except ValueError as exc:
                assert "其他进程正在写入" in str(exc)
            else:
                raise AssertionError("持锁者尚未退出，另一进程却写入成功")
            held_ms=(perf_counter()-start)*1000
            assert output.read_bytes()==original and sender.seq==0
            timer=Timer(.055,holder.kill)
            timer.start()
            try:
                sample=sender.publish({},False)
            finally:
                timer.join()
            assert sample.seq==1 and not SnapshotReader(output).read().enable
        finally:
            if holder.poll() is None:
                holder.kill()
            holder.wait(4)
    # Also check two simultaneous initial claims. A failed claimant may never replace the marker.
    claim=folder/"同时启动"
    claim.mkdir()
    emit(claim/"claim.json",True)
    with spawn(sys.executable,HERE,"--child","claim",claim,stdout=subprocess.DEVNULL) as contender:
        wait(claim/"peer-ready.json")
        with spawn(sys.executable,HERE,"--child","tape",claim,stdout=subprocess.DEVNULL) as winner:
            assert contender.wait(5)==winner.wait(5)==0
    assert "活动发布源" in wait(claim/"refused.json")
    won=json.loads((claim/"交互.json").read_bytes())["session"]
    assert json.loads(gamepad_tape.marker_for(claim/"交互.json").read_bytes())["session"]==won
    assert set(f.name for f in claim.glob("*.json"))=={
        "claim.json","peer-ready.json","attempt.json","checked.json","window.json","refused.json",
        "交互.json","交互.json.armstudio-playback.json"}

    queued=folder/"队列"
    queued.mkdir()
    queued_out=queued/"交互.json"
    with spawn(sys.executable,HERE,"--child","hold",queued) as holder:
        try:
            wait(queued/"held.json")
            timer=Timer(.084,holder.kill)
            timer.start()
            try:
                Publisher(queued_out).publish({"LX":.5},True,sampled_ns=monotonic_ns()-215_000_000)
            except ValueError as exc:
                assert "发布等待超过 250 ms" in str(exc)
            else:
                raise AssertionError("排队期间已过期的输入仍然发布")
            finally:
                timer.join()
            assert not queued_out.exists()
        finally:
            if holder.poll() is None:
                holder.kill()
            holder.wait(4)
    return dict(ownership_change=reason,interleaved_peer_preserved_byte_for_byte=True,
                conflict_wait_ms=round(held_ms,2),timed_out_frame_left_previous_source_unchanged=True,
                recovered_after_killing_lock_holder=True,expired_queued_frame_rejected=True,
                simultaneous_starts_single_winner=True,extra_lock_file_created=False)


def legacy(folder,archive,python):
    # Run the old code bytes from the actual published add-on with the old sandbox interpreter.
    with ZipFile(archive) as z:
        source=z.read(OLD_MEMBER)
    old=folder/"已发布旧接口"
    old.mkdir()
    (old/"gamepad_exchange.py").write_bytes(source)
    path=folder/"旧版互读.json"
    from gamepad_clock import WORKER
    with spawn(python,"-c",WORKER,old,path,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
               stderr=subprocess.PIPE,encoding="utf8") as proc:
        def ask(command):
            proc.stdin.write(command+"\n")
            proc.stdin.flush()
            return json.loads(proc.stdout.readline())
        try:
            runtime=json.loads(proc.stdout.readline())
            new=Publisher(path)
            for _ in range(10):
                frame=new.publish({"LX":.25},True)
                reply=ask("read")
                assert reply[0]==frame.seq and reply[1] and 0<=reply[2]<=250
            reader=SnapshotReader(path)
            for _ in range(10):
                reply=ask("write")
                frame=reader.read()
                assert frame.seq==reply[0] and frame.axes["LX"]==-.4 and frame.enable
        finally:
            proc.stdin.close()
            if proc.wait(5)!=0:
                raise RuntimeError(proc.stderr.read())
    return dict(archive=archive.name,archive_sha256=sha256(archive.read_bytes()).hexdigest(),
                old_module_sha256=sha256(source).hexdigest(),new_module_sha256=sha256((ROOT/"studio/gamepad_exchange.py").read_bytes()).hexdigest(),
                old_python=runtime[0],current_python=sys.version.split()[0],old_to_new=10,new_to_old=10)


if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--child":
        agent(sys.argv[2],Path(sys.argv[3]))
    else:
        p=argparse.ArgumentParser(description=__doc__)
        p.add_argument("--old-addon",required=True,type=Path)
        p.add_argument("--old",type=Path,default=ROOT.parent/"状态机/block_sandbox")
        p.add_argument("--report",type=Path)
        args=p.parse_args()
        with TemporaryDirectory(prefix="快照接管 ") as folder:
            temp=Path(folder)
            result=process_tests(temp)
            result["actual_old_addon"]=legacy(temp,args.old_addon,args.old/".venv/Scripts/python.exe")
            current=(ROOT/"studio/gamepad_exchange.py").read_bytes()
            assert (args.old/"gamepad_exchange.py").read_bytes()==current
            locks=json.loads((ROOT/"tools/portable-sandbox-lock.json").read_bytes())
            assert sha256(current.replace(b"\r\n",b"\n")).hexdigest()==locks["legacy_sources_lf_sha256"]["gamepad_exchange.py"]
            result["active_2d_3d_module_and_lock_match"]=True
        if args.report:
            args.report.parent.mkdir(parents=True,exist_ok=True)
            args.report.write_text(json.dumps(result,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
        print(json.dumps(result,ensure_ascii=True))
