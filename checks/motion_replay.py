"""实测两种机构的归档、显示隔离、非均匀时间轴、段边界与四元数动画。"""
from copy import deepcopy
import json
from math import cos, dist, radians, sin
from pathlib import Path
from shutil import copytree
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZipFile

import mujoco as mj
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.control import Session
from studio.motion_replay import MotionReplay, motion_sample, start_metadata
from studio.project import Project
from p0 import save_png


def sample(arm):
    state = arm.state()
    return dict(event="sample", t=round(state.pop("time"),8), **state,
                sensors=arm.sensors(), **motion_sample(arm.engine))


def write_rows(path, rows):
    path.write_text("".join(json.dumps(r, ensure_ascii=False)+"\n" for r in rows), encoding="utf8")


def expect_failure(path, fragment):
    try:
        MotionReplay(path)
    except ValueError as exc:
        assert fragment in str(exc), exc
    else:
        raise AssertionError(f"应当报告：{fragment}")


def model_case(folder, name):
    project = Project.open(ROOT/"examples"/name).save_as(folder/name)
    path = project.root/"runs"/"run.jsonl"
    with Session(project) as arm:
        xml_path = project.root/project.data["robot"]
        source_xml = xml_path.read_bytes()
        # 编译后更改磁盘上的机器人文件，记录应保存实际使用的那一版。
        xml_path.write_bytes(b"<changed-on-disk/>")
        start = perf_counter()
        fields = start_metadata(arm.engine, path)
        cold_ms = 1000*(perf_counter()-start)
        start = perf_counter()
        assert start_metadata(arm.engine, path.with_name("another.jsonl")) == fields
        warm_ms = 1000*(perf_counter()-start)
        archive = path.parent/fields["motion"]["archive"]
        with ZipFile(archive) as package:
            files = package.namelist()
            assert package.read("source/"+project.data["robot"]) == source_xml
            assert not any(n.endswith((".py",".ino",".uf2")) for n in files)
            manifest = json.loads(package.read("source/project.json"))
            assert manifest["scene"] == project.data["scene"] and manifest["cameras"]
            assert set(m["name"] for m in manifest["cameras"]) == arm.cameras().keys()
            meshes = [f for f in files if f.lower().endswith(".stl")]
            if name == "Arm500_R2":
                assert meshes
        xml_path.write_bytes(source_xml)
        with Session.load(project.root) as independent:
            duplicate = start_metadata(independent.engine, path.with_name("same-model.jsonl"))
            assert fields == duplicate and len(list(archive.parent.glob("*.zip"))) == 1
        project.data["scene"][0]["rgba"][0] += .012
        with Session(project) as edited:
            assert start_metadata(edited.engine, path)["motion"]["sha256"] != fields["motion"]["sha256"]
        project.data["scene"][0]["rgba"][0] -= .012

        rows = [dict(event="start", t=0, script="motion_test.py", **fields),sample(arm)]
        if name == "bench":
            targets = {"shoulder":.45, "elbow":0}
        else:
            targets = {"J1": arm.joints()["J1"]["value"]+.10, "jaw":arm.joints()["jaw"]["minimum"]}
        arm.schedule([(1.1,targets)])
        for i in range(730):
            arm.step()
            if i % 31 == 7 or i % 89 == 11:
                rows.append(sample(arm))
        rows.append(sample(arm))
        primary_count = len(rows)-1
        final = rows[-1]
        start_xyz, end_xyz = rows[1]["objects"]["cube"], final["objects"]["cube"]
        displacement = 1000*dist(start_xyz[:2], end_xyz[:2])
        if name == "bench":
            assert displacement > 30
            assert any({c["a"],c["b"]}=={"cube","paddle"} for row in rows[1:] for c in row["contacts"])
        view = (480,320,315,-30,1.1 if name != "bench" else .8, [.08,.055,.035])
        live_pixels = arm.engine.render(*view, axes=False, trail=False).copy()
        rows.append(dict(event="reset", t=0))
        arm.reset()
        rows.append(sample(arm))
        arm.wait(.018)
        rows.append(sample(arm))
        write_rows(path, rows)
        # 脱离原项目，只复制日志及其相邻 models 目录。
        moved = copytree(path.parent, folder/("move-"+name))/path.name
        live_q, live_clock = arm.engine.data.qpos.copy(), arm.clock
        start = perf_counter()
        replay = MotionReplay(moved)
        opened_ms = 1000*(perf_counter()-start)
        try:
            assert replay._engine.model is not arm.engine.model and replay._engine.data is not arm.engine.data
            assert [s["count"] for s in replay.segments] == [primary_count,2]
            assert replay.info["project_name"] == project.data["name"]
            times = replay.times(0)
            assert len(set(round(x,6) for x in np.diff(times))) >= 3
            start = perf_counter()
            for index,t in enumerate(times):
                chosen = replay.seek(0,t)
                assert chosen == dict(time=t,interpolated=False,sample_index=index)
                assert np.array_equal(replay._engine.data.qpos,rows[index+1]["qpos"])
                assert np.allclose(replay._engine.state()["tip"]["pos"],rows[index+1]["tip"]["pos"],atol=1e-12)
            seek_ms = 1000*(perf_counter()-start)/len(times)
            pixels = replay.render(*view,axes=False,trail=False)
            pixel_max = int(np.abs(live_pixels.astype(int)-pixels).max())
            assert pixel_max == 0
            if name=="bench":
                save_png(ROOT/"evidence"/"motion-replay-bench.png", replay.render(*view,axes=True,trail=True))
            left, right = times[4:6]
            at = (left+right)/2
            chosen = replay.seek(0,at)
            assert chosen["interpolated"] and chosen["sample_index"] == 4
            assert replay.state()["joints"] == rows[5]["joints"] and replay.state()["contacts"]==rows[5]["contacts"]
            assert replay.state()["time"]==left and replay.state()["display_time"]==at
            assert replay.seek(0,at,False)["time"]==left
            assert replay.seek(1,-10)["time"]==0 and replay.seek(1,9)["time"]==.018
            assert len(replay._engine._trail) <= 3
            assert arm.clock==live_clock and np.array_equal(live_q, arm.engine.data.qpos)
            result = dict(nq=arm.engine.model.nq, physical_samples=len(times), reset_samples=2,
                          duration_s=times[-1], joint_names=list(arm.joints()), free_cube_motion_xy_mm=displacement,
                          archive_bytes=archive.stat().st_size, archived_mesh_count=len(meshes),
                          max_exact_sample_rgb_difference=pixel_max, cold_archive_ms=cold_ms,
                          cached_archive_ms=warm_ms, open_ms=opened_ms, mean_seek_and_check_ms=seek_ms)
        finally:
            replay.close()
        if name == "bench":
            check_edges(moved,rows,arm)
        return result


