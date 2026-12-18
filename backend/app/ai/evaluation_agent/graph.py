
"""Execution graph for the clinical evaluation agent."""

from collections.abc import Sequence

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from .state import EvaluationAgentState

REQUIRED_CLINICAL_TOOLS = frozenset({
    "get_session_summary",
    "get_case_ground_truth",
    "get_conversation_history",
    "get_clinical_findings",
    "get_student_actions",
})


class EvaluationExecutionError(RuntimeError):
    """Raised when the agent cannot complete safely."""


def completed_tools(
    state: EvaluationAgentState,
) -> set[str]:
    """Identify successfully executed tools."""

    return {
        message.name
        for message in state["messages"]
        if isinstance(message, ToolMessage)
        and message.name
        and message.status == "success"
    }


def build_evaluation_graph(
    model: BaseChatModel,
    tools: Sequence[BaseTool],
    *,
    required_tools: frozenset[str] = frozenset(),
    max_model_calls: int = 5,
):
    """Build a bounded tool-calling evaluation graph."""

    tools = list(tools)

    if not tools:
        raise ValueError(
            "Evaluation agent requires at least one tool."
        )

    if max_model_calls <= 0:
        raise ValueError(
            "max_model_calls must be positive."
        )

    tool_names = [tool.name for tool in tools]

    if len(tool_names) != len(set(tool_names)):
        raise ValueError(
            "Evaluation tools must have unique names."
        )

    if not required_tools.issubset(set(tool_names)):
        raise ValueError(
            "Required evaluation tools are missing."
        )

    model_with_tools = model.bind_tools(tools)

    async def agent_node(
        state: EvaluationAgentState,
    ) -> dict:
        """Invoke the model within its execution budget."""

        calls = state.get("model_calls", 0)

        if calls >= max_model_calls:
            raise EvaluationExecutionError(
                "Evaluation model-call budget exhausted."
            )

        response = await model_with_tools.ainvoke(
            state["messages"]
        )

        return {
            "messages": [response],
            "model_calls": calls + 1,
        }

    def route_next_step(
        state: EvaluationAgentState,
    ) -> str:
        """Route execution without accepting incomplete output."""

        last_message = state["messages"][-1]

        if getattr(last_message, "invalid_tool_calls", None):
            raise EvaluationExecutionError(
                "Model returned invalid tool calls."
            )

        missing = required_tools - completed_tools(state)

        if getattr(last_message, "tool_calls", None):
            if state.get("model_calls", 0) >= max_model_calls:
                raise EvaluationExecutionError(
                    "No model calls remain after tool execution."
                )

            return "tools"

        if missing:
            if state.get("model_calls", 0) >= max_model_calls:
                raise EvaluationExecutionError(
                    "Mandatory clinical tools were not completed."
                )

            return "require_tools"

        if not last_message.content:
            raise EvaluationExecutionError(
                "Model returned an empty response."
            )

        return END

    def require_tools_node(
        state: EvaluationAgentState,
    ) -> dict:
        """Request mandatory clinical evidence still missing."""

        missing = sorted(
            required_tools - completed_tools(state)
        )

        return {
            "messages": [
                SystemMessage(
                    content=(
                        "The evaluation is incomplete. "
                        "Execute the following mandatory "
                        "clinical tools before returning "
                        "a final response: "
                        + ", ".join(missing)
                    )
                )
            ]
        }

    graph = StateGraph(EvaluationAgentState)

    graph.add_node("agent", agent_node)

    graph.add_node(
        "tools",
        ToolNode(
            tools,
            handle_tool_errors=False,
        ),
    )

    graph.add_node(
        "require_tools",
        require_tools_node,
    )

    graph.add_edge(START, "agent")

    graph.add_conditional_edges(
        "agent",
        route_next_step,
        {
            "tools": "tools",
            "require_tools": "require_tools",
            END: END,
        },
    )

    graph.add_edge("tools", "agent")
    graph.add_edge("require_tools", "agent")

    return graph.compile()
