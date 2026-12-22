# Follow-along training (training cards)

> Status: implemented behind the rollout flag `training_cards` (off by default). Server: migrations
> `1240_training_cards.sql` and `1245_training_card_plans.sql`, code in `body_engine/src/body_engine/training/cards.py`,
> `card_plans.py` and `card_tools.py`, tests in `body_engine/tests/test_training_cards.py` and `test_card_plans.py`.
> iPhone: the screens of section 8 (redesigned on 2026-12-13: the entry is the creators the user follows, not the exercise
> library) are built in SwiftUI under `apps/ios/Watch2Whoop/Features/Record/` (`FollowPage`, `TrainingCardsView`,
> `CardExplainView`, `TrainingClipStore`), tests in `TrainingCardTests`. Getting a creator's posts in and cutting the clips
> is the next pull request (section 8b); until it lands a combo has cues but no clip. The pictures in section 8 are
> prototype renders, not simulator screenshots.

## 1. What it is for
Many people do not write their own sessions: they train along with a creator they follow on a video or image platform, and
repeat that creator's "chest day" or "leg day" for weeks. Until now the only place such a session could live was the weekly
plan itself, so it could not be kept, compared or reused.

A **training card** is one such session, saved once and picked into the weekly plan whenever the user wants it. On screen
it is called a **combo** (训练组合):

- two phases, the way a session is actually done: a **warm-up combination** (`warmup`) and a **training combination** (`main`);
- attribution: who it is from (`creator`), where (`platform`, `source_url`) and what it was read from (`source_kind`);
- for each exercise, how the creator explains it: a short cue, and on the phone the part of the user's saved video that
  shows it (section 3b);
- on the server nothing else: no video, no image, no caption text.

What the user sees is organised around people, not around the library (section 8):

- **Creators** (跟练博主): each creator's combos by body part, and their **plans** (how many days a week, which combo in
  which order). Following a plan puts its combos on weekdays.
- **My combos** (我的组合): the user's own, made by telling the AI what to put together ("the incline press and bench press
  from A's push day with B's lat pulldown and row"), never by searching the library.
- The exercise library stays the base layer underneath (names, muscles, restrictions); it is no longer the way in.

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

## 3b. The creator's explanation, per exercise
A combo row is only useful mid-session if one tap shows how the creator does that exercise. Two parts:

- **Cue** (text, on the server): one or two short lines per exercise, written by the AI in its own words from what the
  video shows or says (`note` of the item, 120 characters). Facts about how to do the movement, not the creator's script.
- **Clip** (media, on the phone only): when the card is read from a video the user saved to Photos, the AI also returns
  for each exercise the seconds of the video that show it (`clip_start_sec`, `clip_end_sec`); the phone cuts that part out
  of the saved video and keeps it in the app's own storage, with a still for the row. For a picture post it keeps the
  picture that shows the exercise (`media_index`). The server stores the two numbers, never the media. A phone without
  the clip (a new phone, a card made from text) shows the cue and the link to the post instead. A combo that is saved and
  a clip that plays on this phone are two things: when the numbers are there and the clip is not, the app says so and the
  user can pick the video again (section 11, "When a clip is missing").

An item of the user's own combo that was taken from a creator's combo keeps where it came from (`from_card_id`), so the
phone shows the same clip and the same credit.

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

**Following a creator's plan** is the same operation several times: each of the plan's combos goes to its weekday with
`mode=replace`, days the plan leaves out become rest days, and the weekly plan records which creator plan it follows. The
user can move a combo to another day before confirming, and switch to another plan later.

## 5. Data
`training_cards` (migration 1240): `user_id`, `title`, `focus`, `creator`, `platform` (`douyin` / `xiaohongshu` / `bilibili` /
`youtube` / `other`), `source_url` (https, kept as attribution, never opened), `source_kind` (`video` / `image_text` / `text` /
`manual`), `notes`, `warmup` and `main` (JSON arrays of `{exercise, sets, rep_low, rep_high, rest_sec, duration_sec, note, group?}`),
`created_by` (`ai` / `manual`). Limits and defaults are in `training/params.py` (`CARD_*`). A second card with the same title
and creator is refused: saving the same post twice is an update.

Added with the redesign:
- item fields `clip_start_sec`, `clip_end_sec`, `media_index`, `from_card_id` (section 3b), inside the same JSON arrays
  (`plans.CARD_ITEM_MARKS`; no schema change). They are copied into the weekly plan with the item, so today's session
  knows which combo an exercise came from;
