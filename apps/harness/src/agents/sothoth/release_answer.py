from ag_ui_langgraph import CustomEventNames
from langchain.agents.middleware import AgentState, after_agent
from langchain_core.callbacks import adispatch_custom_event
from langgraph.runtime import Runtime


@after_agent
async def release_answer(state: AgentState, runtime: Runtime) -> None:
    """Sends the client the agent's last message whole, since the client sees none of
    the answer's text as the model writes it"""
    message = state["messages"][-1]
    if message.text:
        await adispatch_custom_event(
            CustomEventNames.ManuallyEmitMessage,
            {"message_id": message.id, "message": message.text},
        )
