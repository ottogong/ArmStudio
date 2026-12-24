"""Workstation queries run on a single background thread. No Qt objects enter these functions."""
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
from random import Random

from . import experiments
from .experiments.analysis import identity, select_match, summarize
from .experiment_ui_text import label


CHART_LIMIT = 10000
STATS_LIMIT = 30000
PAGE = 100
DETAIL_LIMIT = 100000
BULKY = {"inputs", "output", "log", "trajectory", "traceback", "initial_qpos"}


def assignments(source, language):
    values = {}
    for i, line in enumerate(source.splitlines(), 1):
        if not line.strip():
            continue
        name, _, value = line.partition("=")
        name = name.strip()
        if not name or name in values or not value.strip():
            raise ValueError(label("invalid", language, n=i))
        values[name] = value.strip()
    return values


def parameter(value):
    # Parse JSON, never execute a Python expression from the form.
    if value.startswith(("[", "{")):
        return json.loads(value)
    if value.count(":") == 2 and not value.startswith('"'):
        return {k: json.loads(v) for k, v in zip(("start", "stop", "step"), value.split(":"))}
    return json.loads("[" + value.replace("，", ",") + "]")


def parse(fields, language):
    options = dict(fields)
    if not options["name"] or not options["script"]:
        raise ValueError(label("required", language))
    options["seed"] = int(options["seed"]) if options["seed"] else None
    seeds = assignments(options["seeds"], language)
    options["seeds"] = {int(k): int(v) for k, v in seeds.items()}
    if len(options["seeds"]) != len(seeds):
        raise ValueError(label("seeds", language))
    if any(n < 1 or n > options["count"] for n in options["seeds"]):
        raise ValueError(label("seeds", language))
    if any(v is not None and not 0 <= v < 2**32 for v in [options["seed"], *options["seeds"].values()]):
        raise ValueError(label("seed", language) + " ∈ [0, 4294967295]")
    options["parameters"] = {k: parameter(v) for k, v in assignments(options["params"], language).items()}
    del options["params"]
    options["algorithms"] = assignments(options["algorithms"], language) or None
    def resolved(path):
        if path and Path(path).parts[:1] == ("examples",):
            return str(Path(__file__).resolve().parents[1] / path)
        return path
    for key in ("script", "project"):
        options[key] = resolved(options[key])
    if options["algorithms"]:
        options["algorithms"] = {k: resolved(v) for k, v in options["algorithms"].items()}
    options["metrics"] = [v.strip() for v in options["metrics"].replace("，", ",").split(",") if v.strip()]
    total = experiments.workload(**{k: options[k] for k in ("count", "algorithms", "parameters", "repeats")})
    return options, total


def metadata(root):
    from .experiments.engine import is_running
    meta = experiments.load(root)
    if "fixed" in meta:
        meta["fixed"] = True
    if meta["status"] in ("running", "paused") and not is_running(root):
        meta["status"] = "interrupted"
    return meta


def history():
    items = []
    for root in experiments.history():
        try:
            items.append((root, metadata(root)))
        except (ValueError, OSError, KeyError):
            continue
    return items


@dataclass(slots=True)
class Entry:
    key: str
    case_id: str
    seed: int
    algorithm: str
    status: str
    reason: str
    offset: int
    signature: bytes | None


@dataclass
class View:
    root: Path
    meta: dict
    stats: dict
    chart_rows: list
    regression_count: int


def details(row):
    # Keep the failure reason and traceback above potentially very large arrays.
    order = ("case_id", "seed", "algorithm", "status", "reason", "traceback", "params", "inputs",
             "inputs_ready", "initial_qpos",
             "output", "metrics", "repeat", "init_s", "algorithm_s", "simulation_s", "wall_s", "log", "trajectory")
    ordered = {k: row[k] for k in order if k in row}
    content = json.dumps(ordered, ensure_ascii=False, indent=2)
    return content[:DETAIL_LIMIT], len(content) > DETAIL_LIMIT


def chart_sample(rows):
    """Stratify within the reservoir. Fixed strides can skip every second algorithm."""
    if len(rows) <= CHART_LIMIT:
        return rows.copy()
    groups = defaultdict(list)
    for row in rows:
        groups[row["algorithm"]].append(row)
    rng = Random(42)
    if len(groups) >= CHART_LIMIT:
        return [rng.choice(group) for group in rng.sample(list(groups.values()), CHART_LIMIT)]
    # Give every represented algorithm a slot, then apportion the rest by group size.
    slots, population = CHART_LIMIT-len(groups), len(rows)-len(groups)
    quota, remainder = {}, {}
    for name, group in groups.items():
        n, remainder[name] = divmod((len(group)-1)*slots, population)
        quota[name] = 1+n
    for name in sorted(groups, key=remainder.get, reverse=True)[:CHART_LIMIT-sum(quota.values())]:
        quota[name] += 1
    return [row for name, group in groups.items() for row in rng.sample(group, quota[name])]


