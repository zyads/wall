#!/usr/bin/env python3
"""Moderate one wall event from repository_dispatch.

Two event types (WALL_EVENT):
  wall-post   append a moderated post to a board
  wall-admin  owner action relayed by the Worker (delete / edit by id)

Boards: 'wall' -> data.json (public, 140 chars)
        'room' -> room.json (the observatory, solvers only, 280 chars)

Text arrives via env vars only — never interpolated into shell or YAML.
Rejections exit 0 so the workflow stays green; the request is simply dropped.
The Worker is the auth boundary: only it holds the dispatch token, and it
verifies the room proof / admin key before anything reaches this script.
"""
import hashlib
import json
import os
import re
import secrets
import sys
import time

MAX_POSTS = 500
NAME_MAX = 24
BOARDS = {"wall": "data.json", "room": "room.json"}
MSG_MAX = {"wall": 140, "room": 280}

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")
URL = re.compile(r"https?://\S+|www\.\S+", re.I)
CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
ID_RE = re.compile(r"^[0-9a-f]{4,16}$")
# short and obvious; this is a guestbook, not a forum
BLOCKLIST = re.compile(
    r"\b(nigg|fagg|kike|spic|chink|tranny|rape|hitler|nazi)\w*\b", re.I
)


def clean(s, limit):
    s = CTRL.sub("", str(s))
    s = EMAIL.sub("[redacted]", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit]


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        data = {"posts": []}
    posts = data.get("posts")
    if not isinstance(posts, list):
        posts = []
    return [p for p in posts if isinstance(p, dict)]


def save(path, posts):
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"posts": posts[-MAX_POSTS:]}, f, ensure_ascii=False, indent=1)
        f.write("\n")


def ensure_ids(posts):
    """Give any legacy post a stable, deterministic id."""
    seen = set()
    for p in posts:
        pid = p.get("id")
        if not (isinstance(pid, str) and ID_RE.match(pid)) or pid in seen:
            basis = "%s|%s|%s" % (p.get("ts"), p.get("name"), p.get("message"))
            pid = hashlib.sha1(basis.encode("utf-8")).hexdigest()[:8]
            while pid in seen:  # collision paranoia
                pid = secrets.token_hex(4)
            p["id"] = pid
        seen.add(pid)
    return seen


def new_id(taken):
    pid = secrets.token_hex(4)
    while pid in taken:
        pid = secrets.token_hex(4)
    return pid


def handle_post(board, path):
    name = clean(os.environ.get("WALL_NAME", ""), NAME_MAX) or "anonymous"
    message = clean(os.environ.get("WALL_MESSAGE", ""), MSG_MAX[board])

    if not message:
        print("reject: empty message")
        return
    if BLOCKLIST.search(message) or BLOCKLIST.search(name):
        print("reject: blocklist")
        return
    if URL.search(message) or URL.search(name):
        print("reject: no links on the wall")
        return

    posts = load(path)
    taken = ensure_ids(posts)
    for p in posts[-5:]:
        if p.get("message") == message and p.get("name") == name:
            print("reject: duplicate")
            return

    posts.append({
        "id": new_id(taken),
        "name": name,
        "message": message,
        "ts": int(time.time() * 1000),
    })
    save(path, posts)
    print("accepted [%s]: %r: %r" % (board, name, message))


def handle_admin(board, path):
    action = os.environ.get("WALL_ACTION", "")
    pid = os.environ.get("WALL_ID", "").lower()
    if action not in ("delete", "edit") or not ID_RE.match(pid):
        print("reject: bad admin request")
        return

    posts = load(path)
    ensure_ids(posts)
    hit = next((p for p in posts if p.get("id") == pid), None)
    if hit is None:
        print("reject: no post with id %s on %s" % (pid, board))
        # still save if ensure_ids back-filled anything
        save(path, posts)
        return

    if action == "delete":
        posts = [p for p in posts if p.get("id") != pid]
        save(path, posts)
        print("deleted [%s] %s" % (board, pid))
        return

    message = clean(os.environ.get("WALL_MESSAGE", ""), MSG_MAX[board])
    name = clean(os.environ.get("WALL_NAME", ""), NAME_MAX)
    if not message and not name:
        print("reject: edit with nothing to change")
        return
    if message:
        hit["message"] = message
    if name:
        hit["name"] = name
    hit["edited"] = int(time.time() * 1000)
    save(path, posts)
    print("edited [%s] %s" % (board, pid))


def main():
    event = os.environ.get("WALL_EVENT", "wall-post")
    board = os.environ.get("WALL_BOARD", "wall")
    if board not in BOARDS:
        board = "wall"
    path = BOARDS[board]

    if event == "wall-admin":
        handle_admin(board, path)
    else:
        handle_post(board, path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
