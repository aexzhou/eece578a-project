#!/usr/bin/env python3
"""Harness v1: time benchmark binaries and append one CSV row per run.

    scripts/run_bench.py --batch phase0 --runs 10 --cpu 2 --perf \
        build/adl/is-B-no build/adl/is-B-man-d64 build/adl/cg-B-no build/adl/cg-B-man-d64

* Runs are randomised and interleaved across binaries (seeded, seed logged), so
  thermal or frequency drift cannot line up with one configuration.
* Resumable: (batch, machine, binary, run) rows already in the CSV are skipped,
  so a crashed or interrupted batch continues where it stopped.
* Aborts on the first failed verification and writes no row for it.
* Logs every launch to log/<batch>/run_bench-<UTC>.log (scripts/runlog.py):
  command line, git state, config, machine snapshot, every run, and how the
  launch ended. Failed runs' output goes to log/<batch>/FAILED-*.log.
* Refuses to start unless the machine is timing-ready (prep_machine1.sh on,
  perf works, code committed) and its settings match the batch's first launch
  (log/<batch>/settings.json). Aborts if the settings change mid-sweep.
  --force overrides both checks; the log records that it was used.
* --perf wraps each run in `perf stat` (Linux). On the hybrid i7-12700KF perf
  splits events into cpu_core and cpu_atom; cpu_atom counts near zero confirm
  that pinning held, and the script warns if they are not.

Binary names follow build_nas.sh: <bench>-<class>-<config>[-d<N>].
Stdlib only.
"""
import argparse, csv, hashlib, json, os, random, re, shutil, subprocess, sys, tempfile, time
import runlog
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
#     means a miscompile. The reference lives in data/raw/references-<machine>.json,
#     keyed by <bench>-<class> and tied to the `no` binary's sha: rebuilding
#     `no` re-records it (||r|| is roundoff-level and shifts with any codegen change).
CG_ITER = re.compile(r"^\s+(\d+)\s+([-+0-9.eE]+)\s*([-+0-9.eE]+)\s*$", re.M)
PARSERS = {
    "is": (re.compile(r"^time : ([0-9.]+)", re.M),
           lambda o: "IS Benchmark Completed" in o and "Failed" not in o and "out of sort" not in o,
           None),
    "cg": (re.compile(r"Time in seconds =\s+([0-9.]+)"),
           lambda o: "Benchmark completed" in o and len(CG_ITER.findall(o)) > 0,
           lambda o: "\n".join(" ".join(t) for t in CG_ITER.findall(o))),
    # RandomAccess through bench/randacc-driver.c: "time : X" is wall time of
    # table init + updates; the table checksum must match the -O3 build's.
    "randacc": (re.compile(r"^time : ([0-9.]+)", re.M),
                lambda o: "randacc completed" in o,
                lambda o: "\n".join(re.findall(r"^(?:table_words|checksum) .*$", o, re.M))),
    # Microbenchmark (bench/microbench): same contract as randacc.
    "mb": (re.compile(r"^time : ([0-9.]+)", re.M),
           lambda o: "mb completed" in o,
           lambda o: "\n".join(re.findall(r"^checksum .*$", o, re.M))),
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
        dirty = runlog.code_dirty()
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
        atom = "cpu_atom" in ev
        try:
            v = int(float(val))
        except ValueError:          # <not counted> / <not supported>
            # A cpu_atom event is <not counted> when the process never ran on an
            # E-core: that is pinning working, so record 0. Elsewhere it is missing data.
            v = 0 if atom and val.strip() == "<not counted>" else None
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
    ap.add_argument("--force", action="store_true",
                    help="time even if the machine is not timing-ready or its settings "
                         "differ from this batch's first launch (recorded in the log)")
    a = ap.parse_args()
    logdir = runlog.start(a.batch, "run_bench")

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
        sys.exit(f"[harness] not verified (run scripts/check_correct.py): {' '.join(bad)}")

    seed = a.seed if a.seed is not None else int(time.time())
    jobs = [(p, meta, h, r) for (p, meta, h) in bins for r in range(a.runs)
            if (a.batch, machine, os.path.basename(p), r) not in done]
    random.Random(seed).shuffle(jobs)
    print(f"[harness] {len(jobs)} runs to do ({len(bins)*a.runs - len(jobs)} already in {csv_path}), seed={seed}")

    use_perf = a.perf and shutil.which("perf") is not None
    if a.perf and not use_perf:
        print("[harness] perf not found; running without counters", file=sys.stderr)
    pin = ["taskset", "-c", str(a.cpu)] if a.cpu and shutil.which("taskset") else []
    if a.cpu and not pin:
        print("[harness] taskset not available; NOT pinned", file=sys.stderr)
    events = "instructions,cycles,LLC-load-misses"

    # Is the machine in the state this batch must be timed in?
    problems = runlog.preflight(a.cpu, use_perf)
    diffs, settings_path, settings_now = runlog.batch_settings(logdir, a.cpu)
    for p_ in problems:
        print(f"[harness] NOT READY: {p_}", file=sys.stderr)
    for d_ in diffs:
        print(f"[harness] DIFFERS from this batch's first launch ({settings_path}): {d_}",
              file=sys.stderr)
    if problems or diffs:
        if not a.force:
            sys.exit("[harness] refusing to time; fix the above or pass --force")
        print("[harness] WARNING: --force given; timing anyway", file=sys.stderr)
    if jobs:
        runlog.save_batch_settings(settings_path, settings_now)
    with open(os.path.join(os.path.dirname(csv_path), "seeds.log"), "a") as s:
        s.write(f"{datetime.now(timezone.utc).isoformat()} seed={seed} jobs={len(jobs)}\n")
    start_state = runlog.timing_state(a.cpu)

    ref_path = os.path.join(repo, "data", "raw", f"references-{machine}.json")
    refs = json.load(open(ref_path)) if os.path.exists(ref_path) else {}

    def check_signature(path, meta, out):
        """Compare against the -O3 (`no`) build's signature.

        Each reference stores the sha of the `no` binary it came from. When that
        binary is rebuilt (sha differs, or a pre-sha entry), the reference is
        re-recorded from the current `no` binary, so a stale one never fails a run.
        """
        sig_fn = PARSERS[meta["bench"]][2]
        if sig_fn is None:
            return True
        key = f"{meta['bench']}-{meta['input']}"
        sig = sig_fn(out)
        base = path if meta["config"] == "no" else os.path.join(os.path.dirname(path), f"{key}-no")
        if not os.path.exists(base):
            sys.exit(f"[harness] no reference output for {key}: build {base} first")
        base_sha = sha(base)
        ref = refs.get(key)
        if not isinstance(ref, dict) or ref.get("sha") != base_sha:
            if meta["config"] == "no":
                base_sig = sig
            else:
                pr0, _, _ = run_once(base)
                out0 = pr0.stdout + pr0.stderr
                if pr0.returncode != 0 or not PARSERS[meta["bench"]][1](out0):
                    sys.exit(f"[harness] ABORT: reference build {os.path.basename(base)} "
                             f"did not complete (rc={pr0.returncode}); cannot record its signature")
                base_sig = sig_fn(out0)
            old = ref.get("sha") if isinstance(ref, dict) else ("none" if ref is None else "pre-sha")
            refs[key] = {"binary": os.path.basename(base), "sha": base_sha, "sig": base_sig,
                         "utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
            json.dump(refs, open(ref_path, "w"), indent=1)
            print(f"[harness] reference output for {key} recorded from "
                  f"{os.path.basename(base)} sha={base_sha} (previous: {old})")
        return refs[key]["sig"] == sig

    def run_once(path):
        perf_out = tempfile.NamedTemporaryFile(delete=False, suffix=".perf").name
        cmd = pin + (["perf", "stat", "-x,", "-o", perf_out, "-e", events, "--"] if use_perf else []) + [path]
        t0 = time.perf_counter()
        pr = subprocess.run(cmd, capture_output=True, text=True, cwd=os.path.dirname(path))
        wall = time.perf_counter() - t0
        counters = parse_perf(perf_out) if use_perf else {}
        if use_perf and counters.get("instructions") is None:
            counters["_raw"] = open(perf_out).read() if os.path.exists(perf_out) else "(no perf output)"
        if os.path.exists(perf_out):
            os.unlink(perf_out)
        return pr, wall, counters

    if a.warmup:
        for (p, meta, h) in bins:
            if any(j[0] == p for j in jobs):
                for _ in range(a.warmup):
                    pr, _, _ = run_once(p)
                    if pr.returncode != 0:
                        print(f"[harness] WARNING: warm-up of {os.path.basename(p)} exited "
                              f"rc={pr.returncode}", file=sys.stderr)
                    if meta["config"] == "no":   # lets the reference exist before shuffled runs
                        check_signature(p, meta, pr.stdout + pr.stderr)

    new = not os.path.exists(csv_path)
    with open(csv_path, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        if new:
            w.writeheader()
        t_loop, perf_warned, drift_warned = time.time(), False, False
        for i, (p, meta, h, r) in enumerate(jobs, 1):
            changed = runlog.drift(start_state, runlog.timing_state(a.cpu))
            if changed:
                if not a.force:
                    sys.exit("[harness] ABORT: machine settings changed mid-sweep: "
                             + "; ".join(changed) + f". {i-1} runs written; fix and relaunch to resume")
                if not drift_warned:
                    drift_warned = True
                    print("[harness] WARNING (--force): settings changed mid-sweep: "
                          + "; ".join(changed), file=sys.stderr)
            pr, wall, cnt = run_once(p)
            out = pr.stdout + pr.stderr
            rx, ok, _ = PARSERS[meta["bench"]]
            m = rx.search(out)
            if pr.returncode != 0 or not ok(out) or not m or not check_signature(p, meta, out):
                log = os.path.join(logdir, f"FAILED-{os.path.basename(p)}-r{r}.log")
                open(log, "w").write(out)
                print(f"[harness] last lines of {os.path.basename(p)} output:", file=sys.stderr)
                for line in out.splitlines()[-15:]:
                    print(f"    {line}", file=sys.stderr)
                sys.exit(f"[harness] ABORT: {os.path.basename(p)} run {r} failed verification, "
                         f"output differs from -O3, or no time found (rc={pr.returncode}); "
                         f"output in {log}")
            if "_raw" in cnt and not perf_warned:
                perf_warned = True
                print("[harness] WARNING: perf counted nothing; counter columns will be empty. "
                      "perf said:\n" + cnt["_raw"].rstrip(), file=sys.stderr)
            ins, atom = cnt.get("instructions"), cnt.get("atom_instructions")
            if atom and atom > 0.01 * (ins or 0):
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
            el = time.time() - t_loop
            eta = el / i * (len(jobs) - i) / 60
            temp = runlog.package_temp()
            print(f"[{i}/{len(jobs)}] {os.path.basename(p)} run {r}: {m.group(1)} s "
                  f"(process {wall:.2f} s)" + (f" pkg {temp}C" if temp is not None else "")
                  + f" eta {eta:.0f} min")
    print(f"[harness] done: {len(jobs)} runs -> {csv_path}")


if __name__ == "__main__":
    runlog.main(main)