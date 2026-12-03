#!/usr/bin/env python3
"""Per-launch log files under log/ for the sweep scripts, plus the timing-state
checks that decide whether a sweep may run.

    import runlog
    def main():
        ...parse args...
        logdir = runlog.start("sweep1", "run_bench")  # -> log/sweep1/run_bench-<UTC>.log
        ...
    if __name__ == "__main__":
        runlog.main(main)

start() tees this process's stdout and stderr into the log file (each line
timestamped in the file, unchanged on the terminal) and writes a header: the
command line, git state, the env.sh / config settings, a full machine snapshot
from scripts/machine_env.sh, and the timing state of the pinned CPU.
main() adds a footer with the exit status, or the traceback, Ctrl-C or signal
that ended the script. log/<dir>/latest.log always points at the newest log.

Child processes write to the terminal directly, not through sys.stdout, so
their output reaches the log only if the script captures and prints it
(run_bench.py and check_correct.py do).

If the terminal goes away (SSH dropped), the log keeps being written. A
SIGHUP still stops the script unless it was started under nohup or tmux.
Stdlib only.
"""
import faulthandler, json, os, platform, shlex, signal, subprocess, sys, time, traceback
from datetime import datetime, timezone

REPO = os.environ.get("REPO") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_ROOT = os.path.join(REPO, "log")
SYS = "/sys/devices/system/cpu"
UNCORE = f"{SYS}/intel_uncore_frequency/package_00_die_00"   # prep_machine1.sh pins min = max
PREP_STATE = "/var/tmp/eece578-prep.state"     # written by prep_machine1.sh on

# Settings from env.sh / config/<machine>.env recorded in every header.
ENV_KEYS = ["MACHINE", "MACHINE_CONFIG_FILE", "CC", "OPT", "CFLAGS_BASE", "PIN_CPU",
            "LDP_DIST", "PLUGIN", "PASS_ARGS", "BUILD", "C_L2_BYTES", "LINE_BYTES", "L_CYCLES"]

_log = None          # open log file once start() has run
_t0 = None
_signum = None       # set when SIGTERM/SIGHUP ended the run


def utc(compact=False):
    fmt = "%Y%m%dT%H%M%SZ" if compact else "%Y-%m-%dT%H:%M:%SZ"
    return datetime.now(timezone.utc).strftime(fmt)


class _Tee:
    """Write to the terminal unchanged and to the log with a timestamp per line."""

    def __init__(self, term, logf, tag):
        self.term, self.logf, self.tag, self.bol = term, logf, tag, True

    def write(self, s):
        if self.term is not None:
            try:
                self.term.write(s)
                self.term.flush()
            except (OSError, ValueError):     # terminal gone: keep logging
                self.term = None
        parts = []
        for line in s.splitlines(keepends=True):
            if self.bol:
                parts.append(f"{utc()} {self.tag}")
            parts.append(line)
            self.bol = line.endswith("\n")
        self.logf.write("".join(parts))
        self.logf.flush()
        return len(s)

    def flush(self):
        self.logf.flush()
        if self.term is not None:
            try:
                self.term.flush()
            except (OSError, ValueError):
                self.term = None

    def isatty(self):
        return False

    def fileno(self):
        return self.logf.fileno()


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def _bracket(s):
    """'always [madvise] never' -> 'madvise'."""
    if s and "[" in s:
        return s[s.index("[") + 1:s.index("]")]
    return s


def _git(*args):
    try:
        return subprocess.run(["git", "-C", REPO, *args], capture_output=True,
                              text=True, timeout=30).stdout.rstrip()
    except Exception:
        return None


def code_dirty():
    """Uncommitted changes outside data/ and log/ (the sweep itself writes data/)."""
    try:
        r = subprocess.run(["git", "-C", REPO, "diff", "--quiet", "HEAD", "--", ".",
                            ":(exclude)data", ":(exclude)log"], timeout=30)
        return r.returncode != 0
    except Exception:
        return False


# ---- timing state ---------------------------------------------------------