def check_edges(path,rows,arm):
    # 两个显式姿态靠近 ±180°，中间应经过 180° 而不是 0°。
    free = next(int(a) for a,k in zip(arm.engine.model.jnt_qposadr, arm.engine.model.jnt_type)
                if k==mj.mjtJoint.mjJNT_FREE)
    qa = [cos(radians(85)),0,0,sin(radians(85))]
    qb = [cos(radians(-85)),0,0,sin(radians(-85))]
    a,b = deepcopy(rows[1]),deepcopy(rows[1])
    a["qpos"][free+3:free+7], b["qpos"][free+3:free+7] = qa,qb
    b["qpos"][free] += .06
    b["t"] = 1.
    test = path.with_name("angles.jsonl")
    write_rows(test,[rows[0],a,b,a,dict(event="reset",t=0),a])
    movie = MotionReplay(test)
    try:
        assert [s["count"] for s in movie.segments]==[2,1,1]
        movie.seek(0,.5)
        q = movie._engine.data.qpos
        assert abs(abs(q[free+6])-1)<1e-12 and abs(q[free+3])<1e-12
        assert abs(q[free]-(a["qpos"][free]+.03))<1e-12
    finally:
        movie.close()
    write_rows(test,[{"event":"start","t":0},a])
    expect_failure(test,"运行分析")
    b.pop("qpos")
    write_rows(test,[rows[0],b])
    expect_failure(test,"qpos")
    try:
        MotionReplay(path,cancelled=lambda: True)
    except InterruptedError:
        pass
    else:
        raise AssertionError("取消读取失效")
    broken = path.parent/rows[0]["motion"]["archive"]
    broken.write_bytes(b"damaged fixture")
    expect_failure(path,"SHA-256")
    broken.unlink()
    expect_failure(path,"缺少记录的模型归档")


if __name__=="__main__":
    with TemporaryDirectory() as temp:
        report = {s:model_case(Path(temp),s) for s in ("bench","Arm500_R2")}
    report.update(shortest_arc_fixture_degrees=[170,180,-170], checks=[
        "编译后编辑源文件仍保存原模型", "跨目录迁移", "独立实例同画面", "同内容复用与改动生成新归档",
        "回放不改变实时仿真", "真实样本与插值反馈分离", "复位及时间倒退分段",
        "四元数最短弧", "取消/旧记录/缺少采样或归档/指纹损坏提示"])
    out = json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/motion-replay.json").write_text(out+"\n",encoding="utf8")
    print(out)
