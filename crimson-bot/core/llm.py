"""
core/llm.py
===========
LLM client initialization, fallback pipeline, and token truncation.
Primary engine: NVIDIA NIM. Model ids are defined once below; config.json
("active_model"/"models") can override them. Check availability with your key
before changing: NVIDIA retires models (the old default died 2026-10-03).
"""

from __future__ import annotations

import random
import time
import re
import os
import threading
from functools import lru_cache

from openai import OpenAI as NvidiaOpenAI
import tiktoken

from core.config import cfg, get_nvidia_key, log

# Model constants — verified working with tool calls on NVIDIA NIM 2026-11-28
NVIDIA_BRAIN = "nvidia/nemotron-3.5-super-vl-120b-a12b"    # Main chat model (also understands images)
NVIDIA_FALLBACK = "nvidia/nemotron-3-ultra-550b-a55b"      # Bigger, slightly slower backup
NVIDIA_SCOUT = "nvidia/nemotron-3.5-lightning-30b-a3b"     # Fast MoE model for background work
NVIDIA_VISION = "nvidia/nemotron-3.5-super-vl-120b-a12b"   # Image understanding
NVIDIA_VISION_FALLBACK = "google/gemma-3-12b-it"


def thinking_off_kwargs(model: str) -> dict:
    """Nemotron 3.x models "think" before answering unless told not to. Thinking
    added up to ~8s per reply, and the scout model could spend its whole token
    budget thinking and return an empty reply. Set cfg llm_thinking=true to allow it."""
    if "nemotron" in (model or "").lower() and not cfg("llm_thinking"):
        return {"chat_template_kwargs": {"enable_thinking": False}}
    return {}

nvidia_client: NvidiaOpenAI | None = None
_client_cache: dict[str, NvidiaOpenAI] = {}
_circuit_lock = threading.Lock()
_circuit_state: dict[str, dict[str, float | int]] = {}
_CIRCUIT_FAILURE_LIMIT = 3
_CIRCUIT_COOLDOWN_SECONDS = 30.0

PROVIDER_BASE_URLS = {
    "nvidia": "https://integrate.api.nvidia.com/v1",
    "groq": "https://api.groq.com/openai/v1",
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "together": "https://api.together.xyz/v1",
    "deepseek": "https://api.deepseek.com",
    "xai": "https://api.x.ai/v1",
    "mistral": "https://api.mistral.ai/v1",
    "huggingface": "https://router.huggingface.co/v1",
}

PROVIDER_ENV_KEYS = {
    "nvidia": "NVIDIA_API_KEY",
    "groq": "GROQ_API_KEY",
    "openai": "OPENAI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "together": "TOGETHER_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "xai": "XAI_API_KEY",
    "mistral": "MISTRAL_API_KEY",
    "huggingface": "HF_API_KEY",
}

def init_clients() -> None:
    global nvidia_client
    nvidia_client = _client_for_provider("nvidia")

# ── Token-based Truncation ───────────────────────────────────────────────────

MAX_SYSTEM_TOKENS = 8000
MAX_HISTORY_MSG_TOKENS = 800
MAX_USER_MSG_TOKENS = 2000
MAX_CONTEXT_TOKENS = 1500
MAX_SEARCH_TOKENS = 800

@lru_cache(maxsize=4)
def _get_encoder(model_name: str):
    try:
        return tiktoken.encoding_for_model(model_name)
    except KeyError:
        return tiktoken.get_encoding("cl100k_base")

def truncate_to_tokens(text: str, max_tokens: int = 2000, model_name: str | None = None) -> str:
    if not text:
        return text
    enc = _get_encoder(model_name or cfg("model"))
    tokens = enc.encode(text)
    if len(tokens) > max_tokens:
        tokens = tokens[:max_tokens]
        return enc.decode(tokens) + " ... [truncated]"
    return text

def truncate_messages(messages: list[dict], max_tokens: int = MAX_HISTORY_MSG_TOKENS) -> list[dict]:
    model = cfg("model")
    truncated = []
    for msg in messages:
        if isinstance(msg, dict) and isinstance(msg.get("content"), str):
            if msg.get("role") == "system":
                truncated.append(msg)
                continue
            truncated.append({**msg, "content": truncate_to_tokens(msg["content"], max_tokens, model)})
        else:
            truncated.append(msg)
    return truncated

def _strip_think(text: str) -> str:
    """Strip <think>...</think> blocks from LLM output.
    
    Handles:
    - Complete blocks:  <think>...</think>
    - Unclosed blocks:  <think>...EOF  (model timed out mid-generation)
    - Nested/multiple: multiple complete or partial blocks
    """
    if "<think>" not in text:
        return text
    # First pass: strip complete blocks (non-greedy to handle multiple)
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    # Second pass: strip any leftover unclosed opening tag and everything after it
    text = re.sub(r"<think>.*", "", text, flags=re.DOTALL)
    return text.strip()