def timing_state(cpu):
    """Settings that change timings, read from sysfs/procfs (cheap: call per run).
    Values are strings or None where the platform has no such knob."""
    c = f"{SYS}/cpu{cpu}" if cpu not in (None, "") else None
    nt, boost = _read(f"{SYS}/intel_pstate/no_turbo"), _read(f"{SYS}/cpufreq/boost")
    if nt is not None:
        turbo = "off" if nt == "1" else "on"
    elif boost is not None:
        turbo = "on" if boost == "1" else "off"
    else:
        turbo = None
    return {
        "pin_cpu": None if c is None else str(cpu),
        "governor": _read(f"{c}/cpufreq/scaling_governor") if c else None,
        "epp": _read(f"{c}/cpufreq/energy_performance_preference") if c else None,
        "max_khz": _read(f"{c}/cpufreq/scaling_max_freq") if c else None,
        "turbo": turbo,
        "online_cpus": _read(f"{SYS}/online"),
        "thp_enabled": _bracket(_read("/sys/kernel/mm/transparent_hugepage/enabled")),
        "thp_defrag": _bracket(_read("/sys/kernel/mm/transparent_hugepage/defrag")),
        "aslr": _read("/proc/sys/kernel/randomize_va_space"),
        "uncore_min_khz": _read(f"{UNCORE}/min_freq_khz"),
        "uncore_max_khz": _read(f"{UNCORE}/max_freq_khz"),
    }


def static_state():
    """Settings that cannot change without a reboot or rebuild (read once)."""
    mc = None
    try:
        for line in open("/proc/cpuinfo"):
            if line.startswith("microcode"):
                mc = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    return {"host": platform.node(), "kernel": platform.release(), "microcode": mc,
            "machine": os.environ.get("MACHINE"), "cflags_base": os.environ.get("CFLAGS_BASE"),
            "ldp_dist": os.environ.get("LDP_DIST")}


_coretemp = False    # False = not looked up yet, None = not found


def package_temp():
    """CPU package temperature in C (coretemp), or None."""
    global _coretemp
    if _coretemp is False:
        _coretemp = None
        base = "/sys/class/hwmon"
        for h in sorted(os.listdir(base)) if os.path.isdir(base) else []:
            if _read(f"{base}/{h}/name") == "coretemp":
                _coretemp = f"{base}/{h}/temp1_input"
                break
    v = _read(_coretemp) if _coretemp else None
    return int(v) // 1000 if v and v.isdigit() else None


def _prep_state():
    s = _read(PREP_STATE)
    if s is None:
        return None
    return dict(l.split("=", 1) for l in s.splitlines() if "=" in l)


def preflight(cpu, use_perf):
    """Reasons this machine is not ready for timing. Empty list = ready."""
    problems = []
    if code_dirty():
        problems.append("uncommitted code changes (outside data/): commit first so "
                        "repo_commit in the CSV identifies the code")
    if platform.system() != "Linux":
        return problems
    if cpu in (None, ""):
        problems.append("no CPU to pin to: set PIN_CPU in config/<machine>.env or pass --cpu")
        return problems
    st = timing_state(cpu)
    if st["governor"] != "performance":
        problems.append(f"CPU {cpu} governor is {st['governor']}, not performance "
                        "(sudo scripts/prep_machine1.sh on)")
    prep = _prep_state()
    if prep is None:
        problems.append(f"no {PREP_STATE}: prep_machine1.sh on has not run since boot")
    else:
        if prep.get("cpu") != str(cpu):
            problems.append(f"prep_machine1.sh prepared CPU {prep.get('cpu')}, but pinning to CPU {cpu}")
        if st["uncore_min_khz"] is not None and st["uncore_min_khz"] != st["uncore_max_khz"]:
            problems.append(f"uncore clock not pinned (min {st['uncore_min_khz']} != max "
                            f"{st['uncore_max_khz']} kHz): rerun sudo -E scripts/prep_machine1.sh on")
        sib = prep.get("sibling")
        if sib and _read(f"{SYS}/cpu{sib}/online") != "0":
            problems.append(f"SMT sibling CPU {sib} of CPU {cpu} is online")
    if use_perf:
        par = _read("/proc/sys/kernel/perf_event_paranoid")
        try:
            r = subprocess.run(["taskset", "-c", str(cpu), "perf", "stat", "-x,",
                                "-e", "instructions", "--", "true"],
                               capture_output=True, text=True, timeout=30)
            counted = any(l.split(",")[0].strip().isdigit() for l in r.stderr.splitlines())
        except Exception:
            counted = False
        if not counted:
            problems.append(f"perf stat cannot count instructions (perf_event_paranoid={par}; "
                            "prep_machine1.sh on sets it to 1)")
    return problems


def drift(start, now, keys=None):
    """['key: a -> b', ...] for settings that differ."""
    keys = keys or sorted(set(start) | set(now))
    return [f"{k}: {start.get(k)} -> {now.get(k)}" for k in keys if start.get(k) != now.get(k)]


