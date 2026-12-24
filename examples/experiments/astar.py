"""与 search.py 使用相同的起终点、邻接、代价和优先队列规则。"""
from search import evaluate, solve


def manhattan(cell, goal):
    return abs(goal[0] - cell[0]) + abs(goal[1] - cell[1])


def run(arm, case):
    return solve(case, manhattan)
