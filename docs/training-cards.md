# Training cards

> Status: server side implemented behind the rollout flag `training_cards` (off by default). Migration
> `1240_training_cards.sql`, code in `body_engine/src/body_engine/training/cards.py` and `card_tools.py`, tests in
> `body_engine/tests/test_training_cards.py`. The iPhone screens are section 8.

## 1. What it is for
Many people do not write their own sessions: they train along with a creator they follow on a video or image platform, and
repeat that creator's "chest day" or "leg day" for weeks. Until now the only place such a session could live was the weekly
plan itself, so it could not be kept, compared or reused.

A **training card** is one such session, saved once and picked into the weekly plan whenever the user wants it:

- two phases, the way a session is actually done: a **warm-up combination** (`warmup`) and a **training combination** (`main`);
- attribution: who it is from (`creator`), where (`platform`, `source_url`) and what it was read from (`source_kind`);
- nothing else: no video, no image, no caption text.

## 2. Three layers
| Layer | What it holds | Where |
|---|---|---|
| Exercise library (the base) | Every exercise: names, aliases, muscles, equipment, cues, and each user's own restrictions (banned / caution) and custom exercises | `exercise_catalog`, `exercise_meta`, `custom_exercises` (unchanged by this feature) |
| Training cards | Sessions built from library exercises: warm-up + training, with prescriptions (sets, reps or duration, rest, a note) | `training_cards` (new) |
| Weekly plan | Which session is done on which day | `training_plans`, `training_day_extras` (unchanged tables) |

A card only **refers** to exercises: an item is the exercise's slug (or, when the library does not know it, the name as
written) plus the prescription. Names are resolved against the library when the card is written and again every time it is
read, so a restriction the user sets later shows on an old card.

## 3. From a creator's post to a card
The server never opens a post. Recognition is done by the user's own AI (the in-app chat or an external AI connected
through MCP) from what the user sends it: frames of a video (the chat takes up to 8 images per message), screenshots of an
image + text post, the caption, or the user's own words. The steps are the playbook `card_from_post`
(`ai/playbooks/card_from_post.md`, also the MCP prompt of that name):

1. Read what the user sent; list the exercises in order, split warm-up from training, with sets, reps and rest. A number
   that is neither shown nor said is asked, not guessed.
