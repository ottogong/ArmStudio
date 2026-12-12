"""用真正的 PowerShell JSON Schema 校验器读逐步控制进程输出。校验器只用于测试。"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT=Path(__file__).resolve().parents[1]
GUARD="""import importlib.abc,runpy,sys
class Guard(importlib.abc.MetaPathFinder):
 def find_spec(self,name,path=None,target=None):
  if name.split('.')[0] in ('mujoco','numpy','PySide6','glfw','OpenGL','cv2'):
   raise AssertionError('读取格式不应导入计算或渲染库：'+name)
sys.meta_path.insert(0,Guard())
sys.path.insert(0,sys.argv.pop(1))
runpy.run_module('studio.headless_stream',run_name='__main__')
"""
VALIDATOR="""
$ErrorActionPreference='Stop'
$rows=Get-Content -LiteralPath $env:ARM_MATRIX -Encoding utf8 -Raw | ConvertFrom-Json
foreach($row in $rows) {
    $schema = Join-Path $env:ARM_CONTRACT_DIR ($row.kind+'.json')
    $ok=Test-Json -Json $row.json -SchemaFile $schema -ErrorAction SilentlyContinue
    if ([bool]$ok -ne [bool]$row.want) { throw ('JSON Schema mismatch: '+$row.label) }
}
[Console]::Write($PSVersionTable.PSVersion.ToString())
"""


def check(root,work,pwsh):
    root=root.resolve()
    exe=root/"runtime/python.exe"
    if not exe.is_file():
        exe=Path(sys.executable)
        if exe.name.lower()=="pythonw.exe":
            exe=exe.with_name("python.exe")
    env=dict(os.environ,MUJOCO_GL="disable",DISPLAY="",QT_QPA_PLATFORM="invalid",PYTHONUTF8="1")
    def run(args,stdin=b""):
        p=subprocess.run([str(exe),"-B","-X","utf8",*args],input=stdin,cwd=work,
                         env=env,capture_output=True,timeout=30)
        if p.returncode:
            raise AssertionError(p.stderr.decode("utf8",errors="replace"))
        return p.stdout
    for kind in ("request","reply"):
        raw=run(["-S","-c",GUARD,str(root),"--schema",kind])
        assert raw==(root/"studio/contracts"/f"steps-v1-{kind}.schema.json").read_bytes()
        (work/(kind+".json")).write_bytes(raw)
    inputs=[dict(id="读协议",op="describe"),dict(op="observe"),dict(op="step",count=4.0,target_rad={"shoulder":.12}),
            dict(op="step",count=True),dict(op="step",count=1.25),dict(op="step",count=10001),
            dict(op="observe",extra=True),dict(op="step",count=0,target_rad={"shoulder":"0.12"}),
            dict(op="reset",id={}),dict(op="not-an-operation"),dict(op="step",count=1,target_rad={"unknown":.1}),
            dict(id=9,op="reset"),dict(op="close")]
    structural=[True,True,True,False,False,False,False,False,False,False,True,True,True]
    semantic=[*structural]
    semantic[10]=False
    probes=[dict(op="probe"),dict(op="probe",q_rad={"elbow":.3,"shoulder":.1},differential=True),
            dict(op="probe",q_rad={"shoulder":.1}),dict(op="probe",differential=1),
            dict(op="probe",q_rad={"other":1.,"axis":0.})]
    inputs[-1:-1]=probes
    structural[-1:-1]=[True,True,False,False,True]
    semantic[-1:-1]=[True,True,False,False,False]
    boot="import runpy,sys;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('studio.headless_stream',run_name='__main__')"
    data="".join(json.dumps(item,ensure_ascii=False)+"\n" for item in inputs).encode()
    answers=[json.loads(line) for line in run(["-c",boot,str(root),str(root/"examples/bench")],data).splitlines()]
    assert len(inputs)==len(answers) and [a["ok"] for a in answers]==semantic
    assert answers[2]["result"]["step_index"]==4 and answers[2]["result"]["contacts"]
    assert answers[11]["result"]["step_index"]==0
    tests=[]
    def case(kind,item,want,label):
        tests.append(dict(kind=kind,json=json.dumps(item,ensure_ascii=False),want=want,label=label))
    for i,(req,reply,shape) in enumerate(zip(inputs,answers,structural,strict=True)):
        case("request",req,shape,"req-"+str(i))
        case("reply",reply,True,"reply-"+str(i))
    state=answers[2]["result"]
    probe=answers[13]["result"]
    assert probe["blocked"] and probe["contacts"] and probe["differential"]["rank"]==2
    for change in ({"differential":dict(probe["differential"],rank=3)},
                   {"differential":dict(probe["differential"],tangent_mm_per_deg={"elbow":[0,0,0]})},
                   {"contacts":[dict(probe["contacts"][0],point_world_m=[0,0])]},
                   {"joint_unit":"deg"}):
        case("reply",dict(id=None,ok=True,result=dict(probe,**change)),False,"bad-probe-"+next(iter(change)))
    for change in ({"q_rad":{"shoulder":.1}},{"tip_world_m":[0,0]}, {"step_index":-1},
                   {"contacts":[dict(state["contacts"][0],point_world_m=[.1,.2])]}):
        case("reply",dict(id=0,ok=True,result=dict(state,**change)),False,"bad-"+next(iter(change)))
    case("reply",dict(id=0,ok=False,error=dict(code="checkpoint_error",message="已有同名文件")),True,"save-refusal")
    case("reply",dict(id=0,ok=False,error=dict(code="simulation_error",message="引擎停止")),True,"engine-failure")
    matrix=work/"验收矩阵.json"
    matrix.write_text(json.dumps(tests,ensure_ascii=False),"utf8")
    proc=subprocess.run([str(pwsh),"-NoProfile","-NonInteractive","-Command",VALIDATOR],cwd=work,
              env=dict(env,ARM_MATRIX=str(matrix),ARM_CONTRACT_DIR=str(work)),capture_output=True,timeout=60)
    assert not proc.returncode,(proc.stdout,proc.stderr)
    return dict(schema_draft="draft-07",schema_load_no_graphics_or_physics=True,server_rows=len(answers),
                checked_messages=len(tests),validator="PowerShell "+proc.stdout.decode('ascii').strip()+" Test-Json",
                contact_rows=len(state["contacts"]),mathematically_integral_count_accepted=True,
                shape_valid_unknown_axis_rejected_by_session=True,expected_invalid_requests_recover=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=ROOT)
    parser.add_argument("--pwsh",type=Path,default=shutil.which("pwsh"))
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    if not args.pwsh:
        parser.error("本项格式验收需要 PowerShell 7 的 Test-Json，普通仿真不需要")
    with TemporaryDirectory(prefix="本地管道格式 ") as tmp:
        result=check(args.root,Path(tmp),args.pwsh)
    text=json.dumps(result,ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(text+"\n","utf8")
    print(text)
