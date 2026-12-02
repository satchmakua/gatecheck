# Roadmap

Planned work for Gatecheck, roughly in priority order, with the known
limitations that motivate it.

## Known limitations

- **Partial `seed` support.** Only the OpenAI adapter forwards `seed`, so
  cross-provider reproducibility is best-effort.
- **Judge token counts aren't broken out.** Judge calls are priced into
  `judge_cost_usd`, but their tokens aren't added to the token columns (those
  stay the task model's).
- **Bedrock signing isn't exercised against live AWS.** The SigV4 signer is
  verified against two official AWS test vectors (get-vanilla + get-utf8) and
  the request shape is stub-tested, but there are no AWS credentials available
  here to run a real call end to end.
- **In-run cache dedup is best-effort under concurrency.** With `--cache` and
  `--concurrency > 1`, two identical calls launched at the same instant can both
  run; results stay correct but the cost dedup isn't exact. Exact when
  sequential. A per-key lock/future would make it exact.

## Near term

- _(done 2026-07-14)_ Persist the completion cache to disk (`--cache-dir`) so
  unchanged tasks are skipped across runs.

## Medium term

- Weighted scoring (per-suite or per-tag weights) in the gate.
- A scheduled (non-gating) CI job that runs the judge suites on a stronger judge.

---

## Review-driven hardening — positioning, taste, and proof (added 2026-06-28)

> Added after an external code review (captured in `../ai-docs/project_eval/`). This is
> the most *finished and runnable* project of the family — its gap is **category** (a
> well-built instance of a known tool), not completeness. The landscape moved (promptfoo
> is now part of OpenAI; Inspect AI is the open Python standard; Braintrust owns SaaS
> tracing), and the name collides with EleutherAI's `lm-evaluation-harness`. These items
> raise it from "a solid harness" to "this person understands evaluation."
>
> **Definition of Done — the "Sparkle Bar":** a real captured artifact at the top of the
> README · a flagship demo in one screen · stress-tested core · honest numbers with CIs ·
> cold-clone reproducible (`make demo` + CI) · polished surface · one positioning paragraph.

**Hardening items:**
- [x] **H1 — Position + rename.** Done 2026-07-13: README opens with a "why this
  and not promptfoo / Inspect AI / Braintrust" section plus an EleutherAI
  disambiguation note; package, CLI, and config renamed **lmeval → evalgate**
  (105 tests green under the new name). Superseded 2026-07-15 by a second
  rename, **evalgate → Gatecheck**. *Remaining:* rename the
  GitHub repo itself (`llm-eval-harness` → `gatecheck`) — owner action.
