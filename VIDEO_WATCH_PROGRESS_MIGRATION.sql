-- LearnLoop: persist peer-video playback progress and protect the tracking table.
ALTER TABLE public.exchange_video_views
    ADD COLUMN IF NOT EXISTS position_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS duration_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS updated_at TEXT DEFAULT CURRENT_TIMESTAMP::text;

-- Existing completion timestamps remain unchanged; new progress rows are not completed.
ALTER TABLE public.exchange_video_views
    ALTER COLUMN completed_at DROP NOT NULL,
    ALTER COLUMN completed_at SET DEFAULT NULL;

-- Keep direct Data API access blocked. The LearnLoop Flask backend uses its
-- server-side PostgreSQL connection; do not expose this table to browser clients.
ALTER TABLE public.exchange_video_views ENABLE ROW LEVEL SECURITY;

CREATE INDEX IF NOT EXISTS idx_exchange_video_views_user_video
    ON public.exchange_video_views (user_id, video_id);