"""Generate a standalone SVG and hit regions. No renderer or GUI is imported."""
from collections import Counter, defaultdict
from html import escape
import json
from math import ceil, sqrt, isfinite

from .analysis import describe, metric
from ..interface_resources import catalog, text, theme


WIDTH, HEIGHT = 860, 432
KINDS = ("line", "bar", "histogram", "scatter", "box", "heat", "reasons")


def label(key, language="zh"):
    resource = "chart." + key
    return text(resource, language) if resource in catalog() else key


def fmt(value):
    return "—" if value is None else f"{value:.5g}"


def safe(value, limit=128):
    raw = str(value)
    if len(raw) > limit:
        raw = raw[:max(1, limit-1)] + "…"
    return "".join(c if c.isprintable() else " " for c in raw)


def groups(rows, compare, language):
    result = defaultdict(list)
    for batch, title in ((rows, "current"), (compare or (), "history")):
        for row in batch:
            name = row["algorithm"]
            if compare is not None:
                name = label(title, language)+" · "+name
            result[name].append(row)
    return result


def parameter_names(rows):
    return sorted({key for row in rows for key in row.get("params", {})})


def _limits(values, zero=False):
    lo, hi = min(values), max(values)
    if zero:
        lo, hi = min(0, lo), max(0, hi)
    if lo == hi:
        margin = max(.01, abs(lo)*.08)
        start = lo if zero or not isfinite(lo-margin) else lo-margin
        end = hi+margin if isfinite(hi+margin) else hi
        return start, end
    return lo, hi


