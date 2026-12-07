"""
services/tool_router.py
=======================
Pick the subset of tool schemas worth sending with a given message.

Sending all ~72 tool schemas (~9k tokens) with every chat message made each
LLM call slow and expensive, and made small talk feel robotic. We always send a
small core set and add groups whose keywords appear in the current message or
the last couple of turns (so follow-ups like "yeah do it" still work).
"""

from __future__ import annotations

import re
from functools import lru_cache

CORE = {
    "web_search", "update_user_profile", "update_preferences",
    "schedule_task", "list_tasks", "cancel_task", "request_creator_contact",
}

CREATOR_ONLY = {
    "osint_investigate", "check_osint_tools", "install_osint_tool",
    "publish_temporary_web_app", "revoke_temporary_web_app",
    "run_self_heal", "install_osint_tool",
    "github_create_file", "github_update_file", "github_upsert_file",
}

# group name -> (tool names, keyword regex fragments)
GROUPS: dict[str, tuple[set[str], list[str]]] = {
    "media_download": (
        {"download_audio", "download_video"},
        [r"songs?", r"music", r"audio", r"mp3", r"mp4", r"videos?", r"youtube", r"youtu\.be",
         r"play", r"download", r"tracks?", r"tiktok", r"instagram", r"reels?", r"album", r"lyrics",
         r"clip", r"beat"],
    ),
    "youtube_text": (
        {"get_youtube_transcript"},
        [r"youtube", r"youtu\.be", r"transcript", r"captions?"],
    ),
    "image_gen": (
        {"generate_image", "generate_sticker"},
        [r"image", r"pic(ture)?s?", r"draw", r"generate", r"stickers?", r"photo", r"art",
         r"logo", r"wallpaper", r"illustration", r"meme"],
    ),
    "vision": (
        {"analyze_image", "analyze_video", "smart_sticker_response"},
        [r"image", r"pic(ture)?", r"photo", r"screenshot", r"what('?s| is) (this|that)", r"look at",
         r"sticker", r"video"],
    ),
    "documents": (
        {"parse_document", "create_document", "convert_document", "edit_document", "bridge_send_document"},
        [r"docs?", r"documents?", r"pdf", r"word", r"docx", r"excel", r"xlsx", r"spreadsheet",
         r"ppt", r"pptx", r"slides?", r"presentation", r"files?", r"resume", r"cv", r"letter",
         r"essay", r"report", r"convert", r"assignment"],
    ),
    "web": (
        {"fetch_url_content", "search_reddit", "deep_research", "subscribe_news_feed"},
        [r"https?://", r"www\.", r"links?", r"articles?", r"reddit", r"reviews?", r"opinions?",
         r"research", r"deep dive", r"news", r"headlines?", r"rss", r"feed"],
    ),
    "github_read": (
        {"search_github", "github_get_file", "github_list_files"},
        [r"github", r"repos?", r"repository", r"open source", r"library", r"code"],
    ),
    "github_write": (
        {"github_create_file", "github_update_file", "github_upsert_file"},
        [r"github", r"repos?", r"commit", r"push"],
    ),
    "trading": (
        {"analyze_market", "teach_concept", "list_lessons", "manage_watchlist", "daily_briefing",
         "quick_price", "trading_quiz", "quiz_answer", "live_walkthrough", "multi_timeframe_analysis",
         "detect_patterns", "journal_trade", "journal_stats", "subscribe_briefing",
         "unsubscribe_briefing", "list_briefings"},
        [r"btc", r"bitcoin", r"eth", r"ethereum", r"sol", r"crypto", r"forex", r"fx", r"trad(e|es|ing)",
         r"charts?", r"markets?", r"prices?", r"stocks?", r"gold", r"xau", r"usd", r"eur", r"gbp",
         r"jpy", r"dxy", r"nasdaq", r"s&p", r"pips?", r"candles?", r"candlesticks?", r"support",
         r"resistance", r"briefings?", r"watchlist", r"journal", r"quiz", r"lessons?", r"setups?",
         r"long", r"short", r"entry", r"stop ?loss", r"take ?profit", r"htf", r"ltf", r"liquidity",
         r"patterns?", r"analy[sz]e", r"analysis"],
    ),
    "status": (
        {"post_status"},
        [r"status", r"story", r"stories"],
    ),
    "self": (
        {"self_aware", "run_self_heal", "run_task"},
        [r"are you (ok|good|alive|working)", r"health", r"diagnos", r"heal", r"broken", r"bug",
         r"tasks?", r"dispatcher", r"what('?s| is) wrong"],
    ),
    "group_admin": (
        {"bridge_delete_message", "bridge_forward_message", "bridge_pin_message", "bridge_unpin_message",
         "bridge_get_group_participants", "bridge_set_group_settings", "bridge_lock_group",
         "bridge_unlock_group", "bridge_group_admin_action", "bridge_set_group_rules"},
        [r"groups?", r"admins?", r"kick", r"ban", r"unban", r"remove", r"promote", r"demote", r"mute",
         r"unmute", r"lock", r"unlock", r"pin", r"unpin", r"delete", r"forward", r"members?",
         r"participants?", r"rules?", r"settings", r"announcement"],
    ),
    "contacts": (
        {"get_dm_contacts", "bridge_get_user_groups"},
        [r"contacts?", r"who (has )?(texted|messaged)", r"(my|your) groups", r"which groups", r"dms?"],
    ),
    "messages": (
        {"bridge_get_message", "bridge_search_messages", "bridge_download_media"},
        [r"messages?", r"search (the )?chat", r"find (the|that) (message|msg)", r"history", r"msgs?"],
    ),
    "workflow": (
        {"schedule_conditional_workflow"},
        [r"ask (him|her|them)", r"when (he|she|they)", r"and then", r"deliver", r"workflow",
         r"relay", r"tell (him|her|them)", r"send (it )?to"],
    ),
    "outbound_message": (
        {"bridge_send_text"},
        [r"send (?:a )?(?:text )?message to", r"send (?:a )?text to",
         r"text (?:him|her|them|[a-z][\w'-]*) saying",
         r"message (?:him|her|them|[a-z][\w'-]*) saying", r"tell (?:him|her|them|[a-z][\w'-]*) to say"],
    ),
    "identity": (
        {"escalate_name_mixup"},
        [r"crimson\b", r"elijah", r"dad", r"creator"],
    ),
    "osint": (
        {"osint_investigate", "check_osint_tools", "install_osint_tool"},
        [r"osint", r"investigate", r"look ?up", r"usernames?", r"recon", r"whois", r"emails?"],
    ),
    "web_app": (
        {"publish_temporary_web_app", "revoke_temporary_web_app"},
        [r"web ?app", r"websites?", r"landing page", r"html", r"react", r"publish", r"preview", r"revoke",
         r"page"],
    ),
}


