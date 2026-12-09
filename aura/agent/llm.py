"""LLM construction (Groq with model fallbacks) and the LangGraph agent graph."""

from __future__ import annotations

import sqlite3
import warnings
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import trim_messages
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.prebuilt import create_react_agent

from aura.config import Settings


def build_checkpointer(settings: Settings):
    """Per-thread conversation memory. SQLite persists across restarts; memory is for tests and demos."""
    if settings.memory_backend == "memory":
        return InMemorySaver()
    from langgraph.checkpoint.sqlite import SqliteSaver

    settings.memory_db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(settings.memory_db_path), check_same_thread=False)
    saver = SqliteSaver(conn)
    saver.setup()
    return saver


def build_groq_models(settings: Settings) -> list[BaseChatModel]:
    """Primary model first, then fallbacks. API keys stay server-side."""
    from langchain_groq import ChatGroq

    names = [settings.llm_model, *[m for m in settings.llm_fallback_models if m != settings.llm_model]]
    return [
        ChatGroq(
            model=name,
            temperature=settings.llm_temperature,
            api_key=settings.groq_api_key,
            timeout=settings.llm_timeout_seconds,
            max_retries=1,
            max_tokens=settings.llm_max_tokens,
        )
        for name in names
    ]


def bind_with_fallbacks(models: list[BaseChatModel], tools: list[BaseTool]) -> Runnable:
    bound = [m.bind_tools(tools) for m in models]
    return bound[0].with_fallbacks(bound[1:]) if len(bound) > 1 else bound[0]


def build_agent_graph(
    models: list[BaseChatModel],
    tools: list[BaseTool],
    checkpointer: Any,
    system_prompt: str,
    max_history_messages: int,
):
    runnable = bind_with_fallbacks(models, tools)

    def select_model(state, runtime):  # dynamic model hook: lets us use a fallback chain
        return runnable

    def trim_history(state):
        # Bound the context window: keep the latest messages, starting on a customer turn
        # so tool calls and their results are never split.
        trimmed = trim_messages(
            state["messages"],
            max_tokens=max_history_messages,
            token_counter=len,
            strategy="last",
            start_on="human",
            allow_partial=False,
        )
        return {"llm_input_messages": trimmed}

    with warnings.catch_warnings():
        # create_react_agent still works in LangGraph 1.x; migrating to langchain.agents.create_agent
        # is tracked as a follow-up.
        warnings.simplefilter("ignore", DeprecationWarning)
        warnings.filterwarnings("ignore", message=".*create_react_agent.*")
        return create_react_agent(
            select_model,
            tools,
            prompt=system_prompt,
            checkpointer=checkpointer,
            pre_model_hook=trim_history,
        )
