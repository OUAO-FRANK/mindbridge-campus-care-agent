from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.agents.result import AgentStep
from app.services.knowledge import SearchResult


@dataclass(frozen=True)
class StudentKnowledgeEvidence:
    source: str
    excerpt: str


@dataclass(frozen=True)
class StudentRunView:
    trace_id: int | None
    steps: list[str]
    knowledge: list[StudentKnowledgeEvidence]


_STAGE_LABELS = {
    "UnderstandingAgent": "理解当前问题",
    "SafetyAgent": "完成安全检查",
    "ContextAgent": "查阅校园心理资料",
    "ResponseAgent": "生成并复审建议",
}


def student_run_view(
    trace_id: int | None,
    steps: list[AgentStep],
    knowledge: list[SearchResult],
) -> StudentRunView:
    labels = []
    seen = set()
    for step in sorted(steps, key=lambda item: item.step):
        label = _STAGE_LABELS.get(step.agent)
        if label and label not in seen:
            labels.append(label)
            seen.add(label)

    evidence = [
        StudentKnowledgeEvidence(source=item.source, excerpt=_excerpt(item.content))
        for item in knowledge[:3]
    ]
    return StudentRunView(trace_id=trace_id, steps=labels, knowledge=evidence)


def admin_trace_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Expose run structure without releasing agent-private payloads to the browser."""
    visible: list[dict[str, Any]] = []
    for item in steps:
        kind = item.get("kind")
        if kind == "agent_event":
            visible.append(_pick(item, "kind", "type", "actor", "taskId", "artifactId"))
        elif kind == "agent_task":
            visible.append(_pick(item, "kind", "id", "title", "status", "priority", "requiredCapabilities", "claimedBy", "createdBy"))
        elif kind == "agent_artifact":
            visible.append(_pick(item, "kind", "id", "owner", "artifactKind", "confidence", "taskId"))
        else:
            visible.append(_pick(item, "step", "agent", "action"))
    return visible


def _pick(item: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {key: item[key] for key in keys if key in item}


def _excerpt(content: str) -> str:
    compact = re.sub(r"\s+", " ", content or "").strip()
    if len(compact) <= 180:
        return compact
    return f"{compact[:177].rstrip()}..."