@lru_cache(maxsize=None)
def _group_regex(name: str) -> re.Pattern:
    frags = GROUPS[name][1]
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(frags) + r")(?![a-z0-9])", re.IGNORECASE)


def select_tools(all_tools: list[dict], text: str, *, recent_text: str = "", is_creator: bool = False,
                 is_group: bool = False, has_visual: bool = False, has_document: bool = False) -> list[dict]:
    """Return the tool schemas relevant to this turn (order preserved from all_tools)."""
    haystack = f"{text or ''}\n{recent_text or ''}"
    wanted: set[str] = set(CORE)
    for name, (tools, _) in GROUPS.items():
        if _group_regex(name).search(haystack):
            wanted |= tools
    if has_visual:
        wanted |= GROUPS["vision"][0] | GROUPS["image_gen"][0]
    if has_document:
        wanted |= GROUPS["documents"][0]
    if not is_creator:
        wanted -= CREATOR_ONLY

    known = {t.get("function", {}).get("name") for t in all_tools}
    selected = [t for t in all_tools if t.get("function", {}).get("name") in wanted]
    # Dynamic/plugin tools that we don't know about yet: keep them so nothing silently disappears.
    static = set(CORE) | CREATOR_ONLY | {n for tools, _ in GROUPS.values() for n in tools}
    selected += [t for t in all_tools
                 if t.get("function", {}).get("name") not in static
                 and t.get("function", {}).get("name") in known]
    return selected


# Questions whose answer changes over time. The model tends to answer these from
# (outdated) memory even when told to search, so for these we require a tool
# call; the model still picks which tool (web_search, quick_price, ...).
_FRESH_INFO_RE = re.compile(
    r"(?<![a-z0-9])(?:latest|most recent|recently|who won|winners?|news|headlines?|scores?|"
    r"standings|results?|right now|currently|current (?:price|rate|status|champion|president|leader)|"
    r"price of|how much is|exchange rate|what happened|release date|fixtures?|"
    r"(?:today|tonight|yesterday)'?s? (?:game|match|news|weather|price)|weather)(?![a-z0-9])",
    re.IGNORECASE,
)


def needs_fresh_info(text: str) -> bool:
    """True when the message asks about something time-sensitive."""
    return bool(text) and bool(_FRESH_INFO_RE.search(text))


# Requests to *do* something. Without a forced tool call the model sometimes just
# says "Done, reminder set" without calling anything, which is a lie to the user.
_ACTION_RE = re.compile(
    r"(?<![a-z0-9])(?:remind me|set (?:a |an )?(?:reminder|alarm|timer)|schedule|"
    r"every (?:day|morning|night|week|monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"download|send (?:a )?(?:text )?message to|send (?:a )?text to|text (?:him|her|them|[a-z][\w'-]*) saying|"
    r"message (?:him|her|them|[a-z][\w'-]*) saying|tell (?:him|her|them|[a-z][\w'-]*) to say|"
    r"send me (?:the |a |an |that |this )?(?:song|track|video|audio|mp3|mp4|pic|picture|image|photo|sticker|pdf|doc|document)|"
    r"make (?:me )?(?:a |an )?(?:image|picture|pic|sticker|logo|wallpaper|pdf|doc|document|word doc|presentation|slides?)|"
    r"draw (?:me )?|generate (?:a |an )?(?:image|picture|sticker)|convert (?:this|that|it))",
    re.IGNORECASE,
)


def needs_tool(text: str) -> bool:
    """True when the message should be answered by calling a tool, not from memory."""
    return needs_fresh_info(text) or (bool(text) and bool(_ACTION_RE.search(text)))
