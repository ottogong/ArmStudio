"""Exercise the real desktop firmware editor and Arduino CLI. Uses disposable project copies."""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import hashlib
import json
import base64
import shutil
import sys

from PySide6.QtWidgets import QApplication

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
from studio.project import Project
from studio.firmware_ui import ArduinoWindow


def wait(app, predicate, timeout):
    end=monotonic()+timeout
    while not predicate():
        app.processEvents()
        if monotonic()>end:
            raise TimeoutError('Timed out while waiting for firmware tool')
        sleep(.01)
    app.processEvents()


def main():
    app=QApplication.instance() or QApplication([])
    with TemporaryDirectory(prefix='ArmStudio-firmware-check-') as tmp:
        root=Path(tmp)
        project=Project.open(APP/'examples/bench').save_as(root/'测试项目')
        win=ArduinoWindow(project)
        win.show()
        wait(app,lambda:win.tool_ready,35)
        report=dict(tools=win.tools.text(),boards=win.boards.count(),cli_exe_sha256=hashlib.sha256(win.cli.read_bytes()).hexdigest())
        win.actions['verify'].click()
        wait(app,lambda:win.active is None,180)
        assert win.status.text()=='编译成功',win.output.toPlainText()
        report['uno_outputs']={f.name:{'bytes':f.stat().st_size,'sha256':hashlib.sha256(f.read_bytes()).hexdigest()}
                               for f in win.output_folder.iterdir() if f.suffix in ('.hex','.elf')}
        assert any(n.endswith('.hex') for n in report['uno_outputs'])
        shutil.copy2(win.output_folder/'ArmHeartbeat.ino.hex',APP/'evidence/firmware-ArmHeartbeat.hex')
        win.grab().save(str(APP/'evidence/firmware-success.png'))
        (APP/'evidence/firmware-uno.log').write_text(win.output.toPlainText(),encoding='utf8')

        broken=win.book.create('SyntaxCheck')
        win.load_sketch(broken)
        win.editor.selectAll()
        win.editor.insertPlainText('void setup() {\n  missingSymbol();\n}\nvoid loop() {}\n')
        win.actions['verify'].click()
        wait(app,lambda:win.active is None,120)
        assert '编译失败' in win.status.text(),win.output.toPlainText()
        assert win.editor.textCursor().blockNumber()==1,win.output.toPlainText()
        assert win.output_folder is None
        report['bad_sketch_line']=win.editor.textCursor().blockNumber()+1
        win.grab().save(str(APP/'evidence/firmware-error.png'))
        (APP/'evidence/firmware-error.log').write_text(win.output.toPlainText(),encoding='utf8')
        # Open a multi-file external sketch, edit a header, and cancel a real compile.
        source=root/'External'
        source.mkdir()
        (source/'External.ino').write_text('#include "config.h"\nvoid setup() {}\nvoid loop() {delay(TICK);}\n',encoding='utf8')
        (source/'config.h').write_text('#define TICK 500\n',encoding='utf8')
        win.load_sketch(win.book.open_or_import(source/'External.ino'))
        win._choose_source(1)
        win.editor.selectAll()
        win.editor.insertPlainText('#define TICK 1000\n')
        win.save()
        assert '500' in (source/'config.h').read_text()
        assert '1000' in (win.primary.parent/'config.h').read_text()
        win.actions['verify'].click()
        wait(app,lambda:win.active is not None and int(win.active.processId())>0,20)
        start=monotonic()
        wait(app,lambda:monotonic()-start>.35,8)
        win.actions['cancel'].click()
        wait(app,lambda:win.active is None,15)
        assert win.status.text()=='已取消编译'
        report['cancelled']=True
        win.close()
        moved=project.save_as(root/'moved')
        reopen=ArduinoWindow(moved)
        reopen.show()
        wait(app,lambda:reopen.tool_ready,35)
        assert reopen.primary.name=='External.ino'
        assert (reopen.primary.parent/'config.h').read_text()=='#define TICK 1000\n'
        reopen.actions['verify'].click()
        wait(app,lambda:reopen.active is None,120)
        assert reopen.output_folder and list(reopen.output_folder.glob('*.hex')),reopen.output.toPlainText()
        report['reopened_relative_sketch']=reopen.primary.relative_to(moved.root).as_posix()
        # Only the explicit software loopback is opened. Real enumerated devices are never selected.
        mon=reopen.show_monitor()
        assert mon.reader is None and not mon.connect_btn.isEnabled()
        mon.port.setCurrentIndex(mon.port.findData('loop://'))
        mon.baud.setCurrentIndex(mon.baud.findData(115200))
        mon.connect_btn.click()
        wait(app,lambda:mon.opened,8)
        sample='ARM feedback 角度=12.5'
        mon.send_text.setText(sample)
        mon.send_btn.click()
        wait(app,lambda:mon.view.toPlainText().count(sample)==2,8)
        mon.connect_btn.click()
        wait(app,lambda:mon.reader is None,8)
        mon.save_btn.click()
        content=mon.last_log.read_text(encoding='utf8')
        events=[json.loads(line) for line in content.splitlines()]
        assert events[0]['source']=='software_loopback' and events[-1]['event']=='closed'
        raw=b''.join(base64.b64decode(row['base64']) for row in events if row['event']=='rx')
        assert raw==(sample+'\n').encode('utf8')
        report['software_loopback']={'baud':115200,'received':raw.decode('utf8'),'bytes':len(raw)}
        (APP/'evidence/firmware-serial.jsonl').write_text(content,encoding='utf8')
        mon.grab().save(str(APP/'evidence/firmware-serial.png'))
        mon.close()
        reopen.close()
        (APP/'evidence/firmware.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
        print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()

