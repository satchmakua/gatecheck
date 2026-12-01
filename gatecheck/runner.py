"""Run suites against models and collect scored, costed, timed results."""

import json
import statistics
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import Any, Protocol, cast

from . import recording
from .cache import CacheKey, DiskCache
from .graders import is_deterministic, run_grader
from .graders.llm_judge import JudgeFn
from .pricing import cost_usd
from .providers import get_provider, parse_model_id
from .types import Completion, Suite, Task, TaskResult

_Cache = DiskCache | dict[CacheKey, Completion]


class _TaskProvider(Protocol):
    """A provider that takes the whole task rather than just its messages."""

    def complete_task(self, task: Task, model: str, messages: list[dict[str, str]],
                      options: dict[str, Any] | None) -> Completion: ...


def _make_judge_fn(
    judge_model_id: str,
    default_provider: str,
    on_cost: Callable[[float], None] | None = None,
) -> JudgeFn:
    """Wrap a judge model as a function from prompt to reply.

    Args:
        judge_model_id: The judge's model id.
        default_provider: The provider to assume when the id has no prefix.
        on_cost: Called with the USD cost of each judge call.

    Returns:
        The judge function. It calls the model at temperature 0.
    """
    prov_name, model = parse_model_id(judge_model_id, default_provider)
    full_id = f"{prov_name}:{model}"
    provider = get_provider(prov_name)

    def judge_fn(prompt: str) -> str:
        comp = provider.complete(model, [{"role": "user", "content": prompt}],
                                 options={"temperature": 0})
        if on_cost is not None:
            on_cost(cost_usd(full_id, comp.prompt_tokens, comp.completion_tokens))
        return comp.text

    return judge_fn


def _judge_model_ids(spec: dict[str, Any], fallback: str | None) -> list[str]:
    """Pick the judge model id(s) for a judge-backed grader.

    Args:
        spec: The grader spec: a `judge_models` list or a single `judge_model`.
        fallback: The model to judge with when the spec names none, or None.

    Returns:
        The judge ids, always as a list.

    Raises:
        ValueError: If the spec names no judge and there is no fallback (the target is a
            `python:` function, which can't judge its own output).
    """
    models = spec.get("judge_models") or spec.get("judge_model") or fallback
    if not models:
        raise ValueError(
            f"a {spec.get('type', 'judge')} grader needs judge_model (or --judge-model) when "
            "the target is a python: function, which can't judge its own output"
        )
    return [models] if isinstance(models, str) else list(models)


def resolve_models(
    suite: Suite, config: dict[str, Any], cli_models: list[str] | None
) -> list[str]:
    """Decide which models a suite runs against.

    Args:
        suite: The suite.
        config: The loaded config file.
        cli_models: Models given on the command line, if any.

    Returns:
        The command line's models if given, else the suite's own, else the config's
        `default_models`.
    """
    if cli_models:
        return cli_models
    if suite.models:
        return suite.models
    return cast(list[str], config.get("default_models", []))


def run_task(
    suite: Suite,
    task: Task,
    model_id: str,
    default_provider: str,
    options: dict[str, Any] | None,
    deterministic_only: bool = False,
    cache: _Cache | None = None,
    judge_override: list[str] | None = None,
) -> TaskResult:
    """Run one task against one model, grade it, and cost it.

    A failed model call or a failed grader (a judge's network error, say) doesn't raise:
    it becomes the task's `error`, so one bad task can't abort the run. A task answered
    from the cache or a replayed recording reports no tokens, cost or latency.

    Args:
        suite: The task's suite.
        task: The task.
        model_id: The model to run, with or without a provider prefix.
        default_provider: The provider to assume when the id has no prefix.
        options: Provider options from the config.
        deterministic_only: Skip graders that need a model in the loop.
        cache: A completion cache to read and fill, or None. Providers that opt out
            (`cacheable = False`) never use it.
        judge_override: Judge model ids that replace every judge-backed grader's own.

    Returns:
        The task's result.
    """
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
    comp: Completion | None = None
    key: CacheKey | None = None
    # Both hooks are read from the provider's class, not the instance: a test double made
    # with unittest.mock answers to every attribute name, and it defines neither.
    use_cache = cache is not None and getattr(type(provider), "cacheable", True)
    if use_cache:
        key = (full_id, json.dumps(messages, sort_keys=True),
               json.dumps(options or {}, sort_keys=True))
        comp = cast(_Cache, cache).get(key)
    cached = comp is not None
    if comp is None:
        try:
            # A provider that wants the whole task (structured input, not just messages)
            # defines complete_task; every other provider gets the messages.
            if getattr(type(provider), "complete_task", None) is not None:
                comp = cast(_TaskProvider, provider).complete_task(task, model, messages,
                                                                   options)
            else:
                comp = provider.complete(model, messages, options=options)
        except Exception as exc:
            return TaskResult(suite=suite.name, task_id=task.id, model=full_id,
                              system=task.system, prompt=task.prompt,
                              tags=task.tags, error=str(exc))
        if use_cache:
            cast(_Cache, cache)[cast(CacheKey, key)] = comp

    judge_costs: list[float] = []  # one entry per judge call, summed into the task's cost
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


