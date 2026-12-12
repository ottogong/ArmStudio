"""Rebuild this workspace's Arm500 R2 example from its matching STEP display cache.

From ArmStudio: .venv/Scripts/python checks/build_r2.py
The release includes the finished meshes and needs no CAD software at runtime.
"""
from collections import defaultdict
from hashlib import sha256
import json
import math
from pathlib import Path
import shutil
import sys
import xml.etree.ElementTree as ET

import numpy as np

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from studio.project import Project
from studio.robot import _vec

SOURCE = APP.parent / 'Arm500_R2'
DEST = APP / 'examples/Arm500_R2'
RDIR = DEST / 'robot'
MESH = RDIR / 'meshes'
Q1, Q2 = np.deg2rad([30., 95.])


def direction(angle):
    return np.array([np.cos(angle), np.sin(angle), 0.0])


def rotation(angle):
    c, s, _ = direction(angle)
    return np.array([[c,-s,0],[s,c,0],[0,0,1]])


j1 = np.array([0., -150., 0.])
j2 = j1 + 300 * direction(Q1)
j3 = j2 + 300 * direction(Q1+Q2)
# World-space presentation frames in the source STEP (mm).
frames = {
    'base': (j1, 0.), 'upper': (j1+[0,0,152],Q1),
    'forearm': (j2+[0,0,151],Q1+Q2), 'wrist': (j3+[0,0,105], 0.),
    'right': (j3+[34.5,0,21],0.), 'left': (j3+[-34.5,0,21],0.)
}
palette = dict(frame='.22 .54 .55 1', steel='.64 .71 .72 1', drive='.26 .32 .36 1',
               gear='.83 .55 .25 1', finger='.88 .60 .24 1', pcb='.22 .54 .38 1')


def assign(n):
    if n.startswith('B_'): return 'base'
    if n.startswith('L1_'): return 'upper'
    if n.startswith('L2_'): return 'forearm'
    if n.startswith(('J1_', 'J2_')):
        rotating = any(x in n for x in ('A02_output','A04_mag_cap','diametric','flange_M3','cap_CSK'))
        if n.startswith('J1_'): return 'upper' if rotating else 'base'
        return 'forearm' if rotating else 'upper'
    if n.startswith(('T01','T02','T03','E28_28BYJ','F_motor','F_M3x16','B608')):
        return 'forearm'
    if n.startswith('T07_blade_'): return 'right' if n.endswith('_R') else 'left'
    return 'wrist'


def material(n):
    if 'T07' in n: return 'finger'
    if 'PCB' in n or 'chip' in n: return 'pcb'
    if any(x in n for x in ('output56','pinion16','T08_')): return 'gear'
    if any(x in n for x in ('17HS','SG90','28BYJ','C470','original_horn')): return 'drive'
    if n.startswith('T0') or '_A' in n: return 'frame'
    return 'steel'


def write_stl(tri, path):
    dt = np.dtype([('normal','3<f4'),('tri','(3,3)<f4'),('attr','<u2')])
    arr = np.zeros(len(tri),dtype=dt)
    normals = np.cross(tri[:,1]-tri[:,0], tri[:,2]-tri[:,0])
    normals /= np.maximum(1e-12,np.linalg.norm(normals,axis=1))[:,None]
    arr['normal'], arr['tri'] = normals, tri
    path.write_bytes(bytes(80)+len(arr).to_bytes(4,'little')+arr.tobytes())


def r2_sensors(robot):
    """保留全部常规位置/速度采样，同时加入输出轴单圈编码器。"""
    configs = [dict(name=f"{joint}_{kind}", joint=joint, kind=kind)
               for joint in (j.attrib["name"] for j in robot.findall(".//body/joint"))
               for kind in ("position", "velocity")]
    for joint in ("J1", "J2"):
        configs.append(dict(name=f"{joint}_MT6701", joint=joint, kind="position", bits=14,
                            direction=1, bias=0., rate_hz=100))
    return configs


