-- Training cards (docs/training-cards.md, rollout flag training_cards, training/cards.py): one reusable session a user keeps in
-- the exercise library, in two phases: `warmup` (the warm-up combination) and `main` (the training combination). A card is
-- usually read by the user's AI from a creator's post the user follows along with (a video's frames, an image + text post or
-- its caption) and saved with save_training_card; the user then puts it into the weekly plan (add_card_to_plan).
-- The exercise library is the base layer: each item only names an exercise (`exercise` = a catalog slug, "my_<id>" for the
-- user's own exercise, or the post's name when the library does not know it) with its prescription
-- {exercise, sets, rep_low, rep_high, rest_sec, duration_sec, note, group}; names, muscles and the user's restrictions are
-- looked up when the card is read. The server never fetches the post: `creator`, `platform` and `source_url` are attribution
-- the user gave, and no media or caption text is stored. Self-only: nobody else ever sees another user's cards.
CREATE TABLE IF NOT EXISTS training_cards (
  id BIGSERIAL PRIMARY KEY,
  user_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  title TEXT NOT NULL CHECK (char_length(title) BETWEEN 1 AND 80),
  focus TEXT CHECK (focus IS NULL OR char_length(focus) <= 80),
  creator TEXT CHECK (creator IS NULL OR char_length(creator) <= 80),
  platform TEXT CHECK (platform IS NULL OR platform IN ('douyin', 'xiaohongshu', 'bilibili', 'youtube', 'other')),
  source_url TEXT CHECK (source_url IS NULL OR char_length(source_url) <= 500),
  source_kind TEXT NOT NULL DEFAULT 'manual' CHECK (source_kind IN ('video', 'image_text', 'text', 'manual')),
  notes TEXT CHECK (notes IS NULL OR char_length(notes) <= 1000),
  warmup JSONB NOT NULL DEFAULT '[]',
  main JSONB NOT NULL CHECK (jsonb_array_length(main) >= 1),
  created_by TEXT NOT NULL CHECK (created_by IN ('ai', 'manual')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS training_cards_user_idx ON training_cards (user_id, updated_at DESC);
