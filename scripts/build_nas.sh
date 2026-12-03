#!/usr/bin/env bash
# Build one NAS kernel variant from the pinned A&J artifact sources.
#
#   scripts/build_nas.sh <is|cg> <B|C> <no|man|man-nostride|port> [d]
#
#   no            B0: clang $CFLAGS_BASE, no prefetches (is.c / cg.c)
#   ldp           B1: is.c / cg.c at -O3, then LLVM's LoopDataPrefetch via opt
#                     P = prefetch distance in *instructions* (default $LDP_DIST)
#   man           A&J manual prefetches, stride + indirect, distance d (default 64)
#   man-nostride  A&J manual prefetches, indirect only, distance d (for C3)
#   port          is.c / cg.c through pass/IndirectPrefetch ($PLUGIN), c = d (default 64)
#   port-nostride same, indirect prefetch only (for C3)
#
# Output: build/$MACHINE/<bench>-<class>-<cfg>[-d<d>] plus a .cmd file with the
# exact commands and a prefetch-instruction count as a sanity check.
#
# Two fixes are needed for modern clang (16+), both applied to every IS variant
# so that the configurations stay comparable:
#   * is.c calls timer_*() and c_print_results() with no prototype. clang now
#     rejects implicit declarations; bench/nas-compat.h supplies them. Do NOT
#     use -Wno-error=implicit-function-declaration instead: timer_read() would
#     be assumed to return int and the result would be garbage.
#   * is.c's local clock_t start/end collide with c_timers.c's global start[]
#     under -fno-common (the default since clang 11), so they are renamed.
set -euo pipefail
. "$(dirname "$0")/env.sh"

bench=${1:?bench}; cls=${2:?class}; cfg=${3:?config}; d=${4:-64}
src="$AJ/nas-$bench"; common="$AJ/nas-common"
[ -d "$src" ] || { echo "no sources at $src (did you add the submodule?)" >&2; exit 1; }

# Pick the input class. The artifact ships class B; other classes get a copy of
# the sources with a rewritten npbparams.h (quoted #include searches the source
# file's own directory first, so -D or -I cannot override it).
if [ "$cls" != B ]; then
  [ "$bench" = is ] || { echo "only IS supports a non-B class here" >&2; exit 1; }
  csrc="$REPO/build/src/is-$cls"; mkdir -p "$csrc"
  cp "$src"/is.c "$src"/isswpf.c "$src"/npb-C.h "$csrc"/
  sed "s/#define CLASS 'B'/#define CLASS '$cls'/" "$src/npbparams.h" > "$csrc/npbparams.h"
  src="$csrc"
fi

extra=(); libs=("$common/c_print_results.c" "$common/c_timers.c" "$common/wtime.c")
if [ "$bench" = is ]; then
  extra=(-include "$REPO/bench/nas-compat.h" -Dstart=is_clock_start -Dend=is_clock_end)
else
  libs+=("$common/c_randdp.c")
fi

name="$bench-$cls-$cfg"
case "$cfg" in
  no)           file="$src/$bench.c";     defs=() ;;
  man)          file="$src/${bench}swpf.c"; defs=(-DFETCHDIST="$d" -DSTRIDE); name+="-d$d" ;;
  man-nostride) file="$src/${bench}swpf.c"; defs=(-DFETCHDIST="$d");          name+="-d$d" ;;
  port|port-nostride)
                file="$src/$bench.c";     defs=(); name+="-d$d"
                [ -f "$PLUGIN" ] || { echo "PLUGIN='$PLUGIN' not found; build pass/ first" >&2; exit 1; }
                # -Xclang -load makes the plugin's -mllvm options known to clang;
                # -fpass-plugin alone loads it too late for option parsing.
                stride=true; [ "$cfg" = port-nostride ] && stride=false
                # shellcheck disable=SC2206
                extra+=(-fpass-plugin="$PLUGIN" -Xclang -load -Xclang "$PLUGIN"
                        -mllvm -ipf-distance="$d" -mllvm -ipf-stride=$stride $PASS_ARGS) ;;
  ldp)          file="$src/$bench.c";  defs=() ;;
  *) echo "unknown config $cfg" >&2; exit 1 ;;
esac

out="$BUILD/$name";
obj="$BUILD/obj/$name.o";
mkdir -p "$BUILD/obj"


if [ "$cfg" = ldp ]; then
  # Bitcode, not textual .ll: .ll drops use-list order, which changed CG's
  # codegen (LSR picked a different loop shape) even with P=0. Through .bc the
  # P=0 build is identical to B0 on IS-B, IS-C and CG-B. Inspect with llvm-dis.
  P=${LDP_DIST:-420}; ll="$BUILD/obj/$name.bc"; bc="$BUILD/obj/$name.ldp.bc"
  # shellcheck disable=SC2086
  cc1=("$CC" $CFLAGS_BASE "${extra[@]}" -c -emit-llvm "$file" -o "$ll")
  opt1=("$OPT" -passes=loop-data-prefetch -prefetch-distance="$P" -cache-line-size=64 "$ll" -o "$bc")
  # shellcheck disable=SC2086
  cc1b=("$CC" $CFLAGS_BASE -Xclang -disable-llvm-passes -c "$bc" -o "$obj")
  "${cc1[@]}"; "${opt1[@]}"; "${cc1b[@]}"
  cc1=("${cc1[@]}" "&&" "${opt1[@]}" "&&" "${cc1b[@]}")   # so the .cmd file records all three
else
  # shellcheck disable=SC2086
  cc1=("$CC" $CFLAGS_BASE "${extra[@]}" "${defs[@]}" -c "$file" -o "$obj")
  "${cc1[@]}"
fi
# shellcheck disable=SC2086
cc2=("$CC" $CFLAGS_BASE "$obj" "${libs[@]}" -lm -o "$out")
"${cc2[@]}"

# # shellcheck disable=SC2086
# cc1=("$CC" $CFLAGS_BASE "${extra[@]}" "${defs[@]}" -c "$file" -o "$obj")
# # shellcheck disable=SC2086
# cc2=("$CC" $CFLAGS_BASE "$obj" "${libs[@]}" -lm -o "$out")


# "${cc1[@]}"; "${cc2[@]}"




npf=$(objdump -d "$out" | grep -cE 'prefetch|prfm' || true)
{ echo "# $(date -u +%Y-%m-%dT%H:%M:%SZ)  $("$CC" --version | head -1)"; echo "${cc1[*]}"; echo "${cc2[*]}"
  echo "# prefetch instructions in binary: $npf"; } > "$out.cmd"
echo "built $out  (prefetch insns: $npf)"

# Sanity: the baseline must have none, the manual variants must have some.
if [ "$cfg" = no ] && [ "$npf" -ne 0 ]; then echo "WARNING: B0 contains prefetches" >&2; fi
if [[ "$cfg" == man* || "$cfg" == port* ]] && [ "$npf" -eq 0 ]; then echo "ERROR: $cfg build has no prefetches" >&2; exit 1; fi
if [[ "$cfg" == man* || "$cfg" == port* || "$cfg" == ldp ]] && [ "$npf" -eq 0 ]; then echo "ERROR: $cfg build has no prefetches" >&2; exit 1; fi