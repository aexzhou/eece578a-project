# Source this from the repo root:   . scripts/env.sh
# Edit the three EDIT lines once per machine (or export them before sourcing).

export REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# Machine tag used in build dirs and CSV rows.
#   adl   = Machine 1, i7-12700KF (Alder Lake), Debian 13
#   m1pro = Machine 2, MacBook M1 Pro
#   clx   = Machine 3, ECE server VM (Cascade Lake)
export MACHINE="${MACHINE:-adl}"                                  # EDIT

# Your LLVM 23.1.4 build (commit 7a941df). Must contain clang and opt.
export LLVM_BIN="${LLVM_BIN:-$HOME/llvm-project/build/bin}"        # EDIT
export CC="$LLVM_BIN/clang"
export OPT="$LLVM_BIN/opt"

# Logical CPU to pin to on Machine 1. Must be a P-core thread and not CPU 0.
# prep_machine1.sh takes its SMT sibling offline.
export PIN_CPU="${PIN_CPU:-2}"                                    # EDIT

# Baseline flags for every configuration (B0 = clang $CFLAGS_BASE).
export CFLAGS_BASE="${CFLAGS_BASE:--O3}"

# A&J artifact, pinned (MIT licence). Added as a submodule by setup.
export AJ="$REPO/bench/aj-artifact/program"
export AJ_COMMIT=629b1606a0e8e67469261ea5e55df891398a7115

# Ported pass (Phase 1). Leave empty until the plugin builds.
export PLUGIN="${PLUGIN:-}"            # e.g. $REPO/pass/build/IndirectPrefetch.so
export PASS_ARGS="${PASS_ARGS:-}"      # extra flags, e.g. "-mllvm -ipf-distance=64"

export BUILD="$REPO/build/$MACHINE"
mkdir -p "$BUILD"

if [ ! -x "$CC" ]; then
  echo "env.sh: WARNING: $CC not found. Fix LLVM_BIN." >&2
fi
