"""ChatService: one entry point that routes, runs the agent, verifies the answer and falls back safely."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.errors import GraphRecursionError

from aura.agent.guards import extract_amounts, looks_like_injection, sanitize_input, verify_grounding
from aura.agent.intents import Intent, Route, classify, extract_product_query
from aura.agent.llm import build_agent_graph, build_checkpointer, build_groq_models
from aura.agent.offline import DraftAnswer, OfflineResponder
from aura.agent.prompts import SYSTEM_PROMPT
from aura.agent.tools import build_tools
from aura.catalog.service import CatalogService
from aura.config import Settings
from aura.knowledge.store import KnowledgeBase
from aura.security import SessionStore, TokenBudget

logger = logging.getLogger("aura.chat")

# Intents answered deterministically without spending LLM tokens.
FAST_PATH_INTENTS = {Intent.HANDOFF, Intent.ORDER_SUPPORT, Intent.BLOCKED, Intent.GREETING, Intent.SMALLTALK}
MAX_PRODUCT_CARDS = 4
MAX_SOURCES = 3


class SessionBusyError(RuntimeError):
    """Raised when the same session sends a new message while the previous one is still running."""


@dataclass
class ChatResult:
    answer: str
    session_id: str
    intent: str
    mode: str  # "llm", "offline" or "offline_fallback"
    products: list[dict] = field(default_factory=list)
    sources: list[dict] = field(default_factory=list)
    handoff_suggested: bool = False
    request_id: str = ""
    flags: list[str] = field(default_factory=list)
    usage: dict = field(default_factory=dict)


class ChatService:
    def __init__(
        self,
        settings: Settings,
        catalog: CatalogService,
        knowledge: KnowledgeBase,
        models_factory: Callable[[], list] | None = None,
        checkpointer: Any = None,
    ):
        self.settings = settings
        self.catalog = catalog
        self.knowledge = knowledge
        self.offline = OfflineResponder(catalog, knowledge, settings.store_name, settings.assistant_name)
        self.tools = build_tools(catalog, knowledge)
        self.checkpointer = checkpointer if checkpointer is not None else build_checkpointer(settings)
        self.sessions = SessionStore(settings.session_ttl_minutes * 60, on_expire=self._delete_thread)
        self.budget = TokenBudget(settings.daily_token_budget)
        self._session_locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

        models = models_factory() if models_factory else (
            build_groq_models(settings) if settings.llm_enabled else []
        )
        self.graph = None
        if models:
            prompt = SYSTEM_PROMPT.format(store_name=settings.store_name, assistant_name=settings.assistant_name)
            self.graph = build_agent_graph(models, self.tools, self.checkpointer, prompt,
                                           settings.max_history_messages)

    @property
    def llm_available(self) -> bool:
        return self.graph is not None

    # ------------------------------------------------------------------
    def chat(self, session_id: str, message: str) -> ChatResult:
        request_id = uuid.uuid4().hex[:12]
        started = time.perf_counter()
        text = sanitize_input(message, self.settings.max_input_chars)
        session = self.sessions.get_or_create(session_id)
        lock = self._lock_for(session_id)
        if not lock.acquire(timeout=0.5):
            raise SessionBusyError("previous message still in progress")
        try:
            last_product = session.last_product_ids[0] if session.last_product_ids else None
            if looks_like_injection(text):
                route = Route(Intent.BLOCKED, extract_product_query("", self.catalog), "injection pattern")
            else:
                route = classify(text, self.catalog, last_product)

            flags: list[str] = []
            usage: dict = {}
            if route.intent in FAST_PATH_INTENTS or not self.llm_available:
                draft, mode = self.offline.respond(text, route), "offline"
            elif self.budget.exceeded():
                draft, mode = self.offline.respond(text, route), "offline_fallback"
                flags.append("token_budget_exceeded")
            else:
                try:
                    draft, usage = self._run_agent(session.thread_id, text, last_product)
                    mode = "llm"
                    check = verify_grounding(
                        draft.text,
                        self.catalog.all_prices() | extract_amounts(text),
                        draft.evidence + "\n" + self.knowledge.all_text(),
                    )
                    if not check.ok:
                        flags.extend(check.issues)
                        logger.warning("grounding_check_failed request=%s issues=%s amounts=%s",
                                       request_id, check.issues, check.unverified_amounts)
                        draft, mode = self.offline.respond(text, route), "offline_fallback"
                except GraphRecursionError:
                    flags.append("max_steps_reached")
                    self.sessions.rotate_thread(session_id)
                    draft, mode = self.offline.respond(text, route), "offline_fallback"
                except Exception as exc:  # provider outage, timeout, malformed tool call...
                    flags.append(f"llm_error:{type(exc).__name__}")
                    logger.warning("llm_failure request=%s error=%s", request_id, type(exc).__name__)
                    self.sessions.rotate_thread(session_id)
                    draft, mode = self.offline.respond(text, route), "offline_fallback"

            result = self._finalize(session_id, request_id, text, route, draft, mode, flags, usage)
            self._log_turn(result, started, text)
            return result
        finally:
            lock.release()

    def offline_answer(self, session_id: str, message: str, flag: str) -> ChatResult:
        """Deterministic answer used by the API when the agent exceeds the request timeout."""
        text = sanitize_input(message, self.settings.max_input_chars)
        session = self.sessions.get_or_create(session_id)
        self.sessions.rotate_thread(session_id)
        last_product = session.last_product_ids[0] if session.last_product_ids else None
        route = classify(text, self.catalog, last_product)
        draft = self.offline.respond(text, route)
        return self._finalize(session_id, uuid.uuid4().hex[:12], text, route, draft, "offline_fallback", [flag], {})

    def reset(self, session_id: str) -> None:
        self.sessions.reset(session_id)

    def handoff_summary(self, session_id: str) -> list[dict]:
        session = self.sessions.peek(session_id)
        return list(session.transcript) if session else []

    # ------------------------------------------------------------------
    def _run_agent(self, thread_id: str, text: str, last_product: str | None) -> tuple[DraftAnswer, dict]:
        config = {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": self.settings.agent_max_steps * 2 + 1,
        }
        previous = self.graph.get_state(config).values.get("messages", [])
        content = text
        if last_product and self.catalog.get(last_product):
            # Lets the model resolve "this item" without trusting anything but the catalog.
            content = f"{text}\n\n(Context: the product discussed most recently is {last_product}.)"
        state = self.graph.invoke({"messages": [HumanMessage(content=content)]}, config)
        new_messages = state["messages"][len(previous):]

        product_ids: list[str] = []
        sources: list[dict] = []
        evidence: list[str] = []
        handoff = False
        usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        for msg in new_messages:
            if isinstance(msg, ToolMessage):
                artifact = msg.artifact or {}
                kind = artifact.get("type") if isinstance(artifact, dict) else None
                if kind == "products":
                    product_ids.extend(pid for pid in artifact.get("product_ids", []) if pid not in product_ids)
                elif kind == "sources":
                    sources.extend(artifact.get("sources", []))
                    evidence.append(artifact.get("evidence", ""))
                elif kind == "handoff":
                    handoff = True
            elif isinstance(msg, AIMessage) and msg.usage_metadata:
                for key in usage:
                    usage[key] += int(msg.usage_metadata.get(key, 0) or 0)

        final = next((m for m in reversed(new_messages) if isinstance(m, AIMessage) and not m.tool_calls), None)
        answer = _message_text(final) if final else ""
        if not answer.strip():
            raise ValueError("agent returned an empty answer")
        self.budget.add(usage["total_tokens"])

        mentioned = [p.id for p in self.catalog.mentioned_products(answer)]
        cards = [pid for pid in product_ids if pid in mentioned] or (product_ids if not mentioned else mentioned)
        return DraftAnswer(answer.strip(), product_ids=cards, sources=sources, handoff_suggested=handoff,
                           evidence="\n".join(evidence)), usage

    def _finalize(self, session_id, request_id, text, route, draft, mode, flags, usage) -> ChatResult:
        session = self.sessions.get_or_create(session_id)
        products = [self.catalog.get(pid) for pid in draft.product_ids]
        products = [p for p in products if p is not None][:MAX_PRODUCT_CARDS]
        if products:
            session.last_product_ids = [p.id for p in products]
        session.transcript.append({"role": "customer", "text": text[:300]})
        session.transcript.append({"role": "assistant", "text": draft.text[:300]})
        return ChatResult(
            answer=draft.text,
            session_id=session_id,
            intent=route.intent.value,
            mode=mode,
            products=[p.to_public_dict() for p in products],
            sources=_unique_sources(draft.sources)[:MAX_SOURCES],
            handoff_suggested=draft.handoff_suggested,
            request_id=request_id,
            flags=flags,
            usage=usage,
        )

    def _log_turn(self, result: ChatResult, started: float, text: str) -> None:
        latency = int((time.perf_counter() - started) * 1000)
        logger.info(
            "chat_turn request=%s intent=%s mode=%s latency_ms=%d tokens=%s products=%d sources=%d flags=%s",
            result.request_id, result.intent, result.mode, latency, result.usage.get("total_tokens", 0),
            len(result.products), len(result.sources), ",".join(result.flags) or "-",
        )
        if self.settings.log_conversations:  # opt-in only; off by default for customer privacy
            logger.info("chat_content request=%s message=%r answer=%r", result.request_id, text, result.answer)

    def _lock_for(self, session_id: str) -> threading.Lock:
        with self._locks_guard:
            if len(self._session_locks) > 5000:
                self._session_locks = {k: v for k, v in self._session_locks.items() if v.locked()}
            return self._session_locks.setdefault(session_id, threading.Lock())

    def _delete_thread(self, thread_id: str) -> None:
        delete = getattr(self.checkpointer, "delete_thread", None)
        if callable(delete):
            try:
                delete(thread_id)
            except Exception:  # pragma: no cover - best effort cleanup
                logger.debug("could not delete thread %s", thread_id)


def _message_text(message: AIMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in content)
    return str(content)


def _unique_sources(sources: list[dict]) -> list[dict]:
    seen, unique = set(), []
    for src in sources:
        key = (src.get("doc_id"), src.get("section"))
        if key not in seen:
            seen.add(key)
            unique.append(src)
    return unique
