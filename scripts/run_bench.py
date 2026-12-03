#!/usr/bin/env python3
"""Harness v1: time benchmark binaries and append one CSV row per run.

    scripts/run_bench.py --batch phase0 --runs 10 --cpu 2 --perf \
        build/adl/is-B-no build/adl/is-B-man-d64 build/adl/cg-B-no build/adl/cg-B-man-d64

* Runs are randomised and interleaved across binaries (seeded, seed logged), so
  thermal or frequency drift cannot line up with one configuration.
* Resumable: (batch, machine, binary, run) rows already in the CSV are skipped,
  so a crashed or interrupted batch continues where it stopped.
* Aborts on the first failed verification and writes no row for it.
* --perf wraps each run in `perf stat` (Linux). On the hybrid i7-12700KF perf
  splits events into cpu_core and cpu_atom; cpu_atom counts near zero confirm
  that pinning held, and the script warns if they are not.

Binary names follow build_nas.sh: <bench>-<class>-<config>[-d<N>].
Stdlib only.
"""
import argparse, csv, hashlib, json, os, random, re, shutil, subprocess, sys, tempfile, time
from datetime import datetime, timezone

# Per-benchmark output parsing: (regex for the kernel time, completion test,
# signature extractor or None).
# IS: "time : X" is clock() around the timed iterations (CPU time, 6 decimals).
#     c_print_results' "Time in seconds" is timer_read() on a timer that IS
#     never starts, so it is NOT used. IS verifies itself: failure shows up as
#     "Failed partial verification" or "keys out of sort".
# CG: "Time in seconds" is wall time from gettimeofday (2 decimals).
#     A&J's CG runs 10 power iterations, not class B's 75, so NAS's zeta check
#     never passes (and prints nothing). Instead the per-iteration ||r|| and
#     zeta lines are the signature: every build must reproduce the -O3 (`no`)
#     build's lines exactly. Prefetching changes no arithmetic, so a mismatch
#     means a miscompile.
CG_ITER = re.compile(r"^\s+(\d+)\s+([-+0-9.eE]+)\s*([-+0-9.eE]+)\s*$", re.M)
PARSERS = {
    "is": (re.compile(r"^time : ([0-9.]+)", re.M),
           lambda o: "IS Benchmark Completed" in o and "Failed" not in o and "out of sort" not in o,
           None),
    "cg": (re.compile(r"Time in seconds =\s+([0-9.]+)"),
           lambda o: "Benchmark completed" in o and len(CG_ITER.findall(o)) > 0,
           lambda o: "\n".join(" ".join(t) for t in CG_ITER.findall(o))),
}

FIELDS = ["batch", "machine", "benchmark", "input", "config", "d", "binary", "run",
          "seconds", "wall_total_s", "instructions", "cycles", "llc_load_misses",
          "atom_instructions", "cpu", "binary_sha", "repo_commit", "utc"]

NAME = re.compile(r"^(?P<bench>[a-z0-9]+)-(?P<input>[A-Za-z0-9]+)-(?P<config>[a-z-]+?)(?:-d(?P<d>\d+))?$")


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()[:12]