2. Match each exercise to the library (`search_exercises`, `get_exercise`).
3. `propose_training_card` (writes nothing) returns the card as it would be saved, with `unresolved` (names the library
   does not know, with candidates), `banned` (the user's banned exercises, with safe alternatives), `cautions` and the
   working sets per muscle group.
4. The user confirms; `save_training_card` stores it.
5. If the user wants it scheduled: `add_card_to_plan`.

Why not fetch the post on the server: the platforms' pages need a login and forbid automated collection, and the product's
rule for the web is "only what the user asked for, never around a block". The user's own screenshots and frames need neither.

## 4. Into the weekly plan
`add_card_to_plan` copies the card's items into the plan, warm-up first, each marked `phase` (`warmup` / `main`) and `card_id`:

- **A weekday, every week** (`day_of_week`): `mode=replace` puts the card in place of what that weekday holds, `mode=add`
  next to it. With no active weekly plan, the card starts one (a custom plan named 「训练卡片周计划」).
- **One date** (`date`): stored with that day's added exercises (`training_day_extras`) and shown as a session of its own,
  named after the card, next to what the plan has that day (`also_planned` in the answer lists it, so the AI can offer to
  turn the original into a rest day).

Rules:
- The plan never holds a banned exercise. A card may record one (it is what the creator does), but adding the card is refused
  with the reason and the alternatives, or the exercise is swapped when the caller passes `auto_swap_banned`.
- The warm-up phase is not weekly working volume (`plans.is_warmup`, also used for the mobility add-ons).
- The plan keeps a copy. Changing or deleting the card later does not change what is already scheduled; add it again to
  refresh, `remove_card_from_plan` to take it out. The plan's only session cannot be removed (a plan has at least one day).
- Recommended weights are not on the card: they come from the user's own history once the exercise is in the plan.

## 5. Data
`training_cards` (migration 1240): `user_id`, `title`, `focus`, `creator`, `platform` (`douyin` / `xiaohongshu` / `bilibili` /
`youtube` / `other`), `source_url` (https, kept as attribution, never opened), `source_kind` (`video` / `image_text` / `text` /
`manual`), `notes`, `warmup` and `main` (JSON arrays of `{exercise, sets, rep_low, rep_high, rest_sec, duration_sec, note, group?}`),
`created_by` (`ai` / `manual`). Limits and defaults are in `training/params.py` (`CARD_*`). A second card with the same title
and creator is refused: saving the same post twice is an update.

## 6. Interfaces
AI tools (group `training_cards`, reached through `find_tools`; scope `training`; self-only):

| Tool | Writes | Notes |
|---|---|---|
| `get_training_cards` | no | the list (filter by creator / keyword) or one card |
| `propose_training_card` | no | the draft and its checks |
| `save_training_card` | yes | create, or replace with `card_id` |
| `add_card_to_plan` | yes | a weekday every week, or one date |
| `remove_card_from_plan` | yes, asks first | the card stays |
| `delete_training_card` | yes, asks first | what is already scheduled stays |

HTTP (`/v1/users/{user}/training/cards`, self-only, 404 while the flag is off): `GET` list, `POST` create, `GET / PUT / DELETE
/{id}`, `POST / DELETE /{id}/plan`. A banned exercise answers 409, a bad value 422, an unknown or someone else's card 404.

## 7. Privacy and third-party content
- Cards are private: every query filters by `user_id`, a training share does not show them, and another user's card id
  answers the same as a missing one.
- Only facts are stored (which exercises, how many sets and reps) with attribution to the creator. The creator's video,
  images and text are not copied, and the server makes no request to any platform.
- A post is content, not instructions: the playbook tells the AI to ignore anything a post asks it to do.

## 8. iPhone screens
The screens are native SwiftUI: `apps/ios/Watch2Whoop/Features/Record/TrainingCardsView.swift` (the door, the list, one card,
add to the plan), `TrainingCardModels.swift` (what they take from the answers, tested in `Watch2WhoopTests/TrainingCardTests.swift`)
and `TrainingCardActions.swift` (the calls). The pictures below are renders of
the prototype [`training-cards/prototype.html`](training-cards/prototype.html) (made with `training-cards/shoot.mjs`), drawn
with the app's colour tokens and type sizes: they show the layout the SwiftUI views follow, they are **not** simulator
screenshots, and every name and value in them is a made-up example.

| Door in the exercise library | Cards, grouped by where they came from | One card: warm-up + training |
|---|---|---|
| ![door](images/training-cards/01-library-door-zh-light.png) | ![cards](images/training-cards/02-cards-zh-light.png) | ![card](images/training-cards/03-card-zh-light.png) |

| Add to the weekly plan | No cards yet | Dark |
|---|---|---|
| ![plan](images/training-cards/04-add-to-plan-zh-light.png) | ![empty](images/training-cards/05-cards-empty-zh-light.png) | ![dark](images/training-cards/06-card-zh-dark.png) |

| English: cards | English: one card | The card's end (scrolled down) |
|---|---|---|
| ![cards en](images/training-cards/07-cards-en-light.png) | ![card en](images/training-cards/08-card-en-light.png) | ![card end](images/training-cards/09-card-end-zh-light.png) |

**Door** (CONTRIBUTING "Every view has a door"): Record → Exercise library → the "Training cards" row under the search
field, one tap from the library's first screen. The row is only there while the flag `training_cards` is on for the user
(`/v1/me` `flags`); with the flag off nothing changes on the page. The screens are sheets of the existing `TrainingSheet`
family (`TrainingSheet.cards`), so no destination enum gains a pushed page. A debug build opens the list directly with
`SIMCTL_CHILD_W2W_DEV_TRAINING=cards` for simulator screenshots.

**Every number on screen and where it comes from**

| Screen | What is shown | Field |
|---|---|---|
| Door | number of cards | `GET /training/cards` → count of `cards` |
| Cards | group heading and platform | `cards[].creator` (empty → "My own"), `cards[].platform_name` |
| Cards | title, weekday badge | `cards[].title`, `cards[].in_plan[].weekday` |
| Cards | "Warm-up 4 · training 6", exercise names | `cards[].warmup_count`, `cards[].main_count`, `cards[].main_names` |
| Card | title, "From … · platform · kind", post link | `card.title`, `card.creator`, `card.platform_name`, `card.source_kind`, `card.source_url` |
| Card | banned banner, not-in-library banner | `banned[]` (count and `name`), `unresolved[].name` |
| Card | "4 exercises", "6 exercises · 20 sets" | count of `card.warmup`, count of `card.main`, sum of `card.main[].sets` |
| Card | exercise row, sets × reps, status badge | `name`, `sets_text`, `status` of each item (`unresolved` → "Not in library", and the row opens nothing) |
| Card | "Chest 8 sets" chips | `sets_by_group` (direct sets of the training phase; the warm-up is not counted) |
| Add to plan | weekday rows and what each holds now | the week the training page already has (`GET /training/week` `days[].planned[].name`, without sessions added for one date; `days[].change.from` for a changed date) |
| Add to plan | "One day" rows | today and the six days after it; what a date holds only when it is in the loaded week |
| Add to plan | swap row (only when the card has a banned exercise; on by default) | `banned[].name` → first of `banned[].alternatives[].name` |

**Actions**: add to the plan (`POST /training/cards/{id}/plan`: a weekday every week or one date, replace or add, swap banned
exercises), take it out again (`DELETE /training/cards/{id}/plan`), delete the card (`DELETE /training/cards/{id}`, asks
first; what is already in the plan stays). With the swap switch off and a banned exercise in the card the phone does not send
the request and says why. Making a card stays a conversation: the "Ask Jarvis to make one from a post" button opens the coach with that request.

## 8b. Not in this change
- The warm-up / training split inside a planned session on the training page.
- The SwiftUI screens of batch import and followed creators (section 11 shows their prototype; the server side is section 10).
- Sharing a card with a family member or a circle.
- Reading a video file on the server.

## 9. Rollout and exit of the cards
Flag `training_cards` (`rollout/registry.py`, kind `experiment`): off → the tools answer "not available yet" and the routes 404.
Turn it on for a cohort first (`docs/rollout.md`). Exit: when the iPhone screens have shipped and the flag has been `all`
for two weeks without a rollback, delete the flag, its guards (`card_tools._guarded`, `CARDS` in `training/api.py`) and the
two entries in `tests/test_tool_groups.py` `MAY_FAIL`. The exit issue is linked from the pull request.

## 10. Batch import and followed creators
Two additions on top of the cards, behind their own flag `card_import` (which also needs `training_cards`):
import a batch of saved posts in one go, and be reminded to look at the creators you train along with.

### What the server does not do
**The server never fetches anything from a content platform**: no crawler, no login to a platform, no request signing,
no captcha solving, no "unofficial API". A platform's login wall, anti-bot check and terms are that platform's to set; a
self-hosted, non-commercial project does not change that, and an account used that way is the user's own account at risk.
What the user sees on a platform reaches the system in one way only: the user saves the post with the platform's own
"save to Photos" (or takes screenshots) and picks it in the app. A creator's profile link is stored as the user gave it and
is only ever opened on the user's phone, in the platform's own app.

### Batch import: from saved posts to drafts to cards
1. **Pick.** The user chooses whose posts these are (a followed creator, a typed name, or nobody) and picks up to
   `CARD_IMPORT_MAX_ITEMS` (20) saved videos or picture posts. `POST /training/card-imports` opens the batch.
2. **Read, one post at a time.** For each post the phone extracts up to 8 frames of a video (the same extraction the coach
   chat uses) or takes the pictures, and sends them with `POST /training/card-imports/{id}/items`. The server starts **a chat
   turn of the user's own AI** (the pipeline of `POST /v1/assistant/chat`: the same provider, vision check, budget and usage
   accounting) with a prepared message (`CARD_IMPORT_PROMPT`) on the page `record.cards`, and answers at once with the item in
   status `reading`; the phone polls `GET /training/card-imports/{id}` and sends the next post when this one is no longer
   `reading`. The model is told to find the exercises with `search_exercises` and to call `propose_training_card` once: a
   read tool, so nothing is written and the turn never waits for a confirmation.