class Index:
    """Append-only offset index. Full inputs, stack traces and trajectories stay on disk."""

    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / "results.jsonl"
        self.notes = experiments.annotations(root)
        self.offset = 0
        self.entries = {}
        self.counts = Counter()
        self.sample = []
        self.random = Random(42)
        self.filter_key = self.filtered = None

    def _append(self, row, offset):
        item = Entry(row["key"], row["case_id"], row["seed"], row["algorithm"],
                     row["status"], row.get("reason", ""), offset, identity(row))
        if item.key in self.entries:
            raise ValueError("Duplicate case key " + item.key)
        self.entries[item.key] = item
        self.counts[item.status] += 1
        if len(self.sample) < STATS_LIMIT:
            index = len(self.sample)
        else:
            index = self.random.randrange(len(self.entries))
        if index < STATS_LIMIT:
            compact = {k: v for k, v in row.items() if k not in BULKY}
            if index == len(self.sample):
                self.sample.append(compact)
            else:
                self.sample[index] = compact
        self.filter_key = None

    def refresh(self, elapsed=None):
        meta = metadata(self.root)
        if self.path.exists():
            if self.path.stat().st_size < self.offset:
                self.__init__(self.root)
            with self.path.open("rb") as stream:
                stream.seek(self.offset)
                while True:
                    raw = stream.readline()
                    if not raw or not raw.endswith(b"\n"):
                        break
                    self._append(json.loads(raw), self.offset)
                    self.offset = stream.tell()
        count = len(self.entries)
        elapsed = meta.get("elapsed_s", 0) if elapsed is None else elapsed
        stats = summarize(self.sample, total=meta["total"], elapsed_s=elapsed)
        if count > len(self.sample):
            for key in ("success", "failure", "timeout", "error", "crash"):
                stats[key] = self.counts[key]
            speed = count/elapsed if elapsed else 0
            stats.update(completed=count, exceptions=stats["error"] + stats["crash"],
                         unsuccessful=count-stats["success"], success_rate=stats["success"]/count,
                         throughput=speed, eta_s=(meta["total"]-count)/speed if speed else None)
        rows = chart_sample(self.sample)
        if count > CHART_LIMIT:
            rows.sort(key=lambda row: self.entries[row["key"]].offset)
        return View(self.root, meta, stats, rows, sum(bool(note.get("regression")) for note in self.notes.values()))

    def page(self, query, mode, number):
        if self.filter_key != (query, mode):
            terms = query.casefold().split()
            filtered = []
            for item in self.entries.values():
                note = self.notes.get(item.key, {})
                if mode in ("favorite", "regression"):
                    if not note.get(mode):
                        continue
                elif mode == "failed":
                    if item.status == "success":
                        continue
                elif mode != "all" and item.status != mode:
                    continue
                if terms:
                    content = (f"{item.key} {item.seed} {item.algorithm} {item.reason} "
                               f"{note.get('tags', '')} {note.get('note', '')}").casefold()
                    if not all(term in content for term in terms):
                        continue
                filtered.append(item)
            self.filter_key, self.filtered = (query, mode), filtered
        count = len(self.filtered)
        pages = max(1, (count + PAGE - 1)//PAGE)
        number = max(1, min(number, pages))
        records = [(item, self.notes.get(item.key, {}))
                   for item in self.filtered[(number-1)*PAGE:number*PAGE]]
        return count, number, pages, records

    def read(self, key):
        with self.path.open("rb") as stream:
            stream.seek(self.entries[key].offset)
            row = json.loads(stream.readline())
        if row["key"] != key:
            raise ValueError("Result file changed. Reopen this experiment.")
        return row

    def inspect(self, key, reference=None):
        current = self.read(key)
        before = None
        signature = identity(current)
        if reference and signature:
            entry = reference.entries.get(key)
            if entry and entry.algorithm == current["algorithm"] and entry.signature == signature:
                previous = key
            else:
                # A reordered scan changes keys. Search compact signatures before reading a full row.
                matches = {(item.algorithm, item.key): item.key for item in reference.entries.values()
                           if item.signature == signature}
                previous = select_match(current, matches)
            if previous is not None:
                old = reference.read(previous)
                if identity(old) == signature:
                    before = details(old)
        return current, details(current), before, self.notes.get(key, {})

    def annotate(self, key, values):
        experiments.annotate(self.root, key, **values)
        self.notes = experiments.annotations(self.root)
        self.filter_key = None
        return sum(bool(note.get("regression")) for note in self.notes.values())


def open_experiment(root):
    index = Index(root)
    return index, index.refresh()


def write_report(root, reference):
    from .experiments.report import export
    return export(root, compare=reference)
