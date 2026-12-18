
"""State definitions for the clinical evaluation agent."""

from typing import NotRequired

from langgraph.graph import MessagesState


class EvaluationAgentState(MessagesState):
    """State shared between evaluation graph nodes."""

    simulation_id: str

    case_id: str

    model_calls: NotRequired[int]
