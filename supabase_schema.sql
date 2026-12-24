-- Stoud Supabase Schema (only touches stoud_* tables; RLS enabled with no public policies)
CREATE TABLE IF NOT EXISTS public.stoud_config (
    id TEXT PRIMARY KEY DEFAULT 'default',
    settings JSONB NOT NULL DEFAULT '{}'::jsonb,
    schedules JSONB NOT NULL DEFAULT '[]'::jsonb,
    playlists JSONB NOT NULL DEFAULT '[]'::jsonb,
    queue JSONB NOT NULL DEFAULT '[]'::jsonb,
    active_stream JSONB NOT NULL DEFAULT '{"status":"idle","current_video":null,"start_time":null,"pid":null,"log_file":null}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE public.stoud_config ENABLE ROW LEVEL SECURITY;

CREATE TABLE IF NOT EXISTS public.stoud_live (
    id TEXT PRIMARY KEY DEFAULT 'default',
    destinations JSONB NOT NULL DEFAULT '[]'::jsonb,
    saved_videos JSONB NOT NULL DEFAULT '[]'::jsonb,
    active_stream JSONB NOT NULL DEFAULT '{"status":"idle","current_video":null,"start_time":null,"pid":null,"log_file":null}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE public.stoud_live ENABLE ROW LEVEL SECURITY;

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

NOTIFY pgrst, 'reload schema';