def _provider_key(provider: str) -> str:
    provider = (provider or "").lower()
    configured = (cfg("providers") or {}).get(provider) or ""
    return configured or os.getenv(PROVIDER_ENV_KEYS.get(provider, ""), "")


def _provider_base_url(provider: str) -> str:
    provider = (provider or "").lower()
    configured = (cfg("provider_base_urls") or {}).get(provider) or ""
    return configured or PROVIDER_BASE_URLS.get(provider, "")


def _client_for_provider(provider: str) -> NvidiaOpenAI | None:
    provider = (provider or "").lower()
    key = _provider_key(provider)
    base_url = _provider_base_url(provider)
    if not key or not base_url:
        return None
    cache_key = f"{provider}:{base_url}:{key[:8]}"
    if cache_key in _client_cache:
        return _client_cache[cache_key]
    try:
        client = NvidiaOpenAI(base_url=base_url, api_key=key, max_retries=0)  # fallback chain handles retries
        _client_cache[cache_key] = client
        return client
    except Exception as e:
        log.warning("Could not initialize %s client: %s", provider, e)
        return None


init_clients()


def _provider_is_open(provider: str) -> bool:
    with _circuit_lock:
        state = _circuit_state.get(provider, {})
        opened_until = float(state.get("opened_until", 0))
        if opened_until and time.monotonic() >= opened_until:
            state["opened_until"] = 0
            state["failures"] = 0
            return False
        return opened_until > time.monotonic()


def _provider_succeeded(provider: str) -> None:
    with _circuit_lock:
        _circuit_state[provider] = {"failures": 0, "opened_until": 0}


def _provider_failed(provider: str) -> None:
    with _circuit_lock:
        state = _circuit_state.setdefault(provider, {"failures": 0, "opened_until": 0})
        failures = int(state.get("failures", 0)) + 1
        state["failures"] = failures
        if failures >= _CIRCUIT_FAILURE_LIMIT:
            state["opened_until"] = time.monotonic() + _CIRCUIT_COOLDOWN_SECONDS
            log.warning("[Brain] circuit opened for %s for %.0fs", provider, _CIRCUIT_COOLDOWN_SECONDS)


def _infer_provider(model: str) -> str:
    m = (model or "").lower()
    if m.startswith("gpt-") or m.startswith("o1") or m.startswith("o3") or m.startswith("o4"):
        return "openai"
    if "deepseek" in m:
        return "deepseek"
    if "grok" in m:
        return "xai"
    if "mistral" in m or "mixtral" in m:
        return "mistral"
    if "llama-3.3" in m or "llama3-" in m:
        return "groq"
    if m.startswith("meta/") or "huggingface" in m or "hf/" in m or "router.huggingface" in m:
        return "huggingface"
    if "openrouter" in m:
        return "openrouter"
    if "together" in m:
        return "together"
    return "nvidia"


def _model_candidates(primary_model: str) -> list[dict[str, str]]:
    configured = cfg("models") or []
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(model: str, provider: str | None = None) -> None:
        model = (model or "").strip()
        provider = (provider or _infer_provider(model)).strip().lower()
        if not model or not provider:
            return
        key = (provider, model)
        if key not in seen:
            seen.add(key)
            out.append({"provider": provider, "model": model})

    if primary_model:
        provider = None
        for item in configured:
            if isinstance(item, dict) and item.get("id") == primary_model:
                provider = item.get("provider")
                break
        add(primary_model, provider)

    for tier in ("primary", "fallback", "scout"):
        for item in configured:
            if isinstance(item, dict) and str(item.get("tier", "")).lower() == tier:
                add(str(item.get("id") or ""), str(item.get("provider") or ""))

    add(NVIDIA_BRAIN, "nvidia")
    add(NVIDIA_FALLBACK, "nvidia")
    add(NVIDIA_SCOUT, "nvidia")

    # Fallback dynamically to whichever provider has an active API key in env
    for p in PROVIDER_ENV_KEYS:
        if _provider_key(p):
            if p == "huggingface":
                add("meta-llama/Llama-3.2-11B-Vision-Instruct", "huggingface")
            elif p == "groq":
                add("llama-3.3-70b-versatile", "groq")
            elif p == "openai":
                add("gpt-4o-mini", "openai")
            elif p == "openrouter":
                add("meta-llama/llama-3.3-70b-instruct", "openrouter")
            elif p == "deepseek":
                add("deepseek-chat", "deepseek")

    return out


