"""Run suites against models and collect scored, costed, timed results."""

import json
import statistics
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from . import recording
from .cache import DiskCache
from .graders import is_deterministic, run_grader
from .pricing import cost_usd
from .providers import get_provider, parse_model_id
from .types import TaskResult


def _make_judge_fn(judge_model_id, default_provider, on_cost=None):
    prov_name, model = parse_model_id(judge_model_id, default_provider)
    full_id = f"{prov_name}:{model}"
    provider = get_provider(prov_name)

    def judge_fn(prompt):
        comp = provider.complete(model, [{"role": "user", "content": prompt}],
                                 options={"temperature": 0})
        if on_cost is not None:
            on_cost(cost_usd(full_id, comp.prompt_tokens, comp.completion_tokens))
        return comp.text

    return judge_fn


def _judge_model_ids(spec, fallback):
    """Judge model id(s) for an llm_judge spec: `judge_models` list, a single
    `judge_model`, or the task's own model as a fallback. Always a list."""
    models = spec.get("judge_models") or spec.get("judge_model") or fallback
    if not models:
        raise ValueError(
            f"a {spec.get('type', 'judge')} grader needs judge_model (or --judge-model) when "
            "the target is a python: function, which can't judge its own output"
        )
    return [models] if isinstance(models, str) else list(models)


def resolve_models(suite, config, cli_models):
    """CLI override > suite's own models > config default_models."""
    if cli_models:
        return cli_models
    if suite.models:
        return suite.models
    return config.get("default_models", [])


def run_task(suite, task, model_id, default_provider, options,
             deterministic_only=False, cache=None, judge_override=None):
    prov_name, model = parse_model_id(model_id, default_provider)
    full_id = f"{prov_name}:{model}"
    provider = get_provider(prov_name)

    messages = []
    if task.system:
        messages.append({"role": "system", "content": task.system})
    messages.append({"role": "user", "content": task.prompt})

    # Optional in-run cache: reuse the completion for an identical
    # (model, messages, options) call so duplicates aren't paid for twice.
    # Exact when sequential; best-effort under concurrency (the get/set is a
    # check-then-act, so two simultaneous identical misses can both run).
    # A provider can opt out (an application target does: its code changes between runs).
    comp = None
    key = None
    # Both hooks are read from the provider's class, not the instance: a test double made
    # with unittest.mock answers to every attribute name, and it defines neither.
    use_cache = cache is not None and getattr(type(provider), "cacheable", True)
    if use_cache:
        key = (full_id, json.dumps(messages, sort_keys=True),
               json.dumps(options or {}, sort_keys=True))
        comp = cache.get(key)
    cached = comp is not None
    if comp is None:
        try:
            # A provider that wants the whole task (structured input, not just messages)
            # defines complete_task; every other provider gets the messages.
            if getattr(type(provider), "complete_task", None) is not None:
                comp = provider.complete_task(task, model, messages, options)
            else:
                comp = provider.complete(model, messages, options=options)
        except Exception as exc:
            return TaskResult(suite=suite.name, task_id=task.id, model=full_id,
                              system=task.system, prompt=task.prompt,
                              tags=task.tags, error=str(exc))
        if use_cache:
            cache[key] = comp

    judge_costs = []  # one entry per judge call, summed into the task's cost
    grades = []
    try:
        for spec in task.graders:
            if deterministic_only and not is_deterministic(spec):
                continue
            judge_fns = None
            if spec.get("type") in ("llm_judge", "pairwise"):
                # The judge defaults to the model under test, unless that is a function.
                fallback = None if prov_name == "python" else model_id
                ids = judge_override or _judge_model_ids(spec, fallback)
                judge_fns = [_make_judge_fn(jid, default_provider, judge_costs.append)
                             for jid in ids]
            grades.append(run_grader(spec, comp.text, judge_fns=judge_fns,
                                     task_input=task.prompt))
    except Exception as exc:
        # A grader/judge failure (e.g. a judge network error, or a bad judge
        # score) must not abort the whole run -- degrade this one task to an
        # error, exactly like a primary-model-call failure.
        return TaskResult(suite=suite.name, task_id=task.id, model=full_id,
                          system=task.system, prompt=task.prompt, output=comp.text,
                          tags=task.tags, error=f"grading failed: {exc}")

    rec = recording.current()
    replayed = rec is not None and rec.mode == "replay"
    # A replay answers every call from the recording, the judge's included: nothing is spent.
    judge_cost = 0.0 if replayed else round(sum(judge_costs), 6)
    if cached or replayed:
        # served from the cache or a recording: no API call, so no task tokens/cost/latency
        prompt_tokens = completion_tokens = 0
        task_cost = latency = 0.0
    else:
        prompt_tokens = comp.prompt_tokens
        completion_tokens = comp.completion_tokens
        own_cost = getattr(comp, "cost_usd", None)  # a provider that priced the call itself
        task_cost = (own_cost if own_cost is not None
                     else cost_usd(full_id, comp.prompt_tokens, comp.completion_tokens))
        latency = comp.latency_s

    return TaskResult(
        suite=suite.name,
        task_id=task.id,
        model=full_id,
        system=task.system,
        prompt=task.prompt,
        output=comp.text,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cost_usd=round(task_cost + judge_cost, 6),
        judge_cost_usd=judge_cost,
        latency_s=latency,
        grades=grades,
        cached=cached,
        tags=task.tags,
    )


