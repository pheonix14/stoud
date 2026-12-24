"""Fallback public Supabase endpoint for Stoud.

This file is intentionally tracked in Git (not gitignored) so the public
project URL is always present on Render even without extra configuration.

SECURITY: Never put a Supabase secret/service-role key or personal access
token in this file — set SUPABASE_KEY in Render -> Environment.
"""

SUPABASE_URL = "https://tqokmuqqxypatwhmgzgx.supabase.co"
SUPABASE_KEY = ""
SUPABASE_ENABLED = True
