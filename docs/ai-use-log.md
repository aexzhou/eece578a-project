# AI-use log

The course requires, in report Section 7: which tools, for what, what they got wrong, and logs with token usage.
Add one row per session, on the day it happens. Export or save the transcript to `docs/ai-logs/` and link it.

The model used for this project is Claude Opus 5.5, primarily through the Claude Code harness.

Please see `docs/ai-logs/` for representative transcripts of how AI was used in this project.

Note: `docs/ai-logs/` omits every small log used for the iterative development for `IndirectPrefetch.cpp` to better uphold the signal to noise ratio of AI-use representation shown under `ai-logs`. The following describes, in detail, how a typical conversation with Claude Code sounds like during the development of `IndirectPrefetch.cpp`:

The styles of my typical prompts:
- Why does `XYZ` fail as of now? Guide me through how I can debug similar issues in the future.
- Please scaffold the function `foobar()` such that I can start turning my psuedo-code into proper C++ (i.e., write the first few lines of the function, with the types declared).
- How do I do `XYZ` again in C++?
- Why can't I do `XYZ` in C++?
- Here are my list of TODOs right now, write comments and include some small hints so I can get started on `XYZ` portion of the code.
