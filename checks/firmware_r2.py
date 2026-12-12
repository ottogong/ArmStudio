"""Compile the R2 encoder firmware through the workbench and verify UF2 block framing."""
import hashlib
import json
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication

from firmware import wait

APP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
from studio.project import Project
from studio.ui import MainWindow


def main():
    app=QApplication.instance() or QApplication([])
    with TemporaryDirectory(prefix='armstudio-r2-fw-') as tmp:
        project=Project.open(APP/'examples/Arm500_R2').save_as(Path(tmp)/'R2项目')
        main_window=MainWindow(project)
        main_window.show()
        action=main_window.findChild(QAction,'action_arduino')
        assert action is not None
        action.trigger()
        window=main_window.workbenches['arduino']
        wait(app,lambda:window.tool_ready,45)
        window.install_tools('rp2040')
        wait(app,lambda:window.active is None,1200)
        assert window.status.text()=='工具链已就绪',window.output.toPlainText()
        wait(app,lambda:window.tool_ready,45)
        assert window.boards.currentText()=='rp2040:rp2040:waveshare_rp2040_zero'
        window.actions['verify'].click()
        wait(app,lambda:window.active is None,360)
        text=window.output.toPlainText()
        (APP/'evidence/firmware-r2-build.log').write_text(text,encoding='utf8')
        assert window.status.text()=='编译成功',text
        fw=next(window.output_folder.glob('*.uf2'))
        data=fw.read_bytes()
        assert len(data)>512 and len(data)%512==0
        for offset in range(0,len(data),512):
            magic1,magic2,flags,address,size,block,count,family=struct.unpack_from('<8I',data,offset)
            assert (magic1,magic2)==(0x0A324655,0x9E5D5157)
            assert struct.unpack_from('<I',data,offset+508)[0]==0x0AB16F30
            assert block==offset//512 and count==len(data)//512 and size<=476
            assert flags & 0x2000 and family==0xe48bff56  # RP2040 UF2 family ID
        (APP/'evidence/firmware-R2EncoderFeedback.uf2').write_bytes(data)
        window.grab().save(str(APP/'evidence/firmware-r2.png'))
        result={'fqbn':window.boards.currentText(),'cli_and_cores':window.tools.text(),'uf2_bytes':len(data),
                'uf2_blocks':len(data)//512,'family_id':hex(family),'sha256':hashlib.sha256(data).hexdigest(),
                'uploaded':False,'physical_sensor_tested':False}
        (APP/'evidence/firmware-r2.json').write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n',encoding='utf8')
        print(result)
        window.close()
        main_window.close()


if __name__=='__main__':
    main()

