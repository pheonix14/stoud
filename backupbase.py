"""Fallback public Supabase config for Stoud.

This file is intentionally tracked in Git (not gitignored) so the public
project URL and publishable key are always present on Render.

Note: stoud_live, stoud_config, and stoud_gcloud have RLS enabled with no
public policies, so SUPABASE_PUBLISHABLE_KEY alone cannot read/write them.
Set SUPABASE_KEY (your server-side secret key) in Render -> Environment.

SECURITY: Never put a Supabase secret/service-role key or personal access
token in this file — set SUPABASE_KEY in Render -> Environment.
"""

SUPABASE_URL = "https://tqokmuqqxypatwhmgzgx.supabase.co"
SUPABASE_PUBLISHABLE_KEY = "sb_publishable_0fnAT-XgDdYG8yMax3_rSw__ejXc1WX"
SUPABASE_KEY = ""
SUPABASE_ENABLED = True
