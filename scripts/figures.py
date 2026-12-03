#!/usr/bin/env python3
"""Regenerate every figure from the raw CSVs (TODO Step 13). Stdlib only: no
plotting library, so a clean clone with Python 3 is enough.

    scripts/figures.py data/raw/sweep2/runs.csv [more.csv ...] [--out figs] [--build build/adl]

Writes SVG (light mode, for print):
  figs/a-speedup.svg   speedup over -O3 per kernel and config, median + 95% CI
  figs/b-distance.svg  speedup vs pass distance d per kernel (small multiples),
                       CI band; c=64, the model's d and the oracle d marked
  figs/c-regret.svg    regret of B2/B3/B4 vs microbenchmark work level
Uses the same definitions as scripts/analyze.py (imported), so the figures and
the tables cannot disagree. The tables are the figures' data view.
"""
import argparse, math, os, random, statistics as st
from html import escape
import analyze as A

# Reference categorical palette (dataviz skill), fixed order, validated:
# blue, orange, aqua, yellow, magenta. Text never wears series colour.
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac"]
TEXT, TEXT2, GRID, SURF = "#191919", "#666666", "#e6e6e6", "#ffffff"
FONT = "font-family='Helvetica, Arial, sans-serif'"


class Svg:
    def __init__(self, w, h):
        self.w, self.h, self.el = w, h, []

    def add(self, s):
        self.el.append(s)

    def text(self, x, y, s, size=11, anchor="start", color=TEXT, weight="normal", rotate=None):
        tr = f" transform='rotate({rotate} {x:.1f} {y:.1f})'" if rotate else ""
        self.add(f"<text x='{x:.1f}' y='{y:.1f}' font-size='{size}' text-anchor='{anchor}' "
                 f"fill='{color}' font-weight='{weight}' {FONT}{tr}>{escape(str(s))}</text>")

    def line(self, x1, y1, x2, y2, color=GRID, w=1, dash=None):
        d = f" stroke-dasharray='{dash}'" if dash else ""
        self.add(f"<line x1='{x1:.1f}' y1='{y1:.1f}' x2='{x2:.1f}' y2='{y2:.1f}' stroke='{color}' "
                 f"stroke-width='{w}'{d}/>")

    def save(self, path):
        with open(path, "w") as f:
            f.write(f"<svg xmlns='http://www.w3.org/2000/svg' width='{self.w}' height='{self.h}' "
                    f"viewBox='0 0 {self.w} {self.h}'>\n<rect width='100%' height='100%' fill='{SURF}'/>\n")
            f.write("\n".join(self.el) + "\n</svg>\n")


def nice_ticks(lo, hi, n=5):
    step = 10 ** math.floor(math.log10((hi - lo) / n))
    for m in (1, 2, 2.5, 5, 10):
        if (hi - lo) / (step * m) <= n:
            step *= m
            break
    t = math.floor(lo / step) * step
    out = []
    while t <= hi + 1e-9:
        out.append(round(t, 6))
        t += step
    return out


def fig_a(per, path):
    """Dot + CI whisker per config, one row per kernel. A dot plot, not bars:
    speedup has no meaningful zero, so bars from 0 would exaggerate nothing
    and from 1.0 would misstate length. Reference line at 1.0 (= -O3)."""
    cfgs = [("ldp", "LoopDataPrefetch"), ("man", "manual d=64"), ("p64", "pass d=64"),
            ("ns64", "pass indirect-only d=64"), ("model", "model")]
    cfgs = [c for c in cfgs if any(per[k][c[0]][1] for k in per)]
    ks = list(per)
    vals = [v for k in ks for c, _ in cfgs if per[k][c][1] for v in per[k][c][1]]
    lo, hi = min(vals + [1.0]), max(vals + [1.0])
    pad = (hi - lo) * 0.08
    lo, hi = lo - pad, hi + pad
    W, left, right, top = 700, 120, 20, 50
    rowh, sub = 26 + 12 * len(cfgs), 12
    H = top + rowh * len(ks) + 40
    s = Svg(W, H)
    X = lambda v: left + (v - lo) / (hi - lo) * (W - left - right)
    s.text(left, 18, "Speedup over -O3 (median, 95% bootstrap CI)", 13, weight="bold")
    # legend, one row above the plot
    lx = left
    for i, (c, lab) in enumerate(cfgs):
        s.add(f"<circle cx='{lx + 5}' cy='33' r='4' fill='{SERIES[i]}'/>")
        s.text(lx + 13, 37, lab, 10, color=TEXT)
        lx += 18 + 6.2 * len(lab)
    for t in nice_ticks(lo, hi):
        s.line(X(t), top, X(t), H - 35)
        s.text(X(t), H - 20, f"{t:g}×", 10, "middle", TEXT2)
    s.line(X(1.0), top, X(1.0), H - 35, TEXT2, 1.2, "4 3")
    for r, k in enumerate(ks):
        y0 = top + r * rowh + 14
        s.text(left - 10, y0 + rowh / 2 - 4, f"{k[0].upper()}-{k[1]}", 11, "end")
        for i, (c, _) in enumerate(cfgs):
            v = per[k][c][1]
            if not v:
                continue
            y = y0 + i * sub
            s.line(X(v[1]), y, X(v[2]), y, SERIES[i], 2)
            s.add(f"<circle cx='{X(v[0]):.1f}' cy='{y:.1f}' r='4.5' fill='{SERIES[i]}' "
                  f"stroke='{SURF}' stroke-width='2'/>")
    s.save(path)


