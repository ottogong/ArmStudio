"""Pure statistics over completed cases. All quantiles are linearly interpolated."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import fsum, isfinite, sqrt


TIMES = ("init_s", "algorithm_s", "simulation_s", "wall_s")


def number(value):
    return type(value) in (int, float) and abs(value) <= 1.7976931348623157e308 and isfinite(value)


RESERVED = (*TIMES, "success_rate", "completion")


def values(row):
    for key in TIMES:
        if number(row.get(key)):
            yield key, row[key]
    for key, value in row.get("metrics", {}).items():
        if number(value):
            yield ("metric." + key if key in RESERVED or key.startswith("metric.") else key), value


def metric(row, name):
    if name == "success_rate":
        return int(row.get("success") is True)
    if name in TIMES:
        value = row.get(name)
    else:
        value = row.get("metrics", {}).get(name.removeprefix("metric."))
    return value if number(value) else None


def describe(samples):
    """Population standard deviation. Rescaling avoids overflow when squaring large values."""
    ordered = sorted(samples)
    n = len(ordered)
    if not n:
        return {"count": 0}

    def quantile(p):
        position = (n-1) * p
        i = int(position)
        fraction = position-i
        return ordered[i]*(1-fraction) + ordered[min(i+1, n-1)]*fraction

    scale = max(abs(ordered[0]), abs(ordered[-1])) or 1
    mean = fsum(x / scale for x in ordered) / n
    variance = fsum((x / scale - mean)**2 for x in ordered) / n
    return dict(count=n, min=ordered[0], max=ordered[-1], mean=mean*scale, median=quantile(.5),
                std=sqrt(min(1., variance))*scale, p25=quantile(.25), p75=quantile(.75),
                p90=quantile(.9), p95=quantile(.95), p99=quantile(.99))


def summarize(rows, *, total=None, elapsed_s=0):
    status = Counter()
    reasons = Counter()
    metrics = defaultdict(list)
    for row in rows:
        state = row["status"]
        status[state] += 1
        if state != "success":
            reasons[row.get("reason") or state] += 1
        for key, value in values(row):
            metrics[key].append(value)
    completed = sum(status.values())
    total = completed if total is None else max(completed, total)
    throughput = completed/elapsed_s if elapsed_s > 0 else 0
    remaining = total-completed
    return dict(total=total, completed=completed, success=status["success"], failure=status["failure"],
                timeout=status["timeout"], error=status["error"], crash=status["crash"],
                exceptions=status["error"]+status["crash"], unsuccessful=completed-status["success"],
                success_rate=status["success"]/max(completed, 1), elapsed_s=elapsed_s,
                throughput=throughput, eta_s=remaining/throughput if throughput else (None if remaining else 0),
                reasons=dict(reasons.most_common()), metrics={k: describe(v) for k,v in sorted(metrics.items())})


def by_algorithm(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["algorithm"]].append(row)
    return {key: summarize(group) for key, group in sorted(groups.items())}


def identity(row):
    """Input identity is independent of parameter and algorithm enumeration order."""
    if not row.get("inputs_ready", True) or row.get("inputs") is None:
        return None
    data = [row.get(k) for k in ("case_id", "seed", "repeat", "params", "inputs", "initial_qpos")]
    canonical = json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return sha256(canonical.encode("utf-8")).digest()


def select_match(row, candidates):
    """Candidates have identical inputs. Never choose by insertion or completion order."""
    if not candidates:
        return None
    if len(candidates) == 1:
        return next(iter(candidates.values()))  # A single baseline may have been renamed.
    name = row["algorithm"]
    exact = (name, row.get("key"))
    if exact in candidates:
        return candidates[exact]
    same_name = [item for (algorithm, _), item in candidates.items() if algorithm == name]
    return same_name[0] if len(same_name) == 1 else None


def paired(rows, historical):
    """Only compare equal inputs. A matching ID alone cannot prove a paired comparison."""
    baseline = defaultdict(dict)
    for i, old in enumerate(historical):
        signature = identity(old)
        if signature:
            baseline[signature][old["algorithm"], old.get("key", i)] = old
    counts = Counter(matched=0, improved=0, regressed=0, unmatched=0)
    deltas = defaultdict(list)
    for row in rows:
        old = select_match(row, baseline.get(identity(row)))
        if old is None:
            counts["unmatched"] += 1
            continue
        counts["matched"] += 1
        if row["success"] != old["success"]:
            counts["improved" if row["success"] else "regressed"] += 1
        prior = dict(values(old))
        for name, value in values(row):
            if name in prior and number(value - prior[name]):
                deltas[name].append(value - prior[name])
    return dict(counts, metrics={name: describe(series) for name, series in deltas.items()})
