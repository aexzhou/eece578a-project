#!/usr/bin/env python3
"""Measure load-to-use latency L with bench/ptrchase (TODO Step 6).

    . scripts/env.sh
    scripts/measure_latency.py [--reps 5]

For each working-set size (L2-resident, L3-resident, DRAM) and page mode
(system THP, --nohuge), runs the chase pinned to $PIN_CPU under perf stat at
two hop counts and reports

    cycles/hop = (cycles(H2) - cycles(H1)) / (H2 - H1)

which cancels setup (allocation, shuffle, page faults, warm-up pass). The
median over --reps pairs is the value to put in config/<machine>.env as
L_CYCLES (the DRAM row, system THP: the same pages the benchmarks get).

Writes data/raw/latency-<MACHINE>/runs.csv (one row per process) and logs to
log/latency-<MACHINE>/. Refuses to run unless the machine is timing-ready
(same preflight as run_bench.py). Stdlib only.
"""
import argparse, csv, os, re, statistics as st, subprocess, sys, tempfile
from datetime import datetime, timezone
import runlog

SIZES = [("L2", 1), ("L3", 12), ("DRAM", 1024)]   # MiB of nodes; L2 = 1.25 MiB, L3 = 25 MiB
H1, H2 = 20_000_000, 60_000_000


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    machine = os.environ.get("MACHINE") or sys.exit("source scripts/env.sh first")
    cpu = os.environ.get("PIN_CPU", "2")
    logdir = runlog.start(f"latency-{machine}", "measure_latency")
    probs = runlog.preflight(cpu, True)
    for p in probs:
        print(f"NOT READY: {p}", file=sys.stderr)
    if probs and not a.force:
        sys.exit("refusing to time; fix the above or pass --force")

    repo = runlog.REPO
    exe = os.path.join(os.environ["BUILD"], "ptrchase")
    src = os.path.join(repo, "bench", "ptrchase", "ptrchase.c")
    subprocess.run([os.environ["CC"], "-O2", src, "-o", exe], check=True)
    out_dir = os.path.join(repo, "data", "raw", f"latency-{machine}")
    os.makedirs(out_dir, exist_ok=True)
    csv_path = os.path.join(out_dir, "runs.csv")
    fields = ["machine", "level", "mib", "nohuge", "rep", "hops", "cycles", "ns_per_hop", "repo_commit", "utc"]
    new = not os.path.exists(csv_path)
    commit = runlog._git("rev-parse", "--short", "HEAD") + ("-dirty" if runlog.code_dirty() else "")

    def one(mib, hops, nohuge, rep):
        po = tempfile.mktemp(suffix=".perf")
        cmd = ["taskset", "-c", cpu, "perf", "stat", "-x,", "-o", po, "-e", "cycles", "--",
               exe, str(mib), str(hops), str(1000 + rep)] + (["--nohuge"] if nohuge else [])
        r = subprocess.run(cmd, capture_output=True, text=True, check=True)
        cyc = next(int(l.split(",")[0]) for l in open(po) if "cycles" in l and "cpu_atom" not in l
                   and l.split(",")[0].isdigit())
        os.unlink(po)
        ns = float(re.search(r"ns_per_hop=([0-9.]+)", r.stdout).group(1))
        return cyc, ns

    results = {}
    with open(csv_path, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        if new:
            w.writeheader()
        for level, mib in SIZES:
            for nohuge in (False, True):
                per = []
                for rep in range(a.reps):
                    c1, n1 = one(mib, H1, nohuge, rep)
                    c2, n2 = one(mib, H2, nohuge, rep)
                    per.append(((c2 - c1) / (H2 - H1), n2))
                    for hops, c, n in ((H1, c1, n1), (H2, c2, n2)):
                        w.writerow(dict(machine=machine, level=level, mib=mib, nohuge=int(nohuge), rep=rep,
                                        hops=hops, cycles=c, ns_per_hop=n, repo_commit=commit,
                                        utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))
                    fh.flush()
                cph = [p[0] for p in per]
                results[(level, nohuge)] = (st.median(cph), min(cph), max(cph), st.median(p[1] for p in per))
                print(f"{level:4} {mib:5} MiB {'4K ' if nohuge else 'THP'}: "
                      f"{results[(level, nohuge)][0]:7.1f} cycles/hop (range {min(cph):.1f}-{max(cph):.1f}), "
                      f"{results[(level, nohuge)][3]:6.2f} ns/hop")
    print(f"\nL_CYCLES for config/{machine}: {results[('DRAM', False)][0]:.0f}  (DRAM, system THP mode)")


if __name__ == "__main__":
    runlog.main(main)
