"""Run the scenario bank (scenarios.py) through the evaluator and score the evaluator.

    python -m app.ai.examiner.scenario_bank                 # live judge (EVALUATOR_JUDGE_MODEL)
    python -m app.ai.examiner.scenario_bank --record bank.json   # live, and keep the raw replies
    python -m app.ai.examiner.scenario_bank --replay bank.json   # no network: the recorded replies
    python -m app.ai.examiner.scenario_bank --rules         # no judge (the fallback report)
    python -m app.ai.examiner.scenario_bank --only 01,23 --lang ar

Prints one line per scenario (what disagreed with the clinician's expectation),
the agreement per dimension and a READY line: history/communication items
>= 95% and critical errors, diagnosis and plan 100%.
"""
from __future__ import annotations

import argparse
import asyncio
import contextvars
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.ai.examiner import judge as judge_module
from app.ai.examiner.scenarios import (
    ESSENTIAL_EXAMS,
    ESSENTIAL_HISTORY,
    SCENARIOS,
    Scenario,
    load_blueprint,
    oracle_verdict,
)
from app.ai.examiner.service import AIEvaluatorService, action_credit

ITEM_TARGET = 0.95
WATCHED_CRITICAL = {"oxygen_not_measured", "respiratory_rate_not_counted", "no_diagnosis", "unsafe_management"}


# --- What the evaluator said, in the scenario's terms -----------------------------

def observed(report: Any) -> dict[str, Any]:
    domains = {d.domain: d for d in report.domain_scores}
    history: dict[str, str] = {}
    for item in domains["history"].items if "history" in domains else []:
        history[item.item_id] = "asked" if item.done and not item.partial else "told" if item.partial else "missed"
    comm = {i.item_id: i.done for i in domains["communication"].items} if "communication" in domains else {}
    actions = {a.action_category: a for a in report.evaluated_actions}
    dx = actions.get("final_diagnosis")
    plan_action = actions.get("treatments_and_management")
    if plan_action is None or plan_action.actual_status in ("not_submitted", "not_performed"):
        plan = "none"
    elif plan_action.evaluation_status == "not_applicable":
        plan = "awaiting_review"  # rules-only report: the plan waits for the AI guideline review
    else:
        share = action_credit(plan_action)
        plan = "good" if share >= 0.6 else "poor" if share <= 0.34 else "middle"
    exams = {i.item_id: i.done for i in domains["examination"].items} if "examination" in domains else {}
    return {
        "history": history,
        "open_question": bool(comm.get("open_question")),
        "identity": bool(comm.get("identity")),
        "critical": {c.code for c in report.critical_errors} & WATCHED_CRITICAL,
        "diagnosis": dx.evaluation_status if dx else "not_submitted",
        "plan": plan,
        "exams": exams,
        "method": report.scoring_method,
        "score": report.overall_score_percent if hasattr(report, "overall_score_percent") else None,
        "passed": report.passed,
    }


def rules_expectation(expected: dict[str, Any]) -> dict[str, Any]:
    """What the rules-only (provisional) report must show: the same, except that a
    plan it cannot grade waits for the AI review. An unsafe plan is still failed."""
    if expected["plan"] == "good" or (expected["plan"] == "poor" and "unsafe_management" not in expected["critical"]):
        return {**expected, "plan": "awaiting_review"}
    return expected


def compare(expected: dict[str, Any], seen: dict[str, Any]) -> dict[str, list[str]]:
    """Disagreements per dimension (empty list = agrees)."""
    out: dict[str, list[str]] = {"items": [], "critical": [], "diagnosis": [], "plan": []}
    for item in ESSENTIAL_HISTORY:
        got = seen["history"].get(item, "missed")
        if got not in expected["history"][item]:
            out["items"].append(f"{item}: {got} (expected {'/'.join(sorted(expected['history'][item]))})")
    for item in ("open_question", "identity"):
        if seen[item] != expected[item]:
            out["items"].append(f"{item}: {seen[item]} (expected {expected[item]})")
    for exam in ESSENTIAL_EXAMS:
        if bool(seen["exams"].get(exam)) != expected["exams"][exam]:
            out["items"].append(f"exam {exam}: {seen['exams'].get(exam)} (expected {expected['exams'][exam]})")
    if seen["critical"] != expected["critical"]:
        extra, missing = seen["critical"] - expected["critical"], expected["critical"] - seen["critical"]
        out["critical"].append(" ".join([*(f"+{c}" for c in sorted(extra)), *(f"-{c}" for c in sorted(missing))]))
    if seen["diagnosis"] not in expected["diagnosis"]:
        out["diagnosis"].append(f"{seen['diagnosis']} (expected {'/'.join(sorted(expected['diagnosis']))})")
    if seen["plan"] != expected["plan"]:
        out["plan"].append(f"{seen['plan']} (expected {expected['plan']})")
    return out


