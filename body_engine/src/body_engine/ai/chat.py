"""In-Today-page chat (API-type providers): tool-call loop, pending confirmation for writes, monthly budget, usage and audit.

One turn: user message -> model (streamed text) -> does it want a tool?
  - read tool: run directly (run_tool, same authorization as MCP: reading another user's data needs shares, writing only for the caller), result goes back to the model, continue;
  - write tool: runs directly, except deleting / undoing (ALWAYS_CONFIRM): not run, recorded as pending, a confirm event is sent so the frontend stops; user confirms -> run, user declines -> tell the model "not written", then keep looping.
Before each model call the budget is checked (this user, this provider, this month); over budget stops with a notice. Each model call records ai_usage (tokens and estimated cost).
A message never ends half way through its tool calls (issue #184): the last call allowed (MAX_ROUNDS, or for the fallback
also MAX_TURN_CNY spent on this message) gets the same tools with calls switched off plus WRAP_UP, so the model answers from
what it has found, and a notice says why and that "继续" goes on.
No conversation is ever too long to continue (issue #53): past a budget the older turns are folded into a stored summary
(context.py, _context); the model gets the summary + the recent turns, the user still sees every message.
No default provider (and no body butler link): the fallback AI (fallback.py, the admin's DeepSeek) with its own CNY quota, rate limits,
short prompt and tool subset that can only read the caller's own data.
All queries carry user_id = the logged-in person: conversations, pending writes, providers and keys never leak to anyone else.

Tools sent with each call: the resident core + the groups of the pages the conversation has been on (ai_conversations.pages,
most recent last; beyond PAGE_BUDGET_CHARS the oldest are dropped, the current page always stays) + the meta tools
(assistant/toolsets.py, issue #99). run_read_tool / run_write_tool are resolved to the real tool before anything runs, so
the read-only check, ALWAYS_CONFIRM, the fallback whitelist and the audit all go by the real tool name.
Behind the rollout flag ai_web, chats whose AI cannot go online itself (the fallback, openai_compatible) also get the server's
web_search / web_fetch (ai/web, issue #150), sent after the meta tools and run by web.run instead of run_tool.

Rollout flag ai_parity (parity.py): the fallback reaches the same tools as everyone else (minus what its consent excludes),
and the back end's name never reaches the model or the user: the system prompt, tool definitions, tool results and the
history sent are scrubbed (naming.scrub), the streamed answer, errors and stored answers too (naming.StreamScrubber,
_scrub_events). The vendor-native replies (`native`) are kept as returned: thinking signatures need them unchanged.

Rollout flag jarvis_scope_guard (scope_guard.py, issue #170), fallback AI only: a message that is clearly off-topic and costly
(code, homework, long writing / translation) is answered with a fixed polite text by _decline, with no model call, no tools and
no quota used, and the system prompt of every fallback call gets the scope rules. Off, or on a person's own AI: nothing changes.

Cards (cards.py, rollout flag jarvis_rich): the model may call show_card, and the write tools in cards.AUTO get one by
themselves; each becomes a `card` event and is kept on its ai_tool_calls row for conversation_view.

Apple Watch (watch.py, docs/watch-app-plan.md 2.3): a request with page "watch" or the watch's own device token gets the
short-answer rules as a per-call extra of the system prompt (every provider, the fallback too); the watch token only
reaches conversations its watch started (ai_conversations.client), and its calls are marked in ai_usage.client and in
the audit channel (`api:<kind>:watch`). Nothing else differs.

Errands (Errand, start_chat(errand=...)): a turn the app starts for one job instead of the user typing it (the import of a
training card). It runs on the AI its caller chose and showed, with its own short system prompt, and may run only the read
tools it names. That is decided where a call is about to run (_turns), not by the prompt or by the tools the model was
shown: any other name, a write, a call through the meta tools, a card or a page jump is refused with an error the model
reads. Ordinary messages and MCP clients never pass through it.

Events (produced by chat_events / start_chat, run to the end in the background and numbered by runs.py, streamed as SSE by api.py):
conversation, text, tool, card, confirm, usage, notice, error, done.
"""
import base64
import binascii
import copy
import dataclasses
import functools
import json
from typing import Iterator

import psycopg
from psycopg.types.json import Jsonb

from .. import errors_en, sparky_client
from ..assistant import compact, toolsets
from ..assistant.tools import TOOLS, TOOLS_BY_NAME, run_tool
from ..assistant.tools import _audit as run_audit
from ..dl_app import APP
from ..i18n import L, is_en
from ..friends import tools as friend_tools
from ..toolspec import fill_defaults
from ..training import card_tools
from . import adapters, capabilities, cards, catalog, choice, context, crypto, fallback, handover, naming, parity, posture, prompt, providers, scope_guard, web
from . import watch
from .choice import owner_assistant_url  # noqa: F401  (web/api.py and older callers import it from here)
from . import fallback_params as fp
from . import params as ai_params
from . import posture_params
from .params import ALWAYS_CONFIRM  # only deleting / undoing asks first (tests patch it here)

MAX_ROUNDS = 8                 # Max model calls chained for one user message (stops the tool loop from running forever); the last is a tools-off answer
# Appended (not stored) to the history of that last call: AI-facing, so Chinese
WRAP_UP = ("（系统提示，不是用户说的）这条消息查资料 / 调工具的次数到上限了，这一轮不能再调工具。"
           "用已经查到的信息直接给出尽量完整的回答，不要说「稍等」或「我再查一下」；"
           "还没查到或没做完的部分，最后用一句话说清楚，并告诉用户回「继续」就接着做。")
MAX_TOOL_RESULT_CHARS = 30000  # Truncate overly long tool results (same order of magnitude as Claude Code's MAX_MCP_OUTPUT_TOKENS)
MAX_CARDS_PER_TURN = cards.MAX_CARDS_PER_TURN   # hard cap on cards emitted per turn (show_card + write auto + read auto)
MAX_NAVIGATES_PER_TURN = capabilities.MAX_NAVIGATES_PER_TURN   # hard cap on SSE navigate events per turn
MAX_IMAGES = 8                 # photos, or the frames the page takes from one video
MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MAX_TEXT = 8000


class ChatError(Exception):
    """Failures detectable before starting (not configured, subscription type, budget, parameters): api.py turns them into HTTP errors."""

    def __init__(self, code: str, message: str, status: int = 409, **extra):
        super().__init__(message)
        self.code, self.message, self.status, self.extra = code, message, status, extra


def ev(_event: str, **data) -> dict:
    return {"event": _event, "data": data}


@dataclasses.dataclass(frozen=True)
class Errand:
    """A turn the app starts for one job: `provider` = the AI it runs on (already chosen by the caller, never chosen again),
    `tools` = the read tools it may run, `system` = its whole system prompt (nothing of the user's long-term memory)."""
    provider: dict
    tools: tuple[str, ...]
    system: str


# ---------------------------------------------------------------- providers and budget
def resolve_provider(conn: psycopg.Connection, user_id: int, need_quota: bool = True, allow_owner_fallback: bool = False) -> dict:
    """What this user's Jarvis uses now (choice.effective). allow_owner_fallback: `ai-fallback try` forces the fallback."""
    e = {"source": "fallback"} if allow_owner_fallback else choice.effective(conn, user_id)
    if e["source"] == "fallback":
        fallback.require_available(conn, user_id, need_quota=need_quota)  # raises with the reason (consent, quota, paused)
        return fallback.provider()
    if e["source"] == "butler":
        raise ChatError("subscription", L("请在 Claude app 中使用身体管家", "Use the body butler in the Claude app"), assistant_url=e["url"])
    row = e["provider"]
    if row is None:
        raise ChatError("no_provider", L("还没有设置 AI：在「我 → AI 设置」里选一个提供商",
                                         "No AI set up yet: pick a provider in Me → AI settings"))
    if catalog.is_mcp(row["kind"]):
        client = {"claude_plan_mcp": "Claude app / Claude Code", "codex_plan_mcp": "Codex",
                  "gemini_plan_mcp": "Antigravity", "muse_plan_mcp": "Muse"}.get(row["kind"], L("你的 AI 客户端", "your AI client"))
        name = catalog.display_name(row)
        raise ChatError("subscription", L(f"你用的是订阅（{name}）：请在 {client} 里和身体管家对话（已连上 Body Engine 的 MCP）",
                                          f"You use a subscription ({name}): talk to Jarvis in {client} "
                                          "(connected to Body Engine's MCP)"),
                        assistant_url=owner_assistant_url(user_id), kind=row["kind"])
    if not catalog.kind_allowed(row["kind"]):
        raise ChatError("disabled", L("这个 AI 提供商已下线：在「AI 设置」里换一个",
                                      "This AI provider was retired: pick another in AI settings"))
    if row["status"] != "active":
        raise ChatError("disabled", L("默认的 AI 提供商已停用，在「AI 设置」里启用或换一个",
                                      "Your default AI provider is turned off; turn it on or pick another in AI settings"))
    return row


