# Source this from the repo root:   . scripts/env.sh
# Machine-specific settings live in config/<name>.env, not here. The file is
# chosen by MACHINE_CONFIG=<name> if set, else by matching CONFIG_HOST= to this
# host's name. Anything already exported in the shell overrides the file.
#
# Prints a status report on stderr: every check in an interactive shell, and
# only the WARN/FAIL lines when another script sources it (ENV_VERBOSE=1 forces
# the full report, ENV_QUIET=1 silences it). It never exits or returns non-zero,
# so scripts that source it under `set -e` keep their own error handling.

export REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# ---- machine config -------------------------------------------------------
#   config/machine1.env  adl   i7-12700KF (Alder Lake), Debian 13
#   (machine2: m1pro, MacBook M1 Pro; machine3: clx, ECE server VM; add as needed)
_env_host="${HOSTNAME:-$(uname -n)}"
MACHINE_CONFIG_FILE=""
if [ -n "${MACHINE_CONFIG:-}" ]; then
  MACHINE_CONFIG_FILE="$REPO/config/$MACHINE_CONFIG.env"
else
  for _f in "$REPO"/config/*.env; do
    if grep -qE "^CONFIG_HOST=\"?$_env_host\"?([[:space:]]|$)" "$_f" 2>/dev/null; then
      MACHINE_CONFIG_FILE="$_f"; break
    fi
  done
fi
# Each value loaded from the file is remembered in ENVCFG_LAST_<KEY>. On a
# re-source, a variable still holding that remembered value is reloaded, so
# edits to the config file take effect. A variable holding anything else was
# set by you (or by an older env.sh) and overrides the file, with a WARN below.
_env_overrides=""
if [ -f "$MACHINE_CONFIG_FILE" ]; then
  while IFS='=' read -r _k _val || [ -n "$_k" ]; do
    _k="${_k#"${_k%%[![:space:]]*}"}"                 # trim leading spaces
    case "$_k" in ''|\#*) continue ;; esac
    _env_file_val=$(eval "printf '%s' $_val")         # expands $HOME, drops # comments
    _env_last="ENVCFG_LAST_$_k"
    if [ -n "${!_k+x}" ] && [ "${!_k}" != "${!_env_last-}" ] && [ "${!_k}" != "$_env_file_val" ]; then
      _env_overrides="$_env_overrides $_k"            # yours: shell wins
      continue
    fi
    export "$_k=$_env_file_val" "$_env_last=$_env_file_val"
  done < "$MACHINE_CONFIG_FILE"
fi
export MACHINE_CONFIG_FILE

# Fallbacks only used when no config file matched (env.sh reports FAIL below).
export MACHINE="${MACHINE:-unknown}"
export LLVM_BIN="${LLVM_BIN:-$HOME/llvm-project/build/bin}"
export LLVM_VERSION_WANT="23.1.4"
export CC="$LLVM_BIN/clang"
export OPT="$LLVM_BIN/opt"
export LLVM_MCA="$LLVM_BIN/llvm-mca"   # Step 7 (optional T̂c validation)
# CMake package dir for building pass/, so find_package(LLVM) can't pick up the
# system LLVM 18:  cmake -S pass -B pass/build -DLLVM_DIR="$LLVM_DIR"
export LLVM_DIR="${LLVM_DIR:-$(cd "$LLVM_BIN/.." 2>/dev/null && pwd)/lib/cmake/llvm}"

# PIN_CPU, CFLAGS_BASE, LDP_DIST and the cost-model constants come from the
# config file. These fallbacks keep scripts working without one.
export PIN_CPU="${PIN_CPU:-2}"
export CFLAGS_BASE="${CFLAGS_BASE:--O3}"

# A&J artifact, pinned (MIT licence). Added as a submodule by setup.
export AJ="$REPO/bench/aj-artifact/program"
export AJ_COMMIT=629b1606a0e8e67469261ea5e55df891398a7115

# Ported pass. Defaults to the CMake build output if it exists.
if [ -z "${PLUGIN:-}" ]; then
  for _p in "$REPO/pass/build/IndirectPrefetch.so" "$REPO/pass/build/IndirectPrefetch.dylib"; do
    [ -f "$_p" ] && PLUGIN="$_p" && break
  done
fi
export PLUGIN="${PLUGIN:-}"
export OPT_PASSES="${OPT_PASSES:-indirect-prefetch}"  # name for `opt -passes=` (port_status.sh)
# Extra pass flags. build_nas.sh already sets -ipf-distance and -ipf-stride.
export PASS_ARGS="${PASS_ARGS:-}"

export BUILD="$REPO/build/$MACHINE"
mkdir -p "$BUILD" 2>/dev/null

# ---- status report --------------------------------------------------------
_env_verbose=0
case $- in *i*) _env_verbose=1 ;; esac
[ "${ENV_VERBOSE:-0}" = 1 ] && _env_verbose=1
_env_nfail=0; _env_nwarn=0
_env_ok()   { [ "$_env_verbose" = 1 ] && [ "${ENV_QUIET:-0}" != 1 ] && echo "env.sh: [ ok ] $*" >&2; return 0; }
_env_warn() { _env_nwarn=$((_env_nwarn+1)); [ "${ENV_QUIET:-0}" != 1 ] && echo "env.sh: [WARN] $*" >&2; return 0; }
_env_fail() { _env_nfail=$((_env_nfail+1)); [ "${ENV_QUIET:-0}" != 1 ] && echo "env.sh: [FAIL] $*" >&2; return 0; }

_env_ok "REPO=$REPO  MACHINE=$MACHINE"
if [ -f "$MACHINE_CONFIG_FILE" ]; then _env_ok "config: ${MACHINE_CONFIG_FILE#$REPO/}"
elif [ -n "${MACHINE_CONFIG:-}" ]; then _env_fail "MACHINE_CONFIG=$MACHINE_CONFIG but $REPO/config/$MACHINE_CONFIG.env does not exist"
else _env_fail "no config/*.env has CONFIG_HOST=$_env_host (set MACHINE_CONFIG=<name> or add one)"; fi
for _k in $_env_overrides; do
  _env_warn "$_k='${!_k}' from your shell overrides ${MACHINE_CONFIG_FILE#$REPO/} (unset $_k to use the file)"
done

# clang: present, and the 23.1.4 build rather than a system LLVM 18.
if [ -x "$CC" ]; then
  _v=$("$CC" --version 2>/dev/null | head -1 || true)
  case "$_v" in
    *"version $LLVM_VERSION_WANT"*) _env_ok "clang: $_v" ;;
    *) _env_fail "clang at $CC is '$_v', expected $LLVM_VERSION_WANT. Fix LLVM_BIN." ;;
  esac
else
  _env_fail "clang not found at $CC. Fix LLVM_BIN."
fi

# opt: needed for B1 (loop-data-prefetch) and the opt route in port_status.sh.
if [ -x "$OPT" ]; then
  _v=$("$OPT" --version 2>/dev/null | grep -m1 -o 'LLVM version [0-9.]*' || true)
  case "$_v" in
    *"$LLVM_VERSION_WANT"*) _env_ok "opt: $_v" ;;
    *) _env_fail "opt at $OPT is '$_v', expected $LLVM_VERSION_WANT." ;;
  esac
else
  _env_fail "opt not found at $OPT. Fix LLVM_BIN."
fi

if [ -f "$LLVM_DIR/LLVMConfig.cmake" ]; then _env_ok "LLVM_DIR=$LLVM_DIR"
else _env_fail "no LLVMConfig.cmake in LLVM_DIR=$LLVM_DIR (pass/ will not build against 23)"; fi

if [ -x "$LLVM_MCA" ]; then _env_ok "llvm-mca: $LLVM_MCA"
else _env_ok "llvm-mca not built (only needed for optional Step 7 validation)"; fi

# Pass plugin.
if [ -z "$PLUGIN" ]; then
  _env_warn "PLUGIN not set and pass/build has no plugin. Build it: cmake -S pass -B pass/build -DLLVM_DIR=\"\$LLVM_DIR\" && cmake --build pass/build"
elif [ ! -f "$PLUGIN" ]; then
  _env_fail "PLUGIN=$PLUGIN does not exist"
else
  _env_ok "PLUGIN=$PLUGIN"
  if command -v ldd >/dev/null 2>&1; then
    _l=$(ldd "$PLUGIN" 2>/dev/null | grep -o 'libLLVM[^ ]*' | head -1 || true)
    case "$_l" in
      *18*) _env_fail "plugin links $_l (LLVM 18), not $LLVM_VERSION_WANT" ;;
    esac
  fi
fi

# A&J artifact submodule.
if [ -d "$AJ" ]; then
  _c=$(git -C "$REPO/bench/aj-artifact" rev-parse HEAD 2>/dev/null || true)
  if [ "$_c" = "$AJ_COMMIT" ]; then _env_ok "A&J artifact at pinned commit ${AJ_COMMIT:0:7}"
  else _env_warn "A&J artifact at ${_c:-?}, expected $AJ_COMMIT"; fi
else
  _env_fail "A&J artifact missing at $AJ (git submodule update --init)"
fi

# Flags: TTI costs need a target CPU (Step 7).
case " $CFLAGS_BASE " in
  *" -march="*|*" -mcpu="*) _env_ok "CFLAGS_BASE=$CFLAGS_BASE" ;;
  *) _env_warn "CFLAGS_BASE='$CFLAGS_BASE' has no -march/-mcpu: TTI will use generic x86 costs (Step 7)" ;;
esac

# Pinning and machine state (Linux only).
if [ "$(uname)" = Linux ]; then
  _s=/sys/devices/system/cpu
  if [ ! -d "$_s/cpu$PIN_CPU" ]; then
    _env_fail "PIN_CPU=$PIN_CPU does not exist"
  elif [ "$PIN_CPU" = 0 ]; then
    _env_fail "PIN_CPU=0: pick a P-core thread other than CPU 0"
  else
    _env_ok "PIN_CPU=$PIN_CPU"
    _g=$(cat "$_s/cpu$PIN_CPU/cpufreq/scaling_governor" 2>/dev/null || true)
    _t=$(cat "$_s/intel_pstate/no_turbo" 2>/dev/null || true)
    _sib=$(cat "$_s/cpu$PIN_CPU/topology/thread_siblings_list" 2>/dev/null || true)
    if [ "$_g" = performance ]; then _env_ok "governor=performance no_turbo=${_t:-n/a} siblings=$_sib"
    else _env_warn "governor=${_g:-n/a} (not timing-ready: sudo scripts/prep_machine1.sh on)"; fi
  fi
  _thp=$(grep -o '\[[a-z]*\]' /sys/kernel/mm/transparent_hugepage/enabled 2>/dev/null || true)
  _env_ok "THP=${_thp:-n/a} (recorded by sysinfo.sh)"
  if command -v perf >/dev/null 2>&1; then _env_ok "perf: $(command -v perf)"
  else _env_warn "perf not in PATH (needed for counters in the sweep)"; fi
fi

if [ -d "$BUILD" ] && [ -w "$BUILD" ]; then _env_ok "BUILD=$BUILD"
else _env_fail "cannot create/write BUILD=$BUILD"; fi

if [ "${ENV_QUIET:-0}" != 1 ]; then
  if [ "$_env_nfail" -gt 0 ]; then
    echo "env.sh: FAILED ($_env_nfail fail, $_env_nwarn warn)" >&2
  elif [ "$_env_verbose" = 1 ]; then
    echo "env.sh: OK ($_env_nwarn warn)" >&2
  fi
fi

unset -f _env_ok _env_warn _env_fail
unset _env_verbose _env_nfail _env_nwarn _env_host _env_overrides _env_last _env_file_val _f _k _val _p _v _c _l _s _g _t _sib _thp
