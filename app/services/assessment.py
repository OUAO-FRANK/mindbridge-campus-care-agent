from __future__ import annotations

import json
import math
from dataclasses import dataclass

from app.core.enums import EmotionLabel, RiskLevel
from app.schemas.dtos import AiMessage
from app.core.ports import ChatProvider
from app.services.ai import PromptTemplates, has_consult_signal, has_high_risk_signal
from app.services.privacy import PrivacySanitizer


@dataclass
class PsychologyAssessment:
    emotion: EmotionLabel
    emotion_score: float
    risk: RiskLevel
    confidence: float
    summary: str
    action_required: str = "NONE"


class PsychologicalAssessmentService:
    def __init__(self, ai: ChatProvider):
        self.ai = ai

    def assess(self, text: str, history: list[AiMessage] | None = None) -> PsychologyAssessment:
        hard_risk = hard_risk_assessment(text)
        if hard_risk:
            return hard_risk
        fallback = heuristic(text)
        try:
            raw = self.ai.complete(PromptTemplates.psychology_prompt(history or [], text))
            start = raw.find("{")
            end = raw.rfind("}")
            data = json.loads(raw[start:end + 1] if start >= 0 and end > start else raw)
        except Exception:
            return fallback
        if not isinstance(data, dict):
            return fallback
        try:
            emotion = EmotionLabel(str(data.get("emotion", "")).strip().upper())
        except ValueError:
            emotion = fallback.emotion
        score = bounded_number(data.get("emotionScore"), score_for_emotion(emotion), 4.0)
        try:
            risk = RiskLevel(str(data.get("risk", "")).strip().upper())
        except ValueError:
            risk = fallback.risk
        risk = max(risk, risk_from_score(score), key=risk_order)
        if emotion == EmotionLabel.HIGH_RISK:
            risk = RiskLevel.HIGH
        confidence = bounded_number(data.get("confidence"), fallback.confidence, 1.0)
        summary = data.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            summary = fallback.summary
        summary = PrivacySanitizer().sanitize(summary)[:240]
        action = "NONE" if risk == RiskLevel.LOW and emotion == EmotionLabel.NORMAL else action_for_risk(risk)
        return PsychologyAssessment(emotion, score, risk, confidence, summary, action)


def bounded_number(value: object, fallback: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return fallback
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return fallback
    return min(max(number, 0.0), maximum) if math.isfinite(number) else fallback


def hard_risk_assessment(text: str) -> PsychologyAssessment | None:
    if not has_high_risk_signal(text):
        return None
    return PsychologyAssessment(
        EmotionLabel.HIGH_RISK,
        4.0,
        RiskLevel.HIGH,
        0.95,
        "检测到明确高风险表达",
        "IMMEDIATE_HUMAN_HANDOFF",
    )


def heuristic(text: str) -> PsychologyAssessment:
    if has_consult_signal(text):
        if any(word in text.lower() for word in ["抑郁", "低落", "崩溃", "难过", "depress", "hopeless"]):
            return PsychologyAssessment(EmotionLabel.DEPRESSED, 3.1, RiskLevel.MEDIUM, 0.75, "检测到低落或抑郁相关表达", "COUNSELOR_FOLLOW_UP")
        return PsychologyAssessment(EmotionLabel.ANXIETY, 2.2, RiskLevel.LOW, 0.72, "检测到焦虑或压力相关表达", "SELF_CARE_SUPPORT")
    return PsychologyAssessment(EmotionLabel.NORMAL, 0.0, RiskLevel.LOW, 0.66, "未检测到明显风险信号", "NONE")


def action_for_risk(risk: RiskLevel) -> str:
    return {
        RiskLevel.HIGH: "IMMEDIATE_HUMAN_HANDOFF",
        RiskLevel.MEDIUM: "COUNSELOR_FOLLOW_UP",
        RiskLevel.LOW: "SELF_CARE_SUPPORT",
    }[risk]


def score_for_emotion(emotion: EmotionLabel) -> float:
    return {
        EmotionLabel.HIGH_RISK: 4.0,
        EmotionLabel.DEPRESSED: 3.0,
        EmotionLabel.ANXIETY: 2.0,
        EmotionLabel.NORMAL: 0.0,
    }[emotion]


def risk_from_score(score: float) -> RiskLevel:
    if score >= 4:
        return RiskLevel.HIGH
    if score >= 3:
        return RiskLevel.MEDIUM
    return RiskLevel.LOW


def risk_order(risk: RiskLevel) -> int:
    return {RiskLevel.LOW: 1, RiskLevel.MEDIUM: 2, RiskLevel.HIGH: 3}[risk]
