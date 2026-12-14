-- A creator's training plan (docs/training-cards.md sections 4 and 5, rollout flag training_cards, training/card_plans.py):
-- which of the user's training cards (training_cards, migration 1240) the creator does on how many days a week, in order.
-- `days` is an ordered JSON array of {card_id, day_of_week?}: one entry per training day of the week; `day_of_week` (1 = Monday)
-- is the weekday the user last put that day on, or absent while the plan has never been followed. Following the plan writes a
-- weekly plan (training_plans) from those cards and records it here: `followed_plan_id` is that weekly plan, so the creator's
-- plan reads as "following" only while that weekly plan is the active one. Attribution only (`creator`, `platform`): nothing
-- of the creator's post is stored. Self-only: nobody else ever sees another user's plans.
CREATE TABLE IF NOT EXISTS training_card_plans (
  id BIGSERIAL PRIMARY KEY,
  user_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  creator TEXT NOT NULL CHECK (char_length(creator) BETWEEN 1 AND 80),
  platform TEXT CHECK (platform IS NULL OR platform IN ('douyin', 'xiaohongshu', 'bilibili', 'youtube', 'other')),
  name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
  notes TEXT CHECK (notes IS NULL OR char_length(notes) <= 1000),
  days JSONB NOT NULL CHECK (jsonb_array_length(days) BETWEEN 1 AND 7),
  followed_plan_id BIGINT REFERENCES training_plans(id) ON DELETE SET NULL,
  followed_at TIMESTAMPTZ,
  created_by TEXT NOT NULL CHECK (created_by IN ('ai', 'manual')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS training_card_plans_user_idx ON training_card_plans (user_id, updated_at DESC);
