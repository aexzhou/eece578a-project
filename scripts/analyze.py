#!/usr/bin/env python3
"""The numbers behind the report: C1-C5 table, plateau (C2), regret with a
split-half oracle (Step 11) and the working-set table (Step 12, H2).

    scripts/analyze.py data/raw/sweep2/runs.csv [more.csv ...] [--md out.md]

Rows from all CSVs given are pooled per (machine, binary); pass only batches
timed under the same machine state. Stdlib only.

Definitions (fixed before looking at sweep 2; see work/overnight-notes.md):
* speedup(cfg) = median(B0) / median(cfg); 95% CI by bootstrap (4000
  resamples, each config's runs resampled independently).
* geomean over kernels of per-kernel speedups; its CI resamples every kernel.
* plateau (C2): every pass distance d whose speedup CI overlaps the CI of the
  best d (best = highest median speedup).
* regret (Step 11): oracle d = argmin over the candidate set of the median time
  on ODD run indices; every policy is then scored on EVEN run indices:
  regret = median_even(policy) / median_even(oracle) - 1. Candidates = all
  fixed pass distances plus the model build, so regret is never negative by
  construction on the selection half. Policies:
    B2 = pass at d = 64 (A&J's c)
    B3 = the single fixed d with the best geomean over kernels (chosen on odd runs)
    B4 = the model's d (the `model` build)
"""
import argparse, csv, math, os, random, re, statistics as st, sys
from collections import defaultdict

NBOOT = 4000


def load(paths):
    runs = defaultdict(list)     # binary -> [(run_idx, seconds)]
    meta, counters = {}, defaultdict(list)
    for p in paths:
        for r in csv.DictReader(open(p)):
            b = r["binary"]
            runs[b].append((int(r["run"]), float(r["seconds"])))
            meta[b] = (r["benchmark"], r["input"], r["config"], r["d"])
            if r["instructions"]:
                counters[b].append((int(r["instructions"]), int(r["cycles"] or 0),
                                    int(r["llc_load_misses"] or 0)))
    return runs, meta, counters


def boot_ci(stat, samples, rng, n=NBOOT):
    """stat(list_of_resampled_lists) over independent resamples of each list."""
    vals = sorted(stat([rng.choices(s, k=len(s)) for s in samples]) for _ in range(n))
    return vals[int(0.025 * n)], vals[int(0.975 * n) - 1]


def times(runs, b, half=None):
    return [t for i, t in runs[b] if half is None or i % 2 == half]


def kernels(meta):
    """(benchmark, input) pairs; inputs in natural order (mb w0, w4, w16, w64)."""
    num = lambda i: int(re.sub(r"\D", "", i) or 0)
    return sorted({(m[0], m[1]) for m in meta.values()}, key=lambda k: (k[0], num(k[1]), k[1]))


def name(meta, k, cfg, d=None):
    for b, m in meta.items():
        if (m[0], m[1]) == k and m[2] == cfg and (d is None or m[3] == str(d)):
            return b
    return None


def pass_ds(meta, k):
    return sorted(int(m[3]) for b, m in meta.items() if (m[0], m[1]) == k and m[2] == "port" and m[3])


# The hot loop of each kernel: the model's d reported for a kernel is the one
# chosen for this loop (other prefetched loops are cold, e.g. CG's makea).
HOT = {"is": "is.c:392", "cg": "cg.c:423", "randacc": "randacc.c:125", "mb": "mb.c:63"}


def model_d(binary, build_dir):
    """The d the model chose for the kernel's hot loop, from <binary>.remarks:
    in the build directory if present, else the committed copy in
    data/raw/remarks-<machine>/ (so a clean clone can regenerate the figures)."""
    if not binary:
        return None
    txt = None
    for d in (build_dir, f"data/raw/remarks-{os.path.basename(os.path.normpath(build_dir))}"):
        try:
            txt = open(f"{d}/{binary}.remarks").read()
            break
        except OSError:
            pass
    if txt is None:
        return None
    hot = HOT.get(binary.split("-")[0], "")
    ds = [int(m) for m in re.findall(re.escape(hot) + r":\d+: remark: distance: d=(\d+)", txt)]
    return ds or None


