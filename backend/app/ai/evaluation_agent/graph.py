
"""Execution graph for the clinical evaluation agent."""

from collections.abc import Sequence

from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from .state import EvaluationAgentState


def build_evaluation_graph(
    model: BaseChatModel,
    tools: Sequence[BaseTool],
):
    """Build a reusable tool-calling evaluation graph."""

    tools = list(tools)

    if not tools:
        raise ValueError(
            "Evaluation agent requires at least one tool."
        )

    tool_names = [tool.name for tool in tools]

    if len(tool_names) != len(set(tool_names)):
        raise ValueError(
            "Evaluation tools must have unique names."
        )

    model_with_tools = model.bind_tools(tools)

    async def agent_node(
        state: EvaluationAgentState,
    ) -> dict:
        """Invoke the model using the current state."""

        response = await model_with_tools.ainvoke(
            state["messages"]
        )

        return {
            "messages": [response],
            "model_calls": state.get("model_calls", 0) + 1,
        }

    def route_next_step(
        state: EvaluationAgentState,
    ) -> str:
        """Route the model response to tools or completion."""

        last_message = state["messages"][-1]

        if getattr(last_message, "invalid_tool_calls", None):
            raise RuntimeError(
                "Model returned invalid tool calls."
            )

        if getattr(last_message, "tool_calls", None):
            return "tools"

        if not last_message.content:
            raise RuntimeError(
                "Model returned an empty response."
            )

        return END

    graph = StateGraph(EvaluationAgentState)

    graph.add_node("agent", agent_node)

    graph.add_node(
        "tools",
        ToolNode(tools, handle_tool_errors=False),
    )

    graph.add_edge(START, "agent")

    graph.add_conditional_edges(
        "agent",
        route_next_step,
        {
            "tools": "tools",
            END: END,
        },
    )

    graph.add_edge("tools", "agent")

    return graph.compile()