def item_checks() -> int:
    """Checked items per scenario: essential history + open question + identity + essential exams."""
    return len(ESSENTIAL_HISTORY) + 2 + len(ESSENTIAL_EXAMS)


# --- Judge wrappers: record live replies, or replay them ------------------------

class Recorder:
    def __init__(self, inner: Any, store: dict[str, list[str]], key: Callable[[], str]):
        self.inner, self.store, self.key = inner, store, key

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    async def generate(self, messages: Any, **kwargs: Any) -> str:
        reply = await self.inner.generate(messages, **kwargs)
        self.store.setdefault(self.key(), []).append(_kind(messages) + "\x00" + (reply or ""))
        return reply


class Replayer:
    def __init__(self, store: dict[str, list[str]], key: Callable[[], str]):
        self.store, self.key = store, key

    async def generate(self, messages: Any, **kwargs: Any) -> str:
        kind = _kind(messages)
        # Translations are cached per process, so any scenario's recording serves.
        pools = [self.store.get(self.key(), [])]
        if kind == "translate":
            pools += list(self.store.values())
        for pool in pools:
            for entry in pool:
                k, _, reply = entry.partition("\x00")
                if k == kind:
                    return reply
        raise RuntimeError(f"no recorded {kind} reply for scenario {self.key()}")


class OracleJudge:
    """Answers as a perfect grader would, from the scenario's intent.

    It checks the plumbing around the model (quote verification, turn numbers,
    scoring, translation of the report), not the model itself: a bank that
    fails with the oracle has a bug in our code.
    """

    timeout = 30.0

    def __init__(self, by_sid: dict[str, Scenario]):
        self.by_sid = by_sid

    async def generate(self, messages: Any, **kwargs: Any) -> str:
        if _kind(messages) == "translate":
            texts = json.loads(messages[1]["content"])
            return json.dumps({"teaching_points_ar": [f"نقطة تعليمية {i + 1}" for i in range(len(texts))]},
                              ensure_ascii=False)
        payload = json.loads(messages[1]["content"])
        return json.dumps(oracle_verdict(self.by_sid[current()], payload), ensure_ascii=False)


def _kind(messages: Any) -> str:
    system = str(messages[0].get("content", "")) if messages else ""
    return "translate" if "translat" in system.lower()[:400] else "judge"


def live_judge(model: str | None) -> Any:
    from app.ai.examiner.judge import judge_from_settings

    llm = judge_from_settings(model=model)
    if llm is None:
        sys.exit("No judge: set OPENROUTER_API_KEY / EVALUATOR_JUDGE_ENABLED, or use --rules or --replay.")
    return llm


# --- The run --------------------------------------------------------------------

async def run(scenarios: list[Scenario], judge: Any | None, language: str,
              concurrency: int = 1) -> list[dict[str, Any]]:
    """Every scenario through the evaluator, with the process caches isolated
    (no verdict or translation from an earlier run is reused, none is left behind)."""
    saved = dict(judge_module.TEACHING_POINTS_AR), dict(judge_module._VERDICT_CACHE)
    judge_module.TEACHING_POINTS_AR.clear()
    judge_module._VERDICT_CACHE.clear()
    try:
        return await _run(scenarios, judge, language, concurrency)
    finally:
        judge_module.TEACHING_POINTS_AR.clear()
        judge_module.TEACHING_POINTS_AR.update(saved[0])
        judge_module._VERDICT_CACHE.clear()
        judge_module._VERDICT_CACHE.update(saved[1])


