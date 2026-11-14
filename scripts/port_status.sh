#!/usr/bin/env bash
# Phase 0 status gate: does the ported pass fire, and on which kernels?
#
#   PLUGIN=/path/to/pass.so scripts/port_status.sh
#
# Compiles each A&J kernel to IR at $CFLAGS_BASE, once without and once with the
# plugin, and counts calls to @llvm.prefetch. Pass-agnostic: it does not depend
# on your pass's name, remarks or flags. Also tries the opt route, in case the
# pass is only registered for `opt -passes=` and not at a clang extension point
# (for pass/IndirectPrefetch: OPT_PASSES=indirect-prefetch).
#
# State A: fires on all kernels AND you already have C1-C5 numbers
# State B: fires on IS or a subset
# State C: does not load, or fires on nothing
set -uo pipefail
. "$(dirname "$0")/env.sh"
[ -n "$PLUGIN" ] && [ -f "$PLUGIN" ] || { echo "State C: no plugin at PLUGIN='$PLUGIN'"; exit 0; }

compat="$REPO/bench/nas-compat.h"
kflags() {  # bash 3 compatible (macOS), so no associative array
  case $1 in
    is)       echo "-include $compat -I$AJ/nas-is $AJ/nas-is/is.c" ;;
    cg)       echo "-I$AJ/nas-cg $AJ/nas-cg/cg.c" ;;
    randacc)  echo "$AJ/randacc/randacc.c" ;;
    hj2)      echo "-I$AJ/hashjoin-ph-2 -I$AJ/hashjoin-ph-2/src $AJ/hashjoin-ph-2/src/npj2epb.c" ;;
    hj8)      echo "-I$AJ/hashjoin-ph-8 -I$AJ/hashjoin-ph-8/src $AJ/hashjoin-ph-8/src/npj8epb.c" ;;
    graph500) echo "-std=c99 -I$AJ/graph500 -I$AJ/graph500/generator $AJ/graph500/seq-csr/seq-csr.c" ;;
  esac
}
npf() { grep -c 'call void @llvm.prefetch' "$1" || true; }
log="$REPO/data/raw/phase0/port_status-$MACHINE.txt"; mkdir -p "$(dirname "$log")"
tmp=$(mktemp -d)
fired=0; total=0
{
printf "%-9s %8s %10s %10s   %s\n" kernel base clang+pass opt+pass note
for k in is cg randacc hj2 hj8 graph500; do
  [ $k = hj8 ] || total=$((total+1))
  # shellcheck disable=SC2086
  if "$CC" $CFLAGS_BASE -w -S -emit-llvm $(kflags $k) -o "$tmp/$k.ll" 2>"$tmp/$k.err"
  then base=$(npf "$tmp/$k.ll"); else base=ERR; fi
  # shellcheck disable=SC2086
  if "$CC" $CFLAGS_BASE -w -S -emit-llvm -fpass-plugin="$PLUGIN" -Xclang -load -Xclang "$PLUGIN" $PASS_ARGS $(kflags $k) -o "$tmp/$k.p.ll" 2>"$tmp/$k.p.err"
  then withp=$(npf "$tmp/$k.p.ll"); else withp=ERR; fi
  # opt route: -O3 IR (no optnone) then your pass on top. Set OPT_PASSES to your
  # pass's registered name, e.g. OPT_PASSES=indirect-prefetch
  viaopt=-
  if [ -n "${OPT_PASSES:-}" ] && [ "$base" != ERR ]; then
    if "$OPT" -load-pass-plugin="$PLUGIN" -passes="${OPT_PASSES}" "$tmp/$k.ll" -S -o "$tmp/$k.o.ll" 2>"$tmp/$k.o.err"
    then viaopt=$(npf "$tmp/$k.o.ll"); else viaopt=ERR; fi
  fi
  note=""
  [ "$withp" = ERR ] && note="clang: $(grep -m1 -i error "$tmp/$k.p.err")"
  [ "$viaopt" = ERR ] && note="$note opt: $(grep -m1 -i error "$tmp/$k.o.err")"
  if { [ "$withp" != ERR ] && [ "$base" != ERR ] && [ "$withp" -gt "$base" ]; } || \
     { [ "$viaopt" != - ] && [ "$viaopt" != ERR ] && [ "$viaopt" -gt 0 ]; }; then
    [ $k = hj8 ] || fired=$((fired+1)); fi
  printf "%-9s %8s %10s %10s   %s\n" "$k" "$base" "$withp" "$viaopt" "$note"
done
echo
if   [ $fired -eq 0 ];      then echo "=> State C: plugin fires on no kernel."
elif [ $fired -lt $total ]; then echo "=> State B: fires on $fired of $total kernels (HJ-8 not counted). Nov 18 freeze applies."
else echo "=> Fires on all $total kernels (HJ-8 not counted): State A if you already have C1-C5 numbers, else treat as B."; fi
echo "(HJ-8 is not counted: a single-level pass can only cover the first load of its"
echo " 4-deep chain, as A&J's pass also could not follow it. C4 uses the manual variants.)"
} | tee "$log"
rm -rf "$tmp"
