"""Check reference geometry, active/follower coupling and settled contacts on Arm500 R2."""
import json
from pathlib import Path
import sys

import numpy as np
from PySide6.QtGui import QImage

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.control import Session


def check():
    with Session.load(ROOT / 'examples/Arm500_R2/project.json') as arm:
        pose = np.array(arm.pose()['pos'])
        expected = np.array([.0877346902,.2457456133,.021])
        assert np.linalg.norm(pose-expected) < .0001
        output = dict(tip_at_CAD_pose_m=pose.tolist(), phases={})
        for title, target in [('open',.008),('close',.001),('reopen',.008)]:
            arm.set_target('jaw',target)
            arm.wait(1.)
            state = arm.state()
            joints = state['joints']
            assert not state['error']
            assert abs(joints['jaw']['value']-target)<.001
            assert abs(joints['jaw']['value']-joints['jaw_follower']['value'])<.001
            assert state['contacts'] and all({c['a'], c['b']} == {'table','cube'} for c in state['contacts'])
            assert min(c['distance'] for c in state['contacts'])>-.001
            output['phases'][title] = dict(time=arm.clock, target_m=target, jaw=joints['jaw']['value'],
                                            follower=joints['jaw_follower']['value'], contacts=state['contacts'])
        try:
            arm.set_target('jaw_follower',0)
        except ValueError:
            pass
        else:
            raise AssertionError('The passive jaw received an independent target')
        rgb=arm.engine.render(900,700,240,-30,.85,[.07,.055,.1],False,False,False)
        frame=QImage(rgb.data,rgb.shape[1],rgb.shape[0],rgb.strides[0],QImage.Format.Format_RGB888)
        assert frame.save(str(ROOT / 'evidence/r2-assembled.png'))
        (ROOT/'evidence/r2.json').write_text(json.dumps(output,indent=2)+'\n',encoding='utf8')


if __name__ == '__main__':
    check()