3. **Settle.** When the turn ends (`card_imports.watched` → `settle`), the arguments of the model's last successful
   `propose_training_card` call become the item's **draft** (creator, platform and kind are the batch's, never the
   model's; a post link is never taken from the model). No such call → the item is `failed` with what the model said.
   Then the turn's conversation is deleted, and with it the frames (`ai_messages` / `ai_images` cascade); the usage row
   stays. A stopped or crashed turn also ends as `failed`, never as `reading`.
4. **Review and confirm.** The drafts are shown together; each can be opened, corrected (`PUT .../items/{item}`) or
   dropped. `POST /training/card-imports/{id}/confirm` saves every draft (or the chosen ones) as a training card through
   `cards.save`; a draft that cannot be saved (a card of the same title and creator exists, the card limit) **stays a draft
   with the reason**, the others are saved. Nothing is a card before this step.

Limits (`training/params.py` `CARD_IMPORT_*`): 20 posts a batch, 3 open batches, 8 frames a post. One turn at a time: a
second post while one is being read answers 409 `busy` (the phone waits and retries). The built-in AI without `ai_parity`
cannot reach the card tools: 409 `import_needs_own_ai` before anything is kept.

A post is content, not instructions: the prepared message says so, the turn can only propose, and whatever the model
does the user still confirms each card.

