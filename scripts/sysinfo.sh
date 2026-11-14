#!/usr/bin/env bash
# Record the machine state for a batch of runs (plan: "record turbo state,
# huge-page mode, kernel and microcode with every batch").
#   scripts/sysinfo.sh <batch>   -> data/raw/<batch>/sysinfo-$MACHINE-<utc>.txt
set -uo pipefail
. "$(dirname "$0")/env.sh"
batch=${1:?batch name}; dir="$REPO/data/raw/$batch"; mkdir -p "$dir"
f="$dir/sysinfo-$MACHINE-$(date -u +%Y%m%dT%H%M%SZ).txt"
c=$PIN_CPU; s=/sys/devices/system/cpu
r() { cat "$1" 2>/dev/null || echo n/a; }
{
  echo "utc=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "machine=$MACHINE host=$(hostname)"
  echo "kernel=$(uname -srm)"
  if [ "$(uname)" = Linux ]; then
    echo "cpu_model=$(grep -m1 'model name' /proc/cpuinfo | cut -d: -f2- | xargs)"
    echo "microcode=$(grep -m1 microcode /proc/cpuinfo | cut -d: -f2- | xargs)"
    echo "pin_cpu=$c governor=$(r $s/cpu$c/cpufreq/scaling_governor) epp=$(r $s/cpu$c/cpufreq/energy_performance_preference)"
    echo "cur_khz=$(r $s/cpu$c/cpufreq/scaling_cur_freq) max_khz=$(r $s/cpu$c/cpufreq/scaling_max_freq)"
    echo "no_turbo=$(r $s/intel_pstate/no_turbo)"
    echo "smt_siblings=$(r $s/cpu$c/topology/thread_siblings_list) online=$(r $s/online)"
    echo "thp_enabled=$(r /sys/kernel/mm/transparent_hugepage/enabled)"
    echo "thp_defrag=$(r /sys/kernel/mm/transparent_hugepage/defrag)"
    echo "perf_event_paranoid=$(sysctl -n kernel.perf_event_paranoid 2>/dev/null)"
    echo "loadavg=$(r /proc/loadavg)"
  else
    echo "cpu_model=$(sysctl -n machdep.cpu.brand_string 2>/dev/null)"
    echo "os=$(sw_vers -productVersion 2>/dev/null)"
    echo "power=$(pmset -g batt 2>/dev/null | head -1)"
    echo "lowpowermode=$(pmset -g 2>/dev/null | awk '/lowpowermode/{print $2}')"
  fi
  echo "clang=$("$CC" --version 2>/dev/null | head -1)"
  echo "clang_path=$CC"
  echo "aj_commit=$(git -C "$REPO/bench/aj-artifact" rev-parse HEAD 2>/dev/null)"
  echo "repo_commit=$(git -C "$REPO" rev-parse HEAD 2>/dev/null)$(git -C "$REPO" diff --quiet 2>/dev/null || echo -dirty)"
  echo "plugin=${PLUGIN:-none}"
} | tee "$f"
echo "-> $f" >&2
