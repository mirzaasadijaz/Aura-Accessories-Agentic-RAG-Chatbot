"""Validate the product catalog and rebuild the policy knowledge index from the command line.

Usage:
    python scripts/ingest.py                 # validate catalog + rebuild index
    python scripts/ingest.py --catalog-only  # only validate the catalog
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from aura.catalog.providers import provider_for  # noqa: E402
from aura.config import get_settings  # noqa: E402
from aura.knowledge.store import KnowledgeBase  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--catalog-only", action="store_true")
    args = parser.parse_args()
    settings = get_settings()

    report = provider_for(path=settings.catalog_path).load()
    print("Catalog:", json.dumps(report.summary(), indent=2))
    if not report.ok:
        return 1
    if args.catalog_only:
        return 0

    kb = KnowledgeBase(
        settings.knowledge_dir, backend=settings.retriever_backend, chroma_dir=settings.chroma_dir,
        top_k=settings.retrieval_top_k, min_score=settings.retrieval_min_score,
        chunk_size=settings.chunk_size, chunk_overlap=settings.chunk_overlap,
    )
    print("Knowledge index:", json.dumps(kb.rebuild(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
