"""Edit the robot's readable, project-local MJCF definition (SI units)."""
from copy import deepcopy
from hashlib import sha256
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
import xml.etree.ElementTree as ET

from .project import atomic_write, local_file


def read_robot(project):
    return local_file(project.root, project.data['robot']).read_text(encoding='utf-8-sig')


def _source_asset(root, xml_dir, node):
    compiler = root.find('compiler')
    directory = ''
    if compiler is not None:
        directory = compiler.get('meshdir' if node.tag == 'mesh' else 'texturedir',
                                 compiler.get('assetdir', ''))
    return (xml_dir / directory / node.attrib['file']).resolve()


def asset_files(xml_path):
    root = ET.parse(xml_path).getroot()
    compiler = root.find('compiler')
    names = [n.attrib['file'] for n in root.findall('asset/*') if n.get('file')]
    if compiler is not None:
        names.extend(compiler.get(key, '') for key in ('assetdir', 'meshdir', 'texturedir'))
    if any(Path(name).anchor for name in names):
        raise ValueError('保存的机器人描述必须引用相对路径。通过“导入 MJCF”复制绝对路径指向的资源。')
    return [_source_asset(root, xml_path.parent, n) for n in root.findall('asset/*') if n.get('file')]


def validate_definition(xml_path, tip):
    root = ET.parse(xml_path).getroot()
    _check(root)
    if not tip or not any(s.get('name') == tip for s in root.iter('site')):
        raise ValueError(f'末端 site {tip!r} 缺失，请修正 project.json 的 tip 或恢复模型 site。')


def _body(root, name):
    for b in root.iter('body'):
        if b.get('name') == name:
            return b
    raise ValueError(f'没有名为 {name} 的连杆')


def _vec(value, length):
    if len(value) != length or not all(isfinite(float(x)) for x in value):
        raise ValueError(f'需要 {length} 个有限数值')
    return ' '.join(f'{float(x):.12g}' for x in value)


def _check(root):
    if root.tag != 'mujoco':
        raise ValueError('请选择 MJCF <mujoco> 模型')
    compiler = root.find('compiler')
    if compiler is None or compiler.get('angle', 'degree') != 'radian':
        raise ValueError('请先将全部角度换算为弧度，并在 MJCF 中显式设置 <compiler angle="radian"/>。')
    if compiler.get('eulerseq', 'xyz') != 'xyz':
        raise ValueError('首版的欧拉角约定为局部 xyz，请先转换其他旋转顺序')
    sections = set()
    for node in root:
        if node.tag == 'custom' and any(item.tag != 'text' for item in node):
            raise ValueError('当前支持 custom/text 模型元数据')
        if node.tag not in ('compiler','worldbody','actuator','asset','equality','contact','custom'):
            raise ValueError(f'模型导入不支持 <{node.tag}>。请展开 include/default，并将场景设置移入项目。')
        if node.tag in sections:
            raise ValueError(f'请先合并多个 <{node.tag}> 节点，再导入机器人。')
        sections.add(node.tag)
    world = root.find('worldbody')
    if world is None or world.find('body') is None or any(n.tag != 'body' for n in world):
        raise ValueError('worldbody 下仅支持机器人根 body，桌面和灯光由场景管理。')
    for n in root.findall('asset/*'):
        if n.tag not in ('mesh','texture','material'):
            raise ValueError(f'不支持的 asset/{n.tag}')
        if n.tag == 'texture' and any(k.startswith('file') and k != 'file' for k in n.attrib):
            raise ValueError('请将多面纹理转换为单文件纹理')
    names = set()
    joints = {}
    for body in world.iter('body'):
        name = body.get('name')
        if not name or name in names:
            raise ValueError('每个连杆必须有唯一的 name')
        names.add(name)
        for node in body:
            if node.tag not in ('geom','joint','inertial','body','site'):
                raise ValueError(f'{name} 下不支持 <{node.tag}>')
        for j in body.findall('joint'):
            name = j.get('name')
            if not name or name in joints or j.get('type','hinge') not in ('hinge','slide'):
                raise ValueError('关节必须是有唯一名称的 hinge 或 slide')
            if j.get('limited') == 'false' or 'range' not in j.attrib:
                raise ValueError(f'请为关节 {name} 设置有限 range')
            lo,hi = _floats(j.attrib['range'])
            if not (isfinite(lo) and isfinite(hi) and lo <= float(j.get('ref','0')) <= hi) or lo >= hi:
                raise ValueError(f'关节 {name} 的初始值 ref 必须在有效范围内')
            joints[name] = j
    driven = set()
    for actuator in root.findall('actuator/*'):
        name = actuator.get('joint')
        label = actuator.get('name') or name or '未命名'
        reason = {'motor':'直接控制力或力矩','velocity':'控制目标速度',
                  'intvelocity':'积分速度输入','muscle':'肌肉激活动力学'}.get(actuator.tag)
        if reason:
            raise ValueError(f'<{actuator.tag}> 执行器 {label}：{reason}。请使用直接关节 <position kp="正数"/> 或等价 general 位置伺服。')
        if name not in joints or name in driven:
            raise ValueError(f'<{actuator.tag}> 执行器 {label} 需要独立的有效 joint；{name!r} 重复或不存在。')
        driven.add(name)
    followers = set()
    for e in root.findall('equality/*'):
        if e.tag != 'joint' or e.get('joint1') not in joints or e.get('joint2') not in joints:
            raise ValueError('联动须使用 joint1 从动、joint2 独立驱动的 equality/joint')
        if e.get('active')=='false':
            continue
        if e.get('joint2') not in driven or e.attrib['joint1'] in followers:
            raise ValueError('每个活动联动需要一个独立驱动的主关节和一个唯一从动关节')
        followers.add(e.attrib['joint1'])
    if followers & driven:
        raise ValueError('从动关节不能另设独立执行器')


