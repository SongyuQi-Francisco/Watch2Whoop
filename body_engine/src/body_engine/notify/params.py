"""Notification categories, merging and quiet-hours defaults (notify/, issue #175).

A kind is "<category>.<event>" or "<category>_<event>" (or just "<category>"). The category is what a user switches
on / off in the settings; declare a new one here in the same PR as the feature that sends it (notify() raises on an
unknown category, so a typo fails in tests). MERGED gives the text of a merged push per kind; kinds without one use DEFAULT_MERGED.
"""
from datetime import time

FEATURE = "notifications"   # rollout flag: the Today page list / settings, and whether pushes go out at all

# category -> label (zh, en), default on; "flag": the category only shows in the settings while that rollout flag is on for the user
CATEGORIES: dict[str, dict] = {
    "circle": {"zh": "圈子互动", "en": "Circle activity", "default": True},   # likes / comments on the training feed
    "system": {"zh": "系统消息", "en": "System", "default": True},
    "updates": {"zh": "每周更新", "en": "Weekly updates", "default": True},   # whatsnew/ (every Sunday evening)
    "training": {"zh": "训练提醒", "en": "Training reminders", "default": True, "flag": "card_import"},   # training/creators.py: look at a followed creator's profile for new posts
    "ai_card": {"zh": "Jarvis 额度卡", "en": "Jarvis allowance cards", "default": True, "flag": "ai_cards"},   # ai/quota_cards.py (#182)
}

# Same kind to the same person within MERGE_MINUTES while unread: one notification on the phone, updated in place
# (apns-collapse-id), the text becomes a count; only the first one makes a sound. {n} = people (distinct
# data["actor_id"]) or, without actors, notifications.
MERGE_MINUTES = 30
MAX_PUSHES_PER_WINDOW = 10      # after this many updates in one window the rest stay in-app only
MERGED: dict[str, tuple[str, str]] = {
    "circle.like": ("{n} 个人给你点了 ❤️", "{n} people ❤️ your workout"),          # friends/feed.py (#176)
    "circle.comment": ("{n} 个人评论了你的训练", "{n} people commented on your workout"),
    "circle.joined": ("{n} 个人加入了你的圈子", "{n} people joined your circle"),                  # friends/notes.py (#359)
    "circle.invite_accepted": ("{n} 个人接受了你的邀请", "{n} people accepted your invite"),
    "circle.invite": ("{n} 个人邀请你加入圈子", "{n} people invited you to a circle"),
}
DEFAULT_MERGED = ("{n} 条新的{label}", "{n} new · {label}")
MERGED_BODY = ("点开查看", "Tap to see them")

# Quiet hours in the user's time zone (no push, the in-app list still gets it). start > end wraps midnight.
QUIET_ENABLED = True
QUIET_START = time(23, 0)
QUIET_END = time(7, 0)

LIST_LIMIT = 50                 # notifications per page of the list
KEEP_DAYS = 90                  # older notifications are deleted by prune()
MAX_TITLE = 120
MAX_BODY = 400
MAX_URL = 300
MAX_DATA_BYTES = 2000
