-- Run once in the Supabase SQL Editor to store Google OAuth credentials for Stoud.
-- RLS is enabled with no public policies so only the backend service/secret key can read or write.
CREATE TABLE IF NOT EXISTS public.stoud_gcloud (
    id TEXT PRIMARY KEY DEFAULT 'default',
    client_id TEXT NOT NULL DEFAULT '',
    client_secret TEXT NOT NULL DEFAULT '',
    redirect_uri TEXT NOT NULL DEFAULT '',
    refresh_token TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.stoud_gcloud ENABLE ROW LEVEL SECURITY;

-- Refresh PostgREST schema cache immediately.
NOTIFY pgrst, 'reload schema';
