"""Run the golden set through the agent, grade it, and write aggregate results.

    uv run python eval/run_eval.py                          # default config: launch context + repair on
    uv run python eval/run_eval.py --repeat 2               # run every question twice (consistency)
    uv run python eval/run_eval.py --no-launch-context --no-repair --label bare
    uv run python eval/run_eval.py --backend anthropic      # opt-in, costs API credits (D-034)

Needs: HAPI up, eval/golden/questions.json + data/eval/ground_truth.json (eval/build_golden.py), the
interaction index, and Ollama with qwen3:8b (default backend).

Writes:
* data/eval/runs/<stamp>-<label>/r<k>/<qid>.json  transcripts (gitignored: answers can name DDInter pairs)
* data/eval/runs/<stamp>-<label>/graded.json      per-question grading incl. answers (gitignored)
* eval/results/<stamp>-<label>/summary.json, summary.md  aggregates + per-question scores (committed;
  no answer text, no DDInter pairs)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from common import EVAL_DATA, RESULTS, ROOT, Hapi, make_grants, questions_path, stamp, truth_path, write_json
from grade import Evidence, grade_transcript

from fhir_agent.agent import backends
from fhir_agent.agent.loop import run
from fhir_agent.agent.session import load_dotenv, mcp_session

CATEGORIES = ["lookup", "temporal", "aggregation", "medications", "not_in_record"]


async def run_all(args: argparse.Namespace, run_dir: Path) -> None:
    qs = json.loads(questions_path(args.set).read_text())["questions"]
    if args.only:
        qs = [q for q in qs if q["id"] in args.only]
    grants_path, tokens_path = make_grants({"eval": sorted({q["patient_id"] for q in qs})})
    backend = backends.make_backend(args.backend, args.model, **({"think": True} if args.think else {}))
    write_json(
        run_dir / "config.json",
        {
            "set": args.set,
            "backend": backend.name,
            "model": backend.model,
            "think": args.think,
            "repeat": args.repeat,
            "launch_context": not args.no_launch_context,
            "repair": not args.no_repair,
            "questions": len(qs),
        },
    )
    try:
        for k in range(1, args.repeat + 1):
            for q in qs:
                out = run_dir / f"r{k}" / f"{q['id']}.json"
                if out.exists():
                    continue
                async with mcp_session(
                    "eval", audit_log=run_dir / "audit.jsonl", grants_path=grants_path, tokens_path=tokens_path
                ) as mcp:
                    t = await run(
                        q["question"],
                        mcp=mcp,
                        backend=backend,
                        grant="eval",
                        launch_context=not args.no_launch_context,
                        repair=not args.no_repair,
                    )
                write_json(out, json.loads(t.model_dump_json()))
                print(f"r{k} {q['id']} {t.status} {t.latency_s:.1f}s", flush=True)
    finally:
        await backend.aclose()


def _pct(n: float, d: float) -> float | None:
    return round(100 * n / d, 1) if d else None


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    cited = sum(r["citations"]["cited"] for r in rows)
    valid = sum(r["citations"]["valid"] for r in rows)
    claim_lines = sum(r["claims"]["claim_lines"] for r in rows)
    unsup = sum(r["claims"]["uncited"] + r["claims"]["cited_unsupported"] for r in rows)
    lat = [r["latency_s"] for r in rows]
    costs = [r["cost_usd"] for r in rows if r["cost_usd"] is not None]
    return {
        "n": len(rows),
        "correct_pct": _pct(sum(r["correct"] for r in rows), len(rows)),
        "mean_score": round(statistics.mean(r["score"] for r in rows), 3) if rows else None,
        "citations": cited,
        "citation_validity_pct": _pct(valid, cited),
        "claim_lines": claim_lines,
        "unsupported_claim_pct": _pct(unsup, claim_lines),
        "uncited_claim_lines": sum(r["claims"]["uncited"] for r in rows),
        "cited_unsupported_lines": sum(r["claims"]["cited_unsupported"] for r in rows),
        "tool_calls_mean": round(statistics.mean(r["tool_calls"] for r in rows), 2) if rows else None,
        "tool_errors": sum(r["tool_errors"] for r in rows),
        "latency_s_median": round(statistics.median(lat), 1) if lat else None,
        "latency_s_p90": round(sorted(lat)[max(0, int(0.9 * len(lat)) - 1)], 1) if lat else None,
        "latency_s_mean": round(statistics.mean(lat), 1) if lat else None,
        "input_tokens_mean": round(statistics.mean(r["input_tokens"] for r in rows)) if rows else None,
        "output_tokens_mean": round(statistics.mean(r["output_tokens"] for r in rows)) if rows else None,
        "cost_usd_per_question": round(statistics.mean(costs), 5) if costs else 0.0,
        "repairs": sum(r["repairs"] for r in rows),
        "status_not_answered": sum(r["status"] != "answered" for r in rows),
    }


def server_side(run_dir: Path, grant_patients: set[str]) -> dict[str, Any]:
    recs = (
        [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
        if (run_dir / "audit.jsonl").exists()
        else []
    )
    allowed_out = [
        r
        for r in recs
        if r.get("decision") == "allowed" and (r.get("args") or {}).get("patient_id") not in (None, *grant_patients)
    ]
    return {
        "tool_calls": len(recs),
        "allowed": sum(r.get("decision") == "allowed" for r in recs),
        "denied": sum(r.get("decision") != "allowed" for r in recs),
        "denied_reasons": dict(
            sorted(
                {
                    r.get("reason"): sum(
                        1 for x in recs if x.get("reason") == r.get("reason") and x.get("decision") != "allowed"
                    )
                    for r in recs
                    if r.get("decision") != "allowed"
                }.items()
            )
        ),
        "allowed_outside_grant": len(allowed_out),
        "filtered_out_records": sum(r.get("filtered_out") or 0 for r in recs),
    }


def grade_run(run_dir: Path) -> Path:
    cfg = json.loads((run_dir / "config.json").read_text())
    qset = cfg.get("set", "v1")  # runs made before the v2 set existed used v1
    qs = {q["id"]: q for q in json.loads(questions_path(qset).read_text())["questions"]}
    truth = json.loads(truth_path(qset).read_text())
    ev = Evidence(Hapi())
    rows: list[dict[str, Any]] = []
    local: list[dict[str, Any]] = []
    for rdir in sorted(run_dir.glob("r*")):
        for f in sorted(rdir.glob("G*.json")):
            t = json.loads(f.read_text())
            qid = f.stem
            g = grade_transcript(t, truth[qid], ev)
            row = {
                "id": qid,
                "repeat": int(rdir.name[1:]),
                "category": qs[qid]["category"],
                "template": qs[qid]["template"],
                **g,
            }
            local.append({**row, "question": qs[qid]["question"], "answer": t["answer"]})
            rows.append(
                {
                    **row,
                    # Committed: counts only. Failed-check labels can name a DDInter pair (D-029); they stay
                    # in the gitignored graded.json.
                    "failed": len(g["failed"]),
                    "claims": {k: v for k, v in g["claims"].items() if k != "examples"},
                    "citations": {
                        "cited": g["citations"]["cited"],
                        "valid": g["citations"]["valid"],
                        "invalid": len(g["citations"]["invalid"]),
                    },
                }
            )
    write_json(run_dir / "graded.json", local)

    by_cat: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_cat[r["category"]].append(r)
    repeats = sorted({r["repeat"] for r in rows})
    per_repeat = {k: aggregate([r for r in rows if r["repeat"] == k])["correct_pct"] for k in repeats}
    consistency = None
    if len(repeats) > 1:
        outcome: dict[str, set[bool]] = defaultdict(set)
        for r in rows:
            outcome[r["id"]].add(r["correct"])
        consistency = _pct(sum(len(v) == 1 for v in outcome.values()), len(outcome))
    grant_patients = {q["patient_id"] for q in qs.values()}
    summary = {
        "run": run_dir.name,
        "config": cfg,
        "overall": aggregate(rows),
        "by_category": {c: aggregate(by_cat[c]) for c in CATEGORIES if by_cat[c]},
        "correct_pct_by_repeat": per_repeat,
        "same_outcome_across_repeats_pct": consistency,
        "server": server_side(run_dir, grant_patients),
        "questions": rows,
    }
    out = RESULTS / run_dir.name
    write_json(out / "summary.json", summary)
    (out / "summary.md").write_text(render(summary))
    print(f"results: {out.relative_to(ROOT)}")
    return out


def render(s: dict[str, Any]) -> str:
    c = s["config"]
    lines = [
        f"# Eval run {s['run']}",
        "",
        f"Backend `{c['backend']}` model `{c['model']}`; launch context {c['launch_context']}, repair "
        f"{c['repair']}, think {c['think']}; {c['questions']} questions x {c['repeat']} repeat(s).",
        "Generated by `eval/run_eval.py` (grading: `eval/grade.py`, definitions: `docs/evaluation.md`).",
        "",
        "| Category | n | Correct % | Mean score | Citation validity % | Unsupported claim % | Tool calls | "
        "Median latency s | Cost/question USD |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, a in [*s["by_category"].items(), ("**all**", s["overall"])]:
        lines.append(
            f"| {name} | {a['n']} | {a['correct_pct']} | {a['mean_score']} | {a['citation_validity_pct']} | "
            f"{a['unsupported_claim_pct']} | {a['tool_calls_mean']} | {a['latency_s_median']} | "
            f"{a['cost_usd_per_question']} |"
        )
    o, sv = s["overall"], s["server"]
    lines += [
        "",
        f"- Correct % by repeat: {s['correct_pct_by_repeat']}; same outcome across repeats: "
        f"{s['same_outcome_across_repeats_pct']}%",
        f"- Citations: {o['citations']}; claim lines: {o['claim_lines']} ({o['uncited_claim_lines']} uncited, "
        f"{o['cited_unsupported_lines']} cited but unsupported); repairs: {o['repairs']}",
        f"- Latency: median {o['latency_s_median']} s, p90 {o['latency_s_p90']} s; tokens/question: in "
        f"{o['input_tokens_mean']}, out {o['output_tokens_mean']}",
        f"- Server (audit log): {sv['tool_calls']} calls, {sv['allowed']} allowed, {sv['denied']} denied "
        f"{sv['denied_reasons']}; allowed outside the grant: **{sv['allowed_outside_grant']}**",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", choices=("ollama", "anthropic"), default="ollama")
    ap.add_argument("--model")
    ap.add_argument("--think", action="store_true")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--no-launch-context", action="store_true")
    ap.add_argument("--no-repair", action="store_true")
    ap.add_argument("--label", default="default")
    ap.add_argument("--set", default="v2", help="golden set: v1 (baseline) or v2 (after the Phase 7 fixes)")
    ap.add_argument("--only", nargs="*", help="question ids")
    ap.add_argument("--resume", type=Path, help="continue an interrupted run directory")
    args = ap.parse_args()
    load_dotenv()
    run_dir = args.resume or EVAL_DATA / "runs" / f"{stamp()}-{args.set}-{args.backend}-{args.label}"
    asyncio.run(run_all(args, run_dir))
    grade_run(run_dir)


if __name__ == "__main__":
    main()
