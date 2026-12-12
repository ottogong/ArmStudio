"""从桌面 F5 检查高频输出、两个管道、长行、中止以及实测界面定时器。"""
import argparse
import json
from pathlib import Path
from statistics import quantiles
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.project import Project
from studio.ui import MainWindow

COUNT=4200
SCRIPT=f'''import sys
for i in range({COUNT}):
    print(f"采样 {{i:05d}}")
print("告警", file=sys.stderr, flush=True)
print("汉" * 9500)
print()
print("末尾", end="", flush=True)
'''


def check(folder,baseline):
    app=W.QApplication.instance() or W.QApplication([])
    p=Project.open(ROOT/"examples/bench").save_as(folder/"高频实验")
    script=p.root/"scripts"/"声道.py"
    script.write_text(SCRIPT,encoding="utf8")
    host=MainWindow(p)
    host.show()
    try:
        editor=host.show_tool("editor")
        editor.open_path(script)
        host.script_clock.setChecked(True)
        ticks=[]
        timer=C.QTimer(host,interval=15)
        timer.setTimerType(C.Qt.TimerType.PreciseTimer)
        timer.timeout.connect(lambda:ticks.append(monotonic()))
        timer.start()
        editor.run()
        start=monotonic()
        await_condition(lambda:not host.runner.active,"高频程序未结束",90)
        duration=monotonic()-start
        assert host.runner.last_result=="脚本完成"
        timer.stop()
        rows=[json.loads(s) for s in host.runner.last_record.read_text(encoding="utf8").splitlines()]
        logs=[r for r in rows if r["event"]=="output"]
        assert [r["text"] for r in logs[:COUNT]]==[f"采样 {i:05d}" for i in range(COUNT)]
        assert len(logs)>COUNT and host.console.blockCount()<=1400 and editor.output.blockCount()<=900
        deltas=[1000*(b-a) for a,b in zip(ticks,ticks[1:])]
        stats=dict(lines=COUNT,elapsed_s=round(duration,3),qt_timer_max_ms=round(max(deltas),2),
                   qt_timer_p95_ms=round(quantiles(deltas,n=20)[18],2),events=len(logs),
                   main_blocks=host.console.blockCount(),editor_blocks=editor.output.blockCount())
        if baseline:
            return stats
        expected="".join(f"采样 {i:05d}\n" for i in range(COUNT))+"汉"*9500+"\n\n末尾"
        def transcript(stream):
            return "".join(r["text"]+r["end"] for r in logs if r["stream"]==stream)
        assert transcript("stdout")==expected and transcript("stderr")=="告警\n"
        from studio.workbench_transcript import export_output
        dst=folder/"原始输出.txt"
        export_output(host.runner.last_record,dst,"stdout")
        assert dst.read_bytes()==expected.encode("utf8")
        analysis=host.show_tool("runs")
        analysis.load(host.runner.last_record)
        await_condition(lambda:analysis.loader is None and analysis.path==host.runner.last_record,"分析读取超时")
        analysis.transcript_action.trigger()
        viewer=analysis.transcript_window
        await_condition(lambda:viewer.reader is None and viewer.model.rowCount()==len(logs),"输出表未加载")
        viewer.needle.setText("采样 04199")
        await_condition(lambda:viewer.model.rowCount()==1 and viewer.reader is None,"历史检索失败")
        assert "04199" in viewer.model.data(viewer.model.index(0,2),C.Qt.ItemDataRole.DisplayRole)
        viewer.close()
        legacy=folder/"旧记录.jsonl"
        legacy.write_text('{"event":"output","t":0,"text":"一行"}\n',encoding="utf8")
        export_output(legacy,folder/"旧输出.txt","legacy")
        assert (folder/"旧输出.txt").read_bytes()=="一行\n".encode("utf8")
        script.write_text('''from concurrent.futures import ThreadPoolExecutor
import sys
def read(name):
    for i in range(45):
        if name=="A":
            assert "shoulder" in arm.joints()
        else:
            assert "pos" in arm.pose()
        sys.stdout.write(name+str(i)+"结束"+"传"*110+"\\n")
with ThreadPoolExecutor(2) as workers:
    list(workers.map(read, ("A","B")))
''',encoding="utf8")
        editor.open_path(script)
        editor.run()
        await_condition(lambda:not host.runner.active,"两个读取线程未退出")
        assert host.runner.last_result=="脚本完成",host.console.toPlainText()
        threaded=[json.loads(s) for s in host.runner.last_record.read_text(encoding="utf8").splitlines()]
        assert {r["text"] for r in threaded if r["event"]=="output"}=={
            f"{name}{i}结束"+"传"*110 for name in ("A","B") for i in range(45)}
        script.write_text('i=0\nwhile True:\n    print("持续输出",i)\n    i+=1\n',encoding="utf8")
        editor.open_path(script)
        editor.run()
        await_condition(lambda:"持续输出" in editor.output.toPlainText(),"无限输出未开始")
        stopped=monotonic()
        host.runner.stop()
        stop_ms=(monotonic()-stopped)*1000
        assert not host.runner.active and host.runner.last_result=="已中止脚本"
        last_record=host.runner.last_record
        assert json.loads(last_record.read_text(encoding="utf8").splitlines()[-1])["result"]=="已中止脚本"
        stats.update(exact_stdout_utf8_bytes=dst.stat().st_size,exact_stderr="告警",query_matches=1,
                     abort_ms=round(stop_ms,1),threaded_rpc_and_outputs=90,legacy_export=True)
        return stats
    finally:
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    parser.add_argument("--baseline",action="store_true")
    args=parser.parse_args()
    with TemporaryDirectory() as tmp:
        report=check(Path(tmp),args.baseline)
    data=json.dumps(report,ensure_ascii=False,indent=2)+"\n"
    print(data,end="")
    if args.report:
        args.report.write_text(data,encoding="utf8")
