import json
import math
from datetime import datetime, timezone
from pathlib import Path

from app.core.bootstrap import create_schema, seed_data
from app.core.config import get_settings
from app.core.database import SessionLocal
from app.services.knowledge import KnowledgeService, SearchResult


def evaluate() -> dict:
    settings = get_settings()
    create_schema()
    db = SessionLocal()
    try:
        seed_data(db)
        service = KnowledgeService(db, settings)
        dataset_path = Path(settings.rag_eval_dataset)
        cases = load_cases(dataset_path)
        results = [evaluate_case(service, case, settings.knowledge_top_k) for case in cases]
        report = {
            "createdAt": datetime.now(timezone.utc).isoformat(),
            "dataset": settings.rag_eval_dataset,
            **summarize_results(results, settings.knowledge_top_k),
            "results": results,
        }
        output = Path(settings.rag_eval_output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return report
    finally:
        db.close()


def load_cases(path: Path) -> list[dict]:
    cases = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"RAG dataset {path.name} must contain at least one case")
    ids = set()
    for case in cases:
        if not isinstance(case, dict) or not all(isinstance(case.get(field), str) and case[field].strip()
                                                 for field in ("id", "question")):
            raise ValueError(f"RAG dataset {path.name} must give each case an id and a question")
        if case["id"] in ids:
            raise ValueError(f"RAG dataset {path.name} contains duplicate case {case['id']}")
        ids.add(case["id"])
    return cases


def summarize_results(results: list[dict], top_k: int) -> dict:
    total = max(1, len(results))
    hits = [item for item in results if item["hit"]]
    return {
        "topK": top_k,
        "totalCases": len(results),
        "recallAtK": sum(item["recallAtK"] for item in results) / total,
        "precisionAtK": sum(item["precisionAtK"] for item in results) / total,
        "mrr": sum(item["reciprocalRank"] for item in results) / total,
        "ndcgAtK": sum(item["ndcgAtK"] for item in results) / total,
        "hitRate": len(hits) / total,
        "averageFirstRelevantRank": sum(item["firstRelevantRank"] for item in hits) / max(1, len(hits)),
    }


def evaluate_case(service: KnowledgeService, case: dict, top_k: int) -> dict:
    return score_case(case, service.retrieve(case["question"], top_k), top_k)


def score_case(case: dict, retrieved: list[SearchResult], top_k: int) -> dict:
    labels = case.get("expectedSources")
    if not isinstance(labels, list) or not labels or not all(isinstance(label, str) and label.strip() for label in labels):
        raise ValueError(f"RAG case {case.get('id', '<unknown>')} must label at least one expected source")
    if top_k < 1:
        raise ValueError("RAG top_k must be positive")
    expected_sources = {source.strip().casefold() for source in labels}
    observed_sources = set()
    items = []
    first_rank = 0
    relevant_count = 0
    for index, item in enumerate(retrieved[:top_k], start=1):
        source = item.source.casefold()
        relevant = source in expected_sources and source not in observed_sources
        observed_sources.add(source)
        if relevant:
            relevant_count += 1
            if first_rank == 0:
                first_rank = index
        items.append({
            "rank": index,
            "chunkId": item.chunk_id,
            "source": item.source,
            "score": item.score,
            "relevant": relevant,
            "preview": " ".join(item.content.split())[:160],
        })
    hit = first_rank > 0
    return {
        "id": case["id"],
        "question": case["question"],
        "expectedSources": case.get("expectedSources", []),
        "expectedTerms": case.get("expectedTerms", []),
        "retrieved": items,
        "hit": hit,
        "firstRelevantRank": first_rank,
        "recallAtK": relevant_count / len(expected_sources),
        "precisionAtK": relevant_count / top_k,
        "reciprocalRank": 1.0 / first_rank if hit else 0.0,
        "ndcgAtK": ndcg(items, min(top_k, len(expected_sources))),
    }


def ndcg(items: list[dict], ideal_relevant: int) -> float:
    dcg = sum(1.0 / math.log2(item["rank"] + 1) for item in items if item["relevant"])
    ideal = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_relevant + 1))
    return dcg / ideal if ideal else 0.0


if __name__ == "__main__":
    report = evaluate()
    print("RAG evaluation completed.")
    for key in ["totalCases", "topK", "recallAtK", "precisionAtK", "mrr", "ndcgAtK", "hitRate", "averageFirstRelevantRank"]:
        print(f"{key}={report[key]}")