def fig_b(curves, marks, path):
    """Small multiples: one panel per kernel, speedup vs d (log2 axis).
    One series per panel, so no legend; markers are labelled in place."""
    ks = list(curves)
    cols = min(3, len(ks))
    rows = math.ceil(len(ks) / cols)
    pw, ph, gx, gy, top = 220, 186, 20, 30, 40
    W, H = cols * (pw + gx) + 30, top + rows * (ph + gy)
    s = Svg(W, H)
    s.text(30, 20, "Speedup over -O3 vs pass distance d (median, 95% CI band)", 13, weight="bold")
    for n, k in enumerate(ks):
        c = curves[k]
        ds = sorted(c)
        x0 = 30 + (n % cols) * (pw + gx) + 30
        y0 = top + (n // cols) * (ph + gy) + 34   # room for the title and marker key
        w, h = pw - 30, ph - 56
        lo = min(min(v[1] for v in c.values()), 1.0)
        hi = max(max(v[2] for v in c.values()), 1.0)
        pad = (hi - lo) * 0.1 or 0.05
        lo, hi = lo - pad, hi + pad
        X = lambda d: x0 + (math.log2(d) - math.log2(ds[0])) / max(1, math.log2(ds[-1]) - math.log2(ds[0])) * w
        Y = lambda v: y0 + h - (v - lo) / (hi - lo) * h
        s.text(x0, y0 - 22, f"{k[0].upper()}-{k[1]}", 11, weight="bold")
        for t in nice_ticks(lo, hi, 4):
            if lo <= t <= hi:
                s.line(x0, Y(t), x0 + w, Y(t))
                s.text(x0 - 4, Y(t) + 3, f"{t:g}", 9, "end", TEXT2)
        for d in ds:
            s.text(X(d), y0 + h + 13, str(d), 9, "middle", TEXT2)
        s.text(x0 + w / 2, y0 + h + 26, "d (iterations, log scale)", 9, "middle", TEXT2)
        s.line(x0, Y(1.0), x0 + w, Y(1.0), TEXT2, 1)          # -O3 reference: solid
        s.text(x0 + w + 2, Y(1.0) + 3, "-O3", 8, color=TEXT2)
        band = " ".join(f"{X(d):.1f},{Y(c[d][2]):.1f}" for d in ds) + " " + \
               " ".join(f"{X(d):.1f},{Y(c[d][1]):.1f}" for d in reversed(ds))
        s.add(f"<polygon points='{band}' fill='{SERIES[0]}' fill-opacity='0.18' stroke='none'/>")
        s.add(f"<polyline points='{' '.join(f'{X(d):.1f},{Y(c[d][0]):.1f}' for d in ds)}' "
              f"fill='none' stroke='{SERIES[0]}' stroke-width='2'/>")
        for d in ds:
            s.add(f"<circle cx='{X(d):.1f}' cy='{Y(c[d][0]):.1f}' r='3' fill='{SERIES[0]}' "
                  f"stroke='{SURF}' stroke-width='1.5'/>")
        # markers: c=64, the model's d, the oracle d. Their key sits in a row above
        # the plot (never over data); distinct dash patterns keep coinciding
        # markers distinguishable.
        kx = x0
        for label, d, col, dash in marks.get(k, []):
            if d is None or not (ds[0] <= d <= ds[-1]):
                continue
            s.line(X(d), y0, X(d), y0 + h, col, 1.5, dash)
            s.line(kx, y0 - 9, kx + 14, y0 - 9, col, 1.5, dash)
            txt = f"{label} {d}"
            s.text(kx + 17, y0 - 6, txt, 9, color=TEXT)
            kx += 24 + 5.2 * len(txt)
    s.save(path)


def fig_c(rows, b3, path):
    """Regret vs work level, one line per policy, legend + direct end labels.
    Distinct marker shapes, so the policies survive grayscale print. When B3
    chose d=64 too, B2 and B3 are the same binary: one line, one label."""
    if b3 == 64:
        pol = [("B2", "B2 = B3: d=64"), ("B4", "B4: model")]
    else:
        pol = [("B2", "B2: d=64"), ("B3", f"B3: d={b3}"), ("B4", "B4: model")]
    levels = [r[0] for r in rows]
    vals = [v for r in rows for p, _ in pol if r[1].get(p) is not None for v in [r[1][p]]]
    if not vals:
        return
    lo, hi = min(0, min(vals)), max(vals) * 1.15 + 1
    W, H, left, right, top, bot = 340, 240, 46, 80, 40, 40
    s = Svg(W, H)
    X = lambda i: left + i / max(1, len(levels) - 1) * (W - left - right)
    Y = lambda v: top + (H - top - bot) * (1 - (v - lo) / (hi - lo))
    s.text(left, 18, "Regret vs per-iteration work (mb)", 12, weight="bold")
    for t in nice_ticks(lo, hi, 4):
        s.line(left, Y(t), W - right, Y(t))
        s.text(left - 4, Y(t) + 3, f"{t:g}%", 9, "end", TEXT2)
    for i, lv in enumerate(levels):
        s.text(X(i), H - bot + 14, lv, 9, "middle", TEXT2)
    s.text((left + W - right) / 2, H - 8, "hash steps per iteration (WORK)", 9, "middle", TEXT2)
    shapes = ["circle", "square", "diamond"]
    for p, lab in pol:
        j = {"B2": 0, "B3": 1, "B4": 2}[p]
        pts = [(X(i), Y(r[1][p])) for i, r in enumerate(rows) if r[1].get(p) is not None]
        if not pts:
            continue
        s.add(f"<polyline points='{' '.join(f'{x:.1f},{y:.1f}' for x, y in pts)}' fill='none' "
              f"stroke='{SERIES[j]}' stroke-width='2'/>")
        for x, y in pts:
            if shapes[j] == "circle":
                s.add(f"<circle cx='{x:.1f}' cy='{y:.1f}' r='4' fill='{SERIES[j]}' stroke='{SURF}' stroke-width='1.5'/>")
            elif shapes[j] == "square":
                s.add(f"<rect x='{x-4:.1f}' y='{y-4:.1f}' width='8' height='8' fill='{SERIES[j]}' stroke='{SURF}' stroke-width='1.5'/>")
            else:
                s.add(f"<polygon points='{x:.1f},{y-5:.1f} {x+5:.1f},{y:.1f} {x:.1f},{y+5:.1f} {x-5:.1f},{y:.1f}' fill='{SERIES[j]}' stroke='{SURF}' stroke-width='1.5'/>")
        s.text(pts[-1][0] + 8, pts[-1][1] + 3 + (j - 1) * 4, lab, 9, color=TEXT)
    s.save(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv", nargs="+")
    ap.add_argument("--out", default="figs")
    ap.add_argument("--build", default="build/adl")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    rng = random.Random(1)
    runs, meta, _ = A.load(a.csv)
    ks = [k for k in A.kernels(meta) if A.name(meta, k, "no")]

    per = {}
    for k in ks:
        base = A.name(meta, k, "no")
        row = {}
        for label, cfg, d in [("ldp", "ldp", ""), ("man", "man", 64), ("p64", "port", 64),
                              ("ns64", "port-nostride", 64), ("model", "model", "")]:
            b = A.name(meta, k, cfg, d)
            row[label] = (b, A.speedup(runs, base, b, rng) if b else None)
        per[k] = row
    fig_a({k: v for k, v in per.items() if k[0] != "mb"}, os.path.join(a.out, "a-speedup.svg"))

    curves, marks = {}, {}
    for k in ks:
        ds = A.pass_ds(meta, k)
        if not ds:
            continue
        base = A.name(meta, k, "no")
        curves[k] = {d: A.speedup(runs, base, A.name(meta, k, "port", d), rng) for d in ds}
        m = A.name(meta, k, "model", "")
        md = A.model_d(m, a.build) if m else None
        orc = min(ds, key=lambda d: st.median(A.times(runs, A.name(meta, k, "port", d), 1)))
        marks[k] = [("c =", 64, TEXT2, "6 3"), ("model", max(md) if md else None, SERIES[1], "2 2"),
                    ("oracle", orc, SERIES[2], "1 3")]
    fig_b(curves, marks, os.path.join(a.out, "b-distance.svg"))

    # (c) regret per mb work level, same split-half rule as analyze.py
    mbk = sorted((k for k in curves if k[0] == "mb"), key=lambda k: int(k[1][1:]))
    if mbk:
        common = sorted(set.intersection(*[set(A.pass_ds(meta, k)) for k in curves]))

        def gm_odd(d):
            return math.exp(st.mean(math.log(st.median(A.times(runs, A.name(meta, k, "no"), 1)) /
                                             st.median(A.times(runs, A.name(meta, k, "port", d), 1)))
                                    for k in curves))
        b3 = max(common, key=gm_odd)
        rows = []
        for k in mbk:
            c = {f"d{d}": A.name(meta, k, "port", d) for d in A.pass_ds(meta, k)}
            m = A.name(meta, k, "model", "")
            if m:
                c["model"] = m
            orc = min(c, key=lambda x: st.median(A.times(runs, c[x], 1)))
            to = st.median(A.times(runs, c[orc], 0))
            r = lambda b: (st.median(A.times(runs, b, 0)) / to - 1) * 100 if b else None
            rows.append((k[1][1:], {"B2": r(c.get("d64")), "B3": r(c.get(f"d{b3}")), "B4": r(c.get("model"))}))
        fig_c(rows, b3, os.path.join(a.out, "c-regret.svg"))
    print(f"figures -> {a.out}/")


if __name__ == "__main__":
    main()
