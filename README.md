# Stoud 3.6.0

Stoud manages YouTube and Twitch broadcasts from a Render web service.

## Continuous playback

Each video is played as one source. Google Drive playback uses a local range reader to stream bytes without downloading the entire file. Temporary connection errors are retried and expired source links can be resolved again. Drive permissions and provider quotas still apply.

YouTube videos are resolved with yt-dlp. The Docker image includes Node and the yt-dlp default dependencies for public YouTube playback. Some videos require account access or are unavailable in the deployment region.

## Render deployment

Deploy the Docker image from this repository. Set these environment variables in the Render service settings.

- `SUPABASE_URL` is the project URL.
- `SUPABASE_KEY` is the server API key.
- `SUPABASE_ENABLED` is `true`.

The app reads the private `stoud_config/stoud_config.json` storage object at startup and writes configuration changes to it. The Supabase management access token is not needed for runtime storage. Settings shows the last sync status. Use the sync button to reload the stored configuration.

Select All enabled destinations to send to YouTube and Twitch together. Configure each destination in Settings.

The app requests its public health endpoint every five minutes when the Render external URL is available. Render free services can still stop because of platform limits or restarts. Use an always-on paid instance when uninterrupted operation is required. Configure the Render health check path as `/api/health`.

## Components

- `main.py` serves the dashboard and API.
- `player.py` runs FFmpeg and manages destinations.
- `drive_stream.py` provides continuous Drive reads.
- `runner.py` handles queues and schedules.
- `settings.py` persists configuration.
