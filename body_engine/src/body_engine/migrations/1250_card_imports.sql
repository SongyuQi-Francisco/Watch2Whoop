-- Batch import of training cards and the creators a user follows (docs/training-cards.md sections 9-10, rollout flag
-- card_import, training/card_imports.py and training/creators.py). Builds on training_cards (migration 1240).
--
-- The server never opens a platform. A user saves a creator's posts with the platform's own "save" button, picks several of
-- them in the app, and each one (up to 8 frames of a video, or the screenshots of an image + text post) is read by the
-- user's own AI in a chat turn of its own. What it recognises is kept as a draft on the item; nothing becomes a training
-- card until the user confirms the batch. The frames live only in that turn's conversation, which is deleted when the turn
-- ends; no media and no caption text is stored here.

-- A creator the user trains along with: attribution for cards, and a reminder to look at the creator's profile for new posts.
-- `profile_url` is a link the user pasted (https); the app opens it on the phone, the server never does.
CREATE TABLE IF NOT EXISTS training_creators (
  id BIGSERIAL PRIMARY KEY,
  user_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
  name_key TEXT NOT NULL,                                    -- the normalised name (catalog.norm): one row per name and platform
  platform TEXT CHECK (platform IS NULL OR platform IN ('douyin', 'xiaohongshu', 'bilibili', 'youtube', 'other')),
  profile_url TEXT CHECK (profile_url IS NULL OR char_length(profile_url) <= 500),
  remind_days INT NOT NULL DEFAULT 7 CHECK (remind_days BETWEEN 0 AND 90),   -- 0 = never remind
  last_checked_at TIMESTAMPTZ,      -- the user looked at the profile (or imported): the reminder counts from here
  last_imported_at TIMESTAMPTZ,     -- the last confirmed import of this creator's posts
  last_reminded_at TIMESTAMPTZ,     -- the last reminder sent (creators.remind)
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS training_creators_name_idx ON training_creators (user_id, name_key, COALESCE(platform, ''));

-- One batch: the posts picked in one go, all by one creator (or none).
CREATE TABLE IF NOT EXISTS training_card_imports (
  id BIGSERIAL PRIMARY KEY,
  user_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  creator_id BIGINT REFERENCES training_creators(id) ON DELETE SET NULL,
  creator TEXT CHECK (creator IS NULL OR char_length(creator) <= 80),
  platform TEXT CHECK (platform IS NULL OR platform IN ('douyin', 'xiaohongshu', 'bilibili', 'youtube', 'other')),
  state TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'closed')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  closed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS training_card_imports_user_idx ON training_card_imports (user_id, created_at DESC);

-- One picked post. status: reading (its chat turn runs) -> draft (a card was recognised, `draft` = the card as
-- save_training_card takes it) or failed (`error` says why) -> saved (confirmed, `card_id`) or discarded.
CREATE TABLE IF NOT EXISTS training_card_import_items (
  id BIGSERIAL PRIMARY KEY,
  import_id BIGINT NOT NULL REFERENCES training_card_imports(id) ON DELETE CASCADE,
  user_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  position INT NOT NULL,
  source_kind TEXT NOT NULL CHECK (source_kind IN ('video', 'image_text')),
  label TEXT CHECK (label IS NULL OR char_length(label) <= 120),      -- what the user sees in the queue ("视频 3", a file name)
  frames INT NOT NULL CHECK (frames BETWEEN 1 AND 8),
  source_url TEXT CHECK (source_url IS NULL OR char_length(source_url) <= 500),   -- the post's link as the user pasted it (https)
  duration_sec INT CHECK (duration_sec IS NULL OR duration_sec BETWEEN 1 AND 10800),   -- a video's length, as the phone measured it
  conversation_id BIGINT REFERENCES ai_conversations(id) ON DELETE SET NULL,
  status TEXT NOT NULL DEFAULT 'reading' CHECK (status IN ('reading', 'draft', 'failed', 'saved', 'discarded')),
  draft JSONB,
  error TEXT CHECK (error IS NULL OR char_length(error) <= 400),
  card_id BIGINT REFERENCES training_cards(id) ON DELETE SET NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (import_id, position)
);
CREATE INDEX IF NOT EXISTS training_card_import_items_user_idx ON training_card_import_items (user_id, status);
