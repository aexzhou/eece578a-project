# AI-use log

The course requires, in report Section 7: which tools, for what, what they got wrong, and logs with token usage.
Add one row per session, on the day it happens. Export or save the transcript to `docs/ai-logs/` and link it.

Token usage: for claude.ai sessions, the explain-usage skill gives a per-session breakdown; for API or Claude Code use, copy the totals the tool reports.

| Date | Tool / model | Purpose | What it produced | What it got wrong | How the error was caught | Tokens (in / out) | Log |
|---|---|---|---|---|---|---|---|
| 2026-11-13 | Claude (Opus 5.5), claude.ai | Phase 0 setup: repo layout, build/run/summary scripts, Machine 1 prep | `scripts/*`, `bench/nas-compat.h`, this file | | | | |
| 2026-12-02/03 | Claude Code (Opus 5.5), overnight session | Analyse sweep1; harness fixes; Steps 6–13 (latency benchmark, TTI Tc + equation (1) in the pass, RandomAccess driver, microbenchmark, sweep 2, analysis and figure scripts) | `scripts/{measure_latency,analyze,figures}.py`, `bench/{ptrchase,microbench}/`, `bench/randacc-driver.c`, model code in `pass/IndirectPrefetch.cpp`, uncore pinning in `prep_machine1.sh`, `work/overnight-notes.md` | (1) Blamed IS-C's bimodal times on THP; (2) then on the floating uncore clock; (3) claimed d=1 meant an indirect offset of 0 (the code already used max(1, c/2)); (4) `ore::NV` with a double did not compile; (5) first figure (b) drew marker labels over the data; (6) suspected RandomAccess's look-ahead load reads a stale `ran[]` (it does not: f is applied to the not-yet-updated value); (7) edited `scripts/analyze.py` while a timing launch was queued, so the harness refused that launch (uncommitted code) | (1) 8 runs with 100% huge pages, still slow; (2) IS-C rerun with the uncore pinned, still bimodal, so the cause is open; (3) reading the pass source; (4) compiler error; (5) rendered the SVG with headless Chrome and looked; (6) reading `randaccswpf.c`; (7) the harness's NOT READY gate; committed and relaunched, 20 min lost | (fill in) | (export transcript) |
