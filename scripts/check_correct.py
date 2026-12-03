#!/usr/bin/env python3
"""Build every config, run each once untimed, compare with B0 (-O3).

    . scripts/env.sh
    scripts/check_correct.py              # all targets
    scripts/check_correct.py is:B cg:B    # only these

Binaries that pass go into build/$MACHINE/verified.txt as "<sha12> <name>".
run_bench.py refuses any binary not listed there with the same hash.
Exits 1 if anything failed. Stdlib only.

Each launch is logged to log/check_correct/check-<UTC>.log (scripts/runlog.py):
settings, every build command's output, PASS/FAIL, and the tail of any
failing binary's output (full output stays in build/$MACHINE/check/).
"""


# build every config
# run each once but with no timing
# compare with B0
# write build/$MACHINE/verified.txt
# run_bench.py refuses any binary that isnt listed in verified.txt.


import os, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_bench import PARSERS, sha   # same correctness rules and hash as the harness
import runlog

DISTS = [1, 2, 4, 8, 16, 32, 64, 128, 256]
TARGETS = ["is:B", "is:C", "cg:B", "randacc:100M", "mb:w0", "mb:w4", "mb:w16", "mb:w64"]
# The model configs need the machine constants; until L_CYCLES is measured
# (scripts/measure_latency.py) they are skipped.
MODEL = all(os.environ.get(v) for v in ("L_CYCLES", "IPF_ALPHA", "IPF_BETA"))
TIMEOUT = 300                            # seconds; a miscompile can loop forever

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.environ.get("BUILD") or sys.exit("source scripts/env.sh first")
LOGS = os.path.join(BUILD, "check")


_seen_env = set()


def build(bench, cls, cfg, d=None):
    """Build one binary with build_nas.sh and return its name."""
    cmd = [os.path.join(REPO, "scripts", "build_nas.sh"), bench, cls, cfg]
    if d is not None:
        cmd.append(str(d))
    pr = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    lines = []
    for l in pr.stdout.splitlines():
        if l.startswith("env.sh:"):          # every build re-sources env.sh: show each line once
            if l in _seen_env or l.startswith("env.sh: [ ok ]"):
                continue
            _seen_env.add(l)
        lines.append(l)
    out = "\n".join(lines)
    if out:
        print(out)                       # through runlog's tee, so it lands in the log
    if pr.returncode != 0:               # a failed build stops everything
        sys.exit(f"build failed (rc={pr.returncode}): {' '.join(cmd[1:])}")
    return f"{bench}-{cls}-{cfg}" + (f"-d{d}" if d is not None else "")


def run(name):
    """Run once, untimed. Saves the output to LOGS. Returns (output, exited_ok)."""
    try:
        pr = subprocess.run([os.path.join(BUILD, name)], cwd=BUILD,
                            capture_output=True, text=True, timeout=TIMEOUT)
        out, ok = pr.stdout + pr.stderr, pr.returncode == 0
    except subprocess.TimeoutExpired:
        out, ok = f"TIMEOUT after {TIMEOUT}s\n", False
    with open(os.path.join(LOGS, name + ".out"), "w") as f:
        f.write(out)
    return out, ok


def signature(bench, out):
    """What must match B0: the benchmark's own check, plus its data lines (CG)."""
    _, self_check, sig_fn = PARSERS[bench]
    return (self_check(out), sig_fn(out) if sig_fn else None)


def main():
    runlog.start("check_correct", "check")
    os.makedirs(LOGS, exist_ok=True)
    passed, failed = {}, []

    for t in sys.argv[1:] or TARGETS:
        bench, cls = t.split(":")

        # 1. Build everything first (never inside the timing loop).
        ref = build(bench, cls, "no")

        names = [build(bench, cls, "man", 64)] if bench != "mb" else []   # mb: no manual variant
        names += [build(bench, cls, "port-nostride", 64), build(bench, cls, "ldp")]
        
        names += [build(bench, cls, "port", d) for d in DISTS]
        if MODEL:
            names += [build(bench, cls, "model"), build(bench, cls, "model-nostride")]
        

        # 2. B0's output is the reference. It must pass its own check.
        out, ok = run(ref)
        ref_sig = signature(bench, out)
        if not ok or not ref_sig[0]:
            sys.exit(f"B0 fails its own check: see {LOGS}/{ref}.out")
        passed[ref] = sha(os.path.join(BUILD, ref))

        # 3. Every other binary must reproduce it exactly.
        for n in names:
            out, ok = run(n)
            if ok and signature(bench, out) == ref_sig:
                passed[n] = sha(os.path.join(BUILD, n))
                print(f"PASS {n}")
            else:
                failed.append(n)
                print(f"FAIL {n}  (see {LOGS}/{n}.out); last lines:")
                for line in out.splitlines()[-15:]:
                    print(f"    {line}")

    # Merge with the existing list, so checking one target keeps the others.
    vpath = os.path.join(BUILD, "verified.txt")
    entries = {}
    if os.path.exists(vpath):
        for line in open(vpath):
            h, n = line.split()
            entries[n] = h
    entries.update(passed)
    for n in failed:
        entries.pop(n, None)
    with open(vpath, "w") as f:
        for n in sorted(entries):
            f.write(f"{entries[n]} {n}\n")

    print(f"{len(passed)} passed, {len(failed)} failed -> {vpath}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    runlog.main(main)