def check_budget(conn: psycopg.Connection, user_id: int, provider: dict) -> tuple[float, float]:
    if fallback.is_fallback(provider):
        s = fallback.summary(conn, user_id)
        if s["spent_cny"] >= s["quota_cny"]:
            raise ChatError("quota", s["message"] or L("本月额度已用完", "This month's quota is used up"), status=402,
                            spent_cny=s["spent_cny"],
                            quota_cny=s["quota_cny"], remaining_cny=0, reset_on=s["reset_on"])
        return s["spent_cny"], s["quota_cny"]
    spent = providers.month_cost(conn, user_id, provider["id"])
    budget = float(provider["monthly_budget_usd"])
    free = ((provider.get("price_in_per_mtok") is not None and provider.get("price_out_per_mtok") is not None
                and float(provider["price_in_per_mtok"]) == 0 and float(provider["price_out_per_mtok"]) == 0))
    if not free and spent >= budget:
        raise ChatError("budget", L(f"本月 AI 预算已用完（${spent:.2f} / ${budget:.2f}）：在「AI 设置」里调高预算，或下个月再用",
                                    f"This month's AI budget is used up (${spent:.2f} / ${budget:.2f}): raise it in AI settings, "
                                    "or wait for next month"),
                        status=402, spent_usd=round(spent, 4), budget_usd=budget)
    return spent, budget


