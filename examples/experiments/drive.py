"""V3.5 · 扫描传动与控制参数，在实验进程的独立模型副本上仿真。"""


def generate(case):
    # 同一个案例各扫描点用相同的编码器噪声序列。
    return {"noise_seed": case.seed}


def run(arm, case):
    from studio import drivelab
    if arm is None:
        raise ValueError("请指定仿真工程")
    options = dict(case.params)
    base = options.pop("base", {})
    mode = options.pop("mode", "nonideal")
    axes = drivelab.inspect(arm)
    name = options.pop("axis", base.get("axis", axes[0]["name"] if axes else ""))
    info = next((item for item in axes if item["name"] == name), None)
    if not info:
        raise ValueError(f"找不到可驱动关节 {name}")
    cfg = drivelab.validate(base, info) if base else drivelab.defaults(info)
    tolerance = options.pop("tolerance", .01 if info["kind"] == "hinge" else .001)
    if type(tolerance) not in (float, int) or not tolerance >= 0:
        raise ValueError("tolerance 需要非负数")
    for key, value in options.items():
        if key not in drivelab.FIELDS and key not in ("shaper", "profile"):
            raise ValueError(f"未知的扫描参数 {key}")
        if cfg[key] != value and key in drivelab.FIELDS:
            cfg["sources"][key] = "estimate"
        cfg[key] = value
    cfg["seed"] = case.inputs["noise_seed"]
    result = drivelab.compare(arm, cfg, modes=[mode])
    data = result["modes"][mode]
    ref = result["reference"]
    trace = data["trace"]
    # 有界轨迹用于批量对照，单次实验台的 CSV 另存每个物理步。
    step = max(1, (len(ref["t"])+499)//500)
    indices = list(range(0, len(ref["t"]), step))
    if indices[-1] != len(ref["t"])-1:
        indices.append(len(ref["t"])-1)
    for i in indices:
        case.record(dict(t=ref["t"][i], target=ref["target"][i], position=trace["position"][i],
                         measured=trace["measured"][i], effort=trace["effort"][i]))
    case.log({"axis":name, "mode":mode, "unit":"rad" if info["kind"] == "hinge" else "m",
              "stride":step, "model":result["model"]["sha256"], "sources":cfg["sources"]})
    return {"mode":mode, "metrics":data["metrics"], "peak_hz":data["spectrum"]["peak_hz"],
            "identification":data["identification"], "tolerance":tolerance}


def evaluate(arm, case):
    metrics = case.output["metrics"]
    ok = metrics["final_error"] <= case.output["tolerance"]
    return {"success":ok, "reason":"" if ok else "终点误差超过容差",
            "metrics":metrics, "peak_hz":case.output["peak_hz"]}


if __name__ == "__main__":
    from _demo import demo
    demo(__file__, "传动与控制 · 机械和控制参数扫描", project="V2_J1_J2",
         parameters={"backlash":[0.,.004], "kp":[20.,30.]})