def batch_settings(logdir, cpu):
    """Compare this launch's settings with the batch's first launch, saved in
    <logdir>/settings.json. Returns (differences, path, current). Saving is
    left to save_batch_settings(), called once timing actually starts."""
    cur = dict(static_state(), **timing_state(cpu))
    path = os.path.join(logdir, "settings.json")
    if not os.path.exists(path):
        return [], path, cur
    first = json.load(open(path))
    return drift(first.get("settings", {}), cur, sorted(cur)), path, cur


def save_batch_settings(path, cur):
    if not os.path.exists(path):
        json.dump({"first_launch_utc": utc(), "settings": cur}, open(path, "w"), indent=1)
        print(f"[log] batch settings saved to {path}; later launches of this batch must match")


# ---- log file -------------------------------------------------------------

def _header(f, label):
    w = lambda s="": f.write(s + "\n")
    w(f"=== {label} launched {utc()}  pid={os.getpid()} host={platform.node()}")
    w(f"cmd: {shlex.join([sys.executable] + sys.argv)}")
    w(f"cwd: {os.getcwd()}")
    w("--- git")
    w(f"head={_git('rev-parse', '--short', 'HEAD')} code_dirty={code_dirty()}")
    st = _git("status", "--short")
    w(st if st else "(clean)")
    w("--- env.sh / config")
    for k in ENV_KEYS:
        w(f"{k}={os.environ.get(k, '')}")
    cfg = os.environ.get("MACHINE_CONFIG_FILE")
    if cfg and os.path.exists(cfg):
        w(f"--- {os.path.relpath(cfg, REPO)}")
        for line in open(cfg):
            if line.strip() and not line.lstrip().startswith("#"):
                w(line.rstrip())
    w("--- machine snapshot (scripts/machine_env.sh -o -)")
    try:
        r = subprocess.run(["bash", os.path.join(REPO, "scripts", "machine_env.sh"), "-o", "-"],
                           capture_output=True, text=True, timeout=60)
        w(r.stdout.rstrip() or f"(no output; stderr: {r.stderr.strip()})")
    except Exception as e:
        w(f"(machine_env.sh failed: {e})")
    w("--- timing state")
    cpu = os.environ.get("PIN_CPU")
    for k, v in dict(static_state(), **timing_state(cpu)).items():
        w(f"{k}={v}")
    w(f"package_temp_c={package_temp()}")
    w("=== output")
    f.flush()


def start(subdir, label):
    """Open log/<subdir>/<label>-<UTC>.log, write the header, tee stdout/stderr
    into it. Returns log/<subdir> (for failure dumps and settings.json)."""
    global _log, _t0
    logdir = os.path.join(LOG_ROOT, subdir)
    os.makedirs(logdir, exist_ok=True)
    path = os.path.join(logdir, f"{label}-{utc(compact=True)}.log")
    _log = open(path, "a", buffering=1)
    _t0 = time.time()
    _header(_log, label)
    latest = os.path.join(logdir, "latest.log")
    try:
        if os.path.islink(latest) or os.path.exists(latest):
            os.remove(latest)
        os.symlink(os.path.basename(path), latest)
    except OSError:
        pass
    sys.stdout = _Tee(sys.__stdout__, _log, "")
    sys.stderr = _Tee(sys.__stderr__, _log, "!! ")
    faulthandler.enable(file=_log)

    def on_signal(signum, _frame):
        global _signum
        _signum = signum
        raise SystemExit(f"killed by signal {signal.Signals(signum).name}")
    signal.signal(signal.SIGTERM, on_signal)
    if signal.getsignal(signal.SIGHUP) is not signal.SIG_IGN:   # keep nohup's ignore
        signal.signal(signal.SIGHUP, on_signal)

    print(f"[log] {os.path.relpath(path, REPO)}")
    return logdir


def main(fn):
    """Run fn() and write a footer with how it ended."""
    code = 1
    try:
        fn()
        code = 0
    except SystemExit as e:
        if e.code is None or isinstance(e.code, int):
            code = e.code or 0
        else:                       # sys.exit("message"): print it before the footer
            print(e.code, file=sys.stderr)
            code = 128 + _signum if _signum else 1
    except KeyboardInterrupt:
        print("interrupted (Ctrl-C)", file=sys.stderr)
        code = 130
    except BaseException:
        traceback.print_exc()
        code = 1
    finally:
        if _log is not None:
            mins = (time.time() - _t0) / 60
            _log.write(f"=== ended {utc()}  exit={code}  elapsed={mins:.1f} min\n")
            _log.flush()
    sys.exit(code)
