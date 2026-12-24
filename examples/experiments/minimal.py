"""同一个随机数在不同及格线下是否通过。无需机器人模型。"""
import random


def generate(case):
    return {"value": random.random()}


def run(arm, case):
    return case.inputs["value"]


def evaluate(arm, case):
    score = case.output
    passed = score >= case.params.get("threshold", .5)
    return {"success": passed, "reason": "" if passed else "低于及格线", "score": score}


if __name__ == "__main__":
    from _demo import demo
    demo(__file__, "随机数与及格线", parameters={"threshold": [.5, .8]})