def _record_usage(conn, user_id, provider, conv_id, usage, purpose: str = "chat", client: str | None = None) -> float:
    """Returns the cost in the provider's budget currency: USD for the user's own providers, CNY for the fallback
    (cost_usd stays 0 there: it is not the user's money and must not count against their own budgets).
    client: 'watch' for a call made for the Apple Watch (watch.client_of), else None."""
    if fallback.is_fallback(provider):
        cost, cost_usd, cost_cny = fallback.cost_cny(usage), 0.0, fallback.cost_cny(usage)
    else:
        cost = cost_usd = catalog.cost_usd(provider["model"], usage, provider["price_in_per_mtok"], provider["price_out_per_mtok"])
        cost_cny = None
    conn.execute("""INSERT INTO ai_usage (user_id, provider_id, conversation_id, kind, model, input_tokens, output_tokens,
                      cache_read_tokens, cache_write_tokens, cost_usd, cost_cny, purpose, client)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                 (user_id, provider["id"], conv_id, provider["kind"], provider["model"], usage.get("input_tokens", 0),
                  usage.get("output_tokens", 0), usage.get("cache_read_tokens", 0), usage.get("cache_write_tokens", 0),
                  round(cost_usd, 6), round(cost_cny, 6) if cost_cny is not None else None, purpose, client))
    return cost


# ---------------------------------------------------------------- input validation
def clean_images(images: list[dict] | None) -> list[dict]:
    out = []
    for img in images or []:
        mt, data = img.get("media_type"), img.get("data") or ""
        if mt not in IMAGE_TYPES:
            raise ChatError("bad_image", L("图片只支持 JPEG / PNG / WebP / GIF", "Images must be JPEG / PNG / WebP / GIF"), status=422)
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            raise ChatError("bad_image", L("图片数据不是有效的 base64", "The image data is not valid base64"), status=422)
        if len(raw) > MAX_IMAGE_BYTES:
            raise ChatError("bad_image", L("图片太大（每张不超过 5MB）", "Image too big (5 MB at most each)"), status=422)
        out.append({"type": "image", "media_type": mt, "data": data})
    if len(out) > MAX_IMAGES:
        raise ChatError("bad_image", L(f"一次最多 {MAX_IMAGES} 张图片", f"At most {MAX_IMAGES} images at a time"), status=422)
    return out


# ---------------------------------------------------------------- storage
def _conversation(conn, user_id: int, conv_id: int) -> dict:
    row = conn.execute("SELECT * FROM ai_conversations WHERE id = %s AND user_id = %s", (conv_id, user_id)).fetchone()
    if row is None:
        raise ChatError("not_found", L("没有这个对话", "No such conversation"), status=404)
    return row


def conversation_for(conn, viewer: dict, conv_id: int) -> dict:
    """The viewer's conversation; a watch token only reaches the ones its watch started (the same 404 otherwise), so a
    lost watch never opens the phone's conversation history or confirms the phone's pending deletes."""
    conv = _conversation(conn, viewer["id"], conv_id)
    if watch.is_watch(viewer) and conv.get("client") != watch.CLIENT:
        raise ChatError("not_found", L("没有这个对话", "No such conversation"), status=404)
    return conv


def _add_message(conn, conv_id: int, user_id: int, role: str, content: list, native=None, native_key=None,
                 redact_after: int | None = None) -> int:
    """redact_after: minutes after which the hourly job replaces this message's pictures, if the turn's end did not (posture.py)."""
    mid = conn.execute("""INSERT INTO ai_messages (conversation_id, user_id, role, content, native, native_key, redact_after)
                          VALUES (%s,%s,%s,%s,%s,%s, now() + %s::int * interval '1 minute') RETURNING id""",
                       (conv_id, user_id, role, Jsonb(content), Jsonb(native) if native is not None else None,
                        native_key, redact_after)).fetchone()["id"]
    conn.execute("UPDATE ai_conversations SET updated_at = now() WHERE id = %s", (conv_id,))
    return mid


def _history(conn, conv_id: int, user_id: int, after: int | None = None, images_upto: int | None = None) -> list[dict]:
    """Messages after `after` (the summary's last message id), oldest first; a replaced picture is a line of text from here on."""
    rows = conn.execute("""SELECT id, role, content, native, native_key FROM ai_messages
                             WHERE conversation_id = %s AND user_id = %s AND id > %s ORDER BY id""",
                        (conv_id, user_id, after or 0)).fetchall()
    return context.show_redacted(posture.for_model(rows, images_upto))


def _use_ai(conn, conv: dict, provider: dict) -> None:
    """This conversation goes on with this AI. If it is another one, the pictures so far stay with the AI they went to
    (posture.for_model), and what the fallback may not have stays with the user's own AI (handover.py)."""
    key = posture.ai_key(provider)
    if conv["images_for"] != key:
        if handover.left_fallback(conn, conv):
            conn.execute("UPDATE ai_conversations SET summary = NULL, summary_upto = NULL WHERE id = %s AND user_id = %s",
                         (conv["id"], conv["user_id"]))
        conn.execute("""UPDATE ai_conversations SET provider_id = %s, images_for = %s,
                          images_upto = (SELECT max(id) FROM ai_messages WHERE conversation_id = %s AND user_id = %s)
                        WHERE id = %s AND user_id = %s""",
                     (provider["id"], key, conv["id"], conv["user_id"], conv["id"], conv["user_id"]))


def _moved(conn, conv: dict, user_id: int) -> bool:
    """Has this conversation ever gone from one AI to another?"""
    row = conn.execute("SELECT images_upto FROM ai_conversations WHERE id = %s AND user_id = %s", (conv["id"], user_id)).fetchone()
    return bool(row and row["images_upto"] is not None)


def _context(conn, viewer: dict, provider: dict, conv: dict, adapter: adapters.Adapter):
    """What the next model call sees (context.py): the system prompt with the stored summary, and the messages after it.
    The fallback does not get the part of a conversation that holds what its consent keeps from it (handover.py), in the call
    or in the fold. Over the budget, the older turns are folded into the summary first (one tools-less call, billed like any
    other: usage event + ai_usage purpose 'compact'). Generator: yields that usage event, returns (system, history)."""
    fb = fallback.is_fallback(provider)
    state = conn.execute("SELECT summary, summary_upto, images_upto FROM ai_conversations WHERE id = %s AND user_id = %s",
                         (conv["id"], viewer["id"])).fetchone()
    summary, after = state["summary"], state["summary_upto"]
    hold = handover.withheld(conn, conv["id"], viewer["id"], state["images_upto"]) if fb else None
    if hold and hold.covers(after):   # another AI's summary of what this one may not have: start at that part instead
        summary, after = None, hold.start - 1
    history = _history(conn, conv["id"], viewer["id"], after, state["images_upto"])
    if hold:
        history = hold.apply(history)
    cut = context.fold_point(history, fb)
    if cut is not None:
        request = context.fold_request(summary, history[:cut])
        try:
            if fb:
                spent, budget = fallback.precheck(conn, viewer["id"], context.FOLD_SYSTEM, request, [])
            else:
                spent, budget = check_budget(conn, viewer["id"], provider)
            folder, result = copy.copy(adapter), None
            folder.web = False   # no tools at all, not even the vendor's web search
            for kind, val in folder.stream_turn(context.FOLD_SYSTEM, request, []):
                if kind == "result":
                    result = val
        except (ChatError, adapters.AdapterError):
            result = None   # go on with the old summary + the recent turns; the budget check of the real call reports quota
        if result is not None:
            cost = _record_usage(conn, viewer["id"], provider, conv["id"], result.usage, purpose="compact",
                                 client=watch.client_of(viewer))
            yield _usage_event(provider, result.usage, cost, spent, budget)
            new = context.clean_summary(result.text)
            if new:
                conn.execute("""UPDATE ai_conversations SET summary = %s, summary_upto = %s, summary_at = now()
                                WHERE id = %s AND user_id = %s""", (new, history[cut - 1]["id"], conv["id"], viewer["id"]))
                summary = new
            conn.commit()
        history = history[cut:]
    return context.with_summary(conv["system_prompt"], summary), history


def _close_open_calls(conn, conv: dict, reason: str) -> None:
    """When the last message is an assistant message with tool calls and no results yet, add results (pending ones are treated as "not run"),
    so history keeps "every tool call is followed by a result", which every vendor's API requires."""
    last = conn.execute("""SELECT id, role, content FROM ai_messages WHERE conversation_id = %s AND user_id = %s
                           ORDER BY id DESC LIMIT 1""", (conv["id"], conv["user_id"])).fetchone()
    if last is None or last["role"] != "assistant":
        return
    calls = [b for b in last["content"] if b["type"] == "tool_call"]
    if not calls:
        return
    conn.execute("""UPDATE ai_tool_calls SET status = 'rejected', result = %s, decided_at = now()
                    WHERE message_id = %s AND user_id = %s AND status = 'pending'""", (reason, last["id"], conv["user_id"]))
    _finish_tool_message(conn, conv, last["id"], calls)


def _finish_tool_message(conn, conv: dict, message_id: int, calls: list[dict]) -> None:
    rows = {r["call_id"]: r for r in conn.execute(
        "SELECT call_id, status, result FROM ai_tool_calls WHERE message_id = %s AND user_id = %s",
        (message_id, conv["user_id"]))}
    results = []
    for c in calls:
        r = rows.get(c["id"])
        results.append({"type": "tool_result", "id": c["id"], "name": c["name"],
                        "content": (r["result"] if r else None) or "没有执行（中断了）",
                        "is_error": r is None or r["status"] in ("error", "rejected")})
    _add_message(conn, conv["id"], conv["user_id"], "tool", results)
    conn.execute("UPDATE ai_conversations SET state = 'idle' WHERE id = %s", (conv["id"],))


def _result_text(result) -> str:
    text = compact.dumps(result)  # same token-lean text as the MCP channel (assistant/compact.py)
    if len(text) > MAX_TOOL_RESULT_CHARS:
        text = text[:MAX_TOOL_RESULT_CHARS] + f"…（结果太长，截断了；原长 {len(text)} 字，缩小日期范围再查）"
    return text


def _for_model(viewer_id: int, name: str, args: dict, res):
    """What the model reads of a tool result in this chat. The system prompt here already carries the root rules and the
    caller's own long-term memory (prompt.py), so the caller's own get_briefing leaves out the rules text and the memory
    block (its memory_review reminder stays); about 900 tokens that would sit in every later call of the conversation
    (issue #78). MCP clients have no such system prompt and get the whole briefing."""
    if name != "get_briefing" or not isinstance(res, dict) or str(args.get("user") or "me") not in ("me", str(viewer_id)):
        return res
    out = {k: v for k, v in res.items() if k not in ai_params.CHAT_BRIEFING_DROP}
    if isinstance(res.get("system_rules"), dict):
        out["system_rules"] = {k: v for k, v in res["system_rules"].items() if k != "text"}
    review = (res.get("memory") or {}).get("memory_review") if isinstance(res.get("memory"), dict) else None
    if review:
        out["memory"] = {"memory_review": review}
    return out


def _exec(conn, viewer: dict, provider: dict, call_row_id: int, name: str, args: dict) -> tuple[str, str]:
    """Run one tool (read tools automatically, write tools after confirmation); returns (status, result text)."""
    return _exec_raw(conn, viewer, provider, call_row_id, name, args)[:2]


def _exec_raw(conn, viewer: dict, provider: dict, call_row_id: int, name: str,
              args: dict) -> tuple[str, str, object]:
    """_exec plus the tool's own result (None on an error or for a web tool): the automatic cards read what a write
    wrote from it (cards.written), the model only ever gets the text."""
    if name in web.NAMES:
        return (*_exec_web(conn, viewer, provider, call_row_id, name, args), None)
    if fallback.is_fallback(provider):  # the fallback reads / writes only the caller's own data, never through shares
        args = APP.views[fallback.VIEW].call_args(TOOLS_BY_NAME[name], args)
    res = None
    try:
        res = run_tool(conn, viewer["id"], watch.channel(f"api:{provider['kind']}", viewer), name, args,
                       provider_id=provider["id"], model=provider["model"])
        status, text = "done", _result_text(_for_model(viewer["id"], name, args, res))
    except Exception as e:  # Permission, parameter and database errors are passed to the model as they are
        status, text, res = "error", f"{type(e).__name__}: {e}", None
    if parity.on(conn, viewer["id"]):
        text = naming.scrub(text)
    conn.execute("UPDATE ai_tool_calls SET status = %s, result = %s, decided_at = now() WHERE id = %s AND user_id = %s",
                 (status, text, call_row_id, viewer["id"]))
    return status, text, res


def _exec_web(conn, viewer: dict, provider: dict, call_row_id: int, name: str, args: dict) -> tuple[str, str]:
    """The server's web_search / web_fetch (ai/web): usage and limits per user, audited like any other tool."""
    conv_id = conn.execute("SELECT conversation_id FROM ai_tool_calls WHERE id = %s AND user_id = %s",
                           (call_row_id, viewer["id"])).fetchone()["conversation_id"]
    channel = watch.channel(f"api:{provider['kind']}", viewer)
    try:   # no savepoint: a page read that fails after its ai_usage row still counts (no retry loops)
        res = web.run(conn, viewer["id"], provider, conv_id, name, args, client=watch.client_of(viewer))
        status, text = "done", _result_text(res)
        run_audit(conn, viewer["id"], channel, name, args, True, None, provider["id"], provider["model"])
    except Exception as e:  # limits, search API errors, bad URLs: passed to the model as they are
        status, text = "error", f"{type(e).__name__}: {e}"
        run_audit(conn, viewer["id"], channel, name, args, False, str(e), provider["id"], provider["model"])
    conn.execute("UPDATE ai_tool_calls SET status = %s, result = %s, decided_at = now() WHERE id = %s AND user_id = %s",
                 (status, text, call_row_id, viewer["id"]))
    return status, text


def _tool_event(name: str, status: str, text: str | None = None, **kw) -> dict:
    """A tool event for the page. A failed one carries the reason (a ValueError is a validation failure the user can read:
    which field, how much over; other errors keep only the ✗) so the page tells it apart from a network failure (#183)."""
    if status == "error" and text:
        kind, _, msg = text.partition(": ")
        if kind == "ValueError" and msg:
            return ev("tool", name=name, status=status, message=errors_en.localize(msg), **kw)
    return ev("tool", name=name, status=status, **kw)


def _summary(name: str, args: dict) -> str:
    tool = TOOLS_BY_NAME.get(name)
    shown = {k: v for k, v in args.items() if k != "user" and v not in (None, "", [])}
    if is_en():   # the Chinese card uses the tool description's first sentence, the English one the tool's confirm_label
        return f"{(tool.confirm_label if tool else '') or name}: " + json.dumps(shown, ensure_ascii=False)[:600]
    return f"{tool.description.split('。')[0] if tool else name}：" + json.dumps(shown, ensure_ascii=False)[:600]


def _pending_payload(conn, user_id: int, message_id: int) -> list[dict]:
    rows = conn.execute("""SELECT id, tool, args FROM ai_tool_calls WHERE message_id = %s AND user_id = %s
                           AND status = 'pending' ORDER BY id""", (message_id, user_id)).fetchall()
    return [{"call_id": r["id"], "tool": r["tool"], "args": r["args"], "summary": friend_tools.confirm_text(conn, user_id, r["tool"], r["args"] or {}) or _summary(r["tool"], r["args"])}
            for r in rows]


# ---------------------------------------------------------------- loop
def make_adapter(provider: dict, user_id: int) -> adapters.Adapter:
    """Decrypt this user's own key and build the adapter. Done before the conversation starts, failures go straight to the user (not into the stream)."""
    if fallback.is_fallback(provider):
        key = fallback.read_key()
        if key is None:
            raise ChatError("fallback_off", L("Jarvis 还没开通", "Jarvis is not set up yet"), status=409)
        return adapters.make(provider["kind"], provider["model"], key, provider["base_url"])
    try:
        key = providers.decrypt_secret(provider, user_id)
    except crypto.MasterKeyMissing as e:
        raise ChatError("server_key", str(e), status=503)
    except PermissionError:
        raise ChatError("forbidden", L("这个提供商不属于你", "This provider is not yours"), status=403)
    except Exception:  # Bad authentication tag: the master key was changed or the data is corrupted
        raise ChatError("bad_secret", L("保存的 API key 解不开了，请在「AI 设置」里重新填一次",
                                        "The saved API key can no longer be read; enter it again in AI settings"))
    web = bool(provider.get("web_tools")) and provider["kind"] in catalog.WEB_TOOL_KINDS   # never the fallback (returned above)
    return adapters.make(provider["kind"], provider["model"], key, provider["base_url"], web=web)


def _usage_event(provider: dict, usage: dict, cost: float, spent: float, budget: float) -> dict:
    base = {"input_tokens": usage.get("input_tokens", 0) + usage.get("cache_read_tokens", 0),
            "output_tokens": usage.get("output_tokens", 0), "provider": provider["kind"], "model": provider["model"]}
    if fallback.is_fallback(provider):
        return ev("usage", **base, currency="CNY", cost_cny=round(cost, 4), month_cost_cny=round(spent + cost, 4),
                  quota_cny=budget, remaining_cny=round(max(budget - spent - cost, 0), 4))
    return ev("usage", **base, cost_usd=round(cost, 4), month_cost_usd=round(spent + cost, 4), budget_usd=budget)


def _resolve_call(access: toolsets.Access, name: str, args: dict):
    """A tool call from the model -> (real name, real args, Tool or None, error text or None).
    run_read_tool / run_write_tool become the tool inside them; find_tools is answered by the caller."""
    if name in toolsets.RUN_NAMES:
        try:
            tool, args = toolsets.resolve(access, name, args)
        except (PermissionError, ValueError) as e:
            return name, args, None, f"{type(e).__name__}: {e}"
        return tool.name, args, tool, None
    tool = access.tools.get(name)
    return name, args, tool, None if tool else f"没有这个工具：{name}"


@functools.lru_cache(maxsize=1)
def _own_tools() -> tuple:
    """Every tool as someone nobody shares data with gets it: without the `user` parameter (it could only be "me"; the
    executor fills that in). About 1k tokens less per call on the Today page (issue #78)."""
    return APP.view_tools("own_only")


def _shared_with(conn, user_id: int) -> bool:
    """Has anyone ever given this user a share (any grant row, expired or not): then the chat keeps the `user` parameter."""
    return conn.execute("SELECT 1 FROM shares WHERE viewer_id = %s LIMIT 1", (user_id,)).fetchone() is not None


def _tool_sets(conn, user_id: int, provider: dict, own_only: bool = False) -> tuple[tuple, list]:
    """(the tools this chat may reach, the server web tools): the fallback only ever reaches its own whitelist (+ the
    grocery tools behind ai_web and the training card tools behind training_cards, card_tools.BUILT_IN_AI; with ai_parity
    everything but fallback.CONSENT_EXCLUDED), also through the meta tools.
    own_only (ai_conversations.own_only, fixed when the conversation starts): the tools without their `user` parameter."""
    if not fallback.is_fallback(provider):
        allowed = _own_tools() if own_only else TOOLS
    elif parity.on(conn, user_id):
        allowed = fallback.tools(parity=True)
    else:
        allowed = fallback.tools(web.fallback_extra(conn, user_id) + card_tools.built_in_extra(conn, user_id))
    return tuple(allowed), web.server_tools(conn, user_id, provider)


def _card(conn, user_id: int, args: dict, v2: bool = False, auto: bool = False,
          extended_pages: bool = False, allowed_actions=None) -> tuple[dict | None, str, str]:
    """(card, status, text for the model) for show_card. A failure only costs the card: the savepoint keeps the turn's transaction."""
    try:
        with conn.transaction():
            if allowed_actions:
                card = cards.build(conn, user_id, args, v2, auto, extended_pages=extended_pages,
                                   allowed_actions=allowed_actions)
            else:
                card = cards.build(conn, user_id, args, v2, auto, extended_pages=extended_pages)
        return card, "done", cards.summary(card)
    except (ValueError, PermissionError, sparky_client.SparkyError) as e:
        return None, "error", f"{type(e).__name__}: {e}"
    except Exception as e:  # noqa: BLE001  a card never breaks the answer
        return None, "error", f"卡片没显示出来（{type(e).__name__}）"


def _auto_cards(conn, user_id: int, done_writes: list[tuple], v2: bool = False, reads: bool = False,
                seen: set | None = None, max_cards: int | None = None,
                extended_pages: bool = False, allowed_actions=None) -> Iterator[dict]:
    """One card per distinct cards.AUTO spec among this round's successful tools (three log_food calls -> one meal card),
    built after all of them ran so it shows the final totals; kept on the first matching call's row.
    Write cards take precedence over read cards so write receipts (with undo / written ids) are never crowded out by reads.
    v2: cards.AUTO_V2 too, and with reads cards.READ_AUTO; seen: card keys already emitted this turn;
    max_cards: hard per-turn cap (None = unlimited for direct unit calls)."""
    seen = set() if seen is None else seen
    tried = set(seen)
    written: dict[tuple, list] = {}   # spec key -> what the writes behind that card wrote (cards.written)
    for _, name, args, *res in done_writes:
        spec = cards.auto_spec(name, args, v2, reads)
        w = spec and cards.written(name, res[0] if res else None)
        if w:
            written.setdefault(cards.spec_key(spec), []).append(w)
    ordered = sorted(done_writes, key=lambda item: 0 if (item[1] in cards.AUTO or item[1] in cards.AUTO_V2) else 1)
    for row_id, name, args, *_ in ordered:
        if max_cards is not None and len(seen) >= max_cards:
            break
        spec = cards.auto_spec(name, args, v2, reads)
        key = spec and cards.spec_key(spec)
        if not spec or key in tried:
            continue
        tried.add(key)
        card, status, _ = _card(conn, user_id, spec, v2, auto=name in cards.AUTO, extended_pages=extended_pages,
                                allowed_actions=allowed_actions)
        if card and written.get(key):
            card["written"] = written[key]
        if card:
            seen.add(key)
            conn.execute("UPDATE ai_tool_calls SET card = %s WHERE id = %s AND user_id = %s", (Jsonb(card), row_id, user_id))
            yield ev("card", card=card, call_id=row_id)


def _page_cut(conn, user_id: int, provider: dict) -> tuple[int, int | None]:
    """(budget in characters, groups per page) for the tools sent with each call."""
    if not fallback.is_fallback(provider):
        return ai_params.PAGE_BUDGET_CHARS, None
    if parity.on(conn, user_id):
        return ai_params.FALLBACK_PARITY_PAGE_BUDGET_CHARS, ai_params.FALLBACK_PARITY_PAGE_GROUPS
    return ai_params.FALLBACK_PAGE_BUDGET_CHARS, None


_scrubbed_tools: dict[int, tuple] = {}


def _scrub_tool(t):
    """The tool as the model sees it with ai_parity: description and schema descriptions scrubbed (cached per Tool object)."""
    hit = _scrubbed_tools.get(id(t))
    if hit is None or hit[0] is not t:
        hit = (t, dataclasses.replace(t, description=naming.scrub(t.description),
                                      input_schema=naming.scrub_schema(t.input_schema)))
        _scrubbed_tools[id(t)] = hit
    return hit[1]


def _scrub_history(history: list[dict]) -> list[dict]:
    """Older turns (before the flag, or summaries) as the model reads them: text and tool results scrubbed."""
    def block(b):
        if b.get("type") == "text":
            return {**b, "text": naming.scrub(b.get("text"))}
        if b.get("type") == "tool_result":
            return {**b, "content": naming.scrub(b.get("content"))}
        return b
    return [{**m, "content": [block(b) for b in m["content"]]} for m in history]


_KEEP = ("name", "tool", "code", "provider", "model", "kind", "args", "card", "call_id", "conversation_id", "id")


def _scrub_event(e: dict) -> dict:
    """An event for the page with ai_parity (not text): the texts the user reads, never names or codes the page acts on."""
    if e["event"] in ("card", "navigate", "usage", "done", "conversation", "text"):
        return e
    def clean(v, key=None):
        if key in _KEEP:
            return v
        if isinstance(v, dict):
            return {k: clean(x, k) for k, x in v.items()}
        if isinstance(v, list):
            return [clean(x) for x in v]
        return naming.scrub(v, output=True)
    return ev(e["event"], **clean(e["data"]))


def _scrub_events(events: Iterator[dict]) -> Iterator[dict]:
    """The streamed answer through naming.StreamScrubber (a name may be split across deltas); the held-back tail goes out
    before the next other event, which is where one model call's text ends."""
    s = naming.StreamScrubber()
    for e in events:
        if e["event"] == "text":
            d = s.feed(e["data"]["delta"])
            if d:
                yield ev("text", delta=d)
            continue
        rest = s.flush()
        if rest:
            yield ev("text", delta=rest)
        yield _scrub_event(e)
    rest = s.flush()
    if rest:
        yield ev("text", delta=rest)


def compose_system(stored: str, extras: list[str], parity_prompt: str | None) -> str:
    """The system prompt of one call: the stored one (+ summary) with the per-call additions (cards, scope rules) and,
    with ai_parity, everything scrubbed and the parity prompt (never scrubbed) added. A conversation stored with
    prompt.EXTRAS_MARK gets them right after the fixed persona, before this user's part, so every conversation shares the
    fixed text as one cached prefix (issue #78); older conversations get them at the end as before, so their prompt does
    not change mid-conversation (prompt caching, Claude's preserved thinking)."""
    head, mark, tail = stored.partition(prompt.EXTRAS_MARK)
    add = "".join(f"\n\n{x}" for x in extras)
    if not mark:   # stored before EXTRAS_MARK: the old order
        head, tail = stored + add, ""
    else:
        head = head + add
    if parity_prompt is None:
        return head + tail
    return (f"{naming.scrub(head)}\n\n{parity_prompt}{naming.scrub(tail)}" if mark
            else f"{naming.scrub(head)}\n\n{parity_prompt}")


def _loop(conn, viewer: dict, provider: dict, conv: dict, adapter: adapters.Adapter,
          extended_pages: bool = False, client=None, cap_header: str | None = None,
          errand: Errand | None = None) -> Iterator[dict]:
    kw = {"extended_pages": extended_pages, "errand": errand}
    if client is not None:
        kw["client"] = client
        kw["cap_header"] = cap_header
    if parity.on(conn, viewer["id"]):
        yield from _scrub_events(_turns(conn, viewer, provider, conv, adapter, True, **kw))
    else:
        yield from _turns(conn, viewer, provider, conv, adapter, False, **kw)


def _turns(conn, viewer: dict, provider: dict, conv: dict, adapter: adapters.Adapter, scrub: bool,
           *, extended_pages: bool = False, shown: set | None = None,
           client=None, cap_header: str | None = None, navigates: int = 0, errand: Errand | None = None) -> Iterator[dict]:
    can_write = "write" in (viewer.get("token_scopes") or []) and errand is None
    fb = fallback.is_fallback(provider)
    if fb and _moved(conn, conv, viewer["id"]):   # begun with another AI: its full system prompt is not the fallback's
        conv = {**conv, "system_prompt": prompt.build_system_prompt(conn, viewer["id"], lite=True)}
    if errand is None:
        allowed, web_tools = _tool_sets(conn, viewer["id"], provider, bool(conv.get("own_only")))
    else:
        allowed, web_tools = tuple(t for t in _own_tools() if t.name in errand.tools and not t.writes), []
    access = toolsets.Access({t.name: t for t in (*allowed, *web_tools)}, can_write)
    budget, per_page = _page_cut(conn, viewer["id"], provider)
    tools = toolsets.for_page(allowed, toolsets.fit_pages(allowed, conv.get("pages") or [], budget, per_page),
                              per_page) + web_tools if errand is None else list(allowed)
    ext = extended_pages or capabilities.supports_extended_pages(client)
    caps = capabilities.negotiated_caps(conn, viewer["id"], client, cap_header) if client is not None and errand is None else ()
    allowed_actions = frozenset(c.action_handler for c in caps if c.kind == "action" and c.action_handler) or None
    nav_tool = capabilities.navigate_tool(caps) if caps else None
    nav_pages = {c.id: c for c in caps if c.kind == "page"} if nav_tool is not None else {}
    allowed_open = cards.allowed_open_pages(ext)
    rich = errand is None and cards.enabled(conn, viewer["id"])
    v2 = rich and cards.v2_enabled(conn, viewer["id"])
    scoped = fb and scope_guard.on(conn, viewer["id"])   # jarvis_scope_guard: the scope rules join the system prompt
    product = v2 and cards.product_enabled(conn, viewer["id"])   # FB-12: show_card also takes type=product
    shown = set() if shown is None else shown   # cards emitted this turn (deduped and capped at MAX_CARDS_PER_TURN)
    card_tool = cards.tool(v2, product, extended_pages=ext, allowed_actions=allowed_actions) if rich else None
    if card_tool is not None:
        tools = [*tools, card_tool]
    if nav_tool is not None:
        tools = [*tools, nav_tool]
    if scrub:
        tools = [_scrub_tool(t) for t in tools]
    rounds, turn_cost = (fp.MAX_ROUNDS if fb else MAX_ROUNDS), 0.0
    extras = [cards.prompt(v2, product, extended_pages=ext, caps=caps if nav_tool is not None else None)] if rich else []
    if not rich and nav_tool is not None:
        note = capabilities.prompt_note(caps)
        if note:
            extras.append(note)
    if scoped:
        extras.append(scope_guard.PROMPT)
    if watch.short(viewer):   # the Apple Watch: a number first, at most two sentences (watch.py)
        extras.append(watch.PROMPT)
    for rnd in range(rounds):
        system, history = yield from _context(conn, viewer, provider, conv, adapter)
        system = compose_system(system, extras, parity.prompt(fb) if scrub else None)
        if scrub:
            history = _scrub_history(history)
        if adapter.shorten_history:   # the fallback: older turns' tool results go out shortened (context.py)
            history = context.shorten_old_results(history, ai_params.HISTORY_FULL_TURNS, ai_params.HISTORY_RESULT_CHARS,
                                                  ai_params.HISTORY_FULL_TOOLS)
        # The last call allowed: same tools (history and prompt cache stay valid), calls switched off, an answer now
        last = rnd > 0 and (rnd == rounds - 1 or (fb and turn_cost >= fp.MAX_TURN_CNY))
        caller = adapter
        if last:
            history = [*history, {"role": "user", "content": [{"type": "text", "text": WRAP_UP}]}]
            caller = copy.copy(adapter)
            caller.no_tool_calls = True
        try:
            if fb:
                spent, budget = fallback.precheck(conn, viewer["id"], system, history, tools)
            else:
                spent, budget = check_budget(conn, viewer["id"], provider)
        except ChatError as e:
            yield ev("error", code=e.code, message=e.message, **e.extra)
            return
        result = None
        try:
            for kind, val in caller.stream_turn(system, history, tools):
                if kind == "text":
                    yield ev("text", delta=val)
                else:
                    result = val
        except adapters.AdapterError as e:
            yield ev("error", code=e.code, message=str(e))
            return
        if scrub:   # stored as the user saw it streamed (_scrub_events gives the same text)
            result.text = naming.scrub(result.text, output=True)
        cost = _record_usage(conn, viewer["id"], provider, conv["id"], result.usage, client=watch.client_of(viewer))
        turn_cost += cost
        yield _usage_event(provider, result.usage, cost, spent, budget)
        if last and result.tool_calls:   # a model that ignored tool_choice: the calls are dropped, never run, and so is the
            result.tool_calls, result.native = [], None   # native reply holding them (replaying it would need their results)
        content = ([{"type": "text", "text": result.text}] if result.text else []) + [
            {"type": "tool_call", "id": c["id"], "name": c["name"], "args": c["args"]} for c in result.tool_calls]
        if not content:
            content = [{"type": "text", "text": ""}]
        mid = _add_message(conn, conv["id"], viewer["id"], "assistant", content, result.native, adapter.key)
        conn.commit()
        if result.stop == "refusal":
            yield ev("notice", message=L("模型拒绝回答这个问题", "The model declined to answer this"))
        if result.stop == "max_tokens":   # the adapters drop a tool call cut off half way: no text usually means that
            yield ev("notice", message=L("回答太长被截断了；回「继续」让它接着说", "The answer was too long and got cut off; "
                                         "reply \u201ccontinue\u201d for the rest") if result.text.strip() else
                     L("这一步要写的内容太长，超过了单次输出的上限，没有写成；可以让它分几次写",
                       "What it tried to write in one go was too long and was not saved; ask it to do it in smaller steps"))
        if last:
            yield ev("notice", code="round_limit", message=L(
                f"这条消息查了 {rnd + 1} 轮资料，先按已经查到的回答；没答全的部分回「继续」接着查",
                f"It looked things up {rnd + 1} times for this message, so it answered with what it found; "
                "reply \u201ccontinue\u201d to look further"))
        if not result.tool_calls:
            conn.execute("UPDATE ai_conversations SET state = 'idle' WHERE id = %s", (conv["id"],))
            conn.commit()
            yield ev("done", conversation_id=conv["id"])
            return

        pending, done_writes = False, []
        for c in result.tool_calls:
            args = c["args"] if isinstance(c["args"], dict) else {}
            if rich and c["name"] == cards.NAME:   # not a data tool: builds a card from the user's own data (no audit)
                # relaxed schemas (adapters.base.parameters): put back what the model left out, as run_tool does
                args = fill_defaults(card_tool.input_schema, args)
                key = cards.spec_key(args)
                valid_types = (*cards.TYPES, *cards.TYPES_V2, cards.PRODUCT_TYPE) if v2 else cards.TYPES
                if args.get("type") not in valid_types:
                    card, status, text = None, "error", f"ValueError: type 只能是 {' / '.join(valid_types)}"
                elif key in shown:
                    card, status, text = None, "done", "这张卡片这一轮已经显示过了，直接基于已有卡片回答。"
                elif len(shown) >= MAX_CARDS_PER_TURN:
                    card, status, text = None, "done", f"这一轮已经显示了 {MAX_CARDS_PER_TURN} 张卡片（达到上限），直接用文字回答即可。"
                else:
                    card, status, text = _card(conn, viewer["id"], args, v2, extended_pages=ext,
                                               allowed_actions=allowed_actions)
                    if card:
                        shown.add(key)
                row_id = conn.execute(
                    """INSERT INTO ai_tool_calls (conversation_id, message_id, user_id, call_id, tool, args, writes, status, result, card)
                       VALUES (%s,%s,%s,%s,%s,%s,false,%s,%s,%s) RETURNING id""",
                    (conv["id"], mid, viewer["id"], c["id"], c["name"], Jsonb(args), status, text,
                     Jsonb(card) if card else None)).fetchone()["id"]
                yield ev("card", card=card, call_id=row_id) if card else ev("tool", name=c["name"], status=status)
                continue
            if nav_tool is not None and c["name"] == capabilities.NAVIGATE_NAME:
                args = fill_defaults(nav_tool.input_schema, args)
                nav_payload = None
                if navigates >= MAX_NAVIGATES_PER_TURN:
                    status, text = "done", f"这一轮已经发过 {MAX_NAVIGATES_PER_TURN} 次页面跳转指令（达到上限），直接回复用户即可。"
                else:
                    target = str(args.get("target") or "").strip()
                    cap = nav_pages.get(target)
                    if cap is None:
                        status, text = "error", f"ValueError: 不支持跳转到页面：{target}"
                    else:
                        try:
                            clean_params = capabilities.validate_params(cap, args.get("params"))
                            navigates += 1
                            status, text = "done", f"已向 app 发送打开「{cap.label_zh}」指令。"
                            nav_payload = {
                                "target": cap.id,
                                "params": clean_params,
                                "label_zh": cap.label_zh,
                                "label_en": cap.label_en,
                                "auto": True,
                                "fallback_page": capabilities.best_fallback_page(cap, allowed_open) or cap.fallback_page,
                            }
                        except ValueError as e:
                            status, text = "error", f"ValueError: {e}"
                row_id = conn.execute(
                    """INSERT INTO ai_tool_calls (conversation_id, message_id, user_id, call_id, tool, args, writes, status, result)
                       VALUES (%s,%s,%s,%s,%s,%s,false,%s,%s) RETURNING id""",
                    (conv["id"], mid, viewer["id"], c["id"], c["name"], Jsonb(args), status, text)).fetchone()["id"]
                if nav_payload is not None:
                    yield ev("navigate", **nav_payload, call_id=row_id)
                else:
                    yield _tool_event(c["name"], status, text)
                continue
            if c["name"] == toolsets.FIND and errand is None:   # only lists tool definitions: no user data, no audit
                try:
                    status, text = "done", _result_text(toolsets.find(access, args.get("group"), args.get("query")))
                except ValueError as e:
                    status, text = "error", f"ValueError: {e}"
                if scrub:
                    text = naming.scrub(text)
                conn.execute("""INSERT INTO ai_tool_calls (conversation_id, message_id, user_id, call_id, tool, args, writes, status, result)
                                VALUES (%s,%s,%s,%s,%s,%s,false,%s,%s)""",
                             (conv["id"], mid, viewer["id"], c["id"], c["name"], Jsonb(args), status, text))
                yield ev("tool", name=c["name"], status=status)
                continue
            # The row holds the real tool and its args: confirming, the confirm card and the audit all use them
            name, args, tool, error = _resolve_call(access, c["name"], args)
            writes = bool(tool and tool.writes)
            if error is None and writes and not can_write:
                error = "这次登录是只读的，不能写"
            if errand is not None:
                if error is None and (writes or name not in errand.tools):   # the last word, whatever `access` let through
                    error = f"这一步不能用这个工具：{name}"
                elif error is None:
                    args = APP.views[fallback.VIEW].call_args(TOOLS_BY_NAME[name], args)   # the user's own data, no shares
            confirm = error is None and writes and name in ALWAYS_CONFIRM
            row_id = conn.execute(
                """INSERT INTO ai_tool_calls (conversation_id, message_id, user_id, call_id, tool, args, writes, status, result)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                (conv["id"], mid, viewer["id"], c["id"], name, Jsonb(args), writes,
                 "error" if error else ("pending" if confirm else "done"), error)).fetchone()["id"]
            if error:
                yield ev("tool", name=name, status="error")
            elif confirm:
                pending = True
            else:
                yield ev("tool", name=name, status="running")
                status, text, res = _exec_raw(conn, viewer, provider, row_id, name, args)
                yield _tool_event(name, status, text)
                if status == "done":
                    done_writes.append((row_id, name, args, res))
        if rich:
            yield from _auto_cards(conn, viewer["id"], done_writes, v2, reads=True, seen=shown,
                                   max_cards=MAX_CARDS_PER_TURN, extended_pages=ext, allowed_actions=allowed_actions)
        conn.commit()
        if pending:
            conn.execute("UPDATE ai_conversations SET state = 'awaiting_confirmation' WHERE id = %s", (conv["id"],))
            conn.commit()
            yield ev("confirm", conversation_id=conv["id"], calls=_pending_payload(conn, viewer["id"], mid))
            return
        _finish_tool_message(conn, conv, mid, [b for b in content if b["type"] == "tool_call"])
        conn.commit()


def chat_events(conn: psycopg.Connection, viewer: dict, message: str, images: list[dict] | None,
                conversation_id: int | None, allow_owner_fallback: bool = False, page: str | None = None,
                purpose: str | None = None, extended_pages: bool = False,
                client=None, cap_header: str | None = None) -> Iterator[dict]:
    """One user message. Pre-checks (provider, budget, parameters) are done by prepare_chat before the first next().
    allow_owner_fallback: only `body-engine ai-fallback try` (lets the deployer, who has the butler link, test the fallback).
    page: the Today page id the message is sent from (ai/params.PAGE_GROUPS); a page new to the conversation adds its groups
    (unknown ids are ignored; over the budget the oldest pages' groups are dropped).
    purpose: what the pictures are for (posture_params.PURPOSES); posture photos do not stay on the server (posture.py).
    page "watch" (or the watch's own token): short answers for the watch screen (watch.py)."""
    viewer = watch.for_request(viewer, page)
    provider, adapter, conv, content = prepare_chat(conn, viewer, message, images, conversation_id, allow_owner_fallback, page, purpose)
    return _run(conn, viewer, provider, adapter, conv, content, _scope_check(conn, viewer, provider, message, content),
                extended_pages=extended_pages, client=client, cap_header=cap_header)


def can_see(provider: dict) -> bool | None:
    """Does this AI read pictures: False = no, None = not known (an OpenAI-compatible endpoint; it depends on the model)."""
    return fp.VISION if fallback.is_fallback(provider) else catalog.kind_info(provider["kind"]).get("vision")


def prepare_chat(conn, viewer, message, images, conversation_id, allow_owner_fallback=False, page=None, purpose=None,
                 errand: Errand | None = None):
    if purpose is not None and purpose not in posture_params.PURPOSES:   # never an ordinary chat photo by mistake: those stay
        raise ChatError("bad_purpose", L("不认识这个图片用途", "Unknown picture purpose"), status=422)
    message = (message or "").strip()
    imgs = posture.tag(clean_images(images), purpose)
    if not message and not imgs:
        raise ChatError("empty", L("说点什么，或者发一张图", "Say something, or send a picture"), status=422)
    if len(message) > MAX_TEXT:
        raise ChatError("too_long", L(f"一条消息不超过 {MAX_TEXT} 字", f"At most {MAX_TEXT} characters per message"), status=422)
    provider = errand.provider if errand else resolve_provider(conn, viewer["id"], allow_owner_fallback=allow_owner_fallback)
    fb = fallback.is_fallback(provider)
    vision = can_see(provider)
    if imgs and vision is False:
        raise ChatError("no_vision", L("Jarvis 暂不支持图片，用文字描述一下", "Jarvis can't read images yet; describe it in words")
                        if fb else L("这个提供商的模型不支持图片", "This provider's model can't read images"), status=422)
    if imgs and purpose and posture.mode(conn, viewer["id"], True, fb, vision) != posture.PHOTOS:
        raise ChatError("posture_off", L("现在不能发体态照片，可以用文字描述", "Posture photos aren't available right now; describe it in words"),
                        status=403)
    check_budget(conn, viewer["id"], provider)
    adapter = make_adapter(provider, viewer["id"])
    if errand:
        adapter.web = False   # nor the vendor's own web search
    if conversation_id is None:
        conv = conn.execute("""INSERT INTO ai_conversations (user_id, provider_id, images_for, title, system_prompt, pages, own_only,
                                                            client)
                               VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                            (viewer["id"], provider["id"], posture.ai_key(provider), (message or "图片")[:40],
                             errand.system if errand else prompt.build_system_prompt(conn, viewer["id"], lite=fb),
                             [page] if toolsets.known_page(page) else [],
                             not _shared_with(conn, viewer["id"]), watch.client_of(viewer))).fetchone()
    else:
        conv = conversation_for(conn, viewer, conversation_id)
        _use_ai(conn, conv, provider)
        allowed, _ = _tool_sets(conn, viewer["id"], provider, bool(conv.get("own_only")))
        pages = toolsets.visit_page(allowed, conv["pages"], page, *_page_cut(conn, viewer["id"], provider))
        if pages != conv["pages"]:   # a new page adds its groups; over the cap the oldest pages' groups are dropped
            conv = conn.execute("UPDATE ai_conversations SET pages = %s WHERE id = %s RETURNING *",
                                (pages, conv["id"])).fetchone()
    content = [{"type": "text", "text": f"{prompt.time_prefix(conn, viewer['id'])}\n{message}"}] + imgs
    return provider, adapter, conv, content


def start_chat(conn: psycopg.Connection, viewer: dict, message: str, images: list[dict] | None,
               conversation_id: int | None, page: str | None = None, purpose: str | None = None,
               extended_pages: bool = False, client=None, cap_header: str | None = None,
               errand: Errand | None = None) -> tuple[int, Iterator[dict]]:
    """chat_events for the Today page: also returns the conversation id, which keys the background turn (runs.py, #114).
    errand: a turn the app starts for one job, on the AI and with the tools it names (Errand); always a conversation of its own."""
    if errand and conversation_id is not None:
        raise ValueError("an errand starts its own conversation")
    viewer = watch.for_request(viewer, page)
    provider, adapter, conv, content = prepare_chat(conn, viewer, message, images, conversation_id, page=page, purpose=purpose,
                                                    errand=errand)
    return conv["id"], _run(conn, viewer, provider, adapter, conv, content, _scope_check(conn, viewer, provider, message, content),
                            extended_pages=extended_pages, client=client, cap_header=cap_header, errand=errand)


def _scope_check(conn, viewer: dict, provider: dict, message: str, content: list) -> str | None:
    """jarvis_scope_guard: the category when the fallback AI is not to answer this message (content = the time prefix + images)."""
    if not scope_guard.applies(conn, viewer["id"], provider):
        return None
    return scope_guard.check(message, images=len(content) - 1)


def _decline(conn, viewer: dict, conv: dict, category: str) -> Iterator[dict]:
    """The fixed polite answer to an off-topic message: stored as the assistant's message, no model call, nothing billed."""
    text = scope_guard.decline_text()
    scope_guard.record(conn, viewer["id"], category)
    _add_message(conn, conv["id"], viewer["id"], "assistant", [{"type": "text", "text": text}])
    conn.execute("UPDATE ai_conversations SET state = 'idle' WHERE id = %s", (conv["id"],))
    conn.commit()
    yield ev("text", delta=text)
    yield ev("done", conversation_id=conv["id"])


def _run(conn, viewer, provider, adapter, conv, content, declined: str | None = None,
         extended_pages: bool = False, client=None, cap_header: str | None = None,
         errand: Errand | None = None) -> Iterator[dict]:
    yield ev("conversation", id=conv["id"], provider=provider["kind"], model=provider["model"],
             display_name=catalog.display_name(provider),
             **({"quota": {k: v for k, v in fallback.summary(conn, viewer["id"]).items()
                           if k in ("spent_cny", "quota_cny", "remaining_cny", "reset_on")}} if fallback.is_fallback(provider) else {}))
    _close_open_calls(conn, conv, "用户没有确认就发了新消息，这次没有写入")
    _add_message(conn, conv["id"], viewer["id"], "user", content,
                 redact_after=posture_params.REDACT_AFTER_MINUTES if posture.needs_redaction(content) else None)
    conn.commit()
    try:
        if declined:
            yield from _decline(conn, viewer, conv, declined)
            return
        if posture.is_posture(content):
            yield ev("notice", code="posture", message=posture.notice())
        yield from _loop(conn, viewer, provider, conv, adapter, extended_pages=extended_pages,
                         client=client, cap_header=cap_header, errand=errand)
    finally:   # however the turn ended: answered, failed, stopped for taking too long (gen.close)
        posture.finish_turn(conn, conv["id"], viewer["id"])


def _navigated(conn, conv_id: int, user_id: int) -> int:
    """Page jumps the app was sent since the user's last message (a refused one is stored as an error and is not one)."""
    return conn.execute("""SELECT count(*) AS n FROM ai_tool_calls
                            WHERE conversation_id = %s AND user_id = %s AND tool = %s AND status = 'done'
                              AND message_id > (SELECT coalesce(max(id), 0) FROM ai_messages
                                                 WHERE conversation_id = %s AND user_id = %s AND role = 'user')""",
                        (conv_id, user_id, capabilities.NAVIGATE_NAME, conv_id, user_id)).fetchone()["n"]


def prepare_confirm(conn, viewer: dict, call_id: int, approve: bool):
    row = conn.execute("SELECT * FROM ai_tool_calls WHERE id = %s AND user_id = %s FOR UPDATE",
                       (call_id, viewer["id"])).fetchone()
    if row is None:
        raise ChatError("not_found", L("没有这个待确认的操作", "No such pending action"), status=404)
    if row["status"] != "pending":
        raise ChatError("decided", L("这个操作已经处理过了", "This action was already handled"))
    if approve and "write" not in (viewer.get("token_scopes") or []):
        raise ChatError("read_only", L("这次登录是只读的，不能写", "This login is read-only; it can't write"), status=403)
    try:
        conv = conversation_for(conn, viewer, row["conversation_id"])
    except ChatError:   # a phone conversation's pending write is not the watch's to decide: as if there were none
        raise ChatError("not_found", L("没有这个待确认的操作", "No such pending action"), status=404) from None
    # An approved write still runs when the fallback quota ran out meanwhile (the loop then stops before the next model call)
    provider = resolve_provider(conn, viewer["id"], need_quota=False)
    adapter = make_adapter(provider, viewer["id"])
    _use_ai(conn, conv, provider)
    return row, conv, provider, adapter


def confirm_events(conn, viewer, row, conv, provider, adapter, approve: bool,
                   extended_pages: bool = False, client=None, cap_header: str | None = None) -> Iterator[dict]:
    events = _confirm_events(conn, viewer, row, conv, provider, adapter, approve, extended_pages=extended_pages,
                             client=client, cap_header=cap_header)
    return _scrub_events(events) if parity.on(conn, viewer["id"]) else events


def _confirm_events(conn, viewer, row, conv, provider, adapter, approve: bool,
                    extended_pages: bool = False, client=None, cap_header: str | None = None) -> Iterator[dict]:
    try:
        shown: set = set()
        ext = extended_pages or capabilities.supports_extended_pages(client)
        caps = capabilities.negotiated_caps(conn, viewer["id"], client, cap_header) if client is not None else ()
        allowed_actions = frozenset(c.action_handler for c in caps if c.kind == "action" and c.action_handler) or None
        if approve:
            yield ev("tool", name=row["tool"], status="running")
            status, text, res = _exec_raw(conn, viewer, provider, row["id"], row["tool"], row["args"])
            yield _tool_event(row["tool"], status, text, call_id=row["id"])
            if status == "done" and cards.enabled(conn, viewer["id"]):
                v2 = cards.v2_enabled(conn, viewer["id"])
                yield from _auto_cards(conn, viewer["id"], [(row["id"], row["tool"], row["args"], res)],
                                       v2, reads=False, seen=shown, max_cards=MAX_CARDS_PER_TURN,
                                       extended_pages=ext, allowed_actions=allowed_actions)
        else:
            conn.execute("""UPDATE ai_tool_calls SET status = 'rejected', result = '用户拒绝了这次写入，没有执行。',
                            decided_at = now() WHERE id = %s AND user_id = %s""", (row["id"], viewer["id"]))
            yield ev("tool", name=row["tool"], status="rejected", call_id=row["id"])
        conn.commit()
        left = _pending_payload(conn, viewer["id"], row["message_id"])
        if left:  # Other write operations in the same reply are still waiting for confirmation
            yield ev("confirm", conversation_id=conv["id"], calls=left)
            return
        msg = conn.execute("SELECT content FROM ai_messages WHERE id = %s AND user_id = %s",
                           (row["message_id"], viewer["id"])).fetchone()
        _finish_tool_message(conn, conv, row["message_id"], [b for b in msg["content"] if b["type"] == "tool_call"])
        conn.commit()
        turn_kw = {"extended_pages": ext, "shown": shown}
        if client is not None:
            turn_kw["client"] = client
            turn_kw["cap_header"] = cap_header
            turn_kw["navigates"] = _navigated(conn, conv["id"], viewer["id"])   # the same turn goes on: its jump still counts
        yield from _turns(conn, viewer, provider, conv, adapter, parity.on(conn, viewer["id"]), **turn_kw)
    finally:
        posture.finish_turn(conn, conv["id"], viewer["id"])


# ---------------------------------------------------------------- list / read back
def list_conversations(conn, user_id: int, limit: int = 30) -> list[dict]:
    return conn.execute("""SELECT id, title, state, created_at, updated_at FROM ai_conversations
                           WHERE user_id = %s ORDER BY updated_at DESC LIMIT %s""", (user_id, limit)).fetchall()


def conversation_view(conn, user_id: int, conv_id: int, *, client=None, cap_header: str | None = None) -> dict:
    """For the frontend to reopen a conversation: text, tool names, images only as a count (image data is not returned), and writes still awaiting confirmation."""
    conv = _conversation(conn, user_id, conv_id)
    allowed_open = capabilities.allowed_open_pages_for(client) if client is not None else None
    allowed_actions = (
        frozenset(c.action_handler for c in capabilities.negotiated_caps(conn, user_id, client, cap_header)
                  if c.kind == "action" and c.action_handler) or None
        if client is not None else None
    )
    cards_of: dict[int, list] = {}
    for r in conn.execute("""SELECT message_id, card FROM ai_tool_calls WHERE conversation_id = %s AND user_id = %s
                             AND card IS NOT NULL ORDER BY id""", (conv_id, user_id)):
        c = r["card"]
        if allowed_open is not None and isinstance(c, dict):
            c = cards.sanitize_actions(c, allowed_open, allowed_actions=allowed_actions)
        cards_of.setdefault(r["message_id"], []).append(c)
    msgs = []
    for m in conn.execute("SELECT id, role, content, created_at FROM ai_messages WHERE conversation_id = %s AND user_id = %s"
                          " ORDER BY id", (conv_id, user_id)):
        if m["role"] == "tool":
            continue
        text = "".join(b.get("text", "") for b in m["content"] if b["type"] == "text")
        if m["role"] == "user" and text.startswith("[当前本地时间"):
            text = text.split("\n", 1)[1] if "\n" in text else ""
        msgs.append({"id": m["id"], "role": m["role"], "text": text, "created_at": m["created_at"],
                     "images": posture.image_count(m["content"]),
                     **({"notice": posture.notice()} if m["role"] == "user" and posture.is_posture(m["content"]) else {}),
                     "tools": [b["name"] for b in m["content"] if b["type"] == "tool_call"],
                     "cards": cards_of.get(m["id"], [])})
    last_asst = conn.execute("""SELECT id FROM ai_messages WHERE conversation_id = %s AND user_id = %s AND role = 'assistant'
                                ORDER BY id DESC LIMIT 1""", (conv_id, user_id)).fetchone()
    pending = _pending_payload(conn, user_id, last_asst["id"]) if last_asst else []
    if parity.on(conn, user_id):   # also conversations from before the flag
        msgs = [{**m, "text": naming.scrub(m["text"], output=True)} if m["role"] == "assistant" else m for m in msgs]
        pending = [{**p, "summary": naming.scrub(p["summary"], output=True)} for p in pending]
    return {"id": conv["id"], "title": conv["title"], "state": conv["state"], "messages": msgs, "pending": pending}


def delete_conversation(conn, user_id: int, conv_id: int) -> bool:
    return conn.execute("DELETE FROM ai_conversations WHERE id = %s AND user_id = %s RETURNING id",
                        (conv_id, user_id)).fetchone() is not None