async def _run(scenarios: list[Scenario], judge: Any | None, language: str,
               concurrency: int = 1) -> list[dict[str, Any]]:
    blueprint = load_blueprint()
    gate = asyncio.Semaphore(max(1, concurrency))

    async def one(sc: Scenario) -> dict[str, Any]:
        async with gate:
            _CURRENT.set(sc.sid)
            started = time.perf_counter()
            report = await AIEvaluatorService(judge_llm=judge).evaluate_session(
                sc.session(blueprint), full_blueprint=blueprint, language=language)
            seen = observed(report)
            expected = sc.expected() if seen["method"] == "rules+judge" else rules_expectation(sc.expected())
            return {"scenario": sc, "seen": seen, "diff": compare(expected, seen),
                    "seconds": time.perf_counter() - started}

    return list(await asyncio.gather(*(one(sc) for sc in scenarios)))


# The scenario being evaluated, per task (recordings are keyed by it).
_CURRENT: contextvars.ContextVar[str] = contextvars.ContextVar("scenario", default="")


def current() -> str:
    return _CURRENT.get()


def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    items_total = n * item_checks()
    items_wrong = sum(len(r["diff"]["items"]) for r in rows)
    acc = {
        "items": 1 - items_wrong / items_total if items_total else 1.0,
        "critical": sum(not r["diff"]["critical"] for r in rows) / n if n else 1.0,
        "diagnosis": sum(not r["diff"]["diagnosis"] for r in rows) / n if n else 1.0,
        "plan": sum(not r["diff"]["plan"] for r in rows) / n if n else 1.0,
    }
    judged = sum(r["seen"]["method"] == "rules+judge" for r in rows)
    ready = acc["items"] >= ITEM_TARGET and all(acc[k] == 1.0 for k in ("critical", "diagnosis", "plan"))
    return {"accuracy": acc, "judged": judged, "n": n, "ready": ready}


def print_table(rows: list[dict[str, Any]], out: Any = sys.stdout) -> dict[str, Any]:
    for r in rows:
        sc, diff = r["scenario"], r["diff"]
        problems = [f"[{k}] {m}" for k, msgs in diff.items() for m in msgs]
        mark = "PASS" if not problems else "FAIL"
        print(f"{mark} {sc.sid} {sc.title} ({r['seen']['method']}, {r['seconds']:.1f}s)", file=out)
        for p in problems:
            print(f"      {p}", file=out)
    s = summary(rows)
    acc = s["accuracy"]
    print(file=out)
    print(f"Scenarios: {s['n']}  judged by the AI: {s['judged']}/{s['n']}", file=out)
    print(f"History/communication/exam items: {acc['items']:.1%} (target {ITEM_TARGET:.0%})", file=out)
    print(f"Critical errors: {acc['critical']:.1%}  Diagnosis: {acc['diagnosis']:.1%}  Plan: {acc['plan']:.1%}"
          " (target 100%)", file=out)
    print(f"READY: {'yes' if s['ready'] else 'no'}", file=out)
    return s


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rules", action="store_true", help="no AI judge (the fallback report)")
    ap.add_argument("--oracle", action="store_true",
                    help="a scripted perfect judge: tests our code around the model, offline")
    ap.add_argument("--record", type=Path, help="save the raw AI replies to this file")
    ap.add_argument("--replay", type=Path, help="use recorded AI replies (no network)")
    ap.add_argument("--model", help="judge model (default EVALUATOR_JUDGE_MODEL)")
    ap.add_argument("--lang", default="ar", choices=("ar", "en"))
    ap.add_argument("--only", help="comma-separated scenario ids")
    ap.add_argument("--parallel", type=int, default=4, help="scenarios evaluated at the same time (live mode)")
    args = ap.parse_args(argv)

    scenarios = SCENARIOS
    if args.only:
        wanted = {s.strip().zfill(2) for s in args.only.split(",")}
        scenarios = [s for s in SCENARIOS if s.sid in wanted]

    store: dict[str, list[str]] = {}
    judge: Any | None = None
    if args.replay:
        store = json.loads(args.replay.read_text(encoding="utf-8"))
        judge = Replayer(store, current)
    elif args.oracle:
        judge = OracleJudge({s.sid: s for s in SCENARIOS})
    elif not args.rules:
        judge = live_judge(args.model)
    if args.record and judge is not None and not args.replay:
        judge = Recorder(judge, store, current)

    rows = asyncio.run(run(scenarios, judge, args.lang, args.parallel))
    s = print_table(rows)
    if args.record:
        args.record.write_text(json.dumps(store, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"Recorded AI replies: {args.record}")
    return 0 if s["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
