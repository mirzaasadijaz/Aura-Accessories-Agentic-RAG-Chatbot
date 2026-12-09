# Aura Assistant — AI Shopping & Support Assistant

![Python](https://img.shields.io/badge/Python-3.12-blue?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-agent-1C3C3C)
![Tests](https://img.shields.io/badge/tests-88%20passing-2e7d32)

Aura Assistant is a shopping and customer-support chatbot that a small online store can put on its own website. It answers from the store's **own** data: prices and stock come from a structured product catalog, policy answers come from the store's documents with sources, and anything it can't answer goes to a person through a consent-based hand-off.

> **Demo data:** "Aura Accessories" is a fictional store. Every product, price, stock level and policy in this repository is sample data made up for the demo.

## Contents

- [Business problem](#business-problem)
- [The solution](#the-solution)
- [Demo preview](#demo-preview)
- [Implemented features](#implemented-features)
- [System architecture](#system-architecture)
- [Agent routing workflow](#agent-routing-workflow)
- [Structured product lookup](#structured-product-lookup)
- [Policy retrieval](#policy-retrieval)
- [Widget integration](#widget-integration)
- [Evaluation results](#evaluation-results)
- [Installation and configuration](#installation-and-configuration)
- [API documentation](#api-documentation)
- [Testing](#testing)
- [Docker deployment](#docker-deployment)
- [Limitations](#limitations)
- [Roadmap](#roadmap)
- [Author and contact](#author-and-contact)

## Business problem

Small e-commerce stores answer the same questions all day: *Is this in stock? Does it come in black? How long is shipping? Can I return it?* Generic AI chatbots answer quickly, but they guess. A chatbot that invents a price, a discount or a return window creates refunds, complaints and lost trust.

## The solution

Aura Assistant separates **facts** from **language**:

| Question type | Where the answer comes from |
|---|---|
| Prices, variants, stock | Structured catalog records (CSV or JSON), looked up by tools. Product cards are built from the records themselves, never from model text. |
| Shipping, returns, refunds, sizing, care, FAQs | The store's own policy documents, retrieved with source links. |
| Order problems, requests for a person, unknown answers | An explicit hand-off form. The customer chooses what to share, and nothing is sent until they confirm. |
| Anything else | A polite out-of-scope reply. |

An LLM (Groq) handles the conversation when an API key is configured. Every LLM answer is checked against the catalog and policy text, and if it mentions a price or discount that isn't in the data it is replaced by a grounded, deterministic answer. Without an API key, the whole assistant runs in that deterministic mode, so the demo works with no paid services.

## Demo preview

Screenshots were captured from this repository running locally (offline mode, no API key).

| Product lookup with verified variants | Widget on the demo store |
|---|---|
| ![Product lookup](docs/screenshots/home-product-lookup.jpg) | ![Demo store widget](docs/screenshots/demo-store-widget.jpg) |

| Policy answer with sources | Unknown product: no guessing |
|---|---|
| ![Policy with sources](docs/screenshots/policy-with-sources.jpg) | ![Unknown product](docs/screenshots/unknown-product.jpg) |

| Consent-based hand-off | Demo-mode hand-off result |
|---|---|
| ![Hand-off form](docs/screenshots/handoff-consent-form.jpg) | ![Hand-off result](docs/screenshots/handoff-demo-result.jpg) |

| Mobile | Admin console |
|---|---|
| ![Mobile](docs/screenshots/mobile.jpg) | ![Admin](docs/screenshots/admin.jpg) |

There is no public live demo yet. Run it locally in about two minutes with the steps below.

## Implemented features

Everything in this list is implemented and covered by automated tests or a recorded browser check. Items that are not built yet are in the [Roadmap](#roadmap).

- **Structured catalog** with product ID, SKU, name, category, description, price, currency, stock per variant, color, size, product URL, image URL and tags. CSV and JSON import, validation with row-level errors, and normalization.
- **Product search and filters**: keywords with synonyms (purse → handbags), category, price range, color and in-stock.
- **Policy RAG** over Markdown documents with front-matter metadata, section-based chunking, content-hash IDs (re-ingesting never duplicates), result deduplication, configurable `top_k` and score threshold. ChromaDB with local ONNX embeddings, with a dependency-free BM25 fallback.
- **Agent** (LangGraph) with five tools, bounded steps, history trimming, tool error containment, Groq model fallbacks, a daily token budget, and a deterministic responder for outages.
- **Grounding check** that rejects LLM answers containing prices or discounts not found in catalog records or policy text.
- **Prompt-injection screening** of customer input, plus prompt rules that treat tool output and customer text as data.
- **Chat UI and embeddable widget**: welcome message, suggested questions, product cards, source links, typing indicator, retry and error states, new conversation, hand-off form, keyboard support, mobile layout and Shadow DOM style isolation. Assistant text is rendered with DOM APIs only, never `innerHTML`.
- **Human hand-off**: explicit request or suggestion, consent checkbox, optional conversation summary the customer reviews first, honeypot field and rate limits. Demo mode sends no email; SMTP mode uses environment credentials only.
- **Admin console** (`/admin`, Bearer token): validate or publish catalogs, upload or remove policy documents (MD, TXT, PDF, DOCX), and rebuild the index.
- **Security and cost controls**: per-session and per-IP rate limits, input length limits, request timeout, session expiry, one request at a time per session, restricted CORS, CSP and security headers, generic error messages, environment-only secrets, and token usage logging without message content by default.
- **Demo store** at `/demo` with sample products, categories and policies rendered from the same API the assistant uses.

## System architecture

```
Browser / store website
  └─ aura-widget.js (Shadow DOM, no secrets)
        │  POST /chat  {message, session_id}
        ▼
FastAPI (aura/api.py) ── rate limits · input validation · CORS · timeout · security headers
        │
        ▼
ChatService (aura/agent/service.py)
  ├─ sanitize + injection screen
  ├─ rule-based router (aura/agent/intents.py) ── fast paths: hand-off, order help, greeting, blocked
  ├─ LangGraph agent (Groq + fallbacks, max steps, trimmed history, SQLite memory per thread)
  │     tools: search_products · get_product_details · search_store_policies · list_categories · request_human_support
  ├─ grounding check on the final answer
  └─ deterministic responder (no key, outage, budget exceeded, or failed grounding check)
        │
        ├─ CatalogService  ◄── data/catalog/products.csv   (structured facts)
        └─ KnowledgeBase   ◄── data/knowledge/*.md         (ChromaDB or BM25)
```

| Path | Purpose |
|---|---|
| `main.py` | ASGI entry point (`uvicorn main:app`) |
| `aura/config.py` | All settings, read from environment variables |
| `aura/catalog/` | Product models, CSV/JSON providers and validation, search |
| `aura/knowledge/` | Document parsing, chunking, Chroma and BM25 retrieval |
| `aura/agent/` | Router, tools, prompt, guards, LLM graph, offline responder, chat service |
| `aura/handoff.py` | Hand-off validation, demo mode and SMTP delivery |
| `aura/security.py` | Rate limiter, token budget, session store |
| `static/` | Chat page, widget, demo store, admin console |
| `data/` | Demo catalog and policy documents |
| `scripts/` | Ingestion, document upload and evaluation CLIs |
| `eval/` | 30-question dataset and recorded results |
| `tests/` | Offline test suite |

## Agent routing workflow

1. The message is normalized, control characters are removed and the length is capped.
2. Known injection patterns ("ignore previous instructions", "reveal your system prompt") are answered with a fixed refusal.
3. A rule-based router labels the intent: `product_lookup`, `recommendation`, `policy`, `human_handoff`, `order_support`, `store_info`, `greeting`, `smalltalk` or `out_of_scope`. Hand-off, order help, greetings and blocked messages are answered without spending LLM tokens.
4. Other messages go to the LangGraph agent, which chooses tools. The run is capped at `AGENT_MAX_STEPS` tool rounds and only the most recent messages are sent to the model.
5. Tool results carry structured artifacts (product IDs, sources). The API builds product cards and source links from those artifacts.
6. The final answer is checked: any money amount must exist in the catalog, the policy text or the customer's own message. Unverified amounts or discounts trigger the deterministic answer instead.
7. If the provider fails, times out, loops or the daily token budget is spent, the deterministic responder answers and the conversation thread is reset so partial state can't corrupt later turns.

## Structured product lookup

The catalog is one row per variant, similar to a Shopify product export:

```csv
product_id,sku,name,category,description,price,currency,stock,color,size,product_url,image_url,tags
A101,A101-BLK,Midnight Onyx Crossbody,Handbags,Premium full-grain leather crossbody...,245.00,USD,8,Black,,/demo#product-A101,/static/demo-store/img/A101.svg,leather|crossbody
```

Validation rejects missing fields, invalid prices, negative or fractional stock, non-ISO currencies, unsafe URLs (anything other than `http(s)://` or a site path), duplicate SKUs and conflicting product-level fields across rows. JSON uses the same fields with a nested `variants` list.

`CatalogProvider` (in `aura/catalog/providers.py`) is the integration seam: a future WooCommerce or Shopify provider only has to return validated `Product` records. **No live store integration is implemented yet.**

## Policy retrieval

Policies are Markdown files in `data/knowledge/` with front matter:

```markdown
---
doc_id: shipping-policy
title: Shipping Policy
category: shipping
source_url: /demo#policy-shipping
last_updated: 2026-09-01
---
## Delivery times
- Standard Shipping: deliveries take 3-5 business days.
```

Each `##` section becomes a chunk with its title, section, category, source URL and date. The retriever returns up to `RETRIEVAL_TOP_K` deduplicated passages above `RETRIEVAL_MIN_SCORE`. When nothing relevant is found, the assistant says it doesn't have that information and offers the hand-off instead of guessing. General web search was removed so store prices and policies can only come from the store's own data.

## Widget integration

Add one script tag to any page:

```html
<script src="https://YOUR-AURA-API/static/widget/aura-widget.js"
        data-brand="Your Store"
        data-accent="#8b5e3c"
        data-welcome="Hi! How can I help you today?"
        defer></script>
```

If the website and the API are on different domains, add the website origin to `ALLOWED_ORIGINS`. This was tested in a headless browser from a separate origin (`http://localhost:8081` page talking to the API on `:8000`). Options, the JavaScript API, and WordPress, Laravel and plain HTML instructions are in **[docs/WIDGET.md](docs/WIDGET.md)**.

## Evaluation results

`eval/dataset.jsonl` has 30 questions: 10 product, 10 policy, 5 ambiguous and 5 unanswerable or out of scope. Each has a reference answer and automatic checks (expected route, required facts, forbidden content, product cards, filter compliance, policy source, hand-off). Run it with `python scripts/run_eval.py --mode offline` or `--mode llm`.

| Mode | Retrieval | Result | Report |
|---|---|---|---|
| Offline (deterministic, no LLM) | BM25 keyword | **30/30** | [eval/results/offline-keyword.md](eval/results/offline-keyword.md) |
| Offline (deterministic, no LLM) | ChromaDB embeddings | **30/30** | [eval/results/offline-chroma.md](eval/results/offline-chroma.md) |
| LLM (Groq) | — | **Not run yet** (no API key was available in the build environment) | — |

How to read these numbers honestly:

- The dataset was written by the same developer as the system, so the offline score is a **regression check** for the deterministic path, not an independent accuracy benchmark.
- The first offline run scored **29/30**. The miss was "What US size is an EU 38 shoe?", which the router sent to product search instead of the size guide. The router was fixed and the run repeated.
- The LLM mode has **not** been measured. Run `GROQ_API_KEY=... python scripts/run_eval.py --mode llm` to produce `eval/results/llm-keyword.md`.

## Installation and configuration

**Prerequisites:** Python 3.12+ (3.13 also tested). A [Groq API key](https://console.groq.com/keys) is optional.

```bash
git clone https://github.com/mirzaasadijaz/Aura-Accessories-Agentic-RAG-Chatbot.git
cd Aura-Accessories-Agentic-RAG-Chatbot
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env                                  # add GROQ_API_KEY to enable the LLM
uvicorn main:app --reload
```

The first start downloads Chroma's embedding model (about 80 MB) once. Set `RETRIEVER_BACKEND=keyword` to skip it.

| URL | Purpose |
|---|---|
| http://127.0.0.1:8000/ | Full-page chat |
| http://127.0.0.1:8000/demo | Demo store with the floating widget |
| http://127.0.0.1:8000/static/widget/example.html | Widget integration example |
| http://127.0.0.1:8000/admin | Admin console (needs `ADMIN_TOKEN`) |
| http://127.0.0.1:8000/docs | Interactive API documentation |

Key settings (full list in [.env.example](.env.example)):

| Variable | Default | Purpose |
|---|---|---|
| `GROQ_API_KEY` | empty | Enables the LLM. Empty means deterministic offline mode. |
| `LLM_MODEL` / `LLM_FALLBACK_MODELS` | `openai/gpt-oss-120b` / `openai/gpt-oss-20b` | Primary and fallback Groq models. Check Groq's model list, as models are retired over time. |
| `AGENT_MAX_STEPS` | 6 | Maximum tool rounds per message |
| `DAILY_TOKEN_BUDGET` | 300000 | Daily token ceiling; 0 disables it |
| `ALLOWED_ORIGINS` | empty | Other domains allowed to call the API from the widget |
| `ADMIN_TOKEN` | empty | Enables `/admin` (16+ characters) |
| `HANDOFF_MODE` | `demo` | `demo`, `smtp` or `disabled` |
| `SUPPORT_EMAIL`, `SMTP_*` | empty | Hand-off delivery in SMTP mode |
| `RATE_LIMIT_SESSION_PER_MINUTE` / `RATE_LIMIT_IP_PER_MINUTE` | 10 / 30 | Chat rate limits |
| `MAX_INPUT_CHARS` | 800 | Longest accepted message |
| `SESSION_TTL_MINUTES` | 60 | Idle time before a conversation expires |
| `LOG_CONVERSATIONS` | false | Message text is not logged unless this is true |

Catalog and policies can be updated in `/admin`, or on disk followed by `python scripts/ingest.py`.

## API documentation

Interactive docs are served at `/docs`.

| Method | Path | Description |
|---|---|---|
| POST | `/chat` | Send a message. Body `{"message": "...", "session_id": "optional"}` |
| POST | `/chat/reset` | Start a new conversation for a session |
| GET | `/api/products` | Read-only catalog search: `q`, `category`, `min_price`, `max_price`, `color`, `in_stock` |
| GET | `/api/products/{id}` | One product |
| GET | `/api/policies` | Policy documents (used by the demo store) |
| GET | `/api/config` | Public widget settings (no secrets) |
| POST | `/handoff/preview` | Conversation lines that *would* be shared. Sends nothing. |
| POST | `/handoff` | Submit a support request (consent required) |
| GET | `/health` | Health check |
| GET | `/admin/api/status` | Admin: index and usage status |
| POST | `/admin/api/catalog` | Admin: validate (`dry_run=true`) or publish a CSV/JSON catalog |
| POST | `/admin/api/knowledge` | Admin: add or replace a policy document |
| POST | `/admin/api/knowledge/{doc_id}/delete` | Admin: remove a document |
| POST | `/admin/api/reindex` | Admin: rebuild the index |

Example `/chat` response:

```json
{
  "response": "**Midnight Onyx Crossbody** (Handbags) is $245.00 — in stock. ...",
  "session_id": "testsession01",
  "intent": "product_lookup",
  "mode": "offline",
  "products": [{"id": "A101", "price_label": "$245.00", "availability": "in_stock", "colors": ["Black", "Tan", "Burgundy"], "...": "..."}],
  "sources": [],
  "handoff_suggested": false,
  "request_id": "df0698d635ec"
}
```

**Compatibility:** the original `{message, session_id}` request and the `response` field still work. Two deliberate changes: a missing `session_id` now gets a fresh random session (the old shared `default_user` mixed visitors' conversations), and `/upload` now requires the admin token.

## Testing

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

88 tests run fully offline with a scripted fake LLM: no Groq calls and no model downloads. They cover catalog parsing and validation, search and filters, exact prices and stock, policy retrieval and source metadata, unknown products, session isolation and expiry, tool failures, provider failures, bounded iterations, the grounding check, the token budget, rate limiting, CORS, hand-off (demo, SMTP, consent, honeypot, rate limit), admin authentication and uploads, and out-of-scope and injection handling.

Browser behavior (widget, demo store, hand-off, cross-origin embed, Escape key, mobile layout, admin) was checked with Playwright scripts during development. Those scripts are not part of the automated suite yet.

## Docker deployment

```bash
cp .env.example .env    # optional keys
docker compose up --build
```

The image runs as a non-root user, downloads the embedding model at build time, exposes a `HEALTHCHECK` on `/health`, and stores conversation memory and the vector index in the `aura-storage` volume. It was built and run locally: the container reported `healthy` and answered chat requests. The image is about 1.8 GB, mostly ChromaDB and ONNX Runtime.

Hosting instructions for Render and Hugging Face Spaces, required variables, storage and expected limitations are in **[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)**. Nothing has been deployed publicly.

## Limitations

- **Single process state.** Rate limits, sessions, the token budget and hand-off limits live in memory. Run one Uvicorn worker, or move them to Redis before scaling to several workers or replicas.
- **LLM quality not measured.** Only the deterministic mode has recorded eval results. Groq model names change, so check the configured models before deploying.
- **Rule-based router.** Intent rules are tuned for English and for this catalog's vocabulary. Unusual phrasing can be misrouted. In LLM mode the agent still chooses tools itself, but fast-path routes (hand-off, greetings, blocked) are rule-based.
- **Injection screening is pattern-based.** It stops common attacks, and the grounding check limits the damage of others, but it is not a complete defense.
- **No order data.** The assistant cannot look up, change or cancel orders; it routes those to the team.
- **Demo catalog is small** (17 products). Search is in-memory and suited to catalogs of up to a few thousand products.
- **`create_react_agent`** is deprecated in LangGraph 1.x in favor of `langchain.agents.create_agent`. It still works; migrating is a follow-up.
- **SMTP delivery** is tested with a mocked server only. Test it against your provider before going live.

## Roadmap

Not implemented yet:

- WooCommerce and Shopify catalog providers (the `CatalogProvider` seam is ready)
- Redis-backed rate limits and sessions for multi-worker deployments
- LLM-mode evaluation results and a larger, independently written test set
- Streaming responses
- Playwright tests in CI
- Order-status lookup through a store API

## Author and contact

Built by **Asad** ([@mirzaasadijaz](https://github.com/mirzaasadijaz) on GitHub). For questions or collaboration, open an issue on this repository.