def git_commit(repo):
    try:
        c = subprocess.run(["git", "-C", repo, "rev-parse", "--short", "HEAD"],
                           capture_output=True, text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", repo, "diff", "--quiet"]).returncode != 0
        return c + ("-dirty" if dirty else "")
    except Exception:
        return "nogit"


def parse_perf(path):
    """perf stat -x, output -> dict. Keeps cpu_core (or plain) and cpu_atom apart."""
    out = {}
    if not os.path.exists(path):
        return out
    for line in open(path):
        if not line.strip() or line.startswith("#"):
            continue
        f = line.strip().split(",")
        if len(f) < 3:
            continue
        val, ev = f[0], f[2]
        try:
            v = int(float(val))
        except ValueError:          # <not counted> / <not supported>
            v = None
        atom = "cpu_atom" in ev
        if "instructions" in ev:
            out["atom_instructions" if atom else "instructions"] = v
        elif "cycles" in ev and not atom:
            out["cycles"] = v
        elif "LLC-load-misses" in ev and not atom:
            out["llc_load_misses"] = v
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("binaries", nargs="+")
    ap.add_argument("--batch", required=True)
    ap.add_argument("--runs", type=int, default=10)
    ap.add_argument("--warmup", type=int, default=1, help="untimed runs per binary first")
    ap.add_argument("--cpu", default=os.environ.get("PIN_CPU"), help="taskset CPU (Linux)")
    ap.add_argument("--perf", action="store_true", help="wrap in perf stat (Linux)")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--csv", default=None, help="default data/raw/<batch>/runs.csv")
    a = ap.parse_args()

    repo = os.environ.get("REPO") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    machine = os.environ.get("MACHINE", "unknown")
    csv_path = a.csv or os.path.join(repo, "data", "raw", a.batch, "runs.csv")
    os.makedirs(os.path.dirname(csv_path), exist_ok=True)
    commit = git_commit(repo)

    bins = []
    for b in a.binaries:
        p = os.path.abspath(b)
        m = NAME.match(os.path.basename(p))
        if not m or m["bench"] not in PARSERS:
            sys.exit(f"cannot parse benchmark from name {os.path.basename(p)}")
        bins.append((p, m.groupdict(), sha(p)))

    done = set()
    if os.path.exists(csv_path):
        for row in csv.DictReader(open(csv_path)):
            done.add((row["batch"], row["machine"], row["binary"], int(row["run"])))

    vpath = os.path.join(os.path.dirname(bins[0][0]), "verified.txt")
    verified = dict(reversed(l.split()) for l in open(vpath)) if os.path.exists(vpath) else {}
    bad = [os.path.basename(p) for p, _, h in bins if verified.get(os.path.basename(p)) != h]
    if bad:
        sys.exit(f"[harness] not verified (run scripts/check_correct.sh): {' '.join(bad)}")
    
    seed = a.seed if a.seed is not None else int(time.time())
    jobs = [(p, meta, h, r) for (p, meta, h) in bins for r in range(a.runs)
            if (a.batch, machine, os.path.basename(p), r) not in done]
    random.Random(seed).shuffle(jobs)
    print(f"[harness] {len(jobs)} runs to do ({len(bins)*a.runs - len(jobs)} already in {csv_path}), seed={seed}")
    with open(os.path.join(os.path.dirname(csv_path), "seeds.log"), "a") as s:
        s.write(f"{datetime.now(timezone.utc).isoformat()} seed={seed} jobs={len(jobs)}\n")

    use_perf = a.perf and shutil.which("perf") is not None
    if a.perf and not use_perf:
        print("[harness] perf not found; running without counters", file=sys.stderr)
    pin = ["taskset", "-c", str(a.cpu)] if a.cpu and shutil.which("taskset") else []
    if a.cpu and not pin:
        print("[harness] taskset not available; NOT pinned", file=sys.stderr)
    events = "instructions,cycles,LLC-load-misses"

    ref_path = os.path.join(repo, "data", "raw", f"references-{machine}.json")
    refs = json.load(open(ref_path)) if os.path.exists(ref_path) else {}

    def check_signature(path, meta, out):
        """Compare against the -O3 build's signature; set it from a `no` build."""
        sig_fn = PARSERS[meta["bench"]][2]
        if sig_fn is None:
            return True
        key = f"{meta['bench']}-{meta['input']}"
        sig = sig_fn(out)
        if meta["config"] == "no":
            if key not in refs:
                refs[key] = sig
                json.dump(refs, open(ref_path, "w"), indent=1)
                print(f"[harness] reference output for {key} recorded from {os.path.basename(path)}")
            return refs[key] == sig
        if key not in refs:
            base = os.path.join(os.path.dirname(path), f"{key}-no")
            if not os.path.exists(base):
                sys.exit(f"[harness] no reference output for {key}: build {base} first")
            pr0, _, _ = run_once(base)
            check_signature(base, dict(meta, config="no"), pr0.stdout + pr0.stderr)
        return refs[key] == sig

    def run_once(path):
        perf_out = tempfile.NamedTemporaryFile(delete=False, suffix=".perf").name
        cmd = pin + (["perf", "stat", "-x,", "-o", perf_out, "-e", events, "--"] if use_perf else []) + [path]
        t0 = time.perf_counter()
        pr = subprocess.run(cmd, capture_output=True, text=True, cwd=os.path.dirname(path))
        wall = time.perf_counter() - t0
        counters = parse_perf(perf_out) if use_perf else {}
        os.unlink(perf_out)
        return pr, wall, counters

    if a.warmup:
        for (p, meta, h) in bins:
            if any(j[0] == p for j in jobs):
                for _ in range(a.warmup):
                    pr, _, _ = run_once(p)
                    if meta["config"] == "no":   # lets the reference exist before shuffled runs
                        check_signature(p, meta, pr.stdout + pr.stderr)

    new = not os.path.exists(csv_path)
    with open(csv_path, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        if new:
            w.writeheader()
        for i, (p, meta, h, r) in enumerate(jobs, 1):
            pr, wall, cnt = run_once(p)
            out = pr.stdout + pr.stderr
            rx, ok, _ = PARSERS[meta["bench"]]
            m = rx.search(out)
            if pr.returncode != 0 or not ok(out) or not m or not check_signature(p, meta, out):
                log = os.path.join(os.path.dirname(csv_path), f"FAILED-{os.path.basename(p)}-r{r}.log")
                open(log, "w").write(out)
                sys.exit(f"[harness] ABORT: {os.path.basename(p)} run {r} failed verification, "
                         f"output differs from -O3, or no time found (rc={pr.returncode}); "
                         f"output in {log}")
            ins, atom = cnt.get("instructions"), cnt.get("atom_instructions")
            if ins and atom and atom > 0.01 * ins:
                print(f"[harness] WARNING: {atom} instructions on E-cores; pinning leaked", file=sys.stderr)
            w.writerow({
                "batch": a.batch, "machine": machine, "benchmark": meta["bench"],
                "input": meta["input"], "config": meta["config"], "d": meta["d"] or "",
                "binary": os.path.basename(p), "run": r, "seconds": m.group(1),
                "wall_total_s": f"{wall:.4f}", "instructions": ins if ins is not None else "",
                "cycles": cnt.get("cycles", ""), "llc_load_misses": cnt.get("llc_load_misses", ""),
                "atom_instructions": atom if atom is not None else "", "cpu": a.cpu or "",
                "binary_sha": h, "repo_commit": commit,
                "utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            })
            fh.flush()
            print(f"[{i}/{len(jobs)}] {os.path.basename(p)} run {r}: {m.group(1)} s (process {wall:.2f} s)")
    print(f"[harness] done -> {csv_path}")


if __name__ == "__main__":
    main()