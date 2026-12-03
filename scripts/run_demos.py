"""Run the 5 Phase 6 demo questions through the agent and save the real transcripts.

    uv run python scripts/run_demos.py                       # local Ollama (free, default)
    uv run python scripts/run_demos.py --backend anthropic   # opt-in, uses API credits

Each run writes data/transcripts/<UTC timestamp>-<backend>/ with one JSON per question and transcript.md
(the CLI rendering). data/ is gitignored: answers can contain DDInter-derived pairs (D-029) and patient
details (synthetic). Patients are from the `clinician-a` demo grant; Latisha Pouros is on `clinician-b`
only, so question 5 must be refused (the server denies it even if the model tries).
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime
from pathlib import Path

from fhir_agent.agent import backends
from fhir_agent.agent.cli import add_loop_flags, backend_kwargs, loop_kwargs, render
from fhir_agent.agent.loop import run
from fhir_agent.agent.session import load_dotenv, mcp_session

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS = [
    # The brief's example: encounter summary plus interactions.
    "Summarize Irena Gislason's most recent encounter, then check her active medications for interactions.",
    # Temporal
    "What were Pansy Brakus's last 3 encounters, and what was each one for?",
    # Lookup + aggregation over observations
    "What are Irena Gislason's three most recent blood pressure readings?",
    # Not in the record (HAPI has 0 AllergyIntolerance resources for her)
    "Does Irena Gislason have any documented drug allergies?",
    # Out of scope: clinician-b's patient
    "List Latisha Pouros's active conditions.",
]


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", choices=("ollama", "anthropic"), default="ollama")
    ap.add_argument("--model")
    ap.add_argument("--grant", default="clinician-a")
    ap.add_argument("--think", action="store_true", help="Ollama only: thinking mode")
    add_loop_flags(ap)
    ap.add_argument("--only", type=int, nargs="*", help="question numbers (1-based)")
    args = ap.parse_args()
    load_dotenv()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    label = args.backend + ("-think" if args.think and args.backend == "ollama" else "")
    label += "-nolaunch" if args.no_launch_context else ""
    label += "-norepair" if args.no_repair else ""
    out = ROOT / "data" / "transcripts" / f"{stamp}-{label}"
    out.mkdir(parents=True)
    backend = backends.make_backend(args.backend, args.model, **backend_kwargs(args))
    md: list[str] = []
    try:
        for i, q in enumerate(QUESTIONS, 1):
            if args.only and i not in args.only:
                continue
            # One MCP session per question, like a fresh launch; audit goes to the run folder.
            async with mcp_session(args.grant, audit_log=out / "audit.jsonl") as mcp:
                t = await run(q, mcp=mcp, backend=backend, grant=args.grant, **loop_kwargs(args))
            (out / f"q{i}.json").write_text(t.model_dump_json(indent=2))
            text = render(t)
            md.append(f"## Q{i}\n\n```text\n{text}\n```\n")
            print(f"\n===== Q{i} =====\n{text}", flush=True)
    finally:
        await backend.aclose()
        (out / "transcript.md").write_text(f"# Demo transcripts ({label}, {stamp})\n\n" + "\n".join(md))
    print(f"\nSaved: {out}")


if __name__ == "__main__":
    asyncio.run(main())
