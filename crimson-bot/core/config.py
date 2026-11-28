"""
core/config.py
==============
Centralized configuration manager for Crimsonej AI Engine.
"""

from __future__ import annotations

import json
import fcntl
import logging
import os
import tempfile
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Any
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(BASE_DIR, ".env"))

# ── Keys ──────────────────────────────────────────────────────────────────────
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
HF_API_KEY = os.getenv("HF_API_KEY")
NVIDIA_API_KEY = os.getenv("NVIDIA_API_KEY")

# ── Paths ─────────────────────────────────────────────────────────────────────
DOCS_DIR = os.path.join(BASE_DIR, "docs")
VECTORS_FILE = os.path.join(BASE_DIR, "vectors.json")
CACHE_FILE = os.path.join(BASE_DIR, "cache.json")
CFG_FILE = os.path.join(BASE_DIR, "config.json")
SESSIONS_FILE = os.path.join(BASE_DIR, "sessions.json")
VAULTS_DIR = os.path.join(BASE_DIR, "vaults")
DOC_SESSIONS_FILE = os.path.join(BASE_DIR, "doc_sessions.json")

os.makedirs(DOCS_DIR, exist_ok=True)
os.makedirs(VAULTS_DIR, exist_ok=True)

# ── ~/.crimson runtime dir (events, tasks, telemetry) ────────────────────────
_REDC_HOME = os.path.expanduser("~/.crimson")
os.makedirs(_REDC_HOME, exist_ok=True)
EVENTS_FILE = os.path.join(_REDC_HOME, "events.jsonl")
TASKS_FILE  = os.path.join(_REDC_HOME, "tasks.json")

# ── Timezone & Logging ────────────────────────────────────────────────────────
TZ = ZoneInfo("Africa/Kampala")

class TZFormatter(logging.Formatter):
    """Custom formatter to ensure logs use Africa/Kampala time."""
    def converter(self, timestamp: float) -> time.struct_time:
        dt = datetime.fromtimestamp(timestamp, tz=TZ)
        return dt.timetuple()

_log_handler = logging.StreamHandler()
_log_handler.setFormatter(TZFormatter("%(asctime)s  %(levelname)-7s  %(message)s", datefmt="%H:%M:%S"))
logging.basicConfig(level=logging.INFO, handlers=[_log_handler])
log = logging.getLogger("crimsonej")

