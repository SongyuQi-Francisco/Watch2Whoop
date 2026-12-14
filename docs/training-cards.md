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
  the clip (a new phone, a card made from text) shows the cue and the link to the post instead.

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
| Explanation | The clip (played from the phone's own copy), sets and rest, the cues, "Open the post", "Library entry" | an exercise row of a combo; and during training, the first row of the set editor |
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
  folder, removed with the card and pruned against the server's list); nothing in it is uploaded. This change only reads
  it: the explanation page plays the clip when the phone has one and otherwise shows the cue and the link to the post.
  What writes it (cutting the saved video) is the next pull request.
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
conversation with Jarvis; getting a creator's posts in is the next pull request (section 8b).

## 8b. Not in this change
- Getting a creator's posts in (a link, a saved video, picture posts), cutting the clips, the followed-creator record and
  its update reminder: the next pull request. Until then a combo is made in the Jarvis chat and has cues but no clip.
- Sharing a card with a family member or a circle.
- Reading a video file on the server.

## 9. Rollout and exit
Flag `training_cards` (`rollout/registry.py`, kind `experiment`): off → the tools answer "not available yet" and the routes 404.
Turn it on for a cohort first (`docs/rollout.md`). Exit: when the iPhone screens have shipped and the flag has been `all`
for two weeks without a rollback, delete the flag, its guards (`card_tools._guarded`, `CARDS` in `training/api.py`) and the
two entries in `tests/test_tool_groups.py` `MAY_FAIL`. The exit issue is linked from the pull request.