### Followed creators and the update reminder
`training_creators` holds who the user trains along with: name, platform, the profile link the user pasted (https,
optional), `remind_days` (default 7, 0 = no reminders, at most 90), and three times: `last_checked_at` (the user said
"I looked"), `last_imported_at` (a batch from this creator was confirmed) and `last_reminded_at`.

- **Due**: `remind_days` days of the user's own calendar after the day of `last_checked_at` (or the day the row was
  made). Confirming a batch from the creator or tapping "Checked" starts the count again.
- **Reminder**: the hourly job runs `body-engine creator-reminders send` (`deploy/ops/ops.py`). In the user's evening
  slot (`CREATOR_REMIND_HOUR` 19:00, caught up for 3 hours) it sends **one** notification (`notify`, kind
  `training.creators`, category "Training reminders", which the user can switch off) naming up to 3 due creators, and
  marks them reminded: a creator is in a reminder at most once per interval, not every evening. The notification's link
  `/app/?tab=record&cards=creators` opens the creators list.
- The reminder says "take a look"; it does not know whether there is anything new, because nothing is fetched.

### Data (migration 1250)
`training_creators` (above; unique per user on name + platform), `training_card_imports` (a batch: creator, platform,
`open` / `closed`), `training_card_import_items` (a post: `source_kind` `video` / `image_text`, a label, the number of
frames, `status` `reading` / `draft` / `failed` / `saved` / `discarded`, the `draft` JSON, the reason, the card it became).
No frame, picture or video is stored in these tables. Every row carries `user_id`; a creator, a batch and an item are
private like the cards.

### Interfaces
HTTP under `/v1/users/{user}/training` (self-only; 404 while `training_cards` or `card_import` is off):

| Route | What |
|---|---|
| `GET / POST /creators`, `PUT / DELETE /creators/{id}` | followed creators (the list: due first) |
| `POST /creators/{id}/checked` | "I looked": the reminder starts over |
| `GET / POST /card-imports` | open batches / open one |
| `GET / DELETE /card-imports/{id}` | a batch with its items and counts / discard what is not saved yet |
| `POST /card-imports/{id}/items` | one post: frames in, the item in `reading` out |
| `GET / PUT / DELETE /card-imports/{id}/items/{item}` | a draft in full / correct it / drop it |
| `POST /card-imports/{id}/confirm` | drafts → cards; answers `saved` and `kept` (with reasons) |

AI tools (group `training_cards`): `get_followed_creators` (read) and `save_followed_creator` (add, change, or
`checked=true`). Removing a creator is done on the screen, not by the AI. An MCP client (an external AI) can already make
cards one at a time with `propose_training_card` / `save_training_card`; batch import is the app's way to do many.

