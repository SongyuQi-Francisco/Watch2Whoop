"""Playbooks: step-by-step instructions for one task, for the AI (Chinese, AI-facing), issue #100.

Each NAME.md here is served two ways with the very same text: as an MCP prompt NAME (mcp_server.py, next to `butler`)
and by the tool get_playbook(name) (clients that do not show prompts, the in-page chat). The first line `# 标题` is the
title, the `> …` line under it the one-line description; HTML comments are for developers and are stripped.
Every `tool_name` a playbook mentions must exist (tests/test_playbooks.py). FIND_LINE is put under the description of every
playbook (tools not in the client's list are reached with find_tools); FALLBACK marks the ones the fallback AI can do.
Loading and parsing are the datalayer framework's (datalayer/playbooks.py, issue #116); the names, the markers and
the texts stay here.
"""
import re
from importlib import resources

from ...datalayer.playbooks import PlaybookSource
from ..datalayer_texts import MESSAGES

NAMES = ("plan_shopping", "plan_training_week", "weekly_review", "log_meal_from_photo", "memory_review", "card_from_post")
# Playbooks the fallback AI can carry out: every tool they name is in ai/fallback.TOOL_NAMES (tests/test_playbooks.py).
# The whitelist is not widened for them (owner's decision); the others answer the fallback with FALLBACK_NO.
# plan_shopping / log_meal_from_photo need several grocery / meal tools the fallback does not have; card_from_post needs the
# training card tools (training/card_tools.py), which the fallback gets with the rollout flag training_cards (FALLBACK_CARDS).
FALLBACK = {"plan_shopping": False, "plan_training_week": True, "weekly_review": True, "log_meal_from_photo": False,
            "memory_review": True, "card_from_post": False}
# Playbooks the fallback AI can carry out once the rollout flag ai_web gives it the web tools and ai/web.FALLBACK_GROCERY
# (issue #150; tests/test_playbooks.py checks the tools against that list too).
FALLBACK_WEB = {"plan_shopping"}
# Playbooks the fallback AI can carry out once the rollout flag training_cards gives it training/card_tools.BUILT_IN_AI.
FALLBACK_CARDS = {"card_from_post"}
# Tools a playbook can do without: it says what to do when they are missing (weekly_review: suggest the numbers instead of
# changing the nutrition goals; memory_review: only tell the user which status card items look wrong or old). Not counted when
# checking FALLBACK against the whitelist.
OPTIONAL_TOOLS = {"weekly_review": {"set_nutrition_goals"}, "memory_review": {"set_status_items"}}
FALLBACK_NO = "这件事需要用户自己的 AI（托底 AI 没有它要用的工具）：告诉用户可以在「我 → AI 设置」接入自己的 AI；能做的部分照常帮用户做。"
# One line at the top of every playbook, so the MCP prompt and get_playbook stay the same text (#109 review)
FIND_LINE = "提到的工具不在你的工具列表里时，用 find_tools 找，再用 run_read_tool / run_write_tool 调。"
# a backticked word that names a tool (verb_…); field names such as `needs_price` do not start with these verbs
TOOL_RE = re.compile(r"`((?:get|log|list|set|add|update|delete|remove|undo|save|propose|record|generate|mark|find|search|"
                     r"suggest|swap|reschedule|replan|analyze|lookup|rollback|report|create|end|dismiss|apply|follow)_[a-z_]+)`")


_SOURCE = PlaybookSource(resources.files(__name__), NAMES, messages=MESSAGES, find_line=FIND_LINE, tool_re=TOOL_RE)
text = _SOURCE.text
title = _SOURCE.title
description = _SOURCE.description
tools_mentioned = _SOURCE.tools_mentioned


def get(name: str, for_fallback: bool = False, web: bool = False, cards: bool = False) -> dict:
    """What get_playbook returns: the same text as the MCP prompt of that name; the fallback AI gets FALLBACK_NO for the
    playbooks it cannot carry out (web: ai_web is on for the caller, FALLBACK_WEB become possible; cards: training_cards is
    on for the caller, FALLBACK_CARDS become possible)."""
    possible = FALLBACK[name] or (web and name in FALLBACK_WEB) or (cards and name in FALLBACK_CARDS)
    if for_fallback and not possible:
        return {"name": name, "title": title(name), "fallback": False, "text": FALLBACK_NO}
    return {"name": name, "title": title(name), "text": text(name)}
