# Deployment guide

Nothing in this repository has been deployed publicly. These are instructions to follow when you decide to host it. Check each platform's current pricing and limits first, since free tiers change.

## What the service needs

| Item | Requirement |
|---|---|
| Runtime | Docker image from the included `Dockerfile` (Python 3.12, non-root user, UID 1000) |
| Port | Reads `PORT` (default 8000) |
| Health check | `GET /health` returns 200 with catalog, index and LLM status |
| Memory | About 1 GB RAM is comfortable (ONNX embeddings plus the app) |
| Image size | About 1.8 GB |
| Workers | **One** Uvicorn worker. Rate limits, sessions and the token budget are in memory. |
| Storage | `/app/storage` holds `chat_memory.db` (conversation memory) and `chroma_db/` (vector index). Both can be rebuilt; losing them only resets conversations and triggers a re-index on start. |
| Data | `data/catalog/products.csv` and `data/knowledge/*.md` are baked into the image. Admin uploads write to these paths, so without a persistent disk they reset on redeploy. Commit catalog changes to the repo for durability. |

### Environment variables

| Variable | Required | Notes |
|---|---|---|
| `GROQ_API_KEY` | No | Without it the assistant runs in deterministic offline mode |
| `ALLOWED_ORIGINS` | If embedding on other domains | e.g. `https://www.yourstore.com` |
| `ADMIN_TOKEN` | To use `/admin` | Long random string. Leave empty to disable admin entirely. |
| `TRUST_PROXY_HEADERS` | Recommended `true` on Render and Hugging Face | Uses the real client IP for rate limits |
| `HANDOFF_MODE` | No | Keep `demo` for a portfolio deployment; `smtp` needs `SUPPORT_EMAIL` and `SMTP_*` |
| `DAILY_TOKEN_BUDGET` | No | Caps Groq usage per day |
| `DEMO_DATA` | No | `true` shows the "fictional data" notice in the widget |

## Local Docker

```bash
cp .env.example .env
docker compose up --build
# http://localhost:8000/health
```

Verified locally: the image built, the container reached `healthy`, and `/chat` answered.

## Render (Docker web service)

1. Create a **Web Service** from this GitHub repository and choose the **Docker** runtime.
2. Set the health check path to `/health`.
3. Add the environment variables above. Render provides `PORT` automatically.
4. Optional: attach a persistent disk mounted at `/app/storage` so conversation memory survives restarts (paid plans).

Expect free instances to sleep when idle, which makes the first request after a pause slow, and expect the filesystem to reset on each deploy unless a disk is attached.

## Hugging Face Spaces (Docker Space)

1. Create a Space with the **Docker** SDK and push this repository to it.
2. At the top of the Space's `README.md`, add metadata so Spaces routes to the app's port:

   ```yaml
   ---
   title: Aura Assistant
   sdk: docker
   app_port: 8000
   ---
   ```
3. Add `GROQ_API_KEY` and `ADMIN_TOKEN` as **Secrets** in the Space settings, and the other variables as Variables.
4. The container already runs as UID 1000, which Spaces expects.

Space storage is ephemeral unless you enable paid persistent storage (mounted at `/data`). To use it, set `CHROMA_DIR=/data/chroma_db` and `MEMORY_DB_PATH=/data/chat_memory.db`. A public Space is visible to anyone, so keep `HANDOFF_MODE=demo` and a strong `ADMIN_TOKEN`, or leave admin disabled.

## Before a real store uses it

- Replace the demo catalog and policies, and set `DEMO_DATA=false`.
- Run the LLM evaluation with your key: `python scripts/run_eval.py --mode llm`, and review the failures.
- Test SMTP hand-off against your mail provider.
- Restrict `ALLOWED_ORIGINS` to your real domains.
- Put shared state (rate limits, sessions) in Redis before running more than one worker or replica.
- Decide on log retention. Conversation text is off by default (`LOG_CONVERSATIONS=false`).
