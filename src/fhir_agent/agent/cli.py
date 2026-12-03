"""`uv run python -m fhir_agent.agent --grant clinician-a "question"` (local Ollama; `--backend anthropic` opt-in)

Prints the answer, each citation (and whether a tool returned it), and the tool-call trace.
`--save PATH` writes the full transcript as JSON (keep it under gitignored data/: answers can contain
DDInter-derived pairs, D-029).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import TypedDict

from fhir_agent.agent import backends
from fhir_agent.agent.loop import Transcript, run
from fhir_agent.agent.session import demo_grants, load_dotenv, mcp_session


def render(t: Transcript) -> str:
    flags = f"launch context {'on' if t.launch_context else 'off'}, repairs {t.repairs}"
    out = [f"Q: {t.question}", f"[{t.backend} {t.model} | grant {t.grant} | status {t.status} | {flags}]", ""]
    if t.first_answer is not None:
        out += [
            f"First answer (cited {t.first_answer_citations_not_retrieved} ids no tool returned; loop asked once "
            "to fix):",
            *(f"  | {line}" for line in t.first_answer.splitlines()),
            "",
            "Final answer:",
        ]
    out += [t.answer, ""]
    out.append(f"Citations ({len(t.citations)}; {t.citations_not_retrieved} not returned by any tool):")
    out += [f"  {'ok ' if c['retrieved'] else 'NOT RETRIEVED'} {c['ref']}" for c in t.citations] or ["  (none)"]
    out += ["", f"Tool calls ({len(t.tool_calls)}):"]
    for c in t.tool_calls:
        args = json.dumps(c.args, separators=(",", ":"))
        flag = "ERROR " if c.is_error else ""
        where = "launch" if c.turn == 0 else f"turn {c.turn}"
        out.append(
            f"  {c.n:>2}. [{where}] {c.name}({args}) -> {flag}{c.result_bytes} B, "
            f"{c.refs_returned} refs, {c.latency_s:.2f}s"
        )
        if c.error:
            out.append(f"      {c.error[:200]}")
    u = t.usage
    cost = f"${t.cost_usd:.4f}" if t.cost_usd is not None else "n/a (local)"
    out += [
        "",
        f"Model turns: {len(t.turns)} | tokens in {u['input_tokens']}, out {u['output_tokens']}, "
        f"cache read {u['cache_read_tokens']}, cache write {u['cache_write_tokens']} | cost {cost} | "
        f"{t.latency_s:.1f}s",
    ]
    notes = [n for tr in t.turns for n in tr.notes]
    out += [f"NOTE: {n}" for n in notes]
    return "\n".join(out)


def add_loop_flags(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--no-launch-context", action="store_true", help="don't pre-load list_accessible_patients")
    ap.add_argument("--no-repair", action="store_true", help="don't re-ask when citations were not retrieved")


class LoopFlags(TypedDict):
    launch_context: bool
    repair: bool


def loop_kwargs(args: argparse.Namespace) -> LoopFlags:
    return {"launch_context": not args.no_launch_context, "repair": not args.no_repair}


def backend_kwargs(args: argparse.Namespace) -> dict[str, object]:
    return {"think": True} if args.backend == "ollama" and getattr(args, "think", False) else {}


async def ask(args: argparse.Namespace) -> Transcript:
    backend = backends.make_backend(args.backend, args.model, **backend_kwargs(args))
    try:
        async with mcp_session(args.grant) as mcp:
            return await run(args.question, mcp=mcp, backend=backend, grant=args.grant, **loop_kwargs(args))
    finally:
        await backend.aclose()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Ask the FHIR agent a question under one demo grant (synthetic data).")
    ap.add_argument("question", nargs="?")
    ap.add_argument("--grant", default="clinician-a")
    # Ollama (local, free) is the default (D-034); Anthropic is opt-in and needs ANTHROPIC_API_KEY.
    ap.add_argument("--backend", choices=("ollama", "anthropic"), default="ollama")
    ap.add_argument("--model", help=f"default: {backends.DEFAULT_ANTHROPIC_MODEL} / {backends.DEFAULT_OLLAMA_MODEL}")
    ap.add_argument("--think", action="store_true", help="Ollama only: enable the model's thinking mode")
    add_loop_flags(ap)
    ap.add_argument("--save", type=Path, help="write the transcript JSON here")
    ap.add_argument("--list-grants", action="store_true")
    args = ap.parse_args(argv)
    if args.list_grants:
        print("\n".join(demo_grants()))
        return
    if not args.question:
        ap.error("a question is required")
    load_dotenv()
    t = asyncio.run(ask(args))
    print(render(t))
    if args.save:
        args.save.parent.mkdir(parents=True, exist_ok=True)
        args.save.write_text(t.model_dump_json(indent=2))
        print(f"\nTranscript: {args.save}", file=sys.stderr)


if __name__ == "__main__":
    main()
