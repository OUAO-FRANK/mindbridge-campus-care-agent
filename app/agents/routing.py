from app.agents.events import AgentEventType, CollaborationBlackboard
from app.core.enums import IntentType, RiskLevel
from app.services.ai import has_consult_signal, has_high_risk_signal
from app.services.assessment import risk_order


def turn_risk(board: CollaborationBlackboard) -> RiskLevel:
    if has_high_risk_signal(board.user_input) or any(event.type == AgentEventType.SAFETY_OVERRIDE for event in board.events):
        return RiskLevel.HIGH
    levels = {level.value: level for level in RiskLevel}
    return max(
        (levels.get(str(artifact.payload.get("risk", "")).upper(), RiskLevel.LOW)
         for artifact in board.artifacts_by_kind("risk")),
        key=risk_order,
        default=RiskLevel.LOW,
    )


def turn_intent(board: CollaborationBlackboard, risk: RiskLevel) -> IntentType:
    if risk == RiskLevel.HIGH:
        return IntentType.RISK
    artifact = board.latest_artifact("intent")
    default = IntentType.CONSULT if has_consult_signal(board.model_input) else IntentType.CHAT
    try:
        intent = IntentType(str(artifact.payload.get("intent", "")).upper()) if artifact else default
    except ValueError:
        intent = default
    return IntentType.CONSULT if intent == IntentType.CHAT and risk == RiskLevel.MEDIUM else intent