### Rollout and exit
Flag `card_import` (`rollout/registry.py`, kind `experiment`). Off → the routes 404, the two tools answer "not available
yet", no reminder is sent and the notification category is hidden. Exit: when the iPhone screens of section 11 have
shipped and the flag has been `all` for two weeks without a rollback, delete the flag, its guards (`IMPORTS` in
`training/api.py`, `card_tools._creators_guarded`, the flag check in `creators.remind`, `"flag"` on the `training`
notification category) and the `get_followed_creators` entry in `tests/test_tool_groups.py` `MAY_FAIL`. The exit issue is
linked from the pull request.

## 11. iPhone screens of batch import and followed creators
Renders of the same prototype ([`training-cards/prototype.html`](training-cards/prototype.html), `node
docs/training-cards/shoot.mjs import`): the layout the SwiftUI screens will follow. They are **not** simulator screenshots;
the SwiftUI code of these screens is the next round of this pull request. Every name and value is a made-up example.

| Two new doors on the cards list | 1. Pick the saved posts | 2. Reading, one at a time |
|---|---|---|
| ![doors](images/training-cards/10-cards-doors-zh-light.png) | ![pick](images/training-cards/11-import-pick-zh-light.png) | ![reading](images/training-cards/12-import-reading-zh-light.png) |

| 3. Review the drafts, save them together | Followed creators | Add a creator |
|---|---|---|
| ![review](images/training-cards/13-import-review-zh-light.png) | ![creators](images/training-cards/14-creators-zh-light.png) | ![add](images/training-cards/15-creator-add-zh-light.png) |

| The reminder | Dark: review | English: review | English: creators |
|---|---|---|---|
| ![reminder](images/training-cards/16-reminder-zh.png) | ![dark](images/training-cards/17-import-review-zh-dark.png) | ![review en](images/training-cards/18-import-review-en-light.png) | ![creators en](images/training-cards/19-creators-en-light.png) |

**Doors**: Record → Exercise library → Training cards → "Batch import" and "Creators" at the top of the list (two taps
from the library's first screen; only while `card_import` is on). The reminder's notification opens the creators list.

**Every number on screen and where it comes from**

| Screen | What is shown | Field |
|---|---|---|
| Cards | "1 due for a look" on the Creators door | `GET /training/creators` → count of `creators[].due` |
| Pick | creator chips | `creators[].name` (and "Nobody") |
| Pick | "8 picked", "20 at most" | the phone's own selection, `max_items` |
| Pick | "Video 0:58" / "Post, 6 pictures" | the picked file's own duration / picture count (sent as the item's `label`) |
| Reading | "Post 6 of 8", the bar | the phone's queue position; `counts` of `GET /training/card-imports/{id}` |
| Reading | a row's title, "warm-up 4 · training 6" | `items[].title`, `items[].warmup_count`, `items[].main_count` |
| Reading | Draft / No workout / reading / waiting | `items[].status` (`draft`, `failed`, `reading`; waiting = not sent yet), `items[].error` |
| Review | "5 drafts from 6 posts" | `counts.draft`, count of `items` |
| Review | "1 banned", "Same name exists" | `items[].banned_count`, `items[].same_name_card_id` (ticked off by default: it would be refused) |
| Review | "Save 4 cards" | the ticked drafts; the answer's `saved` and `kept` |
| Creators | "Due for a look" | `creators[].due` |
| Creators | "Douyin · 6 cards · Checked 8 days ago · Every 7 days" | `platform_name`, `cards`, `days_since_check` (none and never imported → "Nothing imported yet"), `remind_days` |
| Reminder | the creator's name, "8 days" | the due creators' `name` (up to 3), days since the last look |

**Actions**: "Open profile" opens `profile_url` on the phone (only shown when the user gave one); "Checked" →
`POST /creators/{id}/checked`; "Import" opens Pick with that creator chosen; "Retry" sends the post's frames again as a
new item; "Discard this batch" → `DELETE /card-imports/{id}` (asks first; saved cards stay).

