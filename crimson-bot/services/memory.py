"""
services/memory.py
==================
User profiling, session store, permanent personal vault, and global knowledge base.
Now backed by SQLite (services/storage.py) for persistence and concurrency.
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from typing import Any

from core.config import (
    BASE_DIR, VAULTS_DIR, TZ, cfg, load_json, save_json, log
)
from services.storage import (
    session_get, session_save, session_delete, session_evict_expired,
    session_get_all_active,
    profile_get, profile_update, profile_increment_interaction,
    profile_add_fact, profile_add_interest, profile_set_name,
    profile_set_relationship, profile_set_ignore_status, profile_get_ignore_status,
    profile_get_context_string, profile_get_all_known_names,
    get_vault_context as storage_get_vault_context,
    learn_task_background,
)

# Keep ProfileManager for backward compatibility but delegate to storage
class ProfileManager:
    """Wrapper delegating to SQLite storage."""

    def get_profile(self, user_id: str) -> dict:
        return profile_get(user_id)

    def touch(self, user_id: str, push_name: str | None = None) -> dict:
        return profile_increment_interaction(user_id, push_name)

    def update_profile(self, user_id: str, **kwargs):
        profile_update(user_id, **kwargs)

    def add_fact(self, user_id: str, fact: str):
        profile_add_fact(user_id, fact)

    def add_interest(self, user_id: str, interest: str):
        profile_add_interest(user_id, interest)

    def set_name(self, user_id: str, name: str):
        profile_set_name(user_id, name)

    def set_relationship(self, user_id: str, relationship: str):
        profile_set_relationship(user_id, relationship)

    def set_ignore_status(self, user_id: str, ignore: bool):
        profile_set_ignore_status(user_id, ignore)

    def get_ignore_status(self, user_id: str) -> bool:
        return profile_get_ignore_status(user_id)

    def get_context_string(self, user_id: str) -> str:
        return profile_get_context_string(user_id)

    def set_preference(self, user_id: str, key: str, value):
        p = profile_get(user_id)
        prefs = p.get("preferences") or {}
        prefs[str(key)] = value
        profile_update(user_id, preferences=prefs)

    def get_preferences(self, user_id: str) -> dict:
        p = profile_get(user_id)
        return p.get("preferences", {}) or {}

    def merge_preferences(self, user_id: str, updates: dict) -> dict:
        p = profile_get(user_id)
        prefs = p.get("preferences") or {}
        for k, v in (updates or {}).items():
            prefs[str(k)] = v
        profile_update(user_id, preferences=prefs)
        return prefs

    def get_all_known_names(self) -> dict[str, str]:
        return profile_get_all_known_names()

    # Backward compat - no-op since storage is auto-persisted
    def load(self):
        pass

    def save(self):
        pass

profile_mgr = ProfileManager()

def _sanitize_session_content(role: str, content: str) -> str:
    """Drop raw tool payloads and placeholder links before storing them in session memory."""
    text = str(content or "").strip()
    if role != "assistant" or not text:
        return text
    lower = text.lower()
    if re.match(r'^\s*\{.*?"name"\s*:\s*".*?".*?"parameters"\s*:\s*\{', text, re.DOTALL):
        return "I'm not meant to send raw tool data. Tell me the exact track/version and I'll sort it cleanly."
    if "example.com" in lower or "audio-download-link" in lower or "video-download-link" in lower:
        return "I sent the wrong thing there. Tell me the exact track/version and I'll do it properly."
    if "download_video function" in lower or "download_audio function" in lower:
        return "I'm not supposed to expose the tool call. Tell me the exact track/version and I'll sort it cleanly."
    return text

class Session:
    __slots__ = ("sender", "turns", "last_active", "_skip_next_user_add")
    def __init__(self, sender: str) -> None:
        self.sender = sender
        data = session_get(sender)
        self.turns: list[dict[str, Any]] = data["turns"]
        self.last_active: float = data["last_active"]
        self._skip_next_user_add = False

    def add(self, role: str, content: str, *, message_id: str | None = None,
            ts: float | None = None) -> None:
        """Append a turn. `message_id` and `ts` are optional and used by the
        inbound-edit path to locate this turn later."""
        if role == "user" and self._skip_next_user_add:
            # The inbound-edit path already patched the previous user turn;
            # don't double-add the same content.
            self._skip_next_user_add = False
            return
        content = _sanitize_session_content(role, content)
        turn: dict[str, Any] = {"role": role, "content": content}
        if message_id:
            turn["id"] = message_id
        if ts is not None:
            turn["ts"] = ts
        self.turns.append(turn)
        self.last_active = time.time()
        max_msgs = cfg("session_max_turns") * 2
        if len(self.turns) > max_msgs:
            self.turns = self.turns[-max_msgs:]
        self._persist()

    def update_last_user(self, new_content: str) -> bool:
        """Replace the most recent user turn's content in place. Returns True
        if a turn was updated, False if there was no user turn to update.
        Sets a flag so the next `add("user", ...)` is a no-op."""
        for t in reversed(self.turns):
            if t.get("role") == "user":
                t["content"] = new_content
                t["ts"] = time.time()
                self._skip_next_user_add = True
                self._persist()
                return True
        return False

    def replace_turn(self, idx: int, new_role: str | None = None,
                     new_content: str | None = None) -> bool:
        if idx < 0 or idx >= len(self.turns):
            return False
        if new_role is not None:
            self.turns[idx]["role"] = new_role
        if new_content is not None:
            self.turns[idx]["content"] = new_content
        self._persist()
        return True

    def is_expired(self) -> bool:
        return (time.time() - self.last_active) > cfg("session_ttl")

    def messages(self) -> list[dict[str, Any]]:
        return list(self.turns)

    def _persist(self) -> None:
        session_save(self.sender, self.turns, self.last_active)

import threading

class SessionStore:
    _EVICT_EVERY_SECONDS = 300

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_evict = 0.0

    def load(self) -> None:
        # No-op: sessions are loaded on-demand from SQLite
        pass

    def save(self) -> None:
        # No-op: sessions are auto-persisted
        pass

    def get(self, sender: str) -> Session:
        # Eviction used to run a DELETE query on every get() (several per message).
        now = time.time()
        if now - self._last_evict >= self._EVICT_EVERY_SECONDS:
            with self._lock:
                if now - self._last_evict >= self._EVICT_EVERY_SECONDS:
                    self._last_evict = now
                    self._evict_expired_locked()
        session = Session(sender)
        if session.turns and session.is_expired():
            # Expired but not yet swept: start fresh, as eviction would have.
            session.turns = []
        return session

    def _evict_expired(self) -> None:
        with self._lock:
            self._evict_expired_locked()

    def _evict_expired_locked(self) -> None:
        deleted = session_evict_expired(cfg("session_ttl"))
        if deleted:
            log.info("[SessionStore] Evicted %d expired sessions", deleted)

    def clear(self, sender: str) -> None:
        session_delete(sender)

    @property
    def active_count(self) -> int:
        with self._lock:
            self._evict_expired_locked()
            sessions = session_get_all_active(cfg("session_ttl"))
            return len(sessions)

sessions = SessionStore()

def get_vault_context(user_phone: str, include_personal: bool = True) -> str:
    """Retrieve permanent personal and global vault context for system prompt."""
    return storage_get_vault_context(user_phone, include_personal=include_personal)


_LEARN_PROMPT = (
    "You maintain long-term memory about a person you chat with on WhatsApp.\n"
    "From their latest message (and your reply, for context), extract ONLY durable, "
    "self-stated information about THEM: facts (job, city, family, plans, important dates), "
    "interests (things they like/do), and preferences (how they like to be talked to, tastes).\n"
    "Ignore jokes, hypotheticals, questions, and anything about other people.\n"
    "Return JSON only, no prose:\n"
    '{"facts": ["..."], "interests": ["..."], "preferences": {"key": "value"}}\n'
    "Use empty lists/objects when there is nothing worth remembering (that is the usual case).\n\n"
)


def _message_worth_learning(text: str) -> bool:
    """Cheap gate so we don't spend an LLM call on 'lol' or 'ok'."""
    words = (text or "").split()
    if len(words) < 4:
        return False
    lower = text.lower()
    return any(k in lower for k in (
        "i ", "i'm", "im ", "my ", "me ", "i've", "ive ", "i like", "i love", "i hate",
        "call me", "i work", "i live", "i study", "prefer", "favorite", "favourite",
    ))


