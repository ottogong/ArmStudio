"""Editable scene defaults. All values use metres, radians and kilograms."""
from math import isfinite


def make_object(name, kind):
    styles = {
        'table': ([.04, .03, -.01], [.42, .32, .02], [.31, .36, .40, 1]),
        'block': ([.17, .043, .025], [.05, .05, .05], [.94, .39, .16, 1]),
        'target': ([.15, .105, .0004], [.07, .06, .0008], [.24, .76, .57, .40]),
        'obstacle': ([-.10, .08, .03], [.035, .07, .06], [.50, .54, .62, 1]),
    }
    pos, size, rgba = styles[kind]
    return dict(name=name, kind=kind, pos=pos, size=size, euler=[0., 0., 0.],
                mass=.07, friction=.55, rgba=rgba)


def default_scene():
    return [make_object('table', 'table'), make_object('cube', 'block'),
            make_object('goal', 'target')]


def vector(value, length):
    return (isinstance(value, (list, tuple)) and len(value) == length and
            all(isinstance(x, (int, float)) and isfinite(x) for x in value))


def validate_scene(objects):
    names = set()
    for obj in objects:
        name = obj['name']
        if not isinstance(name, str) or not name.strip() or name in names:
            raise ValueError(f'场景名称必须非空且唯一：{name}')
        names.add(name)
        if obj['kind'] not in ('table', 'block', 'target', 'obstacle'):
            raise ValueError(f'{name} 的对象类型未知')
        for key, n in [('pos', 3), ('euler', 3), ('size', 3), ('rgba', 4)]:
            if not vector(obj[key], n):
                raise ValueError(f'{name}.{key} 需要 {n} 个有限数值')
        if min(obj['size']) <= 0 or min(obj['rgba']) < 0 or max(obj['rgba']) > 1:
            raise ValueError(f'{name} 的尺寸须为正，颜色范围为 0–1')
        if not vector([obj['friction'], obj['mass']], 2) or obj['friction'] < 0 or obj['mass'] <= 0:
            raise ValueError(f'{name} 需要正质量和非负摩擦系数')

