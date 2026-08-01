#!/usr/bin/env python3
"""Moderator for wall posts arriving via repository_dispatch.

Reads MSG / HANDLE from env (never interpolated into shell), applies hard
rules, appends to data.json. Exits 0 without writing when a post is
rejected — the workflow then simply has nothing to commit.
"""
import html
import json
import os
import re
import sys
from datetime import datetime, timezone

MAX_MSG = 140
MAX_HANDLE = 24
MAX_POSTS = 200

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
URL = re.compile(r"https?://\S+|www\.\S+", re.I)
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean(text, limit):
    text = CONTROL.sub("", text or "")
    text = EMAIL.sub("[redacted]", text)
    text = URL.sub("[link removed]", text)
    text = re.sub(r"\s+", " ", text).strip()
    return html.escape(text[:limit], quote=True)


def main():
    msg = clean(os.environ.get("MSG", ""), MAX_MSG)
    handle = clean(os.environ.get("HANDLE", ""), MAX_HANDLE) or "anonymous"
    if not msg:
        print("rejected: empty message after sanitization")
        return
    try:
        with open("data.json", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {"posts": []}
    data["posts"].append({
        "name": handle,
        "message": msg,
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    })
    data["posts"] = data["posts"][-MAX_POSTS:]
    with open("data.json", "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1, ensure_ascii=True)
        fh.write("\n")
    print(f"accepted post from {handle!r} ({len(msg)} chars)")


if __name__ == "__main__":
    sys.exit(main())