class Plot:
    """Fixed viewBox for responsive HTML and resolution-independent Qt zoom."""
    left, right, top, bottom = 95, 816, 78, 365

    def __init__(self, kind, language, style):
        self.language = language
        t = theme(style)
        self.ink, self.grid, self.paper = t["foreground"], t["border"], t["surface"]
        self.good, self.bad = t["success"], t["error"]
        self.colors = [*t["chart"].values(), t["error"], t["editor"]["keyword"], t["muted"]]
        self.hits, self.items = [], []
        self.items.append(f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" '
                          f'viewBox="0 0 {WIDTH} {HEIGHT}" role="img" aria-label="{self.tr(kind)}">')
        self.rect(0, 0, WIDTH, HEIGHT, self.paper)
        self.text(18, 27, self.tr(kind), anchor="start", size=18)

    def tr(self, key):
        return label(key, self.language)

    def text(self, x, y, value, anchor="middle", size=13, ink=None):
        self.items.append(f'<text x="{x:.2f}" y="{y:.2f}" font-size="{size}" text-anchor="{anchor}" '
                          f'font-family="Microsoft YaHei UI, sans-serif" fill="{ink or self.ink}">'
                          f'{escape(safe(value, 110))}</text>')

    def line(self, x, y, x2, y2, color, width=1):
        self.items.append(f'<path d="M{x:.2f} {y:.2f} L{x2:.2f} {y2:.2f}" fill="none" '
                          f'stroke="{color}" stroke-width="{width}"/>')

    def rect(self, x, y, w, h, fill, tip=None, opacity=1):
        title = ""
        if tip:
            self.hits.append((x, y, max(w, 3), max(h, 3), safe(tip, 400)))
            title = f"<title>{escape(safe(tip, 400))}</title>"
        self.items.append(f'<rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" '
                          f'fill="{fill}" fill-opacity="{opacity:.2f}">{title}</rect>')

    def axis(self, values, horizontal=False, zero=False):
        low, high = _limits(values, zero)
        start, end = (self.left, self.right) if horizontal else (self.bottom, self.top)
        scale = (max(abs(low), abs(high)) or 1)
        for i in range(6):
            t = i/5
            v = fmt(low*(1-t)+high*t)
            p = start+(end-start)*t
            if horizontal:
                self.line(p, self.top, p, self.bottom, self.grid)
                self.text(p, self.bottom+21, v)
            else:
                self.line(self.left, p, self.right, p, self.grid)
                self.text(self.left-9, p+5, v, "end")
        return lambda x: start+(end-start)*(x/scale-low/scale)/(high/scale-low/scale)

    def samples(self, rows, yname, xname, connect, outcomes):
        points = []
        for index, r in enumerate(rows, 1):
            x = index if xname == "completion" else metric(r, xname)
            y = metric(r, yname)
            if x is not None and y is not None:
                points.append((x, y, r))
        points.sort(key=lambda p:p[0])
        if not points:
            return
        n = len(points)
        if n > 600:
            # Preserve both extrema as well as the first and last samples.
            indices = {round(i*(n-1)/599) for i in range(600)}
            extrema = {min(range(n), key=lambda i: points[i][1]), max(range(n), key=lambda i: points[i][1])}
            for item in extrema-indices:
                indices.remove(min(indices-extrema-{0,n-1}, key=lambda i: abs(item-i)))
                indices.add(item)
            points = [points[i] for i in sorted(indices)]
        xmap = self.axis([p[0] for p in points], horizontal=True)
        ymap = self.axis([p[1] for p in points])
        self.text(450, 415, self.tr(xname))
        self.text(838, 27, safe(self.tr(yname), 26) + f'   ·   {self.tr("shown")} {len(points)}/{n}', "end")
        keys = []
        prev = {}
        for x, y, row in points:
            key = self.tr("success" if row["success"] else "bad") if outcomes else row["algorithm"]
            if key not in keys:
                keys.append(key)
            color = (self.good if row["success"] else self.bad) if outcomes else self.colors[keys.index(key)%6]
            px, py = xmap(x), ymap(y)
            if connect and key in prev:
                self.line(*prev[key], px, py, color, 1.5)
            prev[key] = px, py
            tip = f'{key} · {row["case_id"]} · {self.tr(xname)} {fmt(x)} · {self.tr(yname)} {fmt(y)}'
            self.hits.append((px-5, py-5, 10, 10, tip))
            self.items.append(f'<circle cx="{px:.2f}" cy="{py:.2f}" r="3" fill="{color}">'
                              f'<title>{escape(safe(tip))}</title></circle>')
        for i, key in enumerate(keys[:5]):
            color = (self.good if key == self.tr("success") else self.bad) if outcomes else self.colors[i]
            self.rect(self.left+145*i, 48, 9, 9, color)
            self.text(self.left+145*i+14, 57, safe(key, 15), "start")

    def bars(self, batches, yname, boxes):
        items = []
        for name, rows in batches.items():
            data = [v for row in rows if (v := metric(row, yname)) is not None]
            if data:
                items.append((name, describe(data)))
        if not items:
            return
        sizes = ("min", "max") if boxes else ("mean",)
        ymap = self.axis([s[k] for _, s in items for k in sizes], zero=not boxes)
        cap = len(items)
        items = items[:12]
        span = (self.right-self.left)/len(items)
        w = min(80, span*.61)
        for i, (name, s) in enumerate(items):
            cx = self.left+(i+.5)*span
            color = self.colors[i%6]
            tip = name+" · "+" · ".join(f"{self.tr(k)} {fmt(s[k])}" for k in ("count", "min", "p25", "median", "p75", "max", "mean"))
            if boxes:
                self.line(cx, ymap(s["min"]), cx, ymap(s["max"]), color, 2)
                for key in ("min", "max"):
                    self.line(cx-w*.28, ymap(s[key]), cx+w*.28, ymap(s[key]), color, 2)
                top, bottom = ymap(s["p75"]), ymap(s["p25"])
                self.rect(cx-w/2, top, w, max(2, bottom-top), color, tip, .76)
                self.line(cx-w/2, ymap(s["median"]), cx+w/2, ymap(s["median"]), self.ink, 3)
            else:
                end, base = ymap(s["mean"]), ymap(0)
                self.rect(cx-w/2, min(end, base), w, max(1, abs(end-base)), color, tip)
                self.text(cx, end-6, fmt(s["mean"]), size=12)
            self.text(cx, 388, safe(name, max(5, int(span/11))))
        note = self.tr("whiskers") if boxes else self.tr("mean")
        self.text(450, 416, note)
        self.text(838, 27, f'{safe(self.tr(yname), 36)}  ·  {len(items)}/{cap}', "end")

    def histogram(self, rows, yname):
        data = [v for r in rows if (v := metric(r, yname)) is not None]
        if not data:
            return
        lo, hi = _limits(data)
        count = min(26, ceil(sqrt(len(data)))) if min(data) != max(data) else 1
        buckets = [0]*count
        scale = (max(abs(lo), abs(hi)) or 1)
        for value in data:
            index = int(count*(value/scale-lo/scale)/(hi/scale-lo/scale))
            buckets[min(count-1, index)] += 1
        ymap = self.axis(buckets, zero=True)
        self.axis(data, horizontal=True)
        w = (self.right-self.left)/count
        for i, freq in enumerate(buckets):
            if freq:
                edges = [lo*(1-j/count)+hi*(j/count) for j in (i,i+1)]
                tip = f'[{fmt(edges[0])}, {fmt(edges[1])}' + ("]" if i == count-1 else ")") + f" · {freq}"
                self.rect(self.left+i*w+1, ymap(freq), w-2, self.bottom-ymap(freq), self.colors[1], tip)
        self.text(450, 415, self.tr(yname))
        self.text(838, 27, f'{self.tr("count")}  ·  {len(data)}', "end")

    def reasons(self, rows):
        data = Counter(r.get("reason") or r["status"] for r in rows if not r["success"])
        if not data:
            return
        top = data.most_common(10)
        for i, (why, freq) in enumerate(top):
            w = 480*freq/top[0][1]
            self.text(282, 79+i*34, safe(why, 19), "end")
            self.rect(296, 65+i*34, w, 17, self.bad, f"{why} · {freq}")
            self.text(305+w, 79+i*34, freq, "start")
        self.text(838, 27, f'{len(top)}/{len(data)}  ·  {self.tr("count")} {sum(data.values())}', "end")

    def heatmap(self, rows, yname, a, b):
        if not a:
            return
        cells = defaultdict(list)
        for row in rows:
            params = row.get("params", {})
            value = metric(row, yname)
            if value is not None and a in params and (not b or b in params):
                key = [params[a], params[b] if b else row["algorithm"]]
                cells[tuple(json.dumps(k, ensure_ascii=False, sort_keys=True) for k in key)].append(value)
        if not cells:
            return
        def ordered(i):
            values = set(k[i] for k in cells)
            try:
                return sorted(values, key=float)
            except ValueError:
                return sorted(values)
        xs, ys = ordered(0), ordered(1)
        full = len(xs)*len(ys)
        xs, ys = xs[:14], ys[:11]
        scores = {k:describe(v)["mean"] for k,v in cells.items()}
        low, high = min(scores.values()), max(scores.values())
        w, h = (self.right-self.left)/len(xs), (self.bottom-self.top)/len(ys)
        for i, x in enumerate(xs):
            self.text(self.left+(i+.5)*w, 388, safe(x, max(5, int(w/10))))
            for j, y in enumerate(ys):
                if i == 0:
                    self.text(self.left-8, self.top+(j+.5)*h+4, safe(y, 9), "end")
                if (x, y) in scores:
                    v = scores[x, y]
                    scale = max(abs(low), abs(high)) or 1
                    ratio = ((v/scale-low/scale)/(high/scale-low/scale) if high>low else .5)
                    opacity = .2+.8*ratio
                    px, py = self.left+i*w, self.top+j*h
                    tip = f'{a} {x} · {b or self.tr("algorithm")} {y} · {yname} {fmt(v)} · n={len(cells[x,y])}'
                    self.rect(px, py, w-2, h-2, self.colors[1], tip, opacity)
                    if w >= 62:
                        self.text(px+w/2, py+h/2+3, fmt(v), size=11,
                                  ink=self.paper if opacity>.76 else self.ink)
        self.text(455, 416, f'{a} × {b or self.tr("algorithm")}')
        self.text(838, 27, f'{self.tr("pooled")} · {safe(self.tr(yname), 30)} · {len(xs)*len(ys)}/{full}', "end")

    def svg(self):
        return "".join(self.items)+"</svg>"


def chart(rows, kind, y="success_rate", *, x="completion", a=None, b=None, compare=None,
          language="zh", style="light", outcomes=False):
    plot = Plot(kind, language, style)
    if kind in ("line", "scatter"):
        plot.samples(rows, y, x, kind == "line", outcomes)
    elif kind in ("bar", "box"):
        plot.bars(groups(rows, compare, language), y, kind == "box")
    elif kind == "histogram":
        plot.histogram(rows, y)
    elif kind == "reasons":
        plot.reasons(rows)
    elif kind == "heat":
        plot.heatmap(rows, y, a, b)
    else:
        raise ValueError(kind)
    if not plot.hits:
        plot.text(430, 218, plot.tr("params" if kind == "heat" and not a else "none"), size=18)
    return plot
