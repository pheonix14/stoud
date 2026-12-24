# Stoud 3.7.01

Stoud manages YouTube and Twitch broadcasts from a Render web service.

## Continuous playback

Each video is played as one source without timed segments. Google Drive playback uses a local range reader without downloading the entire file. Source inspection makes one small range request and caches the result for five minutes. A 429 response pauses further requests for the file using the provider's Retry-After value or an increasing cooldown. Drive permissions and provider quotas still apply. If Drive continues to limit a file, wait for the limit to clear or use another authorized source.

YouTube videos are resolved with yt-dlp. The Docker image includes Node and the yt-dlp default dependencies for public and unlisted YouTube playback. Separate audio and video streams are supported. Sources without H.264 video are converted when copy quality is selected. Some videos require account access or are unavailable in the deployment region.

## Render deployment

Deploy the Docker image from this repository. Set these environment variables in the Render service settings.

- `SUPABASE_URL` is the project URL.
- `SUPABASE_KEY` is the server API key.
- `SUPABASE_ENABLED` is `true`.

The app reads the private `stoud_config/stoud_config.json` storage object at startup and writes configuration changes to it. The Supabase management access token is not needed for runtime storage. Settings shows the last sync status. Use the sync button to reload the stored configuration. The health endpoint reports whether sync is enabled and ready, along with its last successful sync time.

Select All enabled destinations to send to YouTube and Twitch together. Configure each destination in Settings.

The app requests its public health endpoint every five minutes when the Render external URL is available. Render free services can still stop because of platform limits or restarts. Use an always-on paid instance when uninterrupted operation is required. Configure the Render health check path as `/api/health`.

## Components

- `main.py` serves the dashboard and API.
- `player.py` runs FFmpeg and manages destinations.
- `drive_stream.py` provides continuous Drive reads.
- `drive_source.py` handles Drive inspection caching and rate-limit cooldowns.
- `runner.py` handles queues and schedules.
- `settings.py` persists configuration.
