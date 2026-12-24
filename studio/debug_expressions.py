"""Bounded, read-only debugger expressions. No dispatch to functions on script values."""
import ast
from functools import lru_cache
from itertools import islice
import math
import operator
import types

MAX_LENGTH = 192
MAX_WATCHES = 12
MAX_ITEMS = 512
_MAX_BITS = 256
_MAX_STRING = 512
_MISSING = object()
_FRAME_LOCALS = getattr(types, "FrameLocalsProxyType", None)

_ERRORS = {
    "length": ("请输入 1 至 192 个字符的单行表达式", "Enter a single line of 1–192 characters"),
    "syntax": ("表达式语法错误", "Invalid expression syntax"),
    "complexity": ("表达式太复杂，请拆成几条", "Split this expression into smaller ones"),
    "unsafe": ("仅支持名称、基本常量、下标、算术、比较和布尔运算", "Use names, literals, indexing, arithmetic, comparisons and boolean operators only"),
    "scalar": ("需要基本标量，不能对对象或容器运算", "Operations require a primitive scalar"),
    "number": ("需要整数或浮点数", "Expected integers or floats"),
    "range": ("数值或字符串超出监视范围", "Number or string exceeds the watch limit"),
    "name": ("当前帧找不到该名称", "Name not found in this frame"),
    "key": ("字典中找不到该键", "Key not found in dictionary"),
    "index": ("下标越界或类型不支持", "Invalid index or index out of range"),
    "scope": ("仅检查前 512 项", "Only the first 512 entries are inspected"),
    "compare": ("无法比较这两种值", "These values cannot be compared"),
    "zero": ("除数不能为零", "Division by zero"),
    "changed": ("读取时变量发生变化或不可访问", "Value changed or could not be inspected"),
    "count": ("最多同时监视 12 条表达式", "Watch up to 12 expressions at once"),
}


def explain(code, language="zh"):
    return _ERRORS.get(code, _ERRORS["changed"])[language == "en"]


class ExpressionError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(explain(code))


_NUMERIC = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
            ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod}
_COMPARISON = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
               ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}
_SUPPORTED = {ast.Name, ast.Constant, ast.Load, ast.Subscript, ast.UnaryOp, ast.Not,
              ast.USub, ast.UAdd, ast.BinOp, ast.BoolOp, ast.And, ast.Or, ast.Compare,
              *_NUMERIC, *_COMPARISON}


def _scalar(value):
    t = type(value)
    if t is int:
        if value.bit_length() > _MAX_BITS:
            raise ExpressionError("range")
    elif t is float:
        if not math.isfinite(value):
            raise ExpressionError("range")
    elif t is str:
        if len(value) > _MAX_STRING:
            raise ExpressionError("range")
    elif value is not None and t is not bool:
        raise ExpressionError("scalar")
    return value


def _number(value):
    if type(value) is not int and type(value) is not float:
        raise ExpressionError("number")
    return _scalar(value)


@lru_cache(maxsize=256)
def _parse(source):
    try:
        node = ast.parse(source, mode="eval").body
    except (SyntaxError, ValueError, RecursionError, OverflowError):
        raise ExpressionError("syntax") from None
    work = [(node, 1)]
    count = 0
    while work:
        current, depth = work.pop()
        count += 1
        if count > 48 or depth > 10:
            raise ExpressionError("complexity")
        if type(current) not in _SUPPORTED or (type(current) is ast.Name and current.id.startswith("__")):
            raise ExpressionError("unsafe")
        if type(current) is ast.Constant:
            _scalar(current.value)
        work.extend((sub, depth + 1) for sub in ast.iter_child_nodes(current))
    return node


def validate(source):
    if type(source) is not str or not 1 <= len(source) <= MAX_LENGTH or "\n" in source or "\r" in source:
        raise ExpressionError("length")
    source = source.strip()
    if not source:
        raise ExpressionError("length")
    _parse(source)
    return source


def validate_watches(sources):
    if (type(sources) is not tuple and type(sources) is not list) or len(sources) > MAX_WATCHES:
        raise ExpressionError("count")
    return tuple(validate(source) for source in sources)


def scope_items(mapping, limit):
    # Custom class namespaces can supply their own items() method.
    if type(mapping) is not dict and type(mapping) is not _FRAME_LOCALS:
        raise ExpressionError("changed")
    return islice(mapping.items(), limit)


def _lookup(mapping, key):
    # Never use mapping[key]. A colliding user-defined key could execute arbitrary __eq__.
    for k, value in scope_items(mapping, MAX_ITEMS):
        if type(k) is type(key) and k == key:
            return value
    if len(mapping) > MAX_ITEMS:
        raise ExpressionError("scope")
    return _MISSING


def _index(container, key):
    if type(container) is dict and (type(key) is int or type(key) is str):
        value = _lookup(container, _scalar(key))
        if value is _MISSING:
            raise ExpressionError("key")
        return value
    t = type(container)
    if (t is list or t is tuple or t is str) and type(key) is int and -len(container) <= key < len(container):
        return container[key]
    raise ExpressionError("index")


def _read(node, frame):
    t = type(node)
    if t is ast.Name:
        local = frame.f_locals
        result = _lookup(local, node.id)
        if result is _MISSING and local is not frame.f_globals:
            result = _lookup(frame.f_globals, node.id)
        if result is _MISSING:
            raise ExpressionError("name")
        return result
    if t is ast.Constant:
        return node.value
    if t is ast.Subscript:
        return _index(_read(node.value, frame), _read(node.slice, frame))
    if t is ast.UnaryOp:
        value = _read(node.operand, frame)
        if type(node.op) is ast.Not:
            return not _scalar(value)
        value = _number(value)
        return -value if type(node.op) is ast.USub else value
    if t is ast.BinOp:
        left = _number(_read(node.left, frame))
        right = _number(_read(node.right, frame))
        return _number(_NUMERIC[type(node.op)](left, right))
    if t is ast.BoolOp:
        for item in node.values:
            value = _scalar(_read(item, frame))
            if bool(value) == (type(node.op) is ast.Or):
                break
        return value
    if t is ast.Compare:
        left = _scalar(_read(node.left, frame))
        for op, other in zip(node.ops, node.comparators):
            right = _scalar(_read(other, frame))
            try:
                if not _COMPARISON[type(op)](left, right):
                    return False
            except TypeError:
                raise ExpressionError("compare") from None
            left = right
        return True
    raise ExpressionError("unsafe")


def evaluate(source, frame, *, condition=False):
    """A watch may display a container summary. Conditions never invoke its truth protocol."""
    try:
        value = _read(_parse(validate(source)), frame)
        return bool(_scalar(value)) if condition else value
    except ExpressionError:
        raise
    except ZeroDivisionError:
        raise ExpressionError("zero") from None
    except ArithmeticError:
        raise ExpressionError("range") from None
    except Exception:
        raise ExpressionError("changed") from None