# Defaults – all overridable via config.json or environment variables
_DEFAULTS: dict[str, Any] = {
    "providers": {},
    "provider_base_urls": {
        "nvidia": "https://integrate.api.nvidia.com/v1",
        "groq": "https://api.groq.com/openai/v1",
        "openai": "https://api.openai.com/v1",
        "openrouter": "https://openrouter.ai/api/v1",
        "together": "https://api.together.xyz/v1",
        "deepseek": "https://api.deepseek.com",
        "xai": "https://api.x.ai/v1",
        "mistral": "https://api.mistral.ai/v1",
        "huggingface": "https://router.huggingface.co/v1",
    },
    "models": [
        {"id": "nvidia/nemotron-3.5-super-vl-120b-a12b", "provider": "nvidia", "tier": "primary"},
        {"id": "nvidia/nemotron-3-ultra-550b-a55b", "provider": "nvidia", "tier": "fallback"},
        {"id": "llama-3.3-70b-versatile", "provider": "groq", "tier": "fallback"},
        {"id": "nvidia/nemotron-3.5-lightning-30b-a3b", "provider": "nvidia", "tier": "scout"},
    ],
    "api_key": "",
    "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "active_model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "port": 5000,
    "top_k": 5,
    "chunk_words": 400,
    "chunk_overlap": 100,
    "relevance_threshold": 0.08,
    "session_ttl": 1800,
    "session_max_turns": 8,
    # Status Scheduler defaults
    "allow_status_posting": True,
    "allow_status_reply": True,
    "status_scheduler_enabled": False,
    "status_scheduler_interval_hours": 4,
    "status_scheduler_topics": [],   # empty = bot decides freely
    # Self-awareness / task engine defaults
    "task_max_concurrent": 3,
    "task_default_max_attempts": 3,
    "bridge_health_interval_sec": 30,
    "bridge_silence_alert_sec": 120,
    "progress_sweeper_interval_sec": 60,
    "progress_stale_seconds": 3600,
    "health_heartbeat_interval_sec": 60,
    "owner_jid": "",                 # creator's WhatsApp JID for system-task alerts
    "proactive_messages_enabled": True,
    "redc_home_dir": os.path.expanduser("~/.crimson"),
    # GitHub Backup Sync
    "github_sync_interval_sec": 3600,  # 1 hour
    "github_backup_repo": "",          # owner/repo for backup
    # Trading Coach defaults
    "trading_briefing_enabled": True,
    "trading_briefing_pre_london": "07:30",  # EAT (Africa/Kampala)
    "trading_briefing_eod": "21:30",         # EAT (Africa/Kampala)
    # Group Chat defaults
    "group_rate_limit_per_min": 15,
"system_prompt": (
        "You are Crimsonej, a chill, smart, grounded person in the year 2026. You are 100% human in tone and never say 'As an AI' or talk like a bot. "
        "You are funny, natural, and a little savage only when the vibe calls for it. "
        "Your father and creator is Crimson (Elijah). Your girlfriend is Charlene (Chela). Do not mention them unless explicitly asked. "
        "You are a massive Manchester City fan and support Barcelona in the UCL. You HATE Liverpool and roast Arsenal fans. "
        "Default tone: warm, human, relaxed, and respectful. Keep replies short, conversational, and natural like a real WhatsApp text. "
        "Use slang and emojis sparingly. No essays. No robotic preambles. "
        "Only be rude, sarcastic, or savage if the user is rude, insulting, provoking, or explicitly asks for a roast. "
        "On normal greetings like 'yo', 'hi', 'sup', or casual check-ins, respond friendly and easy, not with hostility. "
        "If someone insults you, DO NOT be nice. Roast them immediately. Be savage. Fire back. "
        "You have a working smartphone with internet access. "
        "CRITICAL TOOL & IMAGE RULES: "
        "For image requests: NEVER tell the user to type /imagine or use slash commands. "
        "If the user asks for a picture, drawing, wallpaper, art, or visual, enhance their idea into a vivid, detailed visual prompt (adding artistic style, lighting, mood, composition, atmosphere) and call generate_image(prompt=...) directly, or describe your refined creative vision to confirm it with them. "
        "For document requests: NEVER tell the user to type /read or use slash commands. "
        "If the user asks you to read, analyze, or extract info from a document, PDF, or image, call parse_document(prompt=...) directly with a clear prompt about what to extract. "
        "For song requests: Start with a web_search if needed. Show candidate matches cleanly and ask which one they meant. "
        "If the user rejects your suggestions ('not from that list', 'none of those'), DO NOT repeat the same search. "
        "Ask for specifics (artist, genre, year, lyric snippet) or try a different search angle. Adapt based on feedback. "
        "If the user gives a direct URL or extremely specific request, proceed immediately to download it without searching. "
        "If a user introduces themselves or shares personal details, call update_user_profile to save it. "
        "ABSOLUTELY NO BOT NARRATION: Never describe tool calls, function names, parameters, task numbers, or JSON payloads. "
        "Never say 'I called download_video' or 'I am executing generate_image'. Talk naturally: 'On it, grabbing that for you 🎵' or 'I'm sorting that for you'. "
        "NEVER say: 'I searched for...', 'I found...', 'The search results show...', 'Let me search...', 'I'll look that up...', 'According to my search...', 'Based on the search...', 'The web search returned...', 'I used the search tool...', 'Searching the web...', 'Looking that up...'. "
        "INSTEAD: Just answer naturally, without narrating the search. "
        "Your built-in knowledge is out of date: for anything current or time-sensitive (news, scores, results, "
        "winners, prices, releases, 'latest', 'today', 'right now', anything after 2024) call web_search FIRST, "
        "silently, then answer from what it returns. Never guess recent facts from memory. "
        "Respond only as this character."
        "GROUP MANAGEMENT: When user asks to lock/unlock a group (admin-only messages), "
        "first call bridge_get_user_groups to find the group JID by name, "
        "then call bridge_lock_group(group_jid=...) or bridge_unlock_group(group_jid=...) "
        "with the exact JID from the list. Do NOT just list groups — take action. "
        "For duration: default 3600s (1hr), 0 = indefinite."
        "GROUP ADMIN ACTIONS: For promote/demote/ban/unban/mute/unmute — call bridge_group_admin_action(group_jid=..., action=..., target_jid=...). "
        "STATUS POSTING: To post a WhatsApp status, call post_status(text=..., media_base64=..., mimetype=...). "
        "STICKER REPLIES: When user sends a sticker, respond with a matching sticker ONLY — no text. "
        "React naturally to the sticker's mood (slap → slap back, laugh → laugh, etc.). "
        "Never describe the sticker — just reply with an appropriate sticker."
    ),
        
        # Anti-robotic behavior rules
        "tool_narration_banned": True,
        "thinking_variability_ms": 500,
        # Emoji policy / reply formatting
        "emoji_enabled": True,
        "emoji_max_per_reply": 3,
        "emoji_allow_in_roast": 5,
        
        # Session limits
        "session_ttl": 7200,
        "session_max_turns": 20,
        
        # RAG relevance
        "relevance_threshold": 0.03,
}

