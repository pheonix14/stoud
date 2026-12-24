# Stoud 3.5.1

Stoud is a self-hosted dashboard for scheduling and managing live video broadcasts. It uses Flask for the control panel and FFmpeg for media playback and RTMP delivery.

## What changed in 3.5.1

- Keeps one RTMP output connection open while the source video advances through time-based segments.
- Refreshes remote source URLs between segments and closes the relay after the queue ends.
- Rejects a large video when its duration cannot be confirmed, instead of silently sending it as one long stream.
- Saves configuration atomically and keeps normal status checks in memory.
- Adds explicit GitHub configuration sync and removes repeated full-page refreshes from the dashboard.
- Uses a lower motion, responsive interface for desktop and phone screens.

## Video segmentation

Google Drive and long YouTube videos can be divided into configurable segments. FFmpeg seeks each source segment and feeds it into one persistent RTMP relay, so the broadcast destination sees a continuing output while the video is divided internally. The default segment length is 30 minutes; accepted values are 1 to 180 minutes.

Large remote videos need a readable duration for a safe segment plan. Stoud uses the media metadata and, for Google Drive, a remote FFprobe request. If neither can confirm duration for a file at least 1 GB, the start request fails with an error rather than falling back to one long segment.

## Run locally

```bash
python -m pip install -r requirements.txt
python main.py
```

Open `http://localhost:5000`. FFmpeg must be available on the system path. The included Docker image installs FFmpeg automatically.

## Deploy with Render

Connect the repository to Render as a Blueprint. Render reads `render.yaml`, builds the Docker image, and checks `/api/health`. The dashboard stores configuration in a local `config.json` file. For persistence across instance replacement, enable the optional GitHub configuration backup in Settings and use a private repository. The GitHub access token is kept on the running instance and is not written into the backup file.

## Main files

- `main.py` provides the Flask routes and health endpoint.
- `player.py` builds FFmpeg commands, manages the persistent RTMP relay, and records stream status.
- `runner.py` advances queues and scheduled broadcasts.
- `settings.py` handles local configuration and optional GitHub backup.
- `render.yaml` and `Dockerfile` define the Render deployment.
