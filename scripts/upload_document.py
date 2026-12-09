"""Upload a policy or FAQ document to a running Aura Assistant server.

Usage:
    ADMIN_TOKEN=... python scripts/upload_document.py path/to/returns.md [--url http://127.0.0.1:8000]

The server must have ADMIN_TOKEN configured; uploads without it are rejected.
"""

from __future__ import annotations

import argparse
import mimetypes
import os
import sys
from pathlib import Path

import httpx


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file", type=Path, help="Document to upload (.md, .txt, .pdf or .docx)")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="Base URL of the Aura API")
    parser.add_argument("--title", default="", help="Optional document title")
    parser.add_argument("--category", default="general", help="Document category, e.g. shipping")
    args = parser.parse_args()

    token = os.environ.get("ADMIN_TOKEN", "")
    if not token:
        print("Error: set the ADMIN_TOKEN environment variable.", file=sys.stderr)
        return 2
    if not args.file.exists():
        print(f"Error: '{args.file}' was not found. Check the path and try again.", file=sys.stderr)
        return 2

    print(f"Uploading {args.file.name} to {args.url} ...")
    content_type = mimetypes.guess_type(args.file.name)[0] or "application/octet-stream"
    with args.file.open("rb") as handle:
        response = httpx.post(
            f"{args.url.rstrip('/')}/admin/api/knowledge",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": (args.file.name, handle, content_type)},
            data={"title": args.title, "category": args.category},
            timeout=120,
        )

    if response.status_code == 200:
        print("Upload successful.")
        print("Server response:", response.json())
        return 0
    print(f"Upload failed with status code {response.status_code}.", file=sys.stderr)
    print("Error details:", response.text, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