def main():
    digest = sha256((SOURCE/'cad/Arm500_assembly.step').read_bytes()).hexdigest()
    cache = SOURCE / ('_work/display_'+digest[:12]+'.npz')
    mesh_names = defaultdict(list)
    MESH.mkdir(exist_ok=True, parents=True)
    with np.load(cache) as triangles:
        for name in triangles:
            if name in ('fixture_cube','B_A00_5mm_riser','E90_wrist_ribbon_1000mm'):
                continue
            body = assign(name)
            origin, angle = frames[body]
            mesh_names[body, material(name)].append((triangles[name]-origin) @ rotation(angle))
    root = ET.Element('mujoco',model='Arm500_R2')
    ET.SubElement(root,'compiler',angle='radian')
    assets = ET.SubElement(root,'asset')
    world = ET.SubElement(root,'worldbody')
    actuator = ET.SubElement(root,'actuator')
    bodies = {}
    def make_body(name, parent=None):
        origin, angle = frames[name]
        b = ET.SubElement(world if parent is None else bodies[parent], 'body', name=name)
        if parent:
            parent_origin, parent_angle = frames[parent]
            b.set('pos', _vec(((origin-parent_origin) @ rotation(parent_angle))*.001, 3))
            b.set('euler', _vec([0,0,angle-parent_angle],3))
        bodies[name] = b
        return b
    def joint(b, name, kind, axis, limits, ref, kp, force, damp):
        ET.SubElement(b,'joint',name=name,type=kind,axis=axis,range=_vec(limits,2),ref=f'{ref:.12g}',
                      damping=str(damp), armature='.001' if kind=='hinge' else '.004')
        if kp:
            ET.SubElement(actuator,'position',name=name+'_drive',joint=name,kp=str(kp),
                          ctrlrange=_vec(limits,2),forcerange=_vec([-force,force],2))
    def box(b,name,pos,size):
        ET.SubElement(b,'geom',name=name,type='box',pos=_vec(pos,3),size=_vec(np.array(size)*.5,3),
                      group='3',rgba='.22 .66 .78 .5')
    def inertia(b,mass,pos,diag):
        ET.SubElement(b, 'inertial',pos=_vec(pos,3),mass=str(mass),diaginertia=_vec(diag,3))
    base = make_body('base')
    box(base,'base_plate',[0,-.0135,.0065],[.100,.115,.013])
    box(base,'base_tower',[0,-.014,.076],[.048,.07,.126])
    upper = make_body('upper','base')
    joint(upper,'J1','hinge','0 0 1',np.deg2rad([-52,118]),Q1,45,4,1.9)
    inertia(upper,.8,[.17,0,.020],[.0008,.009,.009])
    box(upper,'upper_beam',[.15,0,.034],[.300,.036,.03])
    fore = make_body('forearm','upper')
    joint(fore,'J2','hinge','0 0 1',np.deg2rad([19,160]),Q2,28,3,.9)
    inertia(fore,.43,[.15,0,-.029],[.0005,.004,.004])
    box(fore,'fore_beam',[.15,0,-.031],[.300,.032,.025])
    wrist = make_body('wrist','forearm')
    joint(wrist,'J3','hinge','0 0 1',np.deg2rad([-270,270]),-(Q1+Q2),6,.65,.12)
    inertia(wrist,.13,[0,0,-.025],[.00010,.00010,.00011])
    box(wrist,'tool_bridge',[0,0,-.037],[.081,.034,.016])
    ET.SubElement(wrist,'site',name='tip',pos='0 0 -.084',size='.003')
    for name,axis,jname in [('right','1 0 0','jaw'),('left','-1 0 0','jaw_follower')]:
        finger = make_body(name,'wrist')
        joint(finger,jname,'slide',axis,[0,.008],.008,1600 if name=='right' else None,12,3)
        inertia(finger,.013,[0,0,.018],[.000004,.000004,.000001])
        box(finger,name+'_pad',[0,0,0],[.007,.020,.016])
        box(finger,name+'_stem',[0,0,.023],[.00604,.02,.030])
    eq=ET.SubElement(root,'equality')
    ET.SubElement(eq,'joint',name='parallel_jaws',joint1='jaw_follower',joint2='jaw',
                  polycoef='0 1 0 0 0', solref='.004 1')
    def visual(b,name,file,rgba,euler=None):
        ET.SubElement(assets,'mesh',name=name,file='meshes/'+file,scale='.001 .001 .001')
        g=ET.SubElement(b,'geom',name=name+'_visual',type='mesh',mesh=name,group='2',
                        mass='0',contype='0',conaffinity='0',rgba=rgba)
        if euler: g.set('euler', euler)
    # print_manifest.csv identifies A00 as unrotated; build_assembly places it at +90°.
    real_stl = 'A00_5mm_riser.stl'
    shutil.copy2(SOURCE/'cad/print'/real_stl, MESH/real_stl)
    visual(base,'riser',real_stl,palette['frame'],'0 0 1.57079632679')
    for (body,color), blocks in sorted(mesh_names.items()):
        name=body+'_'+color
        file=name+'.stl'
        write_stl(np.concatenate(blocks), MESH/file)
        visual(bodies[body],name,file,palette[color])
    ET.indent(root)
    ET.ElementTree(root).write(RDIR/'robot.xml', encoding='utf-8',xml_declaration=True)
    template=json.loads((APP/'examples/bench/project.json').read_text(encoding='utf8'))
    template.update(name='Arm500 R2 · 装配几何',scripts=['scripts/01_parallel_jaws.py','scripts/02_push.py','scripts/03_camera_guided_push.py',
                                                       'scripts/04_grip_transfer.py','scripts/05_vision_grip_transfer.py',
                                                       'scripts/06_observe_motion.py','scripts/07_board_feedback.py'],
                    physics_source='R2 CAD 提供外观及轴距。碰撞、惯量、摩擦和位置伺服为未经实物标定的代理。')
    template['sensors'] = r2_sensors(root)
    template['base']['pos']=[0,-.15,0]
    table,cube,zone=template['scene']
    table.update(pos=[0,.1175,-.010],size=[.770,.685,.020])
    cube['pos']=[.07,.135,.025]
    zone.update(pos=[0,.15,.00025],size=[.420,.320,.0005],rgba=[.15,.7,.55,.15])
    Project(DEST,template).save()
    print(f'R2: {len(mesh_names)+1} appearance meshes, STEP {digest}')


if __name__=='__main__':
    main()
