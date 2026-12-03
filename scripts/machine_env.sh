#!/usr/bin/env bash
# Record the machine/toolchain state for Step 0 of TODO.md:
# kernel, CPU governor, turbo state, THP mode, microcode, clang version,
# and the git hash of the pass.
#
#   scripts/machine_env.sh <X>          -> data/raw/machine<X>_env.txt
#   scripts/machine_env.sh -o FILE [X]  -> FILE ("-" = stdout only; runlog.py
#                                          puts this in every sweep log header)
#
# Run it on machine X after `prep_machine1.sh on` (if that applies), so the
# file shows the state the timings were taken in. Re-running overwrites it;
# the file is tracked in git, so older versions stay in history.
set -uo pipefail

out=""
if [ "${1:-}" = -o ]; then out=${2:?usage: $0 -o FILE [X]}; shift 2; fi
X=${1:-}
if [ -z "$out" ]; then
  [ -n "$X" ] || { echo "usage: $0 <machine number, e.g. 1>  |  $0 -o FILE [X]" >&2; exit 2; }
  case "$X" in *[!0-9]*) echo "machine number must be an integer, got '$X'" >&2; exit 2 ;; esac
fi

ENV_QUIET=1 . "$(dirname "$0")/env.sh"
[ -n "$out" ] || out="$REPO/data/raw/machine${X}_env.txt"
if [ "$out" = - ]; then
  exec 3>&1
else
  mkdir -p "$(dirname "$out")"; exec 3>"$out"
fi

r() { cat "$1" 2>/dev/null || echo n/a; }
s=/sys/devices/system/cpu

{
  echo "# machine${X} environment, written by scripts/machine_env.sh"
  echo "utc=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "machine_tag=$MACHINE host=$(hostname)"
  echo "config=${MACHINE_CONFIG_FILE#$REPO/} sha256=$(sha256sum "$MACHINE_CONFIG_FILE" 2>/dev/null | cut -c1-16)"
  echo "kernel=$(uname -srvm)"

  if [ "$(uname)" = Linux ]; then
    echo "cpu_model=$(grep -m1 'model name' /proc/cpuinfo | cut -d: -f2- | xargs)"
    echo "microcode=$(grep -m1 microcode /proc/cpuinfo | cut -d: -f2- | xargs)"

    # Governor: the pinned CPU, plus a count over all online CPUs so a
    # mixed setting is visible.
    echo "pin_cpu=$PIN_CPU governor=$(r $s/cpu$PIN_CPU/cpufreq/scaling_governor)" \
         "epp=$(r $s/cpu$PIN_CPU/cpufreq/energy_performance_preference)"
    echo "governors_all=$(cat $s/cpu*/cpufreq/scaling_governor 2>/dev/null | sort | uniq -c | xargs || echo n/a)"
    echo "scaling_driver=$(r $s/cpu$PIN_CPU/cpufreq/scaling_driver)"
    echo "min_khz=$(r $s/cpu$PIN_CPU/cpufreq/scaling_min_freq) max_khz=$(r $s/cpu$PIN_CPU/cpufreq/scaling_max_freq)"

    # Turbo: intel_pstate reports no_turbo (1 = turbo OFF); acpi-cpufreq
    # reports boost (1 = turbo ON).
    if [ -r $s/intel_pstate/no_turbo ]; then
      nt=$(r $s/intel_pstate/no_turbo)
      echo "turbo=$([ "$nt" = 1 ] && echo off || echo on) (intel_pstate/no_turbo=$nt)"
    elif [ -r $s/cpufreq/boost ]; then
      b=$(r $s/cpufreq/boost)
      echo "turbo=$([ "$b" = 1 ] && echo on || echo off) (cpufreq/boost=$b)"
    else
      echo "turbo=n/a"
    fi

    echo "smt_siblings=$(r $s/cpu$PIN_CPU/topology/thread_siblings_list) online=$(r $s/online)"
    echo "thp_enabled=$(r /sys/kernel/mm/transparent_hugepage/enabled)"
    echo "thp_defrag=$(r /sys/kernel/mm/transparent_hugepage/defrag)"
    echo "aslr=$(r /proc/sys/kernel/randomize_va_space)"
    u=$s/intel_uncore_frequency/package_00_die_00
    echo "uncore_khz=$(r $u/min_freq_khz)-$(r $u/max_freq_khz)"
    echo "perf_event_paranoid=$(r /proc/sys/kernel/perf_event_paranoid)"
  else
    # macOS (machine 2): no governor/THP/microcode knobs to read.
    echo "cpu_model=$(sysctl -n machdep.cpu.brand_string 2>/dev/null)"
    echo "os=macOS $(sw_vers -productVersion 2>/dev/null)"
    echo "microcode=n/a governor=n/a turbo=n/a thp_enabled=n/a"
    echo "power=$(pmset -g batt 2>/dev/null | head -1)"
    echo "lowpowermode=$(pmset -g 2>/dev/null | awk '/lowpowermode/{print $2}')"
  fi

  echo "clang=$("$CC" --version 2>/dev/null | head -1 || echo n/a)"
  echo "clang_path=$CC"
  echo "opt=$("$OPT" --version 2>/dev/null | grep -m1 -o 'LLVM version [0-9.]*' || echo n/a)"
  echo "cflags_base=$CFLAGS_BASE"

  # Pass hash: last commit that touched pass/, flagged -dirty if pass/ has
  # uncommitted changes (then the hash alone does not identify the code).
  ph=$(git -C "$REPO" log -1 --format=%h -- pass 2>/dev/null)
  git -C "$REPO" diff --quiet HEAD -- pass 2>/dev/null || ph="${ph}-dirty"
  echo "pass_commit=${ph:-n/a}"
  rc=$(git -C "$REPO" rev-parse --short HEAD 2>/dev/null)
  git -C "$REPO" diff --quiet HEAD 2>/dev/null || rc="${rc}-dirty"
  echo "repo_commit=${rc:-n/a}"
  if [ -n "${PLUGIN:-}" ] && [ -f "$PLUGIN" ]; then
    echo "plugin=$PLUGIN sha256=$( (sha256sum "$PLUGIN" 2>/dev/null || shasum -a 256 "$PLUGIN") | cut -c1-16)"
  else
    echo "plugin=none"
  fi
  echo "aj_commit=$(git -C "$REPO/bench/aj-artifact" rev-parse --short HEAD 2>/dev/null || echo n/a)"
} >&3
exec 3>&-

[ "$out" = - ] && exit 0
cat "$out"
grep -q -- '-dirty' "$out" && echo "WARN: uncommitted changes; commit before recording if these numbers matter." >&2
echo "-> $out" >&2
