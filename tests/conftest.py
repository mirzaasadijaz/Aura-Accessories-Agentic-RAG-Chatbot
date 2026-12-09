"""Shared fixtures. Every test runs offline: no Groq calls, no network, no model downloads."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

from aura.agent.service import ChatService
from aura.catalog.service import CatalogService
from aura.config import PROJECT_ROOT, Settings
from aura.knowledge.store import KnowledgeBase


class ScriptedChatModel(BaseChatModel):
    """A fake chat model that replays scripted AIMessages (or raises scripted exceptions)."""

    script: list[Any]
    state: dict = {}

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        calls = self.state.setdefault("calls", [])
        calls.append(messages)
        step = self.script[min(len(calls) - 1, len(self.script) - 1)]
        if isinstance(step, Exception):
            raise step
        return ChatResult(generations=[ChatGeneration(message=step.model_copy())])

    def bind_tools(self, tools, **kwargs):
        return self

    @property
    def _llm_type(self) -> str:
        return "scripted"


def tool_call(name: str, args: dict, call_id: str = "call_1") -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}])


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    shutil.copytree(PROJECT_ROOT / "data", tmp_path / "data")
    return tmp_path / "data"


@pytest.fixture
def settings(data_dir: Path) -> Settings:
    return Settings(
        groq_api_key="",
        catalog_path=data_dir / "catalog/products.csv",
        knowledge_dir=data_dir / "knowledge",
        chroma_dir=data_dir / "chroma",
        retriever_backend="keyword",
        memory_backend="memory",
        handoff_mode="demo",
        admin_token="",
    )


@pytest.fixture
def catalog(settings: Settings) -> CatalogService:
    return CatalogService.from_path(settings.catalog_path)


@pytest.fixture
def knowledge(settings: Settings) -> KnowledgeBase:
    kb = KnowledgeBase(settings.knowledge_dir, backend="keyword")
    kb.rebuild()
    return kb


@pytest.fixture
def offline_service(settings, catalog, knowledge) -> ChatService:
    return ChatService(settings, catalog, knowledge, checkpointer=InMemorySaver())


def make_llm_service(settings, catalog, knowledge, script: list) -> tuple[ChatService, ScriptedChatModel]:
    model = ScriptedChatModel(script=script, state={})
    service = ChatService(settings, catalog, knowledge, models_factory=lambda: [model], checkpointer=InMemorySaver())
    return service, model
