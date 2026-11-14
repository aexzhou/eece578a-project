#!/usr/bin/env python3
"""Summarise a batch: median, IQR, min-max per binary, and speedup over the
`no` (B0) build of the same benchmark and input, with a bootstrap 95% interval.

    scripts/summarize.py data/raw/phase0/runs.csv [--md]

Stdlib only. --md prints a Markdown table ready for the check-in.
"""
import argparse, csv, random, statistics as st, sys
from collections import defaultdict


def q(xs, p):
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def boot_ratio(base, x, n=4000, seed=1):
    rng = random.Random(seed)
    rs = sorted(st.median(rng.choices(base, k=len(base))) / st.median(rng.choices(x, k=len(x)))
                for _ in range(n))
    return rs[int(0.025 * n)], rs[int(0.975 * n) - 1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--md", action="store_true")
    a = ap.parse_args()

    rows = list(csv.DictReader(open(a.csv)))
    if not rows:
        sys.exit("empty CSV")
    g = defaultdict(list)
    meta = {}
    for r in rows:
        k = (r["machine"], r["binary"])
        g[k].append(r)
        meta[k] = (r["benchmark"], r["input"], r["config"], r["d"])

    out = []
    for k in sorted(g, key=lambda k: (meta[k][0], meta[k][1], meta[k][2] != "no", k[1])):
        rs = g[k]
        t = [float(r["seconds"]) for r in rs]
        bench, inp, cfg, d = meta[k]
        base_k = next((b for b in g if b[0] == k[0] and meta[b][:3] == (bench, inp, "no")), None)
        sp = lo = hi = None
        if base_k and base_k != k:
            tb = [float(r["seconds"]) for r in g[base_k]]
            sp = st.median(tb) / st.median(t)
            lo, hi = boot_ratio(tb, t)
        ins = [int(r["instructions"]) for r in rs if r["instructions"]]
        cyc = [int(r["cycles"]) for r in rs if r["cycles"]]
        llc = [int(r["llc_load_misses"]) for r in rs if r["llc_load_misses"]]
        mpki = st.median(l / i * 1000 for l, i in zip(llc, ins)) if llc and ins else None
        ipc = st.median(i / c for i, c in zip(ins, cyc)) if ins and cyc else None
        out.append(dict(machine=k[0], binary=k[1], n=len(t), median=st.median(t),
                        q1=q(t, .25), q3=q(t, .75), mn=min(t), mx=max(t),
                        cv=(st.stdev(t) / st.mean(t) * 100) if len(t) > 1 else 0.0,
                        speedup=sp, lo=lo, hi=hi,
                        ins=st.median(ins) if ins else None, ipc=ipc, mpki=mpki))

    if a.md:
        print("| Binary | n | Median (s) | IQR (s) | Min–max (s) | Speedup vs -O3 [95% CI] | Instr. (×10⁹) | LLC MPKI |")
        print("|---|---|---|---|---|---|---|---|")
        for o in out:
            sp = f"{o['speedup']:.3f} [{o['lo']:.3f}, {o['hi']:.3f}]" if o["speedup"] else "—"
            ins = f"{o['ins']/1e9:.2f}" if o["ins"] else "—"
            mpki = f"{o['mpki']:.2f}" if o["mpki"] is not None else "—"
            print(f"| {o['binary']} | {o['n']} | {o['median']:.3f} | {o['q1']:.3f}–{o['q3']:.3f} | "
                  f"{o['mn']:.3f}–{o['mx']:.3f} | {sp} | {ins} | {mpki} |")
    else:
        for o in out:
            sp = f"speedup {o['speedup']:.3f} [{o['lo']:.3f},{o['hi']:.3f}]" if o["speedup"] else ""
            print(f"{o['machine']:6} {o['binary']:24} n={o['n']:2} median={o['median']:.3f}s "
                  f"IQR={o['q1']:.3f}-{o['q3']:.3f} range={o['mn']:.3f}-{o['mx']:.3f} "
                  f"CV={o['cv']:.1f}% {sp}"
                  + (f" IPC={o['ipc']:.2f}" if o["ipc"] else "")
                  + (f" MPKI={o['mpki']:.2f}" if o["mpki"] is not None else ""))
        # Flag instruction overhead between man and no builds (feeds C5 later).
        by = {(o["machine"], o["binary"]): o for o in out}
        for o in out:
            m = o["binary"].split("-")
            if len(m) >= 3 and m[2] != "no" and o["ins"]:
                b = by.get((o["machine"], f"{m[0]}-{m[1]}-no"))
                if b and b["ins"]:
                    print(f"  {o['binary']}: dynamic instructions +{(o['ins']/b['ins']-1)*100:.1f}% vs -O3 (whole program)")


if __name__ == "__main__":
    main()