def speedup(runs, base, b, rng):
    tb, t = times(runs, base), times(runs, b)
    sp = st.median(tb) / st.median(t)
    lo, hi = boot_ci(lambda s: st.median(s[0]) / st.median(s[1]), [tb, t], rng)
    return sp, lo, hi


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv", nargs="+")
    ap.add_argument("--build", default="build/adl", help="for the model's chosen d (.cmd files)")
    ap.add_argument("--md", help="also write the tables as Markdown here")
    ap.add_argument("--summary", help="write per-binary median, IQR, min, max, n (Step 5) to this CSV")
    a = ap.parse_args()
    rng = random.Random(1)
    runs, meta, counters = load(a.csv)
    out = []
    P = lambda s="": (print(s), out.append(s))

    if a.summary:
        with open(a.summary, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["benchmark", "input", "config", "d", "binary", "n", "median_s", "q1_s", "q3_s", "min_s", "max_s"])
            for b in sorted(runs, key=lambda b: (meta[b][0], meta[b][1], meta[b][2], int(meta[b][3] or 0))):
                t = sorted(x for _, x in runs[b])
                q = st.quantiles(t, n=4) if len(t) > 1 else [t[0]] * 3
                w.writerow([*meta[b], b, len(t), f"{st.median(t):.6f}", f"{q[0]:.6f}", f"{q[2]:.6f}",
                            f"{t[0]:.6f}", f"{t[-1]:.6f}"])
        print(f"wrote {a.summary}", file=sys.stderr)

    ks = kernels(meta)
    # ---- per-kernel speedups (C1, C3, C5) -----------------------------------
    P("## Speedup over -O3 (median ratio, bootstrap 95% CI)\n")
    P("| Kernel | ldp | manual d64 | pass d64 | pass nostride d64 | model (d) | instr. pass d64 / B0 | instr. manual / B0 |")
    P("|---|---|---|---|---|---|---|---|")
    per = {}
    for k in ks:
        base = name(meta, k, "no")
        if not base:
            continue
        row = {}
        for label, cfg, d in [("ldp", "ldp", None), ("man", "man", 64), ("p64", "port", 64),
                              ("ns64", "port-nostride", 64), ("model", "model", None)]:
            b = name(meta, k, cfg, d) if d else name(meta, k, cfg, "")
            row[label] = (b, speedup(runs, base, b, rng)) if b else (None, None)
        per[k] = row

        def f(x):
            return f"{x[1][0]:.3f} [{x[1][1]:.3f}, {x[1][2]:.3f}]" if x[1] else "—"

        def ins(b):
            if not b or not counters[b] or not counters[base]:
                return "—"
            return f"{st.median(c[0] for c in counters[b]) / st.median(c[0] for c in counters[base]):.2f}×"
        md = model_d(row["model"][0], a.build) if row["model"][0] else None
        mtxt = f(row["model"]) + (f" (d={','.join(map(str, sorted(set(md))))})" if md else "")
        P(f"| {k[0]}-{k[1]} | {f(row['ldp'])} | {f(row['man'])} | {f(row['p64'])} | {f(row['ns64'])} | "
          f"{mtxt} | {ins(row['p64'][0])} | {ins(row['man'][0])} |")

    # geomeans
    P("\n## Geomean over kernels\n")
    P("| Config | geomean speedup [95% CI] | kernels |")
    P("|---|---|---|")
    for label, desc in [("p64", "pass d=64 (B2)"), ("man", "manual d=64"), ("ldp", "LoopDataPrefetch (B1)"),
                        ("ns64", "pass indirect-only d=64"), ("model", "model (B4)")]:
        pairs = [(name(meta, k, "no"), per[k][label][0]) for k in per if per[k][label][0]]
        kn = [f"{k[0]}-{k[1]}" for k in per if per[k][label][0]]
        if not pairs:
            continue
        samples = [s for bb, b in pairs for s in (times(runs, bb), times(runs, b))]

        def gm(ss):
            return math.exp(st.mean(math.log(st.median(ss[2 * i]) / st.median(ss[2 * i + 1]))
                                    for i in range(len(ss) // 2)))
        g = gm(samples)
        lo, hi = boot_ci(gm, samples, rng, n=2000)
        P(f"| {desc} | {g:.3f} [{lo:.3f}, {hi:.3f}] | {', '.join(kn)} |")

    # ---- C2: plateau ----------------------------------------------------------
    P("\n## Distance curve and plateau (C2)\n")
    P("| Kernel | best d | speedup at best | plateau (CI overlaps best) | d=64 on plateau? |")
    P("|---|---|---|---|---|")
    curves = {}
    for k in ks:
        base = name(meta, k, "no")
        ds = pass_ds(meta, k)
        if not base or not ds:
            continue
        c = {d: speedup(runs, base, name(meta, k, "port", d), rng) for d in ds}
        curves[k] = c
        best = max(c, key=lambda d: c[d][0])
        plateau = [d for d in ds if c[d][2] >= c[best][1]]
        P(f"| {k[0]}-{k[1]} | {best} | {c[best][0]:.3f} [{c[best][1]:.3f}, {c[best][2]:.3f}] | "
          f"{', '.join(map(str, plateau))} | {'yes' if 64 in plateau else 'no'} |")

    # ---- Step 11: split-half regret ------------------------------------------
    P("\n## Regret, split-half oracle (choose on odd runs, score on even runs)\n")
    cand = {}
    for k in ks:
        ds = pass_ds(meta, k)
        if not ds:
            continue
        c = {f"d{d}": name(meta, k, "port", d) for d in ds}
        m = name(meta, k, "model", "")
        if m:
            c["model"] = m
        cand[k] = c
    # B3: fixed d with best geomean speedup over kernels, on odd runs
    common = sorted(set.intersection(*[set(pass_ds(meta, k)) for k in cand])) if cand else []

    def gm_odd(d):
        return math.exp(st.mean(math.log(st.median(times(runs, name(meta, k, "no"), 1)) /
                                         st.median(times(runs, name(meta, k, "port", d), 1))) for k in cand))
    b3 = max(common, key=gm_odd) if common else None
    P(f"B3 (best single fixed d over all kernels, odd runs): d={b3}\n")
    P("| Kernel | oracle (odd runs) | model d | regret B2 (d=64) | regret B3 (d=%s) | regret B4 (model) |" % b3)
    P("|---|---|---|---|---|---|")
    for k, c in cand.items():
        orc = min(c, key=lambda x: st.median(times(runs, c[x], 1)))
        to = times(runs, c[orc], 0)

        def reg(b):
            if not b:
                return "—"
            tb = times(runs, b, 0)
            r = st.median(tb) / st.median(to) - 1
            lo, hi = boot_ci(lambda s: st.median(s[0]) / st.median(s[1]) - 1, [tb, to], rng)
            return f"{r * 100:+.1f}% [{lo * 100:+.1f}, {hi * 100:+.1f}]"
        md = model_d(c["model"], a.build) if "model" in c else None
        P(f"| {k[0]}-{k[1]} | {orc} | {','.join(map(str, sorted(set(md)))) if md else '—'} | "
          f"{reg(c.get('d64'))} | {reg(c.get(f'd{b3}'))} | {reg(c.get('model'))} |")

    # ---- Step 12 H2: working sets --------------------------------------------
    P("\n## Working set of the indirectly accessed array (H2)\n")
    P("L2 = 1.25 MiB per P-core, LLC = 25 MiB (i7-12700KF).\n")
    P("| Kernel | indirect target | elements × bytes | size | fits in |")
    P("|---|---|---|---|---|")
    for kern, tgt, n, sz in WORKING_SETS:
        mib = n * sz / 2**20
        where = "L2" if mib <= 1.25 else "LLC" if mib <= 25 else "DRAM only"
        P(f"| {kern} | {tgt} | {n:,} × {sz} | {mib:.2f} MiB | {where} |")

    if a.md:
        open(a.md, "w").write("\n".join(out) + "\n")
        print(f"\nwrote {a.md}", file=sys.stderr)


# From the sources (A&J artifact, npbparams.h / randacc / mb.c), not guesses:
#   IS class B: MAX_KEY = 2^21 -> key_buff1 has MAX_KEY ints; class C: 2^23.
#   CG class B: NA = 75000 -> p[] (gathered vector) has NA+2 doubles.
#   RandomAccess 100000000 bytes -> TableSize 2^23 u64.
#   mb: A has 2^25 u64.
WORKING_SETS = [
    ("IS-B", "key_buff1[key]", 2**21, 4),
    ("IS-C", "key_buff1[key]", 2**23, 4),
    ("CG-B", "p[colidx[k]]", 75002, 8),
    ("RandomAccess", "Table[ran & mask]", 2**23, 8),
    ("mb", "A[B[j]]", 2**25, 8),
]

if __name__ == "__main__":
    main()