- `training_card_plans` (migration 1245): `user_id`, `creator`, `platform`, `name`, `notes`, `days` (JSON: ordered
  `{card_id, day_of_week?}`, 1 to 7 entries), `followed_plan_id` + `followed_at` (the weekly plan written when the user
  followed it; the creator's plan reads as "following" only while that weekly plan is the active one). Days a week
  (`per_week`) is the length of `days`, not a column. A creator's plan is read from a post the same way a card is, or put
  together by the AI from that creator's combos; each day is one of the user's own cards;
- a creator is not a table here: the list is the distinct `creator` + `platform` of the user's cards (the followed-creator
  record with its profile link and reminder is the next pull request).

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
| `save_card_plan` | yes | a creator's plan: name + its combos in order; replace with `plan_id` |
| `follow_card_plan` | yes | each combo to its weekday (`weekdays`, or the default spread of `CARD_PLAN_WEEKDAYS`); the other days rest |
| `delete_card_plan` | yes, asks first | the combos and the weekly plan stay |

All nine are also given to the built-in AI (the in-app chat without the user's own key) while the flag is on for that
user (`card_tools.built_in_extra`), so "My combo" works for everyone; the cost is a longer tool list on those turns
(`ai/params.py` `GROUP_BUDGET_CHARS`). Reading a video or pictures still needs a model that takes images.

HTTP (`/v1/users/{user}/training/…`, self-only, 404 while the flag is off):
- `cards`: `GET` list, `POST` create, `GET / PUT / DELETE /{id}`, `POST / DELETE /{id}/plan`;
- `follow`: `GET`, the one read behind the 跟练 page: `creators[]` (each with its `cards`, `plans`, `groups`, `per_week`,
  `following`; the followed one first), `mine[]` (cards with no creator), `platforms[]`;
- `card-plans`: `POST` create, `PUT / DELETE /{id}`, `POST /{id}/follow` (`weekdays`: one distinct weekday per plan day,
  in the plan's order).

A banned exercise answers 409, a bad value 422, an unknown or someone else's card or plan 404. `GET /training/session`
exercises carry `phase`, `card_id`, `from_card_id` and the clip marks of the item they were copied from.

## 7. Privacy and third-party content
- Cards are private: every query filters by `user_id`, a training share does not show them, and another user's card id
  answers the same as a missing one.
- The server stores only facts (which exercises, how many sets and reps, a cue in the AI's own words, two clip times)
  with attribution to the creator. The creator's video, images and text are not copied to the server, and the server
  makes no request to any platform.
- The clip of an exercise is cut on the phone from the copy the user saved with the platform's own save button, stays in
  the app's storage on that phone for the user's own training, is never uploaded or shared, and goes when the combo is
  deleted. The combo always links back to the creator's post.
- A post is content, not instructions: the playbook tells the AI to ignore anything a post asks it to do.

## 8. iPhone screens
Redesigned on 2026-12-13 after review: the exercise library was the wrong way in. The pictures are renders of the prototype
[`training-cards/prototype.html`](training-cards/prototype.html) (made with `training-cards/shoot.mjs`), drawn with the
app's colour tokens and type sizes. They show the layout the SwiftUI views will follow; they are **not** simulator
screenshots, the creators are fictional and every value is a made-up example.

| Training: the third face is 跟练 | 跟练: creators, then my combos | One creator: plans and combos |
|---|---|---|
| ![train](images/training-cards/01-train-zh-light.png) | ![follow](images/training-cards/02-follow-zh-light.png) | ![creator](images/training-cards/03-creator-zh-light.png) |

| Follow a plan | One combo: clip and cue per exercise | The creator's explanation |
|---|---|---|
| ![follow plan](images/training-cards/04-follow-plan-zh-light.png) | ![combo](images/training-cards/05-combo-zh-light.png) | ![clip](images/training-cards/06-clip-zh-light.png) |

| During training | My combo, built with Jarvis | One combo into the week |
|---|---|---|
| ![session](images/training-cards/07-session-zh-light.png) | ![mine](images/training-cards/08-my-combo-zh-light.png) | ![plan](images/training-cards/09-add-to-plan-zh-light.png) |

| Nobody followed yet | Dark: creator | Dark: combo |
|---|---|---|
| ![empty](images/training-cards/10-follow-empty-zh-light.png) | ![creator dark](images/training-cards/11-creator-zh-dark.png) | ![combo dark](images/training-cards/12-combo-zh-dark.png) |

| English: 跟练 | English: creator | English: combo |
|---|---|---|
| ![follow en](images/training-cards/13-follow-en-light.png) | ![creator en](images/training-cards/14-creator-en-light.png) | ![combo en](images/training-cards/15-combo-en-light.png) |

**Structure**

| Screen | What it is | Door |
|---|---|---|
| 跟练 (Follow along) | The creators (name, platform, combos, days a week, body parts, "Following" on the one whose plan the week follows), then "My combos", then "Ask Jarvis to build a combo". A quiet last row keeps the exercise library reachable (restrictions and custom exercises are managed there) | Record → Training → the third face, which was "Library" (one tap). Only while the flag `training_cards` is on; with it off the face is the library as before |
| Creator | Their plans (name, days a week, order), their combos filtered by body part; a combo shows the weekday it is planned on | a creator card on 跟练 |
| Follow a plan | The plan's combos on weekdays, each day changeable, the swap for banned exercises, one button | a plan row on the creator screen |
| Combo | Where it is from, the post link, warm-up and training; each exercise with its still, cue, sets × reps and restriction badge; "Add to weekly plan" pinned at the bottom | a combo row (creator screen, My combos) |
| Explanation | The clip (played from the phone's own copy; "Pick the original video" when it is missing, section 11), the sets, rest and cues of the row that was tapped (an exercise can be in the warm-up and in the training, with one clip for both), "Open the post", "Library entry" | an exercise row of a combo; and during training, the first row of the set editor |
| During training | Today's session names the creator it follows; an exercise that came from a combo shows its still, and its set editor opens with "Watch the creator's clip" | Record → Training → the set ring (as today) |
| My combo | The Jarvis chat with the request prefilled; Jarvis shows the draft in the conversation (`propose_training_card`) and saves it only after the user says yes | "Ask Jarvis to build a combo" on 跟练 |
| Add to weekly plan | One combo to a weekday every week or to one date (unchanged from the first version) | "Add to weekly plan" on a combo |

**What changed in the app** (built; the first version's list page and its door on the library page are gone):
- `TrainingRoot`: the third face is 跟练 while the flag is on (`RecordRoute.follow` → `FollowPage`, listed in
  `apps/ios/reachability.json`); the library page keeps a door from the last row of 跟练, and is the face itself while the
  flag is off.
- The creator, combo and explanation screens are sheets of the `TrainingSheet` family (`.creator`, `.combo`, `.explain`;
  views `CreatorView`, `FollowPlanView`, `TrainingCardView`, `CardExplainView`, `CardToPlanView`).
- `TrainingClipStore`: the phone-side store of clips and stills (`training-clips/<card id>/` in the account's own
  folder, removed with the card and pruned against the server's list); nothing in it is uploaded. The
  explanation page plays the clip when the phone has one and otherwise shows the cue and the link to the post. What
  writes it is the import (section 10) and picking the video again (section 11).
- The session page names the creator it follows, and the set editor of an exercise that came from a combo opens with
  "Watch the creator's clip" (`PlannedExercise.explainCardId`).
- "Ask Jarvis to build a combo" opens the Jarvis chat with the request prefilled; the built-in AI has the card tools
  (section 6).

**Every number on screen and where it comes from**

| Screen | What is shown | Field |
|---|---|---|
| Face | creators count, who is followed | `GET /training/follow` → count of `creators`, the one with `following` |
| 跟练 | creator card: platform, "6 combos · 4 days a week", body parts | `creators[].platform_name`, `.cards`, `.per_week` (of the followed or first plan), `.groups` (union of the cards' `sets_by_group` keys) |
| 跟练 | my combos: title, weekday badge, "From A and B" | cards with no `creator`: `title`, `in_plan[].weekday`, distinct creators of the items' `from_card_id` |
| Creator | plan rows | `plans[].name`, `.per_week`, `.days[]` (card titles), `.following` |
| Creator | combo rows | `cards[].title`, `.groups`, `.warmup_count`, `.main_count`, `.in_plan[].weekday` |
| Combo | title, "From … · platform · kind", post link | `card.title`, `card.creator`, `card.platform_name`, `card.source_kind`, `card.source_url` |
| Combo | banned banner, not-in-library banner | `banned[]` (count and `name`), `unresolved[].name` |
| Combo | exercise row: cue, sets × reps, badge | `note`, `sets_text`, `status` of each item |
| Explanation | clip length and position | the phone's clip for `card.id` + item position (`clip_start_sec`..`clip_end_sec` of the saved video) |
| Explanation | sets, rest, cues | `sets_text`, `rest_sec`, `note` |
| Add to plan / Follow a plan | weekday rows and what each holds now | `GET /training/week` `days[].planned[].name`; the plan's `days[]` |

**Actions**: follow a plan (`POST /training/card-plans/{id}/follow`), add one combo to the plan and take it out
(`POST` / `DELETE /training/cards/{id}/plan`), delete a combo (asks first; what is in the plan stays). Making a combo is a
conversation with Jarvis; getting a creator's posts in is sections 10 and 11 (flag `card_import`).

## 8b. Not in this change
- Simulator screenshots of the screens of sections 8 and 11 (their pictures are renders of the prototype).
- A deep link from the reminder's notification straight to 跟练 (it lands on the Record tab).
- Sharing a card with a family member or a circle.
- Reading a video file on the server.

## 9. Rollout and exit of the cards
Flag `training_cards` (`rollout/registry.py`, kind `experiment`): off → the tools answer "not available yet" and the routes 404.
Turn it on for a cohort first (`docs/rollout.md`). Exit: when the iPhone screens have shipped and the flag has been `all`
for two weeks without a rollback, delete the flag, its guards (`card_tools._guarded`, `CARDS` in `training/api.py`) and the
two entries in `tests/test_tool_groups.py` `MAY_FAIL`. The exit issue is linked from the pull request.

## 10. Getting a creator's posts in, and followed creators
Two additions on top of the cards, behind their own flag `card_import` (which also needs `training_cards`): bring a
creator's posts in with little work (the post's link plus the copy the user saved), and be reminded to look at the
creators you train along with. Redesigned on 2026-12-13 with section 8: a post is added under its creator, one at a time
or several in a row, and each exercise gets its clip. The server (batch, items, drafts, confirm, the link route, the
clip seconds) and the iPhone screens (section 11) are both in this change.

### What the system does not do
**Nothing gets around a platform's block**: no crawler, no login to a platform, no request signing, no captcha solving,
no "unofficial API", no parser of a platform's video address. A platform's login wall, anti-bot check and terms are that
platform's to set; a self-hosted, non-commercial project does not change that, and an account used that way is the
user's own account at risk. A creator's profile link is stored as the user gave it and is only ever opened on the user's
phone, in the platform's own app.

### A post by its link
The user pastes the post's link (Share → Copy link in the platform's app). It is kept on the combo (`source_url`), so one
tap during training goes back to the creator's post, and it tells two saves of the same post apart.

What can be read from the link is decided by the product's existing web rule (`ai/web/fetch.py`, the rule the price
lookups follow), not by this feature: one page, on the user's request, `robots.txt` read first and obeyed, the request
says who it is, and a login wall, a bot check, a 401 / 403 / 429 means stop, with no retry and no other address. Where a
page answers (its text, its pictures), that is used as the caption. Checked on 2026-12-13: Xiaohongshu's `robots.txt`
does not allow it, and Douyin's post pages need a login and signed requests. So for these two the link gives attribution
only, and the screen says so and asks for the saved copy. `POST /training/card-imports/link` answers which platform a
link belongs to (`CARD_PLATFORM_HOSTS`) and `read`: `not_read` for these two platforms without any request being
made, `ok` with the page's title and text where the web rule let the server read the page, `blocked` / `failed` / `off`
otherwise. Only https links are taken.

**The video itself comes from the copy the user saved** with the platform's own Save button (which also respects a
creator who switched downloads off). The screen opens the system's photo picker (newest first, so after "Share → Save" in
the platform's app the post is at the top; no Photos permission is asked for); a picture post is its saved pictures,
picked together.

### Reading a saved video, and the clips
On the phone, before anything is sent (`CardImportMedia`):
- **Frames**: one every `CARD_IMPORT_FRAME_SECONDS` (2 s; stretched for a long video), each with its time burned into the
  corner, laid out as contact sheets of `CARD_IMPORT_SHEET_TILES` (12) so that the 8 images an item may carry cover the
  whole video (the first version sent 8 single frames);
- **Speech to text**: the voice-over is transcribed on the phone (`SFSpeechURLRecognitionRequest` with
  `requiresOnDeviceRecognition`; the audio never leaves the phone) into lines `[m:ss] text`, sent as `transcript`
  (at most `CARD_IMPORT_MAX_TRANSCRIPT` characters). A switch on the screen turns it off; without the permission or the
  on-device model for the language the import goes on from the frames alone.

The AI's draft then carries, for each exercise, the cue and `clip_start_sec` / `clip_end_sec` (section 3b; both ends or
neither, at most `CARD_MAX_CLIP_SEC`, marks past the video's end are dropped). The review screen shows the range
per exercise and lets the user move it. **When the draft is kept as a combo**, the phone cuts those parts out of the
saved video into the app's storage (`TrainingClipStore`), with a still each and the first frame as the combo's cover; for
a picture post the picture that shows an exercise (`media_index`) is kept as its still. Nothing of the video is uploaded
beyond the frame sheets of the one reading turn, which are deleted with the turn as before. The temporary copy of the
picked video is deleted when the import screen goes: a draft that is opened later (from "Drafts read earlier") is kept
as a combo without clips, and the app says how many are missing and where to get them back. Each clip is read back after it
is cut; one that does not play, or a range that is not all inside the video, counts as missing and is never reported as kept.

### From saved posts to drafts to cards
1. **Pick.** On a creator's screen the user adds a post (its link, its saved video or pictures), and may add more in a
   row, up to `CARD_IMPORT_MAX_ITEMS` (20). `POST /training/card-imports` opens the batch for that creator.
2. **Read, one post at a time.** For each post the phone makes the frame sheets of a video or takes the pictures, and
   sends them with `POST /training/card-imports/{id}/items` (with the post's link, the video's length, the transcript
   and the page's text where there is one). The server starts **a chat
   turn of the user's own AI** (see "Which AI reads a post": the pipeline of `POST /v1/assistant/chat` with its budget and usage
   accounting) with a prepared message (`CARD_IMPORT_PROMPT`), and answers at once with the item in
   status `reading`; the phone polls `GET /training/card-imports/{id}` and sends the next post when this one is no longer
   `reading`. The model finds the exercises with `search_exercises` and calls `propose_training_card` once: a
   read tool, so nothing is written and the turn never waits for a confirmation. It can do nothing else (see "What the
   reading turn can do").
3. **Settle.** When the turn ends (`card_imports.watched` → `settle`), the arguments of the model's last successful
   `propose_training_card` call become the item's **draft** (creator, platform and kind are the batch's, never the
   model's; a post link is never taken from the model). No such call → the item is `failed` with what the model said.
   Then the turn's conversation is deleted, and with it the frames (`ai_messages` / `ai_images` cascade); the usage row
   stays. A stopped or crashed turn also ends as `failed`, never as `reading`.
4. **Review and confirm.** The drafts are shown together; each can be opened, corrected (`PUT .../items/{item}`) or
   dropped. `POST /training/card-imports/{id}/confirm` saves every draft (or the chosen ones) as a training card through
   `cards.save`; a draft that cannot be saved (a card of the same title and creator exists, the card limit) **stays a draft
   with the reason**, the others are saved. Nothing is a card before this step, and it adds a draft **once**: changes of a
   batch run one at a time, and a confirmation of the same `item_ids` that comes again (a second tap, a lost answer) is
   answered with the cards they already became, also after the batch closed.

Limits (`training/params.py` `CARD_IMPORT_*`): 20 posts a batch, 3 open batches, 8 frames a post. One turn at a time: a
second post while one is being read answers 409 `busy` (the phone shows it on that post).

A batch closes when a confirmation leaves no draft and nothing being read, or when it is discarded as a whole; dropping its
last draft leaves it open, for the next post. One that took all its posts and has no draft and nothing being read is **over**
all the same: the app opens a new batch instead of taking it up again, and when the limit of open batches is reached,
opening one first closes those (each locked, then looked at again). A batch with room left is never closed that way, even
with nothing to confirm in it: another phone may be sending it a post.

So three batches with room left and nothing in them could keep a fourth creator out. Only then, when opening a batch was
refused and `GET /card-imports` lists as many as its `max_open`, the app keeps the posts waiting and offers to end **one**
batch without a draft and without a post being read, named by its creator. The user's tap sends `confirm` with
`{"item_ids": []}` (the list has to be there: without it every draft is saved), which saves and drops nothing and closes the
batch only if it is still that empty; otherwise it stays open, and the page says so. Nothing is sent by itself afterwards:
the user taps 开始识别 again. With a draft or a post being read in all of them there is no button, only whose they are. A
phone whose batch was ended elsewhere keeps its post waiting and opens a new batch with the next tap.

### Which AI reads a post
**One the user set up themselves**, the one picked in 我 → AI 设置 (`ai/choice.py`), never the built-in Jarvis: a post is a
creator's pictures and words, and the user is told it goes to their own AI on their own bill. `card_imports.reader` decides
it, once, and the turn runs on exactly that provider (`chat.Errand`; it is not looked up a second time):

- The built-in AI answers 409 `import_needs_own_ai`, with or without `ai_parity`, also when it is only what is left while the
  user's own AI is switched off. `ai_parity` widens what the built-in AI can do in an ordinary chat, not this.
- An AI known not to read pictures, a subscription used in its own app and a month's budget that is used up are refused
  with the codes of the chat, before anything is kept.
- `GET /training/follow` carries `import.ai`: `{"ready": true, "key", "name", "model", "sees"}` (`sees` is `null` when it
  depends on the model of an OpenAI-compatible endpoint) or `{"ready": false, "code", "message"}`. The page names the AI before the user
  starts; the phone sends `key` back as `ai` with each post, and when another AI is in use by then the server
  answers 409 `import_ai_changed` and keeps nothing, so a post never goes to a service the page did not name. An app that
  does not send `ai` works as before.
- `key` stands for the provider **and the version of its settings**: its id and the time the settings were last saved
  (`ai_providers.updated_at`), e.g. `p:12:64e1f0c9a3b40`. The address, model, name or API key of a provider can be changed on another device
  while its id stays the same; the key the page has is then refused in the same way, and the message says that the settings
  may have changed. Any save of that AI's settings counts, the budget included: one more tap is asked for rather than one too few.
  Using the AI, or changing another one, does not change the key. The key holds nothing of the settings (no address,
  no API key, no hash of either), is opaque to the app, and is only for imports: elsewhere an AI is still named `p:<id>`. A
  key without a version (`p:12`) is refused the same way.

### What the reading turn can do
A post is content, not instructions, and may contain text that tells the model to do something. The prepared message says
so, but nothing depends on the model following it: the server holds the turn to `CARD_IMPORT_TOOLS`
(`search_exercises`, `propose_training_card`; both read).

- The model is only offered these two, and no web search, no page navigation, no cards on screen and no `find_tools`.
- Every call is checked again where it would run (`ai/chat.py`): a name outside the list, a write tool, or either of them
  reached through `run_read_tool` / `run_write_tool` is refused and nothing is written, whatever the model was shown.
- The system prompt is a short one of its own (`CARD_IMPORT_SYSTEM`), without the user's profile, long-term memory or numbers.

So before the user confirms there is no card, no change to the week and no memory from a post. This holds for the import
turn only: an ordinary chat with Jarvis, and an external AI over MCP, keep `save_training_card` and their other tools with the rules they
had.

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
frames, the post's link `source_url`, the video's length `duration_sec`, `status` `reading` / `draft` / `failed` /
`saved` / `discarded`, the `draft` JSON, the reason, the card it became).
No frame, picture or video is stored in these tables. Every row carries `user_id`; a creator, a batch and an item are
private like the cards.

### Interfaces
HTTP under `/v1/users/{user}/training` (self-only; 404 while `training_cards` or `card_import` is off):

| Route | What |
|---|---|
| `GET / POST /creators`, `PUT / DELETE /creators/{id}` | followed creators (the list: due first) |
| `POST /creators/{id}/checked` | "I looked": the reminder starts over |
| `GET / POST /card-imports` | open batches (and `max_open`, how many there may be) / open one |
| `POST /card-imports/link` | a pasted link: its platform, and the page's title and text where the web rule allows reading it |
| `GET / DELETE /card-imports/{id}` | `{"import": …}`: a batch with its items and counts / discard what is not saved yet |
| `POST /card-imports/{id}/items` | one post: frame sheets or pictures (+ `source_url`, `duration_sec`, `transcript`, `page_text`, `ai`) in, the item in `reading` out |
| `GET / PUT / DELETE /card-imports/{id}/items/{item}` | a draft in full / correct it (both `{"item": …}`) / drop it (`{"import": …}`, the batch as it is then) |
| `POST /card-imports/{id}/confirm` | drafts → cards, each once; answers `import` (the batch as it is then), `saved` and `kept` (with reasons). `item_ids`: only these; left out: every draft; empty: none, only closes a batch with nothing left |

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

## 11. iPhone screens of the import and followed creators
Renders of the same prototype ([`training-cards/prototype.html`](training-cards/prototype.html), `node
docs/training-cards/shoot.mjs import`), redesigned on 2026-12-13: the layout the SwiftUI screens follow. They are
**not** simulator screenshots (the workspace this was written in has no macOS; CI builds the app and runs its unit
tests). The creators are fictional and every value is a made-up example.

| 跟练 when a creator is due for a look | A creator: import a post, open the profile | One post: its link and the saved video |
|---|---|---|
| ![due](images/training-cards/20-follow-due-zh-light.png) | ![creator](images/training-cards/21-creator-import-zh-light.png) | ![add](images/training-cards/22-add-post-zh-light.png) |

| Reading: what runs on the phone, what the AI does | The draft, with each exercise's clip | Add a creator |
|---|---|---|
| ![reading](images/training-cards/23-reading-zh-light.png) | ![draft](images/training-cards/24-draft-zh-light.png) | ![creator add](images/training-cards/25-creator-add-zh-light.png) |

| The reminder | Dark: draft | English: one post | English: draft |
|---|---|---|---|
| ![reminder](images/training-cards/26-reminder-zh.png) | ![dark](images/training-cards/27-draft-zh-dark.png) | ![add en](images/training-cards/28-add-post-en-light.png) | ![draft en](images/training-cards/29-draft-en-light.png) |

**Built** (`apps/ios/Watch2Whoop/Features/Record/CardImport{Models,Media,Flow,Views}.swift`, tests
`CardImportTests.swift`, `CardImportReturnTests.swift`): the due mark on 跟练 and 「添加博主」 (`TrainingSheet.addCreator`), the creator's page (编辑 /
关注, the due banner, 导入新帖子, 去主页看看, 看过了，没有新的), 导入帖子 (`AddPostView`), 确认草稿 (`ImportDraftView`), one
exercise of a draft or a superset as a whole (`ImportRowEditView`: sets, reps, rest, the clip's start and end as m:ss, remove) and the creator's
form (`CreatorEditView`).

**Where the SwiftUI differs from the pictures**
- The saved video or pictures are picked with the system's `PhotosPicker` (one row, "选视频或图片") instead of a strip of
  recent videos drawn by the app: the strip would need full Photos access, the picker needs no permission.
- Reading is not a page of its own: each post is a row of 「这次导入」 on the same page, with its steps (frames, voice-over
  to text, the AI) shown under it while it is read, then 草稿 (opens the draft), 没认出来 with the reason, or 已存成组合.
  The posts waiting are the rows below it, so there is no "Next: n posts" line.
- The lists follow the server. Keeping or dropping a draft shows the batch of that very answer, so the draft leaves the list
  without another request; an answer that was asked for earlier and still has it as a draft does not bring it back. When the
  answer is lost, the phone asks what became of the draft before it says that it failed. A page opened on a draft that was
  decided on another phone says so and offers no retry. An answer the app cannot read is shown as an error on the post.
- The page names the AI with its model. When its settings were saved again since (the same name, another `key`), it says that
  they may have changed, before the tap and as the reason when posts wait for a new one.
- An exercise in both the warm-up and the training has one clip on the phone: the training's seconds, or the warm-up's when
  the training has none. The card keeps the seconds of each.
- A post that was handed over keeps being read when the sheet closes; its draft then shows under 「之前识别好的草稿」 the
  next time 导入帖子 is opened for that creator (without the saved copy, so its combo is kept without clips and says so).
- Above 开始识别 the page says which AI the frames and the text go to and that it is on the user's own account; with no AI
  of their own it says what is missing instead. A post the server refuses for the AI's sake (none, another one than the
  page named, the budget) is not lost: it keeps waiting with the reason shown, and goes when the user starts again.
- A tap on 开始识别 is for the AI the page names at that moment. When another one is in use by the time a post is about to go
  (one was set up after the page opened, or it was changed between two posts), the page names it and the posts wait
  for another tap. A server that does not say which AI it is gets the posts with one tap, as before.
- The limit of 20 stops new posts only: a full import hides the form, but posts that still wait keep the line about the AI
  and 开始识别. A post can be removed until it is on its way; one removed while the server is asked is not sent.
- A superset (two or more exercises done back to back) has **one** prescription: sets, reps, rest and clip. Each of its rows
  carries 超级组, and any of them opens 改超级组, which names all its exercises and says that the change is for the
  whole set; saving puts the same values on every one of them, so what was set on the second exercise is kept as it was
  set on the first. 「从组里删掉」 takes only that exercise out. After a save the page compares the server's answer with what was
  typed and says so when they differ.
- The reminder itself is the server's notification (section 10); its link lands on the Record tab, from where 跟练 is one
  tap (no new deep link in this change).

**When a clip is missing** (`CardClips.swift`, tests `CardClipTests.swift`). Keeping a draft answers two questions apart: is
the combo saved (the server), and do its clips play on this phone. When clips are missing the message and the post's row
say how many, next to 已存成组合. The way back is on 动作讲解 of such an exercise: the line "博主的讲解在视频的 0:10–0:15，这台手机上
没有这段片段。" and one button, 重选原视频.
- It is there only while `card_import` is on, for a combo made from a saved video, for an exercise with usable seconds and
  no playable clip here. Picture posts, combos made in the chat and exercises taken from another combo have no such button.
- The picked video stays on the phone: nothing is uploaded, no AI is asked, and the combo is not saved again.
- The cut is shown first and kept only with 存下这段: a wrong video that is long enough can only be told by looking. A video
  that ends before the explanation does, or that can't be read, is refused with the reason; one whose length differs by
  more than 3 s from the imported one gets a warning (the length is kept beside the clips; combos kept before this
  have none and get no warning).
- 存下这段 also cuts the combo's other missing clips from the same video, both exercises of a superset included. A clip that
  plays is never replaced. Leaving the page, closing the picker or a failed cut keeps nothing.

**Doors**: Record → Training → 跟练 → a creator → 导入新帖子 (the creator opens as a sheet; the import is its first
button). 「添加博主」 on 跟练 follows a new creator, who then has a card of their own on 跟练. All of it only while
`card_import` is on (`GET /training/follow` then carries `import`); with it off 跟练 is as in section 8.

**Every number on screen and where it comes from**

| Screen | What is shown | Field |
|---|---|---|
| 跟练 | the bell line "last look: 8 days ago" | `GET /training/follow` → `creators[].follow.due`, `.days_since_check` |
| Creator | the due banner, 编辑 / 关注 | `creators[].follow` (`due`, `days_since_check`; `null` = not followed yet) |
| Creator form | platform chips, reminder chips | `platforms[]`; `import.remind_default_days`, `import.remind_max_days`, the record's `remind_days` |
| One post | "已贴上 · platform" and the line under the link | `POST /training/card-imports/link` → `platform_name`, `read` |
| One post | "视频 0:58" / "3 张图片" | the phone's own reading of the picked copy |
| One post | which AI gets the post, or what is missing | `import.ai` (`name`, `sees`; `ready`, `message`) |
| One post | the steps while it is read | the phone's own steps, then `items[].status` (`reading` → `draft` / `failed`) |
| Draft | title, "来自 … · 抖音 · 视频 0:58", 原帖 | `card.title`, the creator of the page, the item's `source_kind`, `duration_sec`, `source_url` |
| Draft | exercise rows, sets × reps, 禁用 | the item's `card.warmup` / `card.main` (`sets_text`, `status`), `banned[]`, `unresolved[]` |
| Draft | "讲解片段 0:19–0:31" / "第 2 张图" | `clip_start_sec`, `clip_end_sec` / `media_index` of each exercise |
| Draft | "这条链接已经做成过一套组合", "已经有同名的组合" | `same_link_card_id`, `same_name_card_id` |
| One post, after 存成组合 | "还差 2 个讲解片段" | the exercises of the draft with a clip range whose clip does not play on this phone |
| Explanation, clip missing | "0:10–0:15" | `clip_start_sec`, `clip_end_sec` of the combo's exercise |
| Explanation, clip missing | "这份视频长 …，导入时那份是 …" | the phone's own reading of the two copies |
| Reminder | the creator's name, "8 days" | the due creators' `name` (up to 3), days since the last look |

**Actions**: 开始识别 sends the waiting posts one after another (`POST /card-imports/{id}/items`, then polling the
batch); a row of the draft saves the corrected draft (`PUT …/items/{item}`); 存成组合 confirms that one draft
(`POST /card-imports/{id}/confirm` with its id) and the phone then cuts and keeps its clips; 重选原视频 and 存下这段 work on the
phone alone (no request); 放弃 drops the draft
(`DELETE …/items/{item}`); 去主页看看 opens `profile_url` on the phone (only shown when the user gave one); 看过了，没有新的 →
`POST /creators/{id}/checked`; 编辑 changes the creator's platform, link and reminder (`PUT /creators/{id}`), 不再关注
removes the record (`DELETE`, the combos stay); 添加博主 → `POST /creators`.

**Not verified on a device**: cutting a clip from a video a platform saved (the tests cut, read back and play clips of
videos they make themselves, on the simulator), on-device speech recognition, a real post read by a real AI. The pure parts (the link, frame times, sheet
layout, transcript lines, clip seconds, the draft's body, a superset's change, the creator's form) and which AI a post goes to
(with a stubbed server) have unit tests.