- [x] **H2 — Show eval *taste*: ship hard suites.** Done 2026-07-13. Shipped
  `faithfulness` (abstention + counterfactual grounding), `tool-use` (selection
  + arg-grounding via `json_schema`, decline/clarify by judge), and `red-team`
  (refuse-harmful **and** don't-over-refuse, both axes tagged). All three ran
  against 3 models and **discriminated** them (e.g. tool-use: Claude 0.75 vs
  local 0.5). The run also surfaced a real methodology finding — the local 8B
  judge mis-graded several nuanced cases — which motivated a swappable
  **`--judge-model`** override (added + tested) and a Claude-judged reference
  run. *Accept met:* suites ship and run.
- [x] **H3 — Upgrade the judge.** Done 2026-07-14. Added a `pairwise` grader:
  compares the output against a fixed `reference` and runs BOTH orderings, so a
  position-biased judge collapses to a tie instead of a spurious win (`require:
  win|tie`). Ships with a `preference` demo suite (ran live) and 5 unit tests
  (incl. the position-bias→tie case). CI still gates only on deterministic
  graders because pairwise, like `llm_judge`, is non-reproducible — documented in
  the grader reference and the grader docstring. *Accept met.*
- [x] **H4 — The real comparison artifact.** Done 2026-07-13: all 3 suites ×
  3 models (llama3.1:8b, qwen2.5:7b-instruct, claude-haiku-4-5 live), ~$0.001
  hosted spend. README now leads with the real table + what the run caught (an
  under-specified task all three models failed identically — since fixed);
  artifacts committed in `docs/example-run/`, post-fix snapshot in
  `baselines/default.json`. *(Screenshot swapped for the committed HTML
  dashboard + inline table — greppable and diffable beat a PNG.)*
- [x] **H5 — Per-tag / category breakdown** — shipped: `tags` on tasks (task- and
  suite-level, merged), pass rate + Wilson CI per (tag, model) in the Markdown
  report and HTML dashboard.

*(The "Known limitations" above — partial `seed` forwarding, judge token columns, no live-Bedrock run — remain valid and tracked; folding a live-AWS Bedrock smoke test into CI would close the last one.)*

---

## Real use (added 2026-11-28)

From here on, gatecheck gets put to work on real workloads before it gets new features. A
milestone in this section is done when three things hold. The tool runs on a real workload
on a schedule, not in a demo script. Nothing load-bearing is mocked: recorded fixtures are
fine only when a live run made them and can remake them. And a result from that use is
published here. It's part of one plan across my tools. Shared plumbing comes first: gatecheck
on httpx with a public API, `kinescope.patch()`, whole applications as gatecheck targets, and
probability and command graders. Then Sooth, my forecasting bot, and Countercheck, my
store-chatbot checker, become the first hosts.

- [x] **G1 — httpx and a public API.** Replace `requests` in `providers/_http.py` and
  `providers/ollama.py` with one `httpx.Client`, add `gatecheck.providers.set_client()`, and
  export a public `gatecheck.complete(model_id, system, user, **opts)`. Release 0.2.0.
  **Test:** the suite passes; Countercheck runs on 0.2.0 with no `gatecheck.providers`
  import; a Kinescope-recorded run replays offline with zero divergences and the same
  results. Latency is wall-clock time, which a recording doesn't hold, so a replayed
  report matches the recorded one on everything except its latency columns and timestamp.
  Recording needs kinescope 0.0.3 or later: gatecheck runs tasks on a thread pool, and
  older Kinescope stores refuse writes from worker threads.
  *Done 2026-11-28, released as 0.2.0.* Countercheck runs on the PyPI build through
  `gatecheck.complete()`. A live Gemini call recorded with Kinescope 0.0.3 replayed with
  the network blocked, with no divergences and no API key in the recording. Building it
  found that Kinescope 0.0.2 couldn't record a threaded run at all, which 0.0.3 fixes.
- [x] **G2 — Applications as targets.** A `python:module.path:function` provider, so a
  suite can evaluate a whole pipeline (Sooth's forecaster, Countercheck's grader) instead of
  one model. With `--record`, the target's own model calls are recorded by Kinescope and
  priced from the recording.
  **Test:** a suite runs against a three-line Python target and the report counts its cost.
  *Done 2026-11-28 (0.3.0).* A model id of `python:module:function` runs your own code as
  the target, with structured `input`. `--record FILE` records the run's model calls and
  prices each task from the calls its function made; `--replay FILE` answers them from the
  file. Checked live: a three-line target calling Gemini was recorded, then gated with the
  key removed from the environment: pass, no divergences, no cost. That run found that the
  built-in providers asked for a key even during a replay, which is fixed.
- [x] **G3 — `probability` and `command` graders.** `probability` scores a forecast against
  the outcome with Brier and log score, reports means with bootstrap intervals, and gates
  on a score regression beyond a tolerance. `command` runs a command on the output and
  passes on exit 0 (for WyrdBench and C-to-Rust checks).
  **Test:** both have tests, and Brier matches a hand computation on five cases.
  *Done 2026-11-29, released as 0.4.0 on 2026-12-02.* 50 new tests: Brier and log score match
  five forecasts worked by hand, the report's means and intervals come out the same on
  every run, the gate fails a Brier rise beyond `--brier-tolerance`, and a suite runs end
  to end through a `python:` target into the Markdown, HTML and CSV reports. The
  reference column puts another forecaster's score, such as a prediction community's,
  beside the one under test.
- [ ] **G4 — Sooth's scoreboard.** Sooth's backtest on resolved Metaculus questions, its
  combiner gate and its live track record all run through gatecheck.
  **Test:** Sooth's README reports its score from gatecheck runs, and this README's "In
  real use" section reports it beside Countercheck's.
- [ ] **G5 — Countercheck's grader and change alerts.** A suite of real labeled store
  answers gates every change to Countercheck's grader. Its weekly re-runs use
  `gatecheck gate` as the change alert; per-task change reporting gets added here if the
  gate can't express it yet.
  **Test:** a planted change in a stored check is flagged.
- [x] **G6 — Real suites in the README.** Replace the 19 bundled tasks as the headline
  with the Sooth and Countercheck results.
  *Done 2026-12-02.* The README now opens with "In real use": Countercheck's grader gate
  (92 hand-decided answers in two suites, replayed offline) and the change it measured
  (findings flagged went from 8 of 22 to 20 of 22 with the rebuilt rule, on the same
  recording), then WyrdBench's `command`-graded run on four models. The bundled suites come
  after it. Both Countercheck numbers were replayed from its committed gate on 2026-12-02
  with gatecheck 0.4.0, no key and no divergences: 0.909 and 0.971 with the rebuilt rule,
  0.364 and 0.957 with the one before it. Sooth's backtest hasn't run yet, so its score
  moves to G4.
