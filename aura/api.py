"""FastAPI application: chat, catalog, policies, hand-off, admin and static pages."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import tempfile
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from aura.agent.service import ChatService, SessionBusyError
from aura.catalog.providers import CatalogError, provider_for, serialize_products
from aura.catalog.service import CatalogService, SearchFilters
from aura.config import PROJECT_ROOT, Settings, get_settings
from aura.handoff import HandoffRequest, HandoffService
from aura.knowledge.documents import ALLOWED_DOC_SUFFIXES, extract_text, slugify
from aura.knowledge.store import KnowledgeBase
from aura.security import RateLimiter, SessionStore, client_ip

logger = logging.getLogger("aura.api")
STATIC_DIR = PROJECT_ROOT / "static"

SUGGESTED_QUESTIONS = [
    "Which products are available?",
    "Do you have accessories under $100?",
    "What is your return policy?",
    "How long does shipping take?",
    "Is the Midnight Onyx Crossbody available in another color?",
]

CSP = (
    "default-src 'self'; img-src 'self' data: https:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; connect-src 'self'; frame-ancestors 'self'; base-uri 'self'; form-action 'self'"
)


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------

class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    # Optional for backwards compatibility; a fresh random session is issued when omitted.
    session_id: Optional[str] = Field(None, max_length=64)


class ChatResponse(BaseModel):
    response: str  # kept for compatibility with the original API
    session_id: str
    intent: str
    mode: str
    products: list[dict]
    sources: list[dict]
    handoff_suggested: bool
    request_id: str


class SessionRequest(BaseModel):
    session_id: str = Field(..., min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


@dataclass
class AppState:
    settings: Settings
    catalog: CatalogService
    knowledge: KnowledgeBase
    chat: ChatService
    handoff: HandoffService
    chat_ip_limiter: RateLimiter
    chat_session_limiter: RateLimiter
    handoff_session_limiter: RateLimiter
    handoff_ip_limiter: RateLimiter
    admin_failure_limiter: RateLimiter


def build_state(settings: Settings, models_factory=None) -> AppState:
    catalog = CatalogService.from_path(settings.catalog_path)
    knowledge = KnowledgeBase(
        settings.knowledge_dir,
        backend=settings.retriever_backend,
        chroma_dir=settings.chroma_dir,
        top_k=settings.retrieval_top_k,
        min_score=settings.retrieval_min_score,
        chunk_size=settings.chunk_size,
        chunk_overlap=settings.chunk_overlap,
    )
    knowledge.rebuild()
    chat = ChatService(settings, catalog, knowledge, models_factory=models_factory)
    return AppState(
        settings=settings,
        catalog=catalog,
        knowledge=knowledge,
        chat=chat,
        handoff=HandoffService(settings),
        chat_ip_limiter=RateLimiter(settings.rate_limit_ip_per_minute, 60),
        chat_session_limiter=RateLimiter(settings.rate_limit_session_per_minute, 60),
        handoff_session_limiter=RateLimiter(settings.handoff_limit_per_hour, 3600),
        handoff_ip_limiter=RateLimiter(settings.handoff_limit_per_hour * 2, 3600),
        admin_failure_limiter=RateLimiter(10, 60),
    )


def create_app(settings: Settings | None = None, state: AppState | None = None, models_factory=None) -> FastAPI:
    settings = settings or (state.settings if state else get_settings())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if not hasattr(app.state, "aura"):
            app.state.aura = build_state(settings, models_factory)
        aura: AppState = app.state.aura
        logger.info(
            "Aura Assistant ready: %d products, %d policy chunks (%s), llm=%s, handoff=%s",
            len(aura.catalog), aura.knowledge.status()["chunks"], aura.knowledge.backend,
            "groq" if aura.chat.llm_available else "offline", settings.handoff_mode,
        )
        yield

    app = FastAPI(title="Aura Assistant API", version="3.0", lifespan=lifespan)
    if state is not None:
        app.state.aura = state

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Authorization"],
        max_age=600,
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > settings.max_upload_bytes + 10_000:
            return JSONResponse({"detail": "Request body too large."}, status_code=413)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        # Swagger UI (/docs, /redoc) loads its assets from a CDN, so it is left out of the strict policy.
        if response.headers.get("content-type", "").startswith("text/html") and \
                request.url.path not in ("/docs", "/redoc", "/docs/oauth2-redirect"):
            response.headers.setdefault("Content-Security-Policy", CSP)
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        messages = []
        for err in exc.errors()[:5]:
            field = ".".join(str(p) for p in err.get("loc", [])[1:]) or "request"
            msg = str(err.get("msg", "invalid value")).removeprefix("Value error, ")
            messages.append(f"{field}: {msg}")
        return JSONResponse({"detail": "; ".join(messages) or "Invalid request."}, status_code=422)

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception):
        error_id = uuid.uuid4().hex[:12]
        logger.exception("unhandled_error id=%s path=%s", error_id, request.url.path)
        return JSONResponse(
            {"detail": "Something went wrong on our side. Please try again.", "error_id": error_id},
            status_code=500,
        )

    def get_state(request: Request) -> AppState:
        return request.app.state.aura

    def ip_of(request: Request) -> str:
        return client_ip(request, settings.trust_proxy_headers)

    def enforce(limiter: RateLimiter, key: str, message: str) -> None:
        allowed, retry_after = limiter.hit(key)
        if not allowed:
            raise HTTPException(429, detail=message, headers={"Retry-After": str(retry_after)})

    def require_admin(request: Request, aura: AppState = Depends(get_state)) -> None:
        if not settings.admin_enabled:
            raise HTTPException(403, detail="Admin is disabled. Set ADMIN_TOKEN (16+ characters) to enable it.")
        ip = ip_of(request)
        header = request.headers.get("authorization", "")
        token = header.removeprefix("Bearer ").strip() if header.startswith("Bearer ") else ""
        if not token or not secrets.compare_digest(token.encode(), settings.admin_token.encode()):
            enforce(aura.admin_failure_limiter, ip, "Too many failed sign-in attempts. Try again shortly.")
            raise HTTPException(401, detail="Invalid or missing admin token.", headers={"WWW-Authenticate": "Bearer"})

    # ------------------------------------------------------------------
    # Pages and static assets
    # ------------------------------------------------------------------
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    async def chat_page():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/demo", include_in_schema=False)
    async def demo_store_page():
        return FileResponse(STATIC_DIR / "demo-store" / "index.html")

    @app.get("/admin", include_in_schema=False)
    async def admin_page():
        return FileResponse(STATIC_DIR / "admin" / "index.html")

    @app.get("/upload-page", include_in_schema=False)
    async def legacy_upload_page():
        return FileResponse(STATIC_DIR / "admin" / "index.html")

    @app.get("/health")
    async def health(aura: AppState = Depends(get_state)):
        return {
            "status": "Running",
            "products": len(aura.catalog),
            "policy_chunks": aura.knowledge.status()["chunks"],
            "retriever": aura.knowledge.backend,
            "llm": "groq" if aura.chat.llm_available else "offline",
        }

    # ------------------------------------------------------------------
    # Public, read-only API
    # ------------------------------------------------------------------
    @app.get("/api/config")
    async def public_config(aura: AppState = Depends(get_state)):
        """Non-secret settings for the widget. Never includes keys or credentials."""
        return {
            "store_name": settings.store_name,
            "assistant_name": settings.assistant_name,
            "demo_data": settings.demo_data,
            "handoff_enabled": aura.handoff.enabled,
            "handoff_mode": settings.handoff_mode,
            "max_input_chars": settings.max_input_chars,
            "suggested_questions": SUGGESTED_QUESTIONS,
        }

    @app.get("/api/products")
    async def list_products(
        q: str = Query("", max_length=100),
        category: Optional[str] = Query(None, max_length=60),
        max_price: Optional[Decimal] = Query(None, ge=0),
        min_price: Optional[Decimal] = Query(None, ge=0),
        color: Optional[str] = Query(None, max_length=30),
        in_stock: bool = False,
        limit: int = Query(50, ge=1, le=100),
        aura: AppState = Depends(get_state),
    ):
        if not q and not any([category, max_price, min_price, color, in_stock]):
            products = sorted(aura.catalog.products, key=lambda p: (p.category, p.name))[:limit]
        else:
            products = aura.catalog.search(SearchFilters(
                query=q, category=category, max_price=max_price, min_price=min_price,
                color=color, in_stock_only=in_stock, limit=min(limit, 20),
            ))
        return {
            "demo_data": settings.demo_data,
            "categories": aura.catalog.categories(),
            "products": [p.to_public_dict() for p in products],
        }

    @app.get("/api/products/{product_id}")
    async def get_product(product_id: str, aura: AppState = Depends(get_state)):
        product = aura.catalog.get(product_id[:64])
        if product is None:
            raise HTTPException(404, detail="Product not found.")
        return product.to_public_dict()

    @app.get("/api/policies")
    async def list_policies(aura: AppState = Depends(get_state)):
        return {
            "demo_data": settings.demo_data,
            "policies": [
                {"doc_id": d.doc_id, "title": d.title, "category": d.category, "source_url": d.source_url,
                 "last_updated": d.last_updated, "body": d.body}
                for d in aura.knowledge.documents
            ],
        }

    # ------------------------------------------------------------------
    # Chat
    # ------------------------------------------------------------------
    @app.post("/chat", response_model=ChatResponse)
    async def chat(body: ChatRequest, request: Request, aura: AppState = Depends(get_state)):
        session_id = body.session_id or ""
        if not SessionStore.valid_id(session_id):
            session_id = SessionStore.new_session_id()
        message = body.message.strip()
        if not message:
            raise HTTPException(422, detail="message: Please type a question.")
        if len(message) > settings.max_input_chars:
            raise HTTPException(422, detail=f"message: Please keep messages under {settings.max_input_chars} characters.")

        enforce(aura.chat_ip_limiter, ip_of(request), "You're sending messages too quickly. Please wait a moment.")
        enforce(aura.chat_session_limiter, session_id, "You're sending messages too quickly. Please wait a moment.")

        try:
            result = await asyncio.wait_for(
                run_in_threadpool(aura.chat.chat, session_id, message),
                timeout=settings.request_timeout_seconds,
            )
        except SessionBusyError:
            raise HTTPException(429, detail="Please wait for the previous reply before sending another message.",
                                headers={"Retry-After": "2"}) from None
        except asyncio.TimeoutError:
            logger.warning("chat_timeout session_hash=%s", hash(session_id) % 10_000)
            result = await run_in_threadpool(aura.chat.offline_answer, session_id, message, "request_timeout")

        return ChatResponse(
            response=result.answer, session_id=result.session_id, intent=result.intent, mode=result.mode,
            products=result.products, sources=result.sources, handoff_suggested=result.handoff_suggested,
            request_id=result.request_id,
        )

    @app.post("/chat/reset")
    async def reset_chat(body: SessionRequest, aura: AppState = Depends(get_state)):
        aura.chat.reset(body.session_id)
        return {"status": "ok", "session_id": SessionStore.new_session_id()}

    # ------------------------------------------------------------------
    # Human hand-off
    # ------------------------------------------------------------------
    @app.post("/handoff/preview")
    async def handoff_preview(body: SessionRequest, aura: AppState = Depends(get_state)):
        """Shows the customer exactly which conversation lines would be shared. Sends nothing."""
        return {"enabled": aura.handoff.enabled, "mode": settings.handoff_mode,
                "transcript": aura.chat.handoff_summary(body.session_id)}

    @app.post("/handoff")
    async def handoff(body: HandoffRequest, request: Request, aura: AppState = Depends(get_state)):
        if not aura.handoff.enabled:
            raise HTTPException(503, detail="Human support requests are not available right now.")
        if body.website:  # honeypot filled in: silently accept without sending anything
            logger.info("handoff_honeypot_triggered")
            return {"status": "received", "ticket_id": "AURA-" + secrets.token_hex(3).upper(),
                    "delivered": False, "mode": settings.handoff_mode}
        enforce(aura.handoff_ip_limiter, ip_of(request), "Too many support requests. Please try again later.")
        enforce(aura.handoff_session_limiter, body.session_id, "Too many support requests. Please try again later.")
        transcript = aura.chat.handoff_summary(body.session_id) if body.include_transcript else []
        try:
            outcome = await run_in_threadpool(aura.handoff.submit, body, transcript)
        except Exception as exc:
            logger.warning("handoff_failed error=%s", type(exc).__name__)
            raise HTTPException(502, detail="We couldn't send your request right now. Please try again later.") from None
        payload = {"status": "received", "ticket_id": outcome.ticket_id, "delivered": outcome.delivered,
                   "mode": outcome.mode}
        if outcome.preview is not None:
            payload["preview"] = outcome.preview
        return payload

    # ------------------------------------------------------------------
    # Admin (Bearer token). No public write access to catalog or knowledge.
    # ------------------------------------------------------------------
    async def read_upload(file: UploadFile, allowed: tuple[str, ...]) -> tuple[str, bytes]:
        filename = Path(file.filename or "").name
        if Path(filename).suffix.lower() not in allowed:
            raise HTTPException(400, detail=f"Unsupported file type. Allowed: {', '.join(allowed)}")
        data = await file.read(settings.max_upload_bytes + 1)
        if len(data) > settings.max_upload_bytes:
            raise HTTPException(413, detail="File is too large.")
        return filename, data

    @app.get("/admin/api/status", dependencies=[Depends(require_admin)])
    async def admin_status(aura: AppState = Depends(get_state)):
        return {
            "catalog": {"products": len(aura.catalog), "categories": aura.catalog.categories(),
                        "source": str(settings.catalog_path.relative_to(PROJECT_ROOT))
                        if settings.catalog_path.is_relative_to(PROJECT_ROOT) else settings.catalog_path.name},
            "knowledge": aura.knowledge.status(),
            "llm": "groq" if aura.chat.llm_available else "offline",
            "tokens_used_today": aura.chat.budget.used,
            "daily_token_budget": settings.daily_token_budget,
            "active_sessions": len(aura.chat.sessions),
            "handoff_mode": settings.handoff_mode,
        }

    @app.post("/admin/api/catalog", dependencies=[Depends(require_admin)])
    async def admin_upload_catalog(
        file: UploadFile = File(...), dry_run: bool = Form(True), aura: AppState = Depends(get_state)
    ):
        filename, data = await read_upload(file, (".csv", ".json"))
        try:
            report = provider_for(content=data.decode("utf-8-sig"), filename=filename).load()
        except (CatalogError, UnicodeDecodeError) as exc:
            raise HTTPException(400, detail=str(exc) if isinstance(exc, CatalogError) else "File must be UTF-8 text.") from None
        summary = report.summary() | {"dry_run": dry_run, "published": False}
        if report.ok and not dry_run:
            # Save the normalized catalog in the configured format so a restart loads the same data.
            fmt = "json" if settings.catalog_path.suffix.lower() == ".json" else "csv"
            _atomic_write(settings.catalog_path, serialize_products(report.products, fmt).encode("utf-8"))
            aura.catalog.replace(report.products)
            summary["published"] = True
        return summary

    @app.post("/admin/api/knowledge", dependencies=[Depends(require_admin)])
    async def admin_upload_document(
        file: UploadFile = File(...),
        title: str = Form("", max_length=120),
        category: str = Form("general", max_length=40),
        source_url: str = Form("", max_length=300),
        aura: AppState = Depends(get_state),
    ):
        filename, data = await read_upload(file, ALLOWED_DOC_SUFFIXES)
        try:
            text = extract_text(filename, data)
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc)) from None
        if len(text.strip()) < 20:
            raise HTTPException(400, detail="The document has no readable text.")
        doc_id = slugify(Path(filename).stem)
        if source_url and not (source_url.startswith("/") or source_url.startswith("https://")):
            raise HTTPException(400, detail="source_url must start with '/' or 'https://'.")
        if not text.lstrip().startswith("---"):
            front = [f"doc_id: {doc_id}", f"title: {title or Path(filename).stem.replace('-', ' ').title()}",
                     f"category: {slugify(category)}"]
            if source_url:
                front.append(f"source_url: {source_url}")
            text = "---\n" + "\n".join(front) + "\n---\n" + text
        target = settings.knowledge_dir / f"{doc_id}.md"
        _atomic_write(target, text.encode("utf-8"))
        status = await run_in_threadpool(aura.knowledge.rebuild)
        return {"status": "indexed", "doc_id": doc_id, "knowledge": status}

    @app.post("/admin/api/knowledge/{doc_id}/delete", dependencies=[Depends(require_admin)])
    async def admin_delete_document(doc_id: str, aura: AppState = Depends(get_state)):
        safe_id = slugify(doc_id)
        target = settings.knowledge_dir / f"{safe_id}.md"
        if not target.exists():
            raise HTTPException(404, detail="Document not found.")
        target.unlink()
        status = await run_in_threadpool(aura.knowledge.rebuild)
        return {"status": "deleted", "doc_id": safe_id, "knowledge": status}

    @app.post("/admin/api/reindex", dependencies=[Depends(require_admin)])
    async def admin_reindex(aura: AppState = Depends(get_state)):
        status = await run_in_threadpool(aura.knowledge.rebuild)
        return {"status": "rebuilt", "knowledge": status}

    @app.post("/upload", dependencies=[Depends(require_admin)], include_in_schema=False)
    async def legacy_upload(file: UploadFile = File(...), aura: AppState = Depends(get_state)):
        """Original upload route, now admin-only. Adds a policy document to the knowledge base."""
        return await admin_upload_document(file=file, title="", category="general", source_url="", aura=aura)

    return app


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".upload-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
