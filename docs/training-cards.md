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
- Batch import of saved videos and the followed-creator update reminder (the next pull request).
- Sharing a card with a family member or a circle.
- Reading a video file on the server.

## 9. Rollout and exit
Flag `training_cards` (`rollout/registry.py`, kind `experiment`): off → the tools answer "not available yet" and the routes 404.
Turn it on for a cohort first (`docs/rollout.md`). Exit: when the iPhone screens have shipped and the flag has been `all`
for two weeks without a rollback, delete the flag, its guards (`card_tools._guarded`, `CARDS` in `training/api.py`) and the
two entries in `tests/test_tool_groups.py` `MAY_FAIL`. The exit issue is linked from the pull request.
