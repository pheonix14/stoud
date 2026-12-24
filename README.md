# Stoud 3.9.0

A self-hosted web dashboard for managing 24/7 live streams to **YouTube Live**, **Twitch**, and custom RTMP destinations simultaneously. Built with Flask, FFmpeg, and `yt-dlp`, designed to run on **Render (Docker)** with **Supabase `stoud_*` tables** persistence and optional **Google OAuth 2.0 (`drive.readonly`)**.

---

## Quick Setup Guide (Render + Supabase)

### 1. Create the Supabase Tables (`stoud_*` only)
Run [`supabase_schema.sql`](supabase_schema.sql) once in your Supabase **SQL Editor**. Stoud uses **only** these three isolated tables (with RLS enabled and zero public policies):
- **`public.stoud_live`** — streaming destinations/keys (YouTube Live, Twitch, custom RTMP), saved video/live links, and live stream metadata.
- **`public.stoud_config`** — general settings, schedules, playlists, and queue.
- **`public.stoud_gcloud`** — optional Google OAuth 2.0 credentials (`client_id`, `client_secret`, `redirect_uri`, `refresh_token`, `email`).

### 2. Deploy on Render (No `.env` File Needed)
1. Fork or connect `pheonix14/stoud` on [Render](https://dashboard.render.com).
2. Create a **Blueprint** (`render.yaml`) or **Docker Web Service** pointing to `main`.
3. In Render -> **Environment**, add your Supabase credentials (**never commit keys to Git**):
   - `SUPABASE_URL` = `https://<your-project-ref>.supabase.co`
   - `SUPABASE_KEY` = `<your-sb_secret-or-service-role-key>`
   - (`SUPABASE_ENABLED=true` is already set by `Dockerfile` and auto-enables when both vars are set.)

---

## Stream to YouTube + Twitch Together
1. Open `https://<your-render-url>/settings`.
2. Enter your **YouTube Live** stream key.
3. Click **Add Twitch** (or name a row `Twitch`) — `rtmp://live.twitch.tv/app` fills automatically — paste your Twitch stream key, and check **Active**.
4. Click **Save Configuration Changes**. Full raw keys stay redacted from unauthenticated API calls for security, while Settings shows a visible input for typing plus a saved hint (`••••WXYZ`) under each configured key.
5. On the **Dashboard**, keep **`All enabled destinations`** selected and click **Start Stream** to broadcast to both at once.

---

## Optional: Google OAuth 2.0 for Google Drive (`public.stoud_gcloud`)

Use this if Google Drive share links show sign-in prompts or HTML pages. Stoud reads your credentials from the private Supabase table **`public.stoud_gcloud`** (or `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` env vars if set).

### Step 1: Create the `public.stoud_gcloud` Table in Supabase
1. Open your Supabase project -> **SQL Editor**.
2. Paste and run [`supabase_gcloud_schema.sql`](supabase_gcloud_schema.sql):
   ```sql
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
   ```
   *(RLS stays enabled with no public policies, so only Stoud's backend `SUPABASE_KEY` can access it.)*

### Step 2: Create Google OAuth Credentials
1. **Create a project:** https://console.cloud.google.com/projectcreate
2. **Enable Google Drive API:** https://console.cloud.google.com/apis/library/drive.googleapis.com -> click **Enable**.
3. **Configure OAuth Consent Screen:** https://console.cloud.google.com/apis/credentials/consent -> choose **External**, fill in App name (`Stoud`) and email, save, and add **your Gmail address** under Test users.
4. **Create OAuth Client ID:** https://console.cloud.google.com/apis/credentials -> **+ Create Credentials** -> **OAuth client ID** -> **Web application**.
5. Under **Authorized redirect URIs**, add:
   ```
   https://<your-render-url>/api/auth/google/callback
   ```
   (The exact URL is also displayed in Stoud under **Settings -> Google OAuth**.)
6. Copy the **Client ID** and **Client Secret**.

### Step 3: Save Credentials in `stoud_gcloud` & Connect
1. Open `https://<your-render-url>/settings`.
2. Scroll to **Google OAuth (Google Drive — Optional)**.
3. Paste your **Client ID** and **Client Secret** and click **Save OAuth Credentials** (saves straight into `public.stoud_gcloud` — no Render env vars required).
4. Click **Connect Google Drive** and sign in.

*(Alternative: you can also set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` directly in Render -> Environment; env vars take priority over `stoud_gcloud`.)*

---

## Optional: YouTube Source Links on Cloud IPs
YouTube blocks unauthenticated requests from cloud datacenter IPs like Render (`Sign in to confirm you're not a bot`). To use YouTube URLs as a *source* (direct or `download_first: true`):
- Upload your own exported Netscape `cookies.txt` as a Render **Secret File** at `/etc/secrets/cookies.txt`, or set the `YOUTUBE_COOKIES` environment variable (raw text, `\n`-escaped, or base64).
- Never commit `cookies.txt` to a public GitHub repo.

For reliable 24/7 playback with zero Google/YouTube restrictions, direct `https://` MP4/MKV/HLS links (for example from Cloudflare R2) work out of the box.

---

## Architecture
- `main.py` — Flask REST API, health check (`/api/health`), Google OAuth routes, and Gunicorn entry point.
- `settings.py` — Thread-safe persistence across `public.stoud_live`, `public.stoud_config`, and `public.stoud_gcloud` in Supabase.
- `supabase_schema.sql` — Full SQL migration for all three `stoud_*` tables.
- `google_oauth.py` — Stdlib OAuth 2.0 helper (`drive.readonly`), CSRF state, and access-token cache.
- `drive_source.py` / `drive_stream.py` — Range-based Google Drive API v3 streaming (`supportsAllDrives=true` for 50GB–100GB+ files & Shared Drives), optional OAuth Bearer auth, `401` token refresh retry, 256KB zero-disk auto-resume (up to 8 consecutive retries), and 429 cooldowns.
- Authenticated preview proxy (`GET /api/media/drive-preview/<file_id>`) — streams Dashboard `<video>` previews via backend OAuth instead of anonymous Google Drive iframes.
- Complete portrait mobile layout (`360px` / `390px`) — 5-tab navigation bar with zero clipping and stacked mobile cards for stream destinations.
- `player.py` — FFmpeg subprocess manager, continuous RTMP relay, optional `download_first` YouTube mode, and short terminal logs.
- `runner.py` — Background queue, scheduler, and keep-alive pinger.
- `supabase_gcloud_schema.sql` — SQL migration for `public.stoud_gcloud`.
