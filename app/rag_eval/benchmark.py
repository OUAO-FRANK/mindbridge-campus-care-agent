"""Measure local retrieval against an isolated, in-memory corpus."""

import argparse
import json
import math
from pathlib import Path
from statistics import median
from time import perf_counter

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.entities import KnowledgeChunk
from app.rag_eval.runner import load_cases, score_case, summarize_results
from app.services.knowledge import KnowledgeService


def benchmark(rounds: int, extra_chunks: int) -> dict:
    settings = Settings(_env_file=None, knowledge_vector_enabled=False, knowledge_vector_required=False)
    root = settings.project_root
    cases = load_cases(root / settings.rag_eval_dataset)
    engine = create_engine("sqlite://")
    KnowledgeChunk.metadata.create_all(engine)
    with Session(engine) as db:
        service = KnowledgeService(db, settings)
        for path in sorted((root / "app" / "knowledge").glob("*.md")):
            service.ingest(path.name, path.read_text(encoding="utf-8"))
        db.bulk_insert_mappings(KnowledgeChunk, [
            {"source": f"synthetic-{index}", "source_index": 0,
             "content": f"reference{index} " + "campus bulletin weekly schedule and facilities " * 10}
            for index in range(extra_chunks)
        ])
        db.commit()
        chunks = service.count()

        def retrieve(case):
            started = perf_counter()
            results = KnowledgeService(db, settings).retrieve(case["question"])
            return (perf_counter() - started) * 1000, results

        cold_ms, _ = retrieve(cases[0])
        timings = []
        results_by_case = {}
        for _ in range(rounds):
            for case in cases:
                elapsed_ms, hits = retrieve(case)
                timings.append(elapsed_ms)
                results_by_case[case["id"]] = hits

    engine.dispose()
    scored = [score_case(case, results_by_case[case["id"]], settings.knowledge_top_k) for case in cases]
    return {
        "chunks": chunks,
        "queries": len(timings),
        "coldMs": round(cold_ms, 3),
        "p50Ms": round(median(timings), 3),
        "p95Ms": round(sorted(timings)[math.ceil(len(timings) * 0.95) - 1], 3),
        "metrics": summarize_results(scored, settings.knowledge_top_k),
        "rankings": {key: [hit.source for hit in hits] for key, hits in results_by_case.items()},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--extra-chunks", type=int, default=0)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.rounds < 1 or args.extra_chunks < 0:
        parser.error("--rounds must be positive and --extra-chunks cannot be negative")
    report = benchmark(args.rounds, args.extra_chunks)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "rankings"}, indent=2))
