#!/usr/bin/env bash
# Pass tests: (1) guard-page legality + output equality on synthetic loops,
# (2) the pass fires on the IS and CG hot loops.
#   pass/test/run_tests.sh [path/to/IndirectPrefetch.so]
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; repo="$here/../.."
. "$repo/scripts/env.sh"
P=${1:-${PLUGIN:-$repo/pass/build/IndirectPrefetch.so}}
LOAD=(-fpass-plugin="$P" -Xclang -load -Xclang "$P")
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
fail=0

"$CC" -O3 "$here/guard_test.c" -o "$t/ref"
"$t/ref" > "$t/ref.out"
for d in 1 2 8 64 256 4096; do
  for s in true false; do
    "$CC" -O3 "${LOAD[@]}" -mllvm -ipf-distance=$d -mllvm -ipf-stride=$s \
      -Rpass=indirect-prefetch "$here/guard_test.c" -o "$t/pf" 2> "$t/remarks"
    n=$(grep -c 'remark: prefetching' "$t/remarks" || true)
    if ! "$t/pf" > "$t/pf.out"; then
      echo "FAIL d=$d stride=$s: crashed (out-of-bounds look-ahead?)"; fail=1; continue
    fi
    if cmp -s "$t/ref.out" "$t/pf.out"; then echo "ok   d=$d stride=$s  ($n loads prefetched)"
    else echo "FAIL d=$d stride=$s: output differs"; fail=1; fi
  done
done

if [ -d "$AJ" ]; then
  for k in is cg; do
    extra=(); [ $k = is ] && extra=(-include "$repo/bench/nas-compat.h")
    "$CC" -O3 -w "${LOAD[@]}" "${extra[@]}" -I"$AJ/nas-$k" -Rpass=indirect-prefetch \
      -S -emit-llvm "$AJ/nas-$k/$k.c" -o /dev/null 2> "$t/$k.r"
    echo "$k: $(grep -c 'remark: prefetching' "$t/$k.r") indirect loads prefetched"
  done
  grep -q 'is.c:392' "$t/is.r" && echo "ok   IS hot loop (is.c:392) transformed" || { echo "FAIL IS hot loop not transformed"; fail=1; }
  grep -q 'cg.c:423' "$t/cg.r" && echo "ok   CG SpMV loop (cg.c:423) transformed" || { echo "FAIL CG SpMV loop not transformed"; fail=1; }
fi
exit $fail
