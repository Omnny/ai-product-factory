# Factory checker regression evidence

Run `python3 -m unittest discover -s scripts -p 'test_*.py'` from the root.
For each change below, the parent is the pre-fix revision. Replay by copying
the changed tests onto that parent in a disposable checkout. The commit that
adds each section contains its corresponding tested fix.

## Isolated contract tests and discovery

At db16c78 the 51 tests missed 13 of 24 selected changes to the checker.
The fixture often had several reasons to fail, so removing a rule could go
unnoticed. The 13 tests starting with `test_extra_arch` isolate upstream
obligations, illegal links, tag types, retired code, slow-suite selection,
matrix failure and invalid option combinations. The extended suite passed
64 tests and detected all 24 changes in the same focused experiment. This
sample measures those specific changes only. CI runs explicit discovery and
rejects an empty suite, since default discovery at the root found no tests.
