#!/usr/bin/env bash
# Put Machine 1 (i7-12700KF, Debian 13) into a quiet timing state, or undo it.
#
#   sudo scripts/prep_machine1.sh on  [CPU]   # default CPU = $PIN_CPU or 2
#   sudo scripts/prep_machine1.sh off
#
# "on" does, and remembers how to undo:
#   * checks CPU is a P-core thread (hybrid: /sys/devices/cpu_core/cpus)
#   * takes CPU's SMT sibling offline
#   * performance governor + EPP=performance on every online CPU
#   * turbo off by default (TURBO=on to keep it); lowest run-to-run variance.
#     Whatever you choose, keep it for the whole project: L is measured in
#     cycles under this same setting in Phase 2.
#   * kernel.perf_event_paranoid=1 so perf stat works without root
#   * uncore (ring/L3) clock pinned to UNCORE_KHZ (config/<machine>.env), if the
#     intel_uncore_frequency driver is loaded. Left free, it floats 0.8-4.6 GHz and
#     sets L3 and memory latency, which is what a prefetch study measures.
# Transparent huge pages are left alone and recorded by sysinfo.sh.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "run with sudo" >&2; exit 1; }
mode=${1:?on|off}; cpu=${2:-${PIN_CPU:-2}}
state=/var/tmp/eece578-prep.state
sysc=/sys/devices/system/cpu
unc=$sysc/intel_uncore_frequency

# Set every uncore domain's min/max. Min goes to its floor first, so neither write
# is ever rejected for min > max.
set_uncore() { # min_khz max_khz
  local d; for d in "$unc"/package_*; do
    [ -w "$d/min_freq_khz" ] || continue
    cat "$d/initial_min_freq_khz" > "$d/min_freq_khz"
    echo "$2" > "$d/max_freq_khz"; echo "$1" > "$d/min_freq_khz"
  done; }

expand() { # "0-3,8" -> "0 1 2 3 8"
  local IFS=,; for r in $1; do
    if [[ $r == *-* ]]; then seq "${r%-*}" "${r#*-}"; else echo "$r"; fi; done | tr '\n' ' '; }

if [ "$mode" = on ]; then
  [ "$cpu" != 0 ] || { echo "don't pin to CPU 0 (it takes most interrupts)" >&2; exit 1; }
  if [ -r /sys/devices/cpu_core/cpus ]; then
    pcores=$(expand "$(cat /sys/devices/cpu_core/cpus)")
    [[ " $pcores " == *" $cpu "* ]] || { echo "CPU $cpu is not a P-core thread (P-cores: $pcores)" >&2; exit 1; }
  fi
  sib=$(expand "$(cat $sysc/cpu$cpu/topology/thread_siblings_list)" | tr ' ' '\n' | grep -vx "$cpu" | grep . || true)
  # The state file keeps the settings from before the FIRST "on", so a repeated
  # "on" (e.g. to pick up a new setting) cannot make "off" restore prepped values.
  # save KEY VALUE: record only if KEY is not saved yet.
  save() { grep -q "^$1=" "$state" 2>/dev/null || echo "$1=$2" >> "$state"; }
  if [ -r "$state" ] && ! grep -qx "cpu=$cpu" "$state"; then
    echo "$state was saved for another CPU: run 'off' first" >&2; exit 1
  fi
  save cpu "$cpu"
  save sibling "$sib"
  save governor "$(cat $sysc/cpu$cpu/cpufreq/scaling_governor)"
  [ -r $sysc/cpu$cpu/cpufreq/energy_performance_preference ] && \
    save epp "$(cat $sysc/cpu$cpu/cpufreq/energy_performance_preference)"
  [ -r $sysc/intel_pstate/no_turbo ] && save no_turbo "$(cat $sysc/intel_pstate/no_turbo)"
  save paranoid "$(sysctl -n kernel.perf_event_paranoid)"
  d0=$(ls -d "$unc"/package_* 2>/dev/null | head -1 || true)
  if [ -n "$d0" ]; then
    save uncore_min "$(cat $d0/min_freq_khz)"
    save uncore_max "$(cat $d0/max_freq_khz)"
  fi

  if [ -n "$sib" ]; then echo 0 > $sysc/cpu$sib/online; echo "sibling CPU $sib offline"; fi
  for g in $sysc/cpu[0-9]*/cpufreq/scaling_governor; do echo performance > "$g" 2>/dev/null || true; done
  for e in $sysc/cpu[0-9]*/cpufreq/energy_performance_preference; do echo performance > "$e" 2>/dev/null || true; done
  if [ -w $sysc/intel_pstate/no_turbo ]; then
    if [ "${TURBO:-off}" = off ]; then echo 1 > $sysc/intel_pstate/no_turbo; else echo 0 > $sysc/intel_pstate/no_turbo; fi
  fi
  sysctl -q kernel.perf_event_paranoid=1
  if [ -n "$d0" ]; then
    [ -n "${UNCORE_KHZ:-}" ] || { echo "UNCORE_KHZ not set: source scripts/env.sh and use sudo -E" >&2; exit 1; }
    set_uncore "$UNCORE_KHZ" "$UNCORE_KHZ"
    echo "uncore pinned: min=$(cat $d0/min_freq_khz) max=$(cat $d0/max_freq_khz) kHz"
  else
    echo "no intel_uncore_frequency driver: uncore clock NOT pinned (modprobe intel_uncore_frequency)"
  fi
  echo "governor=$(cat $sysc/cpu$cpu/cpufreq/scaling_governor)  no_turbo=$(cat $sysc/intel_pstate/no_turbo 2>/dev/null || echo n/a)  paranoid=$(sysctl -n kernel.perf_event_paranoid)"
  echo "ready: pin with  taskset -c $cpu"
elif [ "$mode" = off ]; then
  [ -r "$state" ] || { echo "no saved state at $state" >&2; exit 1; }
  # shellcheck disable=SC1090
  . "$state"
  [ -n "${sibling:-}" ] && echo 1 > $sysc/cpu$sibling/online
  for g in $sysc/cpu[0-9]*/cpufreq/scaling_governor; do echo "$governor" > "$g" 2>/dev/null || true; done
  [ -n "${epp:-}" ] && for e in $sysc/cpu[0-9]*/cpufreq/energy_performance_preference; do echo "$epp" > "$e" 2>/dev/null || true; done
  [ -n "${no_turbo:-}" ] && echo "$no_turbo" > $sysc/intel_pstate/no_turbo
  sysctl -q kernel.perf_event_paranoid="$paranoid"
  [ -n "${uncore_min:-}" ] && set_uncore "$uncore_min" "$uncore_max"
  rm -f "$state"; echo "restored"
else
  echo "usage: $0 on|off [CPU]" >&2; exit 1
fi