def _run_task_sampled(
    suite: Suite,
    task: Task,
    model_id: str,
    default_provider: str,
    options: dict[str, Any] | None,
    deterministic_only: bool,
    repeat: int,
    cache: _Cache | None = None,
    judge_override: list[str] | None = None,
) -> TaskResult:
    """Run one task `repeat` times and collapse the runs to one majority-vote result.

    The runs are summed (tokens, cost), averaged (latency) and voted (`pass_fraction`),
    with the first run's input and output kept as a representative sample. The cache is
    bypassed when `repeat > 1`: repeated sampling has to make real calls to measure
    variance, not replay one cached answer.

    Args:
        suite: The task's suite.
        task: The task.
        model_id: The model to run.
        default_provider: The provider to assume when the id has no prefix.
        options: Provider options from the config.
        deterministic_only: Skip graders that need a model in the loop.
        repeat: How many times to run the task.
        cache: A completion cache, used only when `repeat == 1`.
        judge_override: Judge model ids that replace every grader's own.

    Returns:
        The single run unchanged when `repeat == 1`, otherwise the combined result.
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


def run_suites(
    suites: list[Suite],
    config: dict[str, Any],
    cli_models: list[str] | None = None,
    deterministic_only: bool = False,
    max_cost: float | None = None,
    workers: int = 1,
    repeat: int = 1,
    cache: bool = False,
    judge_model: list[str] | None = None,
    cache_dir: str | None = None,
) -> list[TaskResult]:
    """Run every (suite, model, task) and collect the results.

    Each task is one HTTP call, so the work is I/O-bound and parallelizes well; results
    come back in suite/model/task order whatever order they finish in. While a run is
    being recorded or replayed (`gatecheck.recording`), tasks run one at a time whatever
    `workers` says, so the recording replays in the same order, and the cache is off.

    Args:
        suites: The suites to run.
        config: The loaded config: `model_options`, `default_provider` and
            `default_models` are read.
        cli_models: Models that override every suite's own.
        deterministic_only: Skip graders that need a model in the loop.
        max_cost: A soft USD budget: no new task starts once spending reaches it. With
            `workers > 1`, up to `workers` tasks may already be in flight when it trips,
            so the overshoot grows with the worker count. Free (local) models never trip
            it.
        workers: How many tasks run in parallel (1 = sequential).
        repeat: Runs per task; the verdict is a majority vote and `pass_fraction` shows
            the variance.
        cache: Reuse identical (model, messages, options) completions within the run, so
            duplicates aren't paid for twice. Bypassed when `repeat > 1`. Exact when
            sequential; best-effort with `workers > 1`.
        judge_model: Judge model ids that override every judge-backed grader's own, so the
            same outputs can be re-graded by a stronger judge without editing the suite.
        cache_dir: Persist the cache to this folder instead, so an unchanged task is
            skipped across runs (and reports $0). Changing a task's prompt or system or
            the model forces a real call; changing a grader doesn't (grading re-runs on
            the cached output).

    Returns:
        One result per task that ran, in order. Tasks skipped by the budget are absent.
    """
    options = config.get("model_options", {})
    default_provider = config.get("default_provider", "ollama")
    workers = max(1, workers)
    recorded = recording.current() is not None
    if recorded:
        workers = 1  # a recording replays by position, so its calls must keep their order
    cache_store: _Cache | None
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

    results: list[TaskResult | None] = [None] * len(work)
    total_cost = 0.0
    next_idx = 0
    announced_budget = False

    def over_budget() -> bool:
        return max_cost is not None and total_cost >= max_cost

    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending: dict[Future[TaskResult], int] = {}  # future -> result index

        def submit_ready() -> None:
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
