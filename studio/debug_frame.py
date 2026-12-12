"""Bounded previews of image data already present in a paused Python frame."""
from itertools import islice

import numpy as np


MAX_WIDTH = 320
MAX_HEIGHT = 240
MAX_LOCALS = 64
MAX_FRAME_FIELDS = 32


def _pixels(value, *, depth=False):
    # Exact type avoids custom indexing, __array__ and ndarray subclass hooks.
    if type(value) is not np.ndarray or not value.size:
        return None
    if depth:
        if value.ndim == 2 and value.dtype.kind == 'f' and value.dtype.itemsize == 4:
            return 'depth'
        return None
    if value.dtype != np.uint8:
        return None
    if value.ndim == 2:
        return 'gray'
    if value.ndim == 3 and value.shape[2] == 3:
        return 'bgr'
    return None


def _indices(length, count):
    # Use Python integer arithmetic even for a huge zero-stride/broadcast view.
    return np.fromiter(((2*i + 1)*length // (2*count) for i in range(count)), np.intp, count)


def _encode(source, array, kind):
    height, width = array.shape[:2]
    if width <= MAX_WIDTH and height <= MAX_HEIGHT:
        w, h = width, height
        sample = array
    else:
        w = max(1, min(MAX_WIDTH, width * MAX_HEIGHT // height))
        h = max(1, min(MAX_HEIGHT, height * MAX_WIDTH // width))
        rows = _indices(height, h)
        cols = _indices(width, w)
        sample = array[rows[:, None], cols]
    result = dict(source=source, original_width=width, original_height=height,
                  width=w, height=h, kind=kind, format='Grayscale8')
    if kind == 'bgr':
        sample = sample[:, :, ::-1]
        result['format'] = 'RGB888'
    elif kind == 'depth':
        valid = np.isfinite(sample) & (sample > 0)
        pixels = np.zeros((h, w), dtype=np.uint8)
        result['range_m'] = None
        if np.any(valid):
            values = sample[valid].astype(np.float64)
            near, far = float(values.min()), float(values.max())
            result['range_m'] = [near, far]
            # 0 means invalid; nearby geometry is bright and distant geometry is dim.
            pixels[valid] = 255 if far == near else np.rint(48 + 207*(far-values)/(far-near))
        sample = pixels
    result['data'] = sample.tobytes(order='C')
    return result


def encode_frame_preview(locals_dict):
    """Return one preview of a recently bound local; the caller owns the returned bytes.

    NumPy image locals take precedence over camera-frame dictionaries. A float32
    array has metric depth semantics only in a frame's explicit depth field.
    A local alias called depth/depth_m can inherit those semantics by identity.
    No frame is captured and no conversion is requested from user objects.
    """
    if type(locals_dict) is not dict:
        return None
    entries = [(key[:96], value) for key, value in islice(reversed(locals_dict.items()), MAX_LOCALS)
               if type(key) is str and not key.startswith('__')]
    fallback = None
    depth_ids = set()
    for name, obj in entries:
        if type(obj) is not dict:
            continue
        # Iterate items instead of looking up strings in a dict with unknown key types.
        fields = {k: v for k, v in islice(obj.items(), MAX_FRAME_FIELDS)
                  if type(k) is str and k in ('bgr', 'depth')}
        depth = fields.get('depth')
        if _pixels(depth, depth=True):
            depth_ids.add(id(depth))
        if fallback is None:
            color = fields.get('bgr')
            if _pixels(color) == 'bgr':
                fallback = (f"{name}['bgr']", color, 'bgr')
            elif id(depth) in depth_ids:
                fallback = (f"{name}['depth']", depth, 'depth')
    for name, obj in entries:
        kind = _pixels(obj)
        if kind:
            return _encode(name, obj, kind)
        if name in ('depth', 'depth_m') and id(obj) in depth_ids:
            return _encode(name, obj, 'depth')
    return _encode(*fallback) if fallback is not None else None
