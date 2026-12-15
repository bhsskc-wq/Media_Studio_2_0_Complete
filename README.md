# Media Studio 2.0 — Windows x64

A CPU-only Windows desktop media downloader and converter. It uses one global worker: only one download or conversion task is processed at a time.

## Features
- Fetch one or more video/playlist URLs and preview returned entries.
- Select individual entries and queue them as separate tasks.
- Video download with best available or height-limited format selection.
- Audio extraction to MP3, M4A, WAV, FLAC or OPUS (where FFmpeg supports the codec).
- Local audio/video file conversion through FFmpeg.
- Persistent SQLite queue and history in `%LOCALAPPDATA%\MediaStudio2`.
- One active task globally; no parallel downloads.
- Pause/resume for downloads and, when psutil process control is available, conversion; cancel current task.
- Single-file Windows x64 EXE built by GitHub Actions.

## Local development
1. Install Python 3.11 x64.
2. Install FFmpeg and ensure `ffmpeg.exe` is on PATH (optional during development; imageio-ffmpeg is also included).
3. In this folder run:
   ```
   py -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   python main.py
   ```

## Build through GitHub in a browser
1. Create a GitHub repository, e.g. `media-studio-2`.
2. On the repository page choose **Add file → Upload files**.
3. Upload the contents of this project folder, including the `.github` folder and its `workflows/build-windows.yml` file. Do not upload `.venv`, `__pycache__`, `build`, or `dist`.
4. Commit the upload to the `main` branch.
5. Open **Actions**. The workflow named **Build Windows Portable EXE** should run automatically after the push.
6. Open the completed run and download the artifact `MediaStudio2-Windows-x64`.
7. Extract the artifact ZIP. It contains `MediaStudio2.exe`.

To rebuild after changing source code, upload/commit the changed files or use **Actions → Build Windows Portable EXE → Run workflow**.

## Notes and limitations
- The EXE bundles Python dependencies, FFmpeg, ffprobe and Deno. No separate Python/FFmpeg/Deno installation is required on the target PC.
- Internet is required for online downloads. Site-side changes, age/region/login restrictions, rate limits and unavailable formats can affect individual URLs.
- Only download material you own or are authorized to download, and comply with applicable platform terms and copyright law.
- Some YouTube videos may require account cookies. This starter version does not include a cookie-import UI.
- YouTube may change extraction requirements. Keep yt-dlp updated and rebuild the EXE when necessary.
- Video conversion uses CPU encoding; speed depends on CPU, source resolution and codec. GPU is not required.
- The app stores queue/history/settings/logs under `%LOCALAPPDATA%\MediaStudio2`.
- Windows SmartScreen may show an unknown-publisher warning because the EXE is not code-signed.
- This is a complete first packaged implementation, but test the resulting artifact on the target Windows PC before relying on it. Codec availability depends on the bundled FFmpeg build.
