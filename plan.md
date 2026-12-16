# Plan: finish adapting the port agent and evals to the new Jython `main`

Written 2026-12-15, against Jython `5d5b0d2fb` and harness `3b60cbe` on branch
`port-agent`.

## Goal

An agent that brings one built-in method or function into line with CPython
3.11, unattended, and a measured answer to whether it does so better than a
single Claude session with only the plugin. If it does not, the plugin alone
wins and the agent should not be adopted.

## Where things stand

| Part | State |
|---|---|
| Plugin (`guide.md`, `hooks/`, `skills/`, `tools/`) | **Done** for the new `main`; not yet tried in a real porting session |
| Agent (`agent/`) | **Step 1 done** for the new `main` with `--billing plan`, and piloted. `--billing api` is broken (see step 3) |
| Evals (`evals/`) | **Step 2 done** for `main` at `5d5b0d2fb`: pass `--base 5d5b0d2fb`. Piloted |
| Pilot | **Step 3 done** for the new `main`; next is step 3b. An earlier one ran on the old `main`: 6 runs, about $3.23 API-equivalent, 7 minutes and 20% of a Pro five-hour session each. It showed that sign-in, sandbox, caps and resume work; its results don't carry over |

What changed underneath us:

- 15 of the 24 eval targets now exist in Jython. Only `list.insert` and
  `str.zfill` pass all their hidden cases; the other 13 are partly wrong,
  mostly because optional arguments are required.
- The other 9 are still missing: `chr`, `divmod`, `ord`, `dict.get`,
  `dict.setdefault`, `float.is_integer`, `int.bit_count`, `int.to_bytes`,
  `str.removeprefix`.
- None of the 27 reference patches apply.
- Functions, lambdas, `for` loops, unpacking and larger dict displays now run.

So the work is now **finishing** existing methods as well as **writing**
missing ones. Both the agent and the evals need to handle the two.

## Decisions that still hold

- Claude Opus 5.5 at `high` effort in both arms.
- The baseline is one session with the current plugin.
- Everything lives in this repository; nothing is added to Jython's.
- You start, or explicitly approve, every run that uses your plan or credit.
- The agent commits to a local branch at most. It never pushes or opens a PR.

## Step 1: Update the agent (done 2026-12-15)

Measuring the limits corrected item 5's list: `float` works as a dict key,
iterating over a dict silently yields nothing, `x in dict` fails, `try` never
catches, and a `str` inside a tuple prints without quotes.

About 30 minutes of Claude's time. Uses no eval runs.

1. **Accept methods that exist** (`agent/port.py`). Preflight stops refusing
   them and reports "missing" or "exists" instead.
2. **Write the probes first.** The probe session already works without seeing
   the port, so it can run before it. Run the probes on the untouched build:
   - the target exists and every probe matches: stop, there is nothing to do,
     and no porting session is paid for. This needs a minimum number of valid
     probes left after item 4's discards; with fewer, port anyway;
   - otherwise port as now. The porting session is not shown the probes until
     a repair round, so it cannot simply fit them.
3. **Reword the shared task** from "port" to "make `X` behave exactly as in
   CPython 3.11", true of both kinds. Both arms must get the same text. Fix the
   hint that says unexposed Java is "not exposed to Python".
4. **Reject probes that fail for someone else's reason.** In the pilot, 6 of
   the 7 dismissed probes needed another missing name, such as `ord` or
   `list.append`. Tell the probe session which names exist, and discard a probe
   whose error names a missing attribute or function other than the target.
5. **Re-measure the limits** in `agent/probes.py`:
   - drop what now works: `def`, `lambda`, `for`, chained assignment, dict
     displays, `type(x)`, `int("3")`, `bytes ==`, tuple and non-ASCII `str`
     output;
   - keep what still fails: `import`, `class`, f-strings, chained comparison,
     `len(dict)`, `list(...)`, `None` or `float` as dict keys, list and bytes
     output;
   - leave the operators alone: still only `+ - * & | ^`, and no `+=` or other
     in-place form. `6/2` appears to work only because CPython folds constants;
   - look inside nested code objects when checking opcodes, now that lambdas
     and functions are allowed.
6. **Cover the new test suites** (`agent/gate.py`): name failing `kernelTest`
   cases, accept tests added there, and ignore reports left by earlier builds.

Done when:

- the offline tests pass, with new ones for each item above;
- a scripted end-to-end run, with fake replies but real builds, succeeds for
  one method that exists (`str.find`) and one that is missing (`chr`), and
  stops early for one that is already right (`str.zfill`);
- replaying session commands against the fake local API shows no new refusals
  and the same isolation as before.

## Step 2: Rebuild the evals (done 2026-12-15)

What differs from the plan below:

- The 3 added "write" targets are `int.bit_length`, `list.copy` and
  `str.casefold`. The pilot targets are `list.index`, `str.startswith` and
  `dict.pop`. `dict.pop` can't count, because Jython prints no `KeyError`
  properly and so its main error can't be checked.
- Jython's own test `StaticTYPETest`, "A race takes place", fails at random on
  untouched code: 1 time in 12 on an idle machine and 8 in 31 on a busy one. The
  gate and the grader ignore exactly that failure, and the task text, which both
  arms get, says so.
- A deliberately wrong patch must also fix something, so that it can't pass the
  self-check merely by failing to start.

About an hour of Claude's time, mostly builds. Uses no eval runs.

1. **Choose 24 targets**, 12 of each kind, 6 of each in the reduced set:

   | Finish (exists, partly wrong) | Write (missing) |
   |---|---|
   | `list.extend`, `list.pop`, `list.sort`, `str.count`, `str.endswith`, `str.expandtabs`, `str.find`, `str.join`, `str.partition`, `str.rindex`, `str.splitlines`, `tuple.index` | The 9 listed above, plus 3 to choose from `dict.pop`, `dict.update`, `int.bit_length`, `list.copy`, `str.casefold` |

   Dropped: `list.insert` and `str.zfill` (already right) and `str.title` (one
   failing case).
2. **Use separate pilot targets**, outside the 24, one or two of each kind.
   The pilot then tests the machinery without showing us anything about the
   tasks that count.
3. **Review the hidden cases.** Keep those that are still fair, and add cases
   for optional arguments where "finish" targets go wrong.
4. **Change the rules for "finish" tasks.** Some cases pass before any work, so
   "every case fails untouched" no longer applies:
   - each task must have at least 3 cases that fail untouched;
   - *solved* still means every case passes, so breaking what worked counts;
   - the secondary score is the share of initially failing cases now fixed;
   - a run the agent stops early, because its probes found nothing to do, is
     graded like any other, so a wrong early stop counts as unsolved.
     `evals.compare` reports early stops separately.
5. **Write new references**: one known-good patch per target, and at least 4
   deliberately wrong ones, 2 of each kind. One "finish" patch should fix the
   fault but break something that worked.
6. **Pin the Jython commit per experiment.** `evals.run` takes `--base` and, on
   resume, uses the saved commit, so pulling `main` midway does no harm. Today
   it refuses to continue.
7. Update `evals/compare.py` for the new kinds and score, and the README.

Done when `evals.grade --self-check` passes: every reference solved, every
wrong patch rejected, every case free of unsupported opcodes. `evals.run
--dry-run` must also pass and leave both checkouts clean.

## Step 3: Pilot

You start this; about half an hour. Use `--billing plan`. With `--billing api`,
`CLAUDE_CODE_SUBPROCESS_ENV_SCRUB` (set in `agent/session.py` to hide the key
from commands) also removes `GRADLE_USER_HOME`, so no build works, and leaves
`/tmp` readable. That needs another way to hide the key before `api` is used.

- 6 runs, so about one full Pro five-hour session going by the last pilot.
- Check for refused commands, dismissed probes and cost per run, not for which
  arm is ahead. Fix any problem before step 4: changing the harness during an
  experiment stops it from resuming.

**Done 2026-12-15** (`evals/results/pilot-2`): both arms solved all 3 targets, at
about $4.31 (API-equivalent) and 11 minutes a run. No command was refused, and
all 28 dismissed probes were rightly dismissed. Fixed afterwards:

- a line of Jython's banner once leaked into a probe's output, which in the
  grader would fail a good port (`tools/pydiff.py`);
- probes gathered bools in tuples, which Jython prints wrongly
  (`agent/probes.py`);
- both arms rewrote much shared code, 22 or 23 source files for `dict.pop`. The
  task they share now says what to leave alone (`agent/port.py`);
- `evals.run --tasks ... --arm ...` runs chosen targets in one arm.

### Step 3b: Are the targets too easy?

You start this. Plugin-only has solved all 6 targets tried in the two pilots. If
it solves nearly everything, the agent cannot show a higher solve rate. Run it
once on the 4 that look hardest, about $16 (API-equivalent) and 40 minutes:

    uv run python -m evals.run --tasks str.casefold int.to_bytes list.sort \
        builtins.divmod --arm baseline --name hard-1 --billing plan \
        --jython ~/src/jython --base 5d5b0d2fb

If it fails some, go on to step 4. If it solves them all, write harder targets or
compare cost instead. Either way, keep these 4 in the measurement as they are:
dropping or changing them because of this result would bias it.

## Step 4: Measure

You start this. Choose the size from the pilot's cost, before looking at
results. Costs go by `pilot-2`, about a third more than the earlier pilot:

| | Runs | API-equivalent | Pro sessions | Max (5x) sessions |
|---|---|---|---|---|
| `--reduced` | 48 | about $207 | about 13 | about 3 |
| `--full` | 144 | about $620 | about 39 | about 8 |

Recommendation: `--reduced`. With 12 tasks it detects only a fairly large
difference, but a small one would not justify the agent's extra steps.

Then run `evals.compare` and decide:

- **more solved, interval above zero:** adopt the agent, and record the result
  in the README;
- **no detectable difference, or fewer solved:** use the plugin alone, and keep
  the probes and gate only if they prove useful by hand.

Don't tune the agent on these tasks and quote the same results again. That
needs new tasks.

## Jython bugs found along the way

These are separate from this plan, each for its own branch in `~/src/jython`.
Both arms meet the same bugs, so the comparison stays fair, but fixing them
before step 2 avoids working around them in the hidden cases. The exception is
`str.expandtabs`: it is an eval target, so leave that bug unfixed until the
measurement is done.

- `[1, 2] + [3]` gives `[3, 1, 2]`.
- `{1.0: 1}[1]` gives `<null>` instead of `1`.
- `"a".upper(1)` returns `'A'` instead of raising `TypeError`.
- `@Default("False")` on an exposed parameter gives `true` (`Exposer.eval`).
- A `KeyError` prints its key without quotes if it is a `str`, and prints nothing
  for other keys, such as `{}.pop(1)` once `dict.pop` exists.
- `StaticTYPETest`, "A race takes place", fails at random (see step 2).
- `str.expandtabs` can fail with a Java `ArithmeticException` (division by zero).
  Leave this one for the evals.

## Risks

- **`main` keeps moving.** References break whenever the code around them
  changes. Pinning protects an experiment under way, not the next one, so do
  steps 2 to 4 close together.
- **"Finish" tasks may be too easy.** If both arms solve nearly all of them,
  they say nothing about the difference. The pilot won't show this, because its
  targets are separate; a full-marks result in step 4 would.
- **Probes decide what "nothing to do" means.** A weak set could call a wrong
  method finished. The report must list the probes used, so you can judge.

## Order

Step 1, the Jython bug fixes if you want them, then steps 2, 3 and 4. Steps 1
and 2 should be committed separately. Nothing here blocks everyday use of the
plugin.
