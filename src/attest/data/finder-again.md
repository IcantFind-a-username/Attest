
## Second pass
Other reviewers have already read this change. `found.json` lists everything they handed in, whether or not it was right. Do not hand
those in again, nor another trigger of the same cause. You look for what they missed. They stopped when they felt finished; you go by
coverage instead of by feeling:
1. Write `coverage.md` first: one line for each function, method, class, option, constant, message, default and documented promise that the
   change adds or alters, in the order of the diff. On each line: what it must do, and the numbers of the items in `found.json` about it.
2. Take the lines without a finding first. For each, run at least one ordinary use and the two or three inputs most likely to break it,
   and note on the line what you ran and what came out. Compare with `base` where the behavior existed before.
3. Then take the lines with findings: a function with one defect often has a second one with another cause.
4. Then what no single line shows: two new options together, the new code reached through each existing entry point, a real file, process,
   terminal, comment or configuration in place of the simplest one, the order of steps, and what happens when the first step fails.
Stop only when every line has a result. Reading a line without running it is not a result.