def _call_provider(provider: str, messages: list, tools: list | None = None,
                   model: str = NVIDIA_BRAIN, max_tokens: int = 512,
                   timeout: float = 35.0, tool_choice: object = "auto") -> object:
    provider = (provider or "nvidia").lower()
    client = nvidia_client if provider == "nvidia" else None
    if client is None:
        client = _client_for_provider(provider)
    if not client:
        raise RuntimeError(f"{provider} client is not initialized.")
    # Map retired / non-NVIDIA model ids that may linger in old config.json files.
    if provider == "nvidia":
        m_lower = (model or "").lower()
        if any(s in m_lower for s in ["scout", "11b", "8b", "mistral-7b", "minitron"]):
            model = NVIDIA_SCOUT
        elif (not model or any(d in m_lower for d in ["llama-3.3", "llama-3.1", "llama-3.2", "versatile",
                                                        "nemotron-3-super-120b"])):
            model = NVIDIA_BRAIN

    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.7,
        "max_tokens": max_tokens,
        "timeout": timeout,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = tool_choice or "auto"
    extra = thinking_off_kwargs(model) if provider == "nvidia" else {}
    if extra:
        payload["extra_body"] = extra
    return client.chat.completions.create(**payload)


def _call_nvidia(messages: list, tools: list | None = None, model: str = NVIDIA_BRAIN, max_tokens: int = 512, timeout: float = 35.0) -> object:
    return _call_provider("nvidia", messages, tools=tools, model=model, max_tokens=max_tokens, timeout=timeout)

_TOOL_COMPLAINT_PHRASES = (
    "don't have a specific function",
    "no specific function to call",
    "don't have a tool to",
    "no tool available to",
    "cannot invoke a function",
    "no function to call",
)


def _is_tool_complaint(text: str) -> bool:
    lower = (text or "").lower()
    return any(p in lower for p in _TOOL_COMPLAINT_PHRASES)


def _assistant_msg_dict(msg) -> dict:
    """Convert an SDK message object into a plain dict any provider accepts."""
    out: dict = {"role": "assistant", "content": msg.content or ""}
    if getattr(msg, "tool_calls", None):
        out["tool_calls"] = [
            {"id": tc.id, "type": "function",
             "function": {"name": tc.function.name, "arguments": tc.function.arguments or "{}"}}
            for tc in msg.tool_calls
        ]
    return out


# Total time we let one reply take across all fallbacks. The bridge gives up at
# 60-90s, so a long chain of 35s timeouts used to produce replies nobody saw.
_TOTAL_BUDGET_SECONDS = 50.0


