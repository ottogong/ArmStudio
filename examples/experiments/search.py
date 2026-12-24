"""均匀代价四邻域。以队列广度优先搜索作独立的最短距离校验。"""
from collections import deque
from heapq import heappush, heappop
import random
from time import perf_counter


def neighbors(cell, size, blocked):
    x, y = cell
    for nx, ny in ((x+1, y), (x, y+1), (x-1, y), (x, y-1)):
        if 0 <= nx < size and 0 <= ny < size and (nx, ny) not in blocked:
            yield (nx, ny)


def reference(size, blocked):
    queue = deque([((0, 0), 0)])
    seen = {(0, 0)}
    while queue:
        cell, steps = queue.popleft()
        if cell == (size-1, size-1):
            return steps
        for other in neighbors(cell, size, blocked):
            if other not in seen:
                seen.add(other)
                queue.append((other, steps+1))
    return None


def generate(case):
    size = case.params.get("size", 20)
    density = case.params.get("density", .24)
    if type(size) is not int or not 2 <= size <= 96 or not 0 <= density <= 1:
        raise ValueError("size 为 2 至 96 的整数，density 为 0 至 1")
    blocks = []
    for x in range(size):
        for y in range(size):
            if (x, y) not in ((0, 0), (size-1, size-1)) and random.random() < density:
                blocks.append([x, y])
    return {"size": size, "blocks": blocks, "optimal": reference(size, set(map(tuple, blocks)))}


def solve(case, heuristic):
    size = case.inputs["size"]
    blocked = set(map(tuple, case.inputs["blocks"]))
    goal = (size-1, size-1)
    start = (0, 0)
    timer = perf_counter()
    frontier = [(0, 0, start)]
    distance = {start: 0}
    parent = {start: None}
    expanded = 0
    while frontier:
        _, negative_cost, cell = heappop(frontier)
        if -negative_cost != distance[cell]:
            continue
        expanded += 1
        if cell == goal:
            break
        for other in neighbors(cell, size, blocked):
            cost = distance[cell] + 1
            if other not in distance or cost < distance[other]:
                distance[other] = cost
                parent[other] = cell
                heappush(frontier, (cost + heuristic(other, goal), -cost, other))
    elapsed = perf_counter() - timer
    path = []
    if goal in distance:
        cell = goal
        while cell is not None:
            path.append(list(cell))
            cell = parent[cell]
        case.record({"path": path[::-1]})
    return {"expanded": expanded, "cost": distance.get(goal), "search_time": elapsed}


def run(arm, case):
    return solve(case, lambda cell, goal: 0)


def evaluate(arm, case):
    cost = case.output["cost"]
    correct = cost == case.inputs["optimal"]
    found = cost is not None
    result = {"success": found and correct, "expanded": case.output["expanded"],
              "search_time": case.output["search_time"], "verified": int(correct)}
    if found:
        result["cost"] = cost
    if not correct:
        result["reason"] = "与广度优先搜索不一致"
    elif not found:
        result["reason"] = "起终点不连通"
    return result


if __name__ == "__main__":
    from _demo import demo
    demo(__file__, "路径搜索对照", algorithms={"Dijkstra": "search.py", "A*": "astar.py"},
         parameters={"size": [16, 24], "density": [.2, .3]})
