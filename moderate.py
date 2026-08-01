#!/usr/bin/env python3
"""Moderate one wall post from repository_dispatch, append to data.json.

Text arrives via env vars only — never interpolated into shell or YAML.
Rejections exit 0 so the workflow stays green; the post is simply dropped.
"""
import json
import os
import re
import sys
import time

MAX_POSTS = 500
NAME_MAX = 24
MSG_MAX = 140

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")
URL = re.compile(r"https?://\S+|www\.\S+", re.I)
CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
# short and obvious; the wall is 140 chars, not a forum
BLOCKLIST = re.compile(
    r"\b(nigg|fagg|kike|spic|chink|tranny|rape|hitler|nazi)\w*\b", re.I
)


def clean(s, limit):
    s = CTRL.sub("", str(s))
    s = EMAIL.sub("[redacted]", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit]


def main():
    name = clean(os.environ.get("WALL_NAME", ""), NAME_MAX) or "anonymous"
    message = clean(os.environ.get("WALL_MESSAGE", ""), MSG_MAX)

    if not message:
        print("reject: empty message")
        return 0
    if BLOCKLIST.search(message) or BLOCKLIST.search(name):
        print("reject: blocklist")
        return 0
    if URL.search(message) or URL.search(name):
        print("reject: no links on the wall")
        return 0

    try:
        with open("data.json", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        data = {"posts": []}
    posts = data.get("posts")
    if not isinstance(posts, list):
        posts = []

    for p in posts[-5:]:
        if isinstance(p, dict) and p.get("message") == message and p.get("name") == name:
            print("reject: duplicate")
            return 0

    posts.append({"name": name, "message": message, "ts": int(time.time() * 1000)})
    data = {"posts": posts[-MAX_POSTS:]}

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"accepted: {name!r}: {message!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