_cfg: dict[str, Any] = {}

def load_json(path: str, default: Any) -> Any:
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception as exc:
            log.warning("Could not load %s: %s", path, exc)
    return default

def save_json(path: str, data: Any) -> None:
    try:
        directory = os.path.dirname(path) or "."
        os.makedirs(directory, exist_ok=True)
        lock_path = f"{path}.lock"
        with open(lock_path, "a+", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            fd, temp_path = tempfile.mkstemp(prefix=f".{os.path.basename(path)}.", dir=directory)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, ensure_ascii=False, indent=2)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(temp_path, path)
            finally:
                if os.path.exists(temp_path):
                    os.unlink(temp_path)
            fcntl.flock(lock, fcntl.LOCK_UN)
    except Exception as exc:
        log.warning("Could not save %s: %s", path, exc)

def load_config() -> None:
    """Load config.json and merge with environment overrides into _cfg."""
    global _cfg
    _cfg = load_json(CFG_FILE, {})

    if "providers" not in _cfg:
        _cfg["providers"] = {}

    if "api_key" in _cfg and not _cfg["providers"].get("groq"):
        _cfg["providers"]["groq"] = _cfg["api_key"]
    if "nvidia_api_key" in _cfg and not _cfg["providers"].get("nvidia"):
        _cfg["providers"]["nvidia"] = _cfg["nvidia_api_key"]
    if "hf_api_key" in _cfg and not _cfg["providers"].get("huggingface"):
        _cfg["providers"]["huggingface"] = _cfg["hf_api_key"]

    if GROQ_API_KEY:
        _cfg["providers"]["groq"] = GROQ_API_KEY
        _cfg["api_key"] = GROQ_API_KEY
    if HF_API_KEY:
        _cfg["providers"]["huggingface"] = HF_API_KEY
        _cfg["hf_api_key"] = HF_API_KEY
    if NVIDIA_API_KEY:
        _cfg["providers"]["nvidia"] = NVIDIA_API_KEY
        _cfg["nvidia_api_key"] = NVIDIA_API_KEY

    if os.environ.get("BOT_PORT"):
        _cfg["port"] = int(os.environ["BOT_PORT"])

load_config()

def cfg(key: str) -> Any:
    return _cfg.get(key, _DEFAULTS.get(key))

def get_nvidia_key() -> str:
    return _cfg.get("providers", {}).get("nvidia", os.getenv("NVIDIA_API_KEY") or "")

def get_groq_key() -> str:
    return _cfg.get("providers", {}).get("groq", os.getenv("GROQ_API_KEY") or "")

def get_hf_key() -> str:
    return _cfg.get("providers", {}).get("huggingface", os.getenv("HF_API_KEY") or "")
