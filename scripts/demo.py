#!/usr/bin/env python3
"""Live demo for the EECE 578 presentation, run on Machine 1.

    scripts/demo.py --prepare        # before your slot: checks, builds, warms the binaries
    scripts/demo.py                  # the demo: pauses before each stage
    scripts/demo.py --no-pause       # rehearsal / screen recording, no prompts
    scripts/demo.py --kernel randacc # RandomAccess instead of NAS IS class B
    scripts/demo.py --no-mb          # IS only, without the mb-w16 second kernel

Stages (Enter = run, s = skip, q = quit at each pause; Ctrl-C aborts only the
running stage):
  1  Compile the kernel with the plugin and the cost model; show the remarks and
     the chosen d for the hot loop. With IS (the default) the microbenchmark
     mb.c at WORK = 16 follows, then a two-line Tc -> d summary of both.
  2  Diff the IR just before and just after IndirectPrefetchPass, so the inserted
     prefetches and the min(i + k, last) clamps are visible.
  3  Time -O3 (B0) against the pass at d = 64 (B2) and the cost model (B4),
     pinned to $PIN_CPU, with the same output checks as run_bench.py; with IS,
     the same for mb-w16. --no-mb drops the mb-w16 parts of stages 1 and 3.
  4  (optional) Legality: guard_test.c at d = 1, 64, 4096 against -O3.
  5  (optional) The main results tables from results/tables-adl.md.

Nothing here has its own build recipe. Settings come from scripts/env.sh and
config/<machine>.env, binaries are built by scripts/build_nas.sh, stage 1 and 2
re-run the exact compile line that build_nas.sh recorded in the model binary's
.cmd file, and stage 3 checks output with run_bench.py's parsers. Files the demo
writes go to build/<machine>/demo/. Stdlib only.
"""
import argparse, csv, difflib, os, re, shlex, shutil, statistics, subprocess, sys, time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

KERNELS = {
    "is": dict(bench="is", input="B", src="nas-is/is.c", funcs=["rank"], hot="is.c:392",
               label="NAS IS class B: rank(), key_buff1[key_buff2[i]]++"),
    "randacc": dict(bench="randacc", input="100M", src="randacc/randacc.c",
                    funcs=["ra_main", "RandomAccessUpdate"], hot="randacc.c:125",
                    label="RandomAccess 100M: Table[ran[j] & (TableSize-1)] ^= ran[j]"),
    # Second kernel beside IS in stages 1 and 3. Its source is in this repo, not $AJ.
    "mb": dict(bench="mb", input="w16", src="bench/microbench/mb.c", src_root="repo",
               funcs=["kernel"], hot="mb.c:63",
               label="microbenchmark mb.c, WORK = 16: A[B[j]] + 16 hash steps per iteration"),
}
# (tag, build_nas.sh config, d, description)
CONFIGS = [("B0", "no", None, "clang -O3 baseline"),
           ("B2", "port", 64, "IndirectPrefetch, fixed d = 64"),
           ("B4", "model", None, "IndirectPrefetch + cost model")]

# ---------------------------------------------------------------- output helpers
USE_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
def _c(code):
    return lambda s: f"\033[{code}m{s}\033[0m" if USE_COLOR else str(s)
bold, dim, red, green, yellow, cyan, magenta = (_c("1"), _c("2"), _c("31"), _c("32"),
                                                _c("33"), _c("36"), _c("35"))

def width():
    return min(shutil.get_terminal_size((100, 30)).columns, 120)

def rule(title=""):
    w = width()
    print(bold(cyan(f"━━ {title} " + "━" * max(0, w - len(title) - 4))) if title else cyan("━" * w))

def ok(msg):   print(f"  {green('[ ok ]')} {msg}")
def warn(msg): print(f"  {yellow('[WARN]')} {msg}")
def fail(msg): print(f"  {red('[FAIL]')} {msg}")
def note(msg): print(f"  {dim(msg)}")

class Quit(Exception):
    pass

PAUSE = True
def pause(next_title):
    """Wait before a stage. Returns False if the presenter skips it."""
    if not PAUSE:
        print()
        return True
    print()
    try:
        ans = input(dim(f"  ▶ Enter: {next_title}   (s = skip, q = quit) ")).strip().lower()
    except EOFError:
        ans = ""
    if ans.startswith("q"):
        raise Quit
    return not ans.startswith("s")

def short(path):
    """Paths relative to the repo ($AJ, $LLVM_BIN for those trees), for readable
    commands on screen. Works on whole tokens such as -fpass-plugin=/abs/path."""
    s = str(path)
    for var in ("AJ", "LLVM_BIN"):
        v = ENV.get(var, "").rstrip("/")
        if v:
            s = s.replace(v + "/", f"${var}/")
    return s.replace(str(REPO) + "/", "")

