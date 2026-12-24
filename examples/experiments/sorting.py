"""原创九块分拣练习。九列托盘，抓手在固定高度平移，入口按颜色分箱。"""
from collections import deque
import random


def generate(case):
    cells = [(x, y) for x in range(1, 8) for y in range(2, 9)]
    selected = random.sample(cells, 12)
    blocks = []
    for index, (x, y) in enumerate(selected[:9]):
        blocks.append({"id": index, "x": x, "y": y, "bin": random.choice([1, 4, 7])})
    return {"blocks": blocks, "walls": [list(p) for p in selected[9:]]}


def route(block, occupied, extra):
    # 夹爪下降时两侧各需一个空格。运输时按所选余量检查横向空间。
    start = block["x"], block["y"]
    goal = block["bin"], 0
    if any((start[0] + dx, start[1]) in occupied for dx in (-1, 1)):
        return None
    parent = {start: None}
    queue = deque([start])
    while queue:
        cell = queue.popleft()
        if cell == goal:
            path = []
            while cell is not None:
                path.append(list(cell))
                cell = parent[cell]
            return path[::-1]
        x, y = cell
        for nx, ny in ((x, y-1), (x+1, y), (x-1, y), (x, y+1)):
            if not extra <= nx <= 8-extra or not 0 <= ny <= 8 or (nx, ny) in parent:
                continue
            if any((nx+dx, ny) in occupied for dx in range(-extra, extra+1)):
                continue
            parent[nx, ny] = cell
            queue.append((nx, ny))
    return None


def run(arm, case):
    extra = case.params.get("clearance", 0)
    if extra not in (0, 1):
        raise ValueError("clearance 为 0 或 1")
    remaining = list(case.inputs["blocks"])
    occupied = set(map(tuple, case.inputs["walls"]))
    occupied.update((b["x"], b["y"]) for b in remaining)
    picked = []
    distance = 0
    while remaining:
        for block in remaining:
            origin = block["x"], block["y"]
            path = route(block, occupied - {origin}, extra)
            if path:
                case.record({"id": block["id"], "path": path})
                distance += len(path)-1
                picked.append(block["id"])
                occupied.remove(origin)
                remaining.remove(block)
                break
        else:
            case.log({"blocked_ids": [b["id"] for b in remaining]})
            break
    return {"order": picked, "remaining": remaining, "distance": distance}


def evaluate(arm, case):
    blocked = len(case.output["remaining"]) > 0
    return {"success": not blocked, "reason": "无可夹取且可运出的方块" if blocked else "",
            "picked": len(case.output["order"]), "deadlocks": int(blocked),
            "distance": case.output["distance"]}


if __name__ == "__main__":
    from _demo import demo
    demo(__file__, "九块托盘分拣", parameters={"clearance": [0, 1]})