def _store(project, root, tip):
    ET.indent(root)
    store_xml(project, ET.tostring(root, encoding='utf-8', xml_declaration=True), tip)


def store_xml(project, content, tip):
    """编译完整 XML 字节，再发布内容寻址修订。保留编辑器提交的注释与元数据。"""
    root = ET.fromstring(content)
    _check(root)
    site_names = {s.get('name') for s in root.iter('site')}
    if not tip or tip not in site_names:
        raise ValueError(f'缺少末端 site：{tip}。请保留 site 或通过设置末端修改。')
    directory = local_file(project.root, project.data['robot']).parent
    directory.mkdir(exist_ok=True)
    # Compile before switching references, including renamed mesh files and inertial checks.
    from .simulation import validate_robot_xml
    with NamedTemporaryFile(dir=directory, suffix='.xml', delete=False) as f:
        tmp = Path(f.name)
        f.write(content)
    try:
        for asset in asset_files(tmp):
            if not asset.is_relative_to(project.root):
                raise ValueError(f'资源必须在项目内：{asset}')
            local_file(project.root, asset.relative_to(project.root))
        validate_robot_xml(tmp)
    finally:
        tmp.unlink(missing_ok=True)
    filename = directory / ('robot-' + sha256(content).hexdigest()[:16] + '.xml')
    atomic_write(filename, content)
    project.data.update(robot=filename.relative_to(project.root).as_posix(), tip=tip)


def apply_robot(project, xml_text):
    _store(project, ET.fromstring(xml_text), project.data['tip'])


def _install_asset(directory, source):
    if not source.is_file():
        raise FileNotFoundError(f'缺少 {source.name}，请补回 {source} 或修正 MJCF 路径')
    raw = source.read_bytes()
    rel = Path('meshes') / (sha256(raw).hexdigest()[:12] + '-' + source.name)
    target = directory / rel
    if not target.exists():
        atomic_write(target, raw)
    return rel.as_posix()


def load_description(path, urdf_options=None):
    root = ET.parse(path).getroot()
    notes = []
    if root.tag == 'robot':
        from .urdf import convert
        root, notes = convert(root, path, urdf_options)
    _check(root)
    return root, notes


def import_robot(project, path, urdf_options=None, *, prepared=None):
    path = Path(path).resolve()
    root = deepcopy(prepared) if prepared is not None else load_description(path, urdf_options)[0]
    sites = [s.get('name') for s in root.iter('site') if s.get('name')]
    tip = 'tip' if 'tip' in sites else next(iter(sites), 'tip')
    if not sites:
        ET.SubElement(list(root.iter('body'))[-1], 'site', name=tip, size='.003')
    _check(root)
    from .simulation import validate_robot_xml
    directory = local_file(project.root,project.data['robot']).parent
    with TemporaryDirectory() as temp:
        stage = Path(temp)
        for node in root.findall('asset/*'):
            if node.get('file'):
                src = _source_asset(root, path.parent, node)
                if 'name' not in node.attrib:
                    node.set('name', src.stem)
                node.set('file', _install_asset(stage,src))
        compiler = root.find('compiler')
        for attr in ('assetdir','meshdir','texturedir','strippath'):
            compiler.attrib.pop(attr, None)
        candidate = stage/'model.xml'
        ET.ElementTree(root).write(candidate,encoding='utf-8')
        validate_robot_xml(candidate)
        for asset in asset_files(candidate):
            target = directory/asset.relative_to(stage)
            if not target.is_file():
                atomic_write(target,asset.read_bytes())
        _store(project, root, tip)
    return tip


def _floats(values):
    return [float(x) for x in values.split()]


def describe(project):
    root = ET.fromstring(read_robot(project))
    parents = {b: p.get('name') for p in root.iter() for b in p.findall('body')}
    bodies, joints = [], []
    for b in root.iter('body'):
        bodies.append(dict(name=b.get('name'), parent=parents[b], pos=_floats(b.get('pos','0 0 0'))))
        for j in b.findall('joint'):
            joints.append(dict(name=j.get('name'), kind=j.get('type','hinge'), link=b.get('name'),
                               pos=_floats(j.get('pos','0 0 0')), axis=_floats(j.get('axis','0 0 1')),
                               range=_floats(j.get('range')), ref=float(j.get('ref','0'))))
    return dict(links=[b['name'] for b in bodies], bodies=bodies, joints=joints, tip=project.data['tip'])