def show_cmd(argv):
    print("  " + magenta("$ ") + " ".join(short(a) for a in argv))

def run(argv, **kw):
    return subprocess.run(argv, cwd=REPO, env=ENV, text=True, capture_output=True, **kw)

# ---------------------------------------------------------------- environment
ENV = {}

def load_env():
    """Source scripts/env.sh (the repo's single source of settings) and return
    (environment, the WARN/FAIL lines it printed)."""
    e = dict(os.environ, ENV_VERBOSE="1")
    p = subprocess.run(["bash", "-c", '. scripts/env.sh && env -0'], cwd=REPO, env=e,
                       capture_output=True)
    env = dict(kv.split("=", 1) for kv in p.stdout.decode(errors="replace").split("\0") if "=" in kv)
    report = [l for l in p.stderr.decode(errors="replace").splitlines() if l.startswith("env.sh:")]
    return env, report

def binary_name(k, cfg, d):
    return f"{k['bench']}-{k['input']}-{cfg}" + (f"-d{d}" if d else "")

def binary_path(k, cfg, d):
    return Path(ENV["BUILD"]) / binary_name(k, cfg, d)

def src_path(k):
    return (REPO if k.get("src_root") == "repo" else Path(ENV.get("AJ", ""))) / k["src"]

def read_cc1(cmd_file):
    """The compile line build_nas.sh recorded (first non-comment line of .cmd)."""
    for line in Path(cmd_file).read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            return shlex.split(line)
    raise RuntimeError(f"no compile line in {cmd_file}")

def build(k, cfg, d):
    argv = ["bash", "scripts/build_nas.sh", k["bench"], k["input"], cfg] + ([str(d)] if d else [])
    show_cmd(argv[1:])
    t0 = time.time()
    p = run(argv)
    if p.returncode != 0:
        print(p.stdout + p.stderr)
        raise RuntimeError(f"build_nas.sh failed for {binary_name(k, cfg, d)}")
    note(f"built in {time.time() - t0:.1f} s")

# ---------------------------------------------------------------- remarks
REMARK = re.compile(r"^(?P<file>.+?):(?P<line>\d+):(?P<col>\d+): remark: (?P<msg>.*?) "
                    r"\[-Rpass(?P<missed>-missed)?=indirect-prefetch\]\s*$")

def parse_remarks(text):
    """Deduplicated remarks: list of (location 'is.c:392', file, line, msg, missed)."""
    out, seen = [], set()
    for l in text.splitlines():
        m = REMARK.match(l)
        if not m:
            continue
        loc = f"{Path(m['file']).name}:{m['line']}"
        key = (loc, m["col"], m["msg"])
        if key in seen:
            continue
        seen.add(key)
        out.append((loc, m["file"], int(m["line"]), m["msg"], bool(m["missed"])))
    return out

def hot_distance(remarks, hot):
    for loc, _, _, msg, missed in remarks:
        if loc == hot and not missed:
            m = re.search(r"distance: d=(\d+)", msg)
            if m:
                return int(m.group(1))
    return None

def kv(msg, key, pat=r"[^\s;,)]+"):
    m = re.search(rf"{re.escape(key)}=({pat})", msg)
    return m.group(1) if m else None