def _run_task_sampled(suite, task, model_id, default_provider, options,
                      deterministic_only, repeat, cache=None, judge_override=None):
    """Run one task `repeat` times; collapse to a single majority-vote result.

    `repeat == 1` returns the single run unchanged. Otherwise the runs are
    summed (tokens, cost), averaged (latency), and voted (`pass_fraction`), with
    the first run's input/output kept as a representative sample.

    The cache is bypassed when `repeat > 1`: repeated sampling has to make real
    calls to measure variance, not replay one cached answer.
    """
    run_cache = cache if repeat == 1 else None
    runs = [run_task(suite, task, model_id, default_provider, options,
                     deterministic_only, cache=run_cache, judge_override=judge_override)
            for _ in range(repeat)]
    if repeat == 1:
        return runs[0]
    decided = [r.verdict for r in runs if r.verdict is not None]
    pass_fraction = round(sum(decided) / len(decided), 4) if decided else None
    first = runs[0]
    return TaskResult(
        suite=first.suite,
        task_id=first.task_id,
        model=first.model,
        system=first.system,
        prompt=first.prompt,
        output=first.output,
        prompt_tokens=sum(r.prompt_tokens for r in runs),
        completion_tokens=sum(r.completion_tokens for r in runs),
        cost_usd=round(sum(r.cost_usd for r in runs), 6),
        judge_cost_usd=round(sum(r.judge_cost_usd for r in runs), 6),
        latency_s=round(statistics.mean([r.latency_s for r in runs]), 3),
        grades=first.grades,
        error=first.error if all(r.error for r in runs) else None,
        samples=repeat,
        pass_fraction=pass_fraction,
        tags=first.tags,
    )


def run_suites(suites, config, cli_models=None, deterministic_only=False,
               max_cost=None, workers=1, repeat=1, cache=False, judge_model=None,
               cache_dir=None):
    """Run every (suite, model, task) and collect results.

    `workers` runs that many tasks in parallel (default 1 = sequential). Each
    task is one HTTP call, so this is I/O-bound and parallelizes well; results
    are returned in suite/model/task order regardless of completion order.

    `judge_model` (a list of `provider:model` ids) overrides the judge for every
    `llm_judge` grader in the run, without editing the suite YAML -- so the same
    outputs can be re-graded by a stronger judge. Judge quality dominates on
    nuanced rubrics; a weak judge produces unreliable verdicts.

    `repeat` runs each task that many times and collapses the runs into one
    majority-vote verdict plus a `pass_fraction`, for measuring variance.

    `cache` (bool) memoizes identical (model, messages, options) completions for
    the duration of the run, so duplicate calls aren't paid for twice. Bypassed
    under `repeat > 1`. Dedup is exact when sequential; under `workers > 1` it's
    best-effort (two identical calls launched at the same instant may both run).

    `cache_dir` (path) persists that cache to disk instead of memory, so an
    unchanged task is skipped across runs (a cached task reports $0 and ~0
    latency -- it was paid for in an earlier run). Editing a task's prompt/system
    or the model changes the key and forces a real call; editing a grader does
    not (grading re-runs on the cached output).

    While a run is being recorded or replayed (`gatecheck.recording`), tasks run one at a
    time whatever `workers` says, so the recording replays in the same order.

    `max_cost` is an optional USD budget. It's a soft cap: no new task is started
    once cumulative spend has reached the budget. With `workers > 1`, up to
    `workers` tasks may already be in flight when the budget trips, so the
    overshoot bound grows with the worker count. Free (local) models never trip
    it.
    """
    options = config.get("model_options", {})
    default_provider = config.get("default_provider", "ollama")
    workers = max(1, workers)
    recorded = recording.current() is not None
    if recorded:
        workers = 1  # a recording replays by position, so its calls must keep their order
    if recorded:
        # A task answered from the cache makes no call, so it would be missing from the
        # recording. Recording and replaying do their own skipping of calls.
        cache_store = None
    elif cache_dir:
        cache_store = DiskCache(cache_dir)
    elif cache:
        cache_store = {}
    else:
        cache_store = None
    judge_override = judge_model or None

    work = [(suite, model_id, task)
            for suite in suites
            for model_id in resolve_models(suite, config, cli_models)
            for task in suite.tasks]

    results = [None] * len(work)
    total_cost = 0.0
    next_idx = 0
    announced_budget = False

    def over_budget():
        return max_cost is not None and total_cost >= max_cost

    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = {}  # future -> result index

        def submit_ready():
            nonlocal next_idx
            while len(pending) < workers and next_idx < len(work) and not over_budget():
                suite, model_id, task = work[next_idx]
                print(f"  {suite.name} :: {model_id} :: {task.id}")
                future = pool.submit(_run_task_sampled, suite, task, model_id,
                                     default_provider, options, deterministic_only,
                                     repeat, cache_store, judge_override)
                pending[future] = next_idx
                next_idx += 1

        submit_ready()
        while pending:
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                idx = pending.pop(future)
                result = future.result()
                results[idx] = result
                total_cost += result.cost_usd
            if over_budget() and next_idx < len(work) and not announced_budget:
                print(f"  cost budget ${max_cost} reached "
                      f"(spent ${round(total_cost, 6)}); stopping early")
                announced_budget = True
            submit_ready()  # a no-op once over budget

    return [r for r in results if r is not None]