def _identifier(root, tag, stem):
    existing = {n.get('name') for n in root.iter(tag)}
    name = stem
    idx = 2
    while name in existing:
        name = f'{stem}_{idx}'
        idx += 1
    return name


def import_mesh(project, path, link, unit='mm', pos=(0,0,0), euler=(0,0,0)):
    path = Path(path).resolve()
    if path.suffix.lower() not in ('.stl','.obj') or unit not in ('m','mm','cm'):
        raise ValueError('请选择 STL/OBJ 和源长度单位 mm、cm 或 m')
    root = ET.fromstring(read_robot(project))
    b = _body(root, link)
    # Keep the starter collision box visible until the first appearance mesh replaces it.
    for geom in b.findall('geom'):
        if geom.get('name') == link + '_proxy':
            geom.set('group', '3')
    assets = root.find('asset')
    if assets is None:
        assets = ET.SubElement(root, 'asset')
    meshname = _identifier(root, 'mesh', path.stem)
    scale = {'m':1., 'mm':.001, 'cm':.01}[unit]
    directory = local_file(project.root,project.data['robot']).parent
    ET.SubElement(assets, 'mesh', name=meshname, file=_install_asset(directory,path), scale=_vec([scale]*3,3))
    ET.SubElement(b,'geom',name=_identifier(root, 'geom', meshname+'_visual'), type='mesh',
                  mesh=meshname, pos=_vec(pos,3), euler=_vec(euler,3), group='2',
                  contype='0', conaffinity='0', mass='0', rgba='.28 .62 .67 1')
    _store(project, root, project.data['tip'])


def add_link(project, name, parent, kind='fixed', pos=(0,0,0), axis=(0,0,1),
             limits=(-1.57,1.57), ref=0):
    root = ET.fromstring(read_robot(project))
    if not name.strip() or name in describe(project)['links'] or kind not in ('fixed','hinge','slide'):
        raise ValueError('连杆须有唯一名称，关节类型为 fixed/hinge/slide')
    p = _body(root,parent) if parent else root.find('worldbody')
    b = ET.SubElement(p, 'body', name=name, pos=_vec(pos,3))
    ET.SubElement(b, 'inertial', pos='.02 0 0', mass='.05', diaginertia='.000005 .00001 .00001')
    ET.SubElement(b, 'geom', name=_identifier(root,'geom',name+'_proxy'), type='box',
                  size='.02 .008 .008', pos='.02 0 0', group='0', rgba='.30 .62 .64 1')
    if kind != 'fixed':
        jointname = _identifier(root, 'joint', name+'_joint')
        ET.SubElement(b, 'joint', name=jointname, type=kind, axis=_vec(axis,3), range=_vec(limits,2),
                      ref=str(float(ref)), damping='.15' if kind=='hinge' else '2', armature='.0001')
        a = root.find('actuator')
        if a is None:
            a = ET.SubElement(root,'actuator')
        ET.SubElement(a,'position',name=jointname+'_drive',joint=jointname,
                      kp='12' if kind=='hinge' else '600',ctrlrange=_vec(limits,2),
                      forcerange='-2 2' if kind=='hinge' else '-12 12')
    _store(project, root, project.data['tip'])


def set_joint(project,name,pos,axis,limits,ref):
    root = ET.fromstring(read_robot(project))
    joint = next((j for j in root.findall('.//body/joint') if j.get('name') == name), None)
    if joint is None:
        raise ValueError(f'未知关节：{name}')
    previous_limits = _floats(joint.get('range'))
    joint.attrib.update(pos=_vec(pos,3), axis=_vec(axis,3), range=_vec(limits,2), ref=str(float(ref)))
    # A narrower servo ctrlrange is intentional. Keep a matched range in sync with joint limits.
    for drive in root.findall('actuator/*'):
        if drive.get('joint')==name and drive.get('ctrlrange') and _floats(drive.get('ctrlrange'))==previous_limits:
            drive.set('ctrlrange',_vec(limits,2))
    _store(project, root, project.data['tip'])


def set_tip(project,link,pos):
    root = ET.fromstring(read_robot(project))
    tip = project.data['tip']
    for b in root.iter('body'):
        for s in b.findall('site'):
            if s.get('name') == tip:
                b.remove(s)
    ET.SubElement(_body(root,link), 'site', name=tip, pos=_vec(pos,3), size='.003')
    _store(project, root, tip)


def update_link(project,name,parent,pos):
    root = ET.fromstring(read_robot(project))
    body = _body(root,name)
    target = _body(root,parent) if parent else root.find('worldbody')
    if target in body.iter():
        raise ValueError('不能把连杆挂到自身或后代上')
    previous = next(b for b in root.iter() if body in list(b))
    previous.remove(body)
    target.append(body)
    body.set('pos', _vec(pos,3))
    _store(project, root, project.data['tip'])