# ---------------------------------------------------------------- preflight
def preflight(ks, args):
    rule("Pre-flight checks")
    global ENV
    ENV, report = load_env()
    fatal = 0
    if not ENV.get("REPO"):
        fail("could not source scripts/env.sh"); return False
    for l in report:
        if "[FAIL]" in l: fail(l.split("] ", 1)[1])
        elif "[WARN]" in l: warn(l.split("] ", 1)[1])
    ok(f"MACHINE={ENV.get('MACHINE')}  config={short(ENV.get('MACHINE_CONFIG_FILE', '?'))}")

    cc = Path(ENV.get("CC", ""))
    if cc.is_file() and os.access(cc, os.X_OK):
        v = run([str(cc), "--version"]).stdout.splitlines()[0]
        (ok if ENV.get("LLVM_VERSION_WANT", "") in v else warn)(f"clang: {v}")
    else:
        fail(f"clang not found at {cc} (LLVM_BIN in config/<machine>.env)"); fatal += 1
    plugin = Path(ENV.get("PLUGIN") or "")
    if ENV.get("PLUGIN") and plugin.is_file():
        ok(f"plugin: {short(plugin)}")
    else:
        fail(f"PLUGIN={ENV['PLUGIN']} does not exist" if ENV.get("PLUGIN") else
             "pass plugin not built: cmake -S pass -B pass/build -DLLVM_DIR=\"$LLVM_DIR\" "
             "&& cmake --build pass/build"); fatal += 1
    for k in ks:
        src = src_path(k)
        if src.is_file():
            ok(f"kernel source: {short(src)}")
        else:
            fail(f"{src} missing" + (" (git submodule update --init)" if k.get("src_root") != "repo" else ""))
            fatal += 1
    for v in ("L_CYCLES", "IPF_ALPHA", "IPF_BETA", "C_L2_BYTES", "LINE_BYTES"):
        if not ENV.get(v):
            fail(f"{v} not set in config/<machine>.env (needed by the model build)"); fatal += 1
    if not shutil.which("objdump", path=ENV.get("PATH")):
        fail("objdump not in PATH (build_nas.sh counts prefetches with it)"); fatal += 1
    if fatal:
        print(); fail(f"{fatal} problem(s) above must be fixed before the demo can run.")
        return False

    # Binaries for stage 3, and the model .cmd/.remarks for stages 1-2.
    for k in ks:
        for tag, cfg, d, desc in CONFIGS:
            b = binary_path(k, cfg, d)
            stale = (b.is_file() and cfg != "no" and plugin.stat().st_mtime > b.stat().st_mtime)
            has_cmd = Path(str(b) + ".cmd").is_file()
            if args.rebuild or not b.is_file() or stale or not has_cmd:
                why = ("--rebuild" if args.rebuild else "older than the plugin" if stale
                       else "missing" if not b.is_file() else "no .cmd file")
                warn(f"{tag} {b.name}: {why}, building")
                build(k, cfg, d)
            ok(f"{tag} {short(b)}")

    if sys.platform.startswith("linux"):
        if shutil.which("taskset", path=ENV.get("PATH")):
            ok(f"taskset: runs pinned to CPU {ENV.get('PIN_CPU')}")
        else:
            warn("taskset not found: stage 3 runs unpinned")
        s = Path("/sys/devices/system/cpu")
        gov = _read(s / f"cpu{ENV.get('PIN_CPU')}/cpufreq/scaling_governor")
        nt = _read(s / "intel_pstate/no_turbo")
        if gov == "performance" and nt == "1":
            ok(f"governor=performance, turbo off")
        else:
            warn(f"governor={gov or 'n/a'} no_turbo={nt or 'n/a'}: timings will be noisier than "
                 "the sweeps (sudo -E scripts/prep_machine1.sh on)")
    else:
        warn("not Linux: stage 3 runs unpinned")
    t = REPO / "results" / "tables-adl.md"
    (ok if t.is_file() else warn)(f"results table: {short(t)}" + ("" if t.is_file() else " missing (stage 5 will skip)"))
    return True

def _read(p):
    try:
        return Path(p).read_text().strip()
    except OSError:
        return ""

def banner(ks):
    cpu = ""
    for l in _read("/proc/cpuinfo").splitlines():
        if l.startswith("model name"):
            cpu = l.split(":", 1)[1].strip(); break
    cc = run([ENV["CC"], "--version"]).stdout.splitlines()[0]
    print()
    rule("Static prefetch distance for indirect accesses — live demo")
    print(f"  host     {os.uname().nodename}  ({ENV.get('MACHINE')})  {cpu}")
    print(f"  compiler {cc}")
    print(f"  flags    {ENV.get('CFLAGS_BASE')}   pinned to CPU {ENV.get('PIN_CPU')}")
    for i, k in enumerate(ks):
        print(f"  {'kernel' if i == 0 else '  + ':<8} {k['label']}")

# ---------------------------------------------------------------- stage 1
def stage_remarks(ks, states):
    rule("Stage 1 — compile with the plugin and the cost model")
    for i, k in enumerate(ks):
        if i:
            print(); rule(f"Stage 1, second kernel — {k['label']}")
        remarks_one(k, states[k["bench"]])
    if len(ks) < 2:
        return
    print(); rule("same pass, same machine constants: d follows the loop-body cost")
    rows = []
    for k in ks:
        msg = states[k["bench"]].get("hot_msg")
        tc = re.search(r"Tc=([\d.]+)", msg or "")
        d = kv(msg, "d", r"\d+") if msg else None
        if tc and d:
            rows.append((k["hot"], f"{float(tc.group(1)):g}", d))
        else:
            warn(f"{k['hot']}: no distance remark for the hot loop")
    w = max((len(r[0]) for r in rows), default=0)
    wt = max((len(r[1]) for r in rows), default=0)
    for hot, tc, d in rows:
        print(f"  {hot:<{w}}   Tc = {tc:>{wt}} cycles/iter  →  d = {bold(d)}")