def call_llm(messages: list[dict[str, str]], tools: list | None = None, tool_executor_fn=None,
             user_id: str | None = None, sender_jid: str | None = None,
             max_tokens: int = 1024, timeout: float = 35.0, tool_choice: object = "auto") -> dict:
    """
    Unified multi-provider LLM calling function.

    Tries configured models in order. Each candidate works on its own copy of
    the conversation, tools are executed at most once per reply, and the whole
    chain is bounded by a total time budget.
    The returned dict includes `_tool_messages` (tool results from this turn) so
    callers such as self-correction can inspect what actually happened.
    """
    base_messages = truncate_messages(messages)
    primary_model = cfg("active_model") or cfg("model") or NVIDIA_BRAIN
    deadline = time.monotonic() + float(cfg("llm_total_budget_seconds") or _TOTAL_BUDGET_SECONDS)

    # Set once tools have run; later candidates only synthesize a reply from them.
    tool_turn: list[dict] | None = None
    tool_results: dict | None = None

    for candidate in _model_candidates(primary_model):
        provider = candidate["provider"]
        model = candidate["model"]
        remaining = deadline - time.monotonic()
        if remaining < 3:
            log.warning("[Brain] time budget exhausted before trying %s (%s)", provider, model)
            break
        circuit_key = f"{provider}:{model}"  # per model: one stalled model shouldn't block the rest
        if _provider_is_open(circuit_key):
            log.info("[Brain] skipping open circuit for %s", circuit_key)
            continue
        if not _client_for_provider(provider):
            continue
        # Models usually answer in ~1s but occasionally stall for 30-40s; cap each
        # attempt so a stall falls through to the next model quickly.
        attempt_cap = float(cfg("llm_attempt_timeout_seconds") or 15.0)
        call_timeout = min(timeout, attempt_cap, remaining)
        try:
            if tool_turn is not None:
                # Tools already executed by an earlier candidate: just write the reply.
                final = _call_provider(provider, [*base_messages, *tool_turn], tools=None, model=model,
                                       max_tokens=min(max_tokens, 768), timeout=min(call_timeout, 20.0))
                content = final.choices[0].message.content or ""
                _provider_succeeded(circuit_key)
                return {**(tool_results or {}), "reply": _strip_think(_sanitize_tool_reply(content)),
                        "_tool_messages": tool_turn}

            log.info("[Brain] %s (%s)", provider, model)
            brain_response = _call_provider(provider, base_messages, tools=tools, model=model,
                                            max_tokens=max_tokens, timeout=call_timeout,
                                            tool_choice=tool_choice if tools else "auto")
            brain_msg = brain_response.choices[0].message
            tool_calls = brain_msg.tool_calls

            if tool_calls and tool_executor_fn:
                log.info("[Brain] Tools via %s: %s", provider, [t.function.name for t in tool_calls])
                work = [*base_messages, _assistant_msg_dict(brain_msg)]
                n_before = len(work)
                results = tool_executor_fn(tool_calls, work, user_id, sender_jid) or {}
                tool_results = results if isinstance(results, dict) else {}
                tool_turn = work[n_before - 1:]  # assistant tool-call msg + tool results
                reply_value = tool_results.get("reply")
                if isinstance(reply_value, str) and reply_value.strip():
                    _provider_succeeded(circuit_key)
                    return {**tool_results, "reply": _sanitize_tool_reply(reply_value),
                            "_tool_messages": tool_turn}
                remaining = deadline - time.monotonic()
                final = _call_provider(provider, [*base_messages, *tool_turn], tools=None, model=model,
                                       max_tokens=min(max_tokens, 768),
                                       timeout=max(3.0, min(20.0, remaining)))
                content = final.choices[0].message.content or ""
                _provider_succeeded(circuit_key)
                return {**tool_results, "reply": _strip_think(_sanitize_tool_reply(content)),
                        "_tool_messages": tool_turn}

            content = _strip_think(brain_msg.content or "")
            if tools and _is_tool_complaint(content):
                # The model talked about tools instead of answering; ask again without them.
                retry = _call_provider(provider, base_messages, tools=None, model=model,
                                       max_tokens=max_tokens,
                                       timeout=max(3.0, min(20.0, deadline - time.monotonic())))
                content = _strip_think(retry.choices[0].message.content or "")
            _provider_succeeded(circuit_key)
            return {"reply": _sanitize_tool_reply(content)}
        except Exception as exc:
            _provider_failed(circuit_key)
            exc_type = type(exc).__name__
            exc_msg = str(exc)
            if "timed out" in exc_msg.lower() or "timeout" in exc_type.lower():
                log.warning("[Brain] %s (%s) timed out — trying next candidate", provider, model)
            elif "connection" in exc_msg.lower():
                log.warning("[Brain] %s (%s) connection error: %s — trying next candidate", provider, model, exc_msg[:80])
            else:
                log.warning("[Brain] %s (%s) failed: %s", provider, model, exc)

    media_keys = ("image", "image_list", "audio", "audio_list", "video", "video_list",
                  "sticker", "sticker_list", "document_list")
    if tool_results and any(tool_results.get(k) for k in media_keys):
        # Tools produced media but no model could write a caption: still deliver it.
        return {**tool_results, "reply": tool_results.get("reply") or "here you go",
                "_tool_messages": tool_turn or []}
    return {"reply": "aye my connection's trippin rn, give me a sec 📡"}


def scout_quick_call(messages: list[dict[str, str]], tools: list | None = None, max_tokens: int = 256, timeout: float = 3.0) -> dict | None:
    """Fast direct call to the NVIDIA 8B scout for low-latency replies.
    Returns a dict like {"reply": str} on success, or None on failure/timeout.
    """
    if not nvidia_client:
        return None
    try:
        resp = _call_nvidia(messages, tools=tools, model=NVIDIA_SCOUT, max_tokens=max_tokens, timeout=timeout)
        msg = resp.choices[0].message
        content = getattr(msg, "content", "") or ""
        return {"reply": _strip_think(content), "tool_calls": getattr(msg, "tool_calls", None)}
    except Exception as e:
        log.info("[Scout Quick] quick scout call failed: %s", e)
        return None

def _sanitize_tool_reply(reply: object) -> str:
    """Reject raw tool payloads and fake placeholder links before they reach the user."""
    if reply is None:
        return ""
    text = str(reply).strip()
    if not text:
        return ""
    if _is_tool_complaint(text):
        # Never leak "I don't have a function for that" to users. Callers retry
        # without tools first; this is only the last-resort fallback.
        return "hmm, say that again? I lost the thread for a sec"
    return text
