"""TSaR — The Rust Room, Phase 1 daemon.

Read-only ingestion of today's harness (relay folders, `claude agents --json`, per-session
boards, the Decision Desk, transcripts) served as one HTTP/SSE API on 127.0.0.1:8787.
The only writes are the owner's broadcast and a Desk answer, both as relay files (room.writes).

Phase 1 is scaffold: in-memory store, rebuilt by rescanning on start. No database.
"""
from . import userdirs as _userdirs

_userdirs.bind_environment()      # the product's %LOCALAPPDATA% layout, on a platform that has no such variable