def _parse_json_object(content: str) -> dict:
    content = (content or "").strip()
    try:
        if content.startswith("{"):
            return json.loads(content)
        m = re.search(r"\{.*\}", content, re.DOTALL)
        return json.loads(m.group(0)) if m else {}
    except Exception:
        return {}


def extract_preferences_background(user_phone: str, text_sample: str, nvidia_scout_fn=None,
                                   assistant_reply: str = ""):
    """Learn durable facts, interests and preferences from one exchange.

    `nvidia_scout_fn` may return either a dict like {"reply": str} (scout_quick_call)
    or a raw OpenAI-style response object; both are handled.
    """
    try:
        if not nvidia_scout_fn or not user_phone or not _message_worth_learning(text_sample):
            return
        prompt = _LEARN_PROMPT + f"Their message:\n{text_sample[:2000]}\n"
        if assistant_reply:
            prompt += f"\nYour reply:\n{assistant_reply[:600]}\n"
        res = nvidia_scout_fn([{"role": "user", "content": prompt}], max_tokens=256, timeout=20.0)
        if isinstance(res, dict):
            content = res.get("reply") or ""
        elif res is not None and getattr(res, "choices", None):
            content = getattr(res.choices[0].message, "content", "") or ""
        else:
            content = ""
        data = _parse_json_object(content)
        if not isinstance(data, dict) or not data:
            return

        learned = 0
        for fact in (data.get("facts") or [])[:5]:
            if isinstance(fact, str) and 3 < len(fact.strip()) < 200:
                profile_mgr.add_fact(user_phone, fact.strip())
                learned += 1
        for interest in (data.get("interests") or [])[:5]:
            if isinstance(interest, str) and 1 < len(interest.strip()) < 60:
                profile_mgr.add_interest(user_phone, interest.strip())
                learned += 1
        prefs = data.get("preferences") or {}
        if isinstance(prefs, dict):
            prefs = {str(k)[:40]: v for k, v in list(prefs.items())[:5]
                     if isinstance(v, (str, int, float, bool)) and str(v).strip()}
            if prefs:
                profile_mgr.merge_preferences(user_phone, prefs)
                learned += len(prefs)
        if learned:
            log.info("[Learn] stored %d memory items for %s", learned, user_phone)
    except Exception as e:
        log.debug("[Learn] extraction failed: %s", e)