def remarks_one(k, state):
    model = binary_path(k, "model", None)
    cc1 = read_cc1(str(model) + ".cmd")
    out = Path(ENV["BUILD"]) / "demo"; out.mkdir(parents=True, exist_ok=True)
    obj = out / f"{model.name}.o"
    argv = cc1[:]
    argv[argv.index("-o") + 1] = str(obj)
    argv.append("-Rpass-missed=indirect-prefetch")
    note(f"the compile line build_nas.sh used for {model.name} (from {short(model)}.cmd):")
    show_cmd(argv)
    t0 = time.time()
    p = run(argv)
    if p.returncode != 0:
        print(p.stderr[-3000:]); raise RuntimeError("compile failed")
    note(f"compiled in {time.time() - t0:.2f} s")
    rem = parse_remarks(p.stderr)
    (out / f"{model.name}.remarks.txt").write_text(p.stderr)
    state["remarks"] = rem

    srcs = {}
    def src_line(f, n):
        if f not in srcs:
            try: srcs[f] = Path(f).read_text(errors="replace").splitlines()
            except OSError: srcs[f] = []
        return srcs[f][n - 1].strip() if 0 < n <= len(srcs[f]) else ""

    locs = []
    for r in rem:
        if (r[0], r[1], r[2]) not in locs:
            locs.append((r[0], r[1], r[2]))
    print()
    for loc, f, n in locs:
        hot = loc == k["hot"]
        head = f"{loc:<16} {src_line(f, n)}"
        print("  " + (bold(yellow("▶ " + head + "   ← hot loop")) if hot else bold("  " + head)))
        for l, _, _, msg, missed in rem:
            if l != loc:
                continue
            if missed:
                print(f"      {yellow('missed:')} {msg}")
            elif msg.startswith("distance:"):
                d, bound = kv(msg, "d", r"\d+"), re.search(r"bound: ([^)]+)", msg)
                tc = re.search(r"Tc=([\d.]+)", msg)
                print(f"      {green('distance')}  d = {bold(d)}  (bound: {bound.group(1) if bound else '?'})"
                      f"   Tc = {tc.group(1) if tc else '?'} cycles/iter")
                if hot:
                    state["hot_msg"] = msg
            else:
                print(f"      {green('inserted')}  {msg.replace('prefetching indirect load: ', '')}")
    if not rem:
        warn("no indirect-prefetch remarks at all: is the plugin loaded?")

    msg = state.get("hot_msg")
    if msg:
        d = int(kv(msg, "d", r"\d+")); dind = max(1, (d + 1) // 2)
        L, beta, alpha = kv(msg, "L"), kv(msg, "beta"), kv(msg, "alpha")
        dlat, dl2 = kv(msg, "d_lat", r"\d+"), kv(msg, "d_L2", r"\d+")
        tc = re.search(r"Tc=([\d.]+) cycles/iter \(body ([\d.]+) over (\d+) insts, inserted ([\d.]+)\)", msg)
        trip = re.search(r"trip count (\d+)", msg)
        print()
        rule(f"cost model on {k['hot']}")
        if tc:
            print(f"  Tc    = {tc.group(2)} (loop body, TTI reciprocal throughput, {tc.group(3)} insts)"
                  f" + {tc.group(4)} (code the pass inserts) = {bold(tc.group(1))} cycles/iter")
        if L and dlat:
            print(f"  d_lat = t·⌈β·L/Tc⌉ = 2·⌈{beta}·{L}/{tc.group(1) if tc else 'Tc'}⌉ = {dlat}"
                  f"      (L = measured DRAM latency in cycles)")
            print(f"  d_L2  = ⌊α·C_L2/(t·B)⌋ = ⌊{alpha}·{ENV.get('C_L2_BYTES')}/(2·{ENV.get('LINE_BYTES')})⌋ = {dl2}")
            cap = f", N/5 = {int(trip.group(1)) // 5}" if trip else ""
            print(f"  d     = min(d_lat, d_L2{cap}) = {bold(d)}")
        print(f"  → stride prefetch of the index array at i + {d}; "
              f"look-ahead load + indirect prefetch at i + ⌈{d}/2⌉ = i + {dind}")
        state["d"] = d
    missed = [r for r in rem if r[4]]
    if not missed:
        note("no missed remarks in this file (-Rpass-missed=indirect-prefetch was on)")

# ---------------------------------------------------------------- stage 2
DUMP = re.compile(r"^;? ?\*\*\* IR Dump After (?P<pass>.+?) on (?P<unit>\S+)(?P<filt> filtered out)? \*\*\*\s*$", re.M)
META = re.compile(r", !(?:dbg|tbaa|llvm\.[\w.]+|prof|noalias|alias\.scope) !\d+")

def ir_lines(text):
    return [META.sub("", l).rstrip() for l in text.splitlines() if l.strip()]

def norm(l):
    # ignore renumbering of unnamed values and attribute groups
    return re.sub(r"#\d+\b", "##", re.sub(r"%\d+\b", "%#", l))

def annotate(l):
    if "@llvm.prefetch" in l:
        return "prefetch"
    m = re.search(r"@llvm\.umin\.i64\(i64 %[\w.]+, i64 (\d+)\)", l)
    if m:
        return f"clamp: min(i + k, last = {m.group(1)})"
    m = re.search(r"= add i64 %indvars\.iv[\w.]*, (\d+)$", l) or re.search(r"= add i64 %[\w.]+, (\d+)$", l)
    if m:
        return f"i + {m.group(1)}"
    if "ipf.idx" in l and "= load" in l:
        return "real look-ahead load of the index (clamped address)"
    if ".ipf =" in l:
        return "cloned address arithmetic"
    return ""

def stage_ir(k, state):
    rule("Stage 2 — IR just before and just after IndirectPrefetchPass")
    model = binary_path(k, "model", None)
    cc1 = read_cc1(str(model) + ".cmd")
    argv = [a for a in cc1 if not a.startswith("-Rpass")]
    argv[argv.index("-o") + 1] = os.devnull
    argv += ["-fno-discard-value-names", "-mllvm", "-print-after-all",
             "-mllvm", "-filter-print-funcs=" + ",".join(k["funcs"])]
    note("same compile line, plus -print-after-all for " + ", ".join(k["funcs"]) +
         " (value names kept so the inserted code is readable)")
    p = run(argv)
    if p.returncode != 0:
        print(p.stderr[-3000:]); raise RuntimeError("compile failed")
    text = p.stderr
    heads = [m for m in DUMP.finditer(text)]
    shown = 0
    out = Path(ENV["BUILD"]) / "demo"; out.mkdir(parents=True, exist_ok=True)
    for i, m in enumerate(heads):
        if "IndirectPrefetch" not in m["pass"] or m["filt"]:
            continue
        unit = m["unit"]
        after = text[m.end(): heads[i + 1].start() if i + 1 < len(heads) else len(text)]
        prev = None
        for j in range(i - 1, -1, -1):
            if heads[j]["unit"] == unit and not heads[j]["filt"]:
                prev = j; break
        if prev is None:
            continue
        before = text[heads[prev].end(): heads[prev + 1].start()]
        a, b = ir_lines(before), ir_lines(after)
        sm = difflib.SequenceMatcher(None, [norm(x) for x in a], [norm(x) for x in b], autojunk=False)
        ops = [op for op in sm.get_opcodes() if op[0] != "equal"]
        if not ops:
            continue
        stem = f"{k['bench']}-{k['input']}-{unit}"
        (out / f"{stem}.before.ll").write_text("\n".join(a) + "\n")
        (out / f"{stem}.after.ll").write_text("\n".join(b) + "\n")
        # Show the hunks that hold prefetch code; the rest is loop-simplify
        # bookkeeping (preheader / dedicated exit blocks the pass asks for).
        groups = list(sm.get_grouped_opcodes(2))
        pf = [g for g in groups if any(annotate(l) for t, i1, i2, j1, j2 in g if t != "equal"
                                       for l in b[j1:j2])]
        added = sum(j2 - j1 for g in pf for t, i1, i2, j1, j2 in g if t != "equal")
        removed = sum(i2 - i1 for g in pf for t, i1, i2, j1, j2 in g if t != "equal")
        print(f"\n  {bold('@' + unit)}: {green(f'+{added}')} lines inserted, {red(f'-{removed}')} removed"
              + (" (the pass only adds code; the original loop is unchanged)" if not removed else ""))
        for g in pf:
            print(dim("  ···"))
            for t, i1, i2, j1, j2 in g:
                if t == "equal":
                    for l in b[j1:j2]:
                        print("  " + bold(l) if re.match(r"^[\w.$-]+:", l) else "    " + dim(l.strip()))
                    continue
                for l in a[i1:i2]:
                    print("  " + red("- " + l))
                for l in b[j1:j2]:
                    an = annotate(l)
                    print("  " + green("+ " + l) + (("   " + cyan("; ← " + an)) if an else ""))
        shown += 1
        if len(groups) > len(pf):
            note(f"{len(groups) - len(pf)} other hunk(s) not shown: loop-simplify form "
                 "(preheader / exit blocks), no prefetch code")
        note(f"full before/after IR: {short(out / (stem + '.before.ll'))}, {short(out / (stem + '.after.ll'))}")
    if not shown:
        warn("could not find the pass's IR dump in -print-after-all output "
             "(dump header format changed?). Showing the prefetch lines of the final IR instead.")
        ll = out / f"{model.name}.ll"
        argv2 = [a for a in cc1 if not a.startswith("-Rpass")]
        argv2[argv2.index("-o") + 1] = str(ll)
        argv2[argv2.index("-c")] = "-S"
        run(argv2 + ["-emit-llvm", "-fno-discard-value-names"])
        lines = ir_lines(ll.read_text()) if ll.exists() else []
        for n, l in enumerate(lines):
            if annotate(l):
                print("  " + green(l) + "   " + cyan("; ← " + annotate(l)))
    state["d"] = state.get("d")

# ---------------------------------------------------------------- stage 3
def parsers():
    try:
        from run_bench import PARSERS          # the sweep harness's own checks
        return PARSERS, "run_bench.py"
    except Exception as e:                     # keep the demo alive regardless
        t = re.compile(r"^time : ([0-9.]+)", re.M)
        return {"is": (t, lambda o: "IS Benchmark Completed" in o and "Failed" not in o
                       and "out of sort" not in o, None),
                "randacc": (t, lambda o: "randacc completed" in o,
                            lambda o: "\n".join(re.findall(r"^(?:table_words|checksum) .*$", o, re.M)))}, \
            f"built-in fallback ({type(e).__name__}: {e})"

def sweep_medians():
    f = REPO / "results" / "summary-adl.csv"
    try:
        with open(f) as fh:
            return {r["binary"]: float(r["median_s"]) for r in csv.DictReader(fh) if r.get("median_s")}
    except (OSError, KeyError, ValueError):
        return {}

def npf(b):
    m = re.search(r"prefetch instructions in binary: (\d+)", _read(str(b) + ".cmd"))
    return m.group(1) if m else "?"

def stage_time(ks, states, runs):
    for i, k in enumerate(ks):
        if i:
            print()
        time_one(k, states[k["bench"]], runs, curve=i > 0)

def time_one(k, state, runs, curve=False):
    rule(f"Stage 3 — run B0 / B2 / B4 live on {k['bench'].upper()}-{k['input']}")
    P, src = parsers()
    tre, complete, sig = P[k["bench"]]
    pin = []
    if sys.platform.startswith("linux") and shutil.which("taskset", path=ENV.get("PATH")):
        pin = ["taskset", "-c", str(ENV.get("PIN_CPU", "2"))]
    d_model = state.get("d") or hot_distance(
        parse_remarks(_read(str(binary_path(k, "model", None)) + ".remarks")), k["hot"])
    note(f"output checks: {src}" + ("; checksum must equal the -O3 build's" if sig else
                                     "; IS self-verifies (partial verification + key sort)"))
    if pin:
        note("each binary: " + " ".join(pin) + " <binary>" + (f", {runs} runs, median" if runs > 1 else ""))
    print()
    res, ref_sig = {}, None
    for tag, cfg, d, desc in CONFIGS:
        b = binary_path(k, cfg, d)
        label = desc + (f" (d = {d_model} on {k['hot']})" if cfg == "model" and d_model else "")
        print(f"  {bold(tag)}  {label:<58} {dim(b.name)}", flush=True)
        times, good = [], True
        for r in range(runs):
            t0 = time.time()
            p = subprocess.run(pin + [str(b)], cwd=REPO, env=ENV, text=True, capture_output=True, timeout=600)
            wall = time.time() - t0
            o = p.stdout
            m = tre.search(o)
            checks = p.returncode == 0 and complete(o) and m is not None
            if sig and checks:
                s = sig(o)
                if ref_sig is None and cfg == "no":
                    ref_sig = s
                elif ref_sig is not None and s != ref_sig:
                    checks = False
            if not checks:
                good = False
                fail(f"{b.name}: exit {p.returncode}, output check failed. Last lines:")
                print("\n".join("      " + l for l in (o + p.stderr).splitlines()[-8:]))
                break
            times.append(float(m.group(1)))
            print(f"        run {r + 1}: kernel {float(m.group(1)):.3f} s   (process {wall:.1f} s)", flush=True)
        if times:
            res[tag] = (statistics.median(times), good, b.name)
    print()
    sweep = sweep_medians()
    base = res.get("B0", (None,))[0]
    sb = sweep.get(binary_name(k, "no", None))
    print(f"  {'':4} {'kernel time':>12} {'speedup':>9}   {'verified':<9} {'prefetch insns':>14}   {dim('sweep median (speedup)')}")
    for tag, cfg, d, desc in CONFIGS:
        if tag not in res:
            continue
        t, good, name = res[tag]
        sp = f"{base / t:.3f}×" if base else "—"
        sw = sweep.get(name)
        sws = f"{sw:.3f} s ({sb / sw:.3f}×)" if sw and sb else "—"
        print(f"  {bold(tag):4} {t:>10.3f} s {bold(sp) if tag != 'B0' else sp:>9}   "
              f"{green('yes') if good else red('NO'):<9} {npf(binary_path(k, cfg, d)):>14}   {dim(sws)}")
    note("sweep medians: results/summary-adl.csv (20 interleaved runs per binary, machine prepped)")
    if curve and d_model:
        # Sweep points bracketing the model's d, plus B2's d = 64, from the same CSV.
        pat = re.compile(rf"^{re.escape(binary_name(k, 'port', None))}-d(\d+)$")
        pts = {int(m.group(1)): t for n, t in sweep.items() if (m := pat.match(n))}
        lo = max((d for d in pts if d <= d_model), default=None)
        hi = min((d for d in pts if d >= d_model), default=None)
        show = sorted({d for d in (lo, hi, 64) if d in pts})
        if show:
            note(f"sweep d curve for {k['bench']}-{k['input']} (results/summary-adl.csv): "
                 + ", ".join(f"d={d} {pts[d]:.3f} s" for d in show)
                 + f", i.e. d={d_model} sits on the steep part")

# ---------------------------------------------------------------- stage 4
def stage_guard(k, state):
    rule("Stage 4 — legality: look-ahead loads never read past the index arrays")
    src = REPO / "pass" / "test" / "guard_test.c"
    out = Path(ENV["BUILD"]) / "demo"; out.mkdir(parents=True, exist_ok=True)
    plugin = ENV["PLUGIN"]
    flags = shlex.split(ENV.get("CFLAGS_BASE", "-O3"))
    note("guard_test.c: every index array ends at a PROT_NONE page; one byte too far = SIGSEGV.")
    note("same check as pass/test/run_tests.sh, three distances (n = 0 .. 100003 inside the test)")
    ref = out / "guard-ref"
    argv = [ENV["CC"], *flags, str(src), "-o", str(ref)]
    show_cmd(argv)
    p = run(argv)
    if p.returncode:
        print(p.stderr); raise RuntimeError("guard_test build failed")
    want = run([str(ref)]).stdout
    allok = True
    for d in (1, 64, 4096):
        exe = out / f"guard-d{d}"
        argv = [ENV["CC"], *flags, f"-fpass-plugin={plugin}", "-Xclang", "-load", "-Xclang", plugin,
                "-mllvm", f"-ipf-distance={d}", "-Rpass=indirect-prefetch", str(src), "-o", str(exe)]
        p = run(argv)
        if p.returncode:
            print(p.stderr[-2000:]); raise RuntimeError("guard_test build failed")
        n = len({(r[0], r[3]) for r in parse_remarks(p.stderr) if r[3].startswith("prefetching")})
        q = run([str(exe)])
        if q.returncode < 0 or q.returncode == 139:
            fail(f"d = {d:<5} crashed (signal {-q.returncode})"); allok = False
        elif q.stdout != want:
            fail(f"d = {d:<5} output differs from -O3"); allok = False
        else:
            ok(f"d = {d:<5} {n} loops prefetched, no fault, output identical to -O3")
    if allok:
        note("the clamp min(i + k, last) keeps the real look-ahead load inside the array at every d")

# ---------------------------------------------------------------- stage 5
def md_tables(text):
    """{section title: (header, rows)} for each '## title' followed by a table."""
    out, title = {}, None
    for line in text.splitlines():
        if line.startswith("## "):
            title = line[3:].strip(); continue
        if title and line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if all(re.fullmatch(r":?-+:?", c) for c in cells):
                continue
            if title not in out:
                out[title] = (cells, [])
            else:
                out[title][1].append(cells)
    return out

def print_table(header, rows, cols, highlight):
    idx = [header.index(c) for c in cols if c in header]
    if not idx:
        return False
    hdr = [header[i] for i in idx]
    body = [[r[i] if i < len(r) else "" for i in idx] for r in rows]
    w = [max(len(x) for x in col) for col in zip(hdr, *body)]
    print("  " + bold("  ".join(h.ljust(w[i]) for i, h in enumerate(hdr))))
    for r in body:
        line = "  ".join(c.ljust(w[i]) for i, c in enumerate(r))
        print("  " + (yellow(line) if r[0] == highlight else line))
    return True

def stage_table(k, state):
    rule("Stage 5 — main results (Machine 1, results/tables-adl.md)")
    f = REPO / "results" / "tables-adl.md"
    if not f.is_file():
        warn(f"{short(f)} not found"); return
    t = md_tables(f.read_text())
    hl = f"{k['bench']}-{k['input']}" if k["bench"] != "randacc" else "randacc-100M"
    plan = [("Speedup over -O3", ["Kernel", "ldp", "manual d64", "pass d64", "model (d)"]),
            ("Geomean over kernels", ["Config", "geomean speedup [95% CI]"]),
            ("Regret, split-half oracle", ["Kernel", "oracle (odd runs)", "model d",
                                           "regret B2 (d=64)", "regret B4 (model)"])]
    printed = False
    for prefix, cols in plan:
        sec = next((s for s in t if s.startswith(prefix)), None)
        if not sec:
            continue
        print("\n  " + bold(sec))
        printed |= print_table(*t[sec], cols, hl)
    if not printed:
        print(f.read_text())
    note("speedup = median ratio vs -O3 with bootstrap 95% CI; ldp = LLVM LoopDataPrefetch (B1)")

# ---------------------------------------------------------------- main
STAGES = [(1, "Stage 1: compile + remarks", stage_remarks),
          (2, "Stage 2: IR diff", stage_ir),
          (3, "Stage 3: timed runs", stage_time),
          (4, "Stage 4 (optional): guard-page legality test", stage_guard),
          (5, "Stage 5 (optional): results tables", stage_table)]

def main():
    global PAUSE, USE_COLOR
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kernel", choices=sorted(KERNELS), default="is")
    ap.add_argument("--stages", default="1,2,3,4,5", help="comma list, e.g. 1,2,3")
    ap.add_argument("--runs", type=int, default=1, help="runs per binary in stage 3 (median shown)")
    ap.add_argument("--no-pause", action="store_true", help="run straight through")
    ap.add_argument("--prepare", action="store_true",
                    help="pre-flight only: check, build missing/stale binaries, warm them, exit")
    ap.add_argument("--rebuild", action="store_true", help="rebuild the three binaries first")
    ap.add_argument("--no-mb", action="store_true",
                    help="IS only: leave out the mb-w16 second kernel in stages 1 and 3")
    ap.add_argument("--no-color", action="store_true")
    args = ap.parse_args()
    if args.no_color:
        USE_COLOR = False
    PAUSE = not args.no_pause and sys.stdin.isatty()
    k = KERNELS[args.kernel]
    # mb-w16 rides along with IS only; stages 2, 4, 5 stay on the primary kernel.
    ks = [k] + ([KERNELS["mb"]] if args.kernel == "is" and not args.no_mb else [])
    want = {int(s) for s in args.stages.split(",") if s.strip()}

    try:
        if not preflight(ks, args):
            return 1
        if args.prepare:
            rule("Warming the binaries (one untimed run each)")
            pin = ["taskset", "-c", str(ENV.get("PIN_CPU"))] if (
                sys.platform.startswith("linux") and shutil.which("taskset", path=ENV.get("PATH"))) else []
            for kk in ks:
                for tag, cfg, d, _ in CONFIGS:
                    b = binary_path(kk, cfg, d)
                    t0 = time.time()
                    p = subprocess.run(pin + [str(b)], cwd=REPO, env=ENV, capture_output=True, text=True)
                    (ok if p.returncode == 0 else fail)(f"{tag} {b.name}: exit {p.returncode}, {time.time() - t0:.1f} s")
            print(); ok("ready. Start the demo with: scripts/demo.py" +
                       (f" --kernel {args.kernel}" if args.kernel != "is" else "") +
                       (" --no-mb" if args.no_mb and args.kernel == "is" else ""))
            return 0
        banner(ks)
        states = {kk["bench"]: {} for kk in ks}
        for n, title, fn in STAGES:
            if n not in want:
                continue
            if not pause(title):
                note(f"skipped {title}")
                continue
            try:
                if n == 1:
                    stage_remarks(ks, states)
                elif n == 3:
                    stage_time(ks, states, max(1, args.runs))
                else:
                    fn(k, states[k["bench"]])
            except KeyboardInterrupt:
                print(); warn(f"{title} interrupted")
            except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as e:
                print(); fail(f"{title}: {e}")
        print(); rule("end of demo")
        return 0
    except (Quit, KeyboardInterrupt):
        print(); note("demo stopped")
        return 130

if __name__ == "__main__":
    sys.exit(main())
