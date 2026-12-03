#!/usr/bin/env python3
"""Build every config, run each once untimed, compare with B0 (-O3).

    . scripts/env.sh
    scripts/check_correct.py              # all targets
    scripts/check_correct.py is:B cg:B    # only these

Binaries that pass go into build/$MACHINE/verified.txt as "<sha12> <name>".
run_bench.py refuses any binary not listed there with the same hash.
Exits 1 if anything failed. Stdlib only.
"""


# build every config
# run each once but with no timing
# compare with B0
# write build/$MACHINE/verified.txt
# run_bench.py refuses any binary that isnt listed in verified.txt.


import os, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_bench import PARSERS, sha   # same correctness rules and hash as the harness

DISTS = [1, 2, 4, 8, 16, 32, 64, 128, 256]
TARGETS = ["is:B", "is:C", "cg:B"]      # add randacc once it builds
TIMEOUT = 300                            # seconds; a miscompile can loop forever

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.environ.get("BUILD") or sys.exit("source scripts/env.sh first")
LOGS = os.path.join(BUILD, "check")


def build(bench, cls, cfg, d=None):
    """Build one binary with build_nas.sh and return its name."""
    cmd = [os.path.join(REPO, "scripts", "build_nas.sh"), bench, cls, cfg]
    if d is not None:
        cmd.append(str(d))
    subprocess.run(cmd, check=True)      # a failed build stops everything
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
    os.makedirs(LOGS, exist_ok=True)
    passed, failed = {}, []

    for t in sys.argv[1:] or TARGETS:
        bench, cls = t.split(":")

        # 1. Build everything first (never inside the timing loop).
        ref = build(bench, cls, "no")

        names = [
            build(bench, cls, "man", 64), 
            build(bench, cls, "port-nostride", 64),
            build(bench, cls, "ldp")
            ]
        
        names += [build(bench, cls, "port", d) for d in DISTS]
        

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
                print(f"FAIL {n}  (see {LOGS}/{n}.out)")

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
    main()