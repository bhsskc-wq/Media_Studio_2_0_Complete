MEDIA STUDIO 2.0 - FIX BUILD

This patch addresses the two errors from media_studio.log:
1) FFmpeg is resolved to a real executable bundled by the Windows build.
2) Optional Chrome browser cookies can be enabled in Settings for the user's own signed-in YouTube session.

GitHub browser deployment:
- Replace repository main.py with this main.py.
- Replace .github/workflows/build-windows.yml with this workflow.
- Keep requirements.txt as supplied.
- Commit the changes and open Actions.
- Download artifact MediaStudio2-Windows-x64-Fixed after a green build.

For the YouTube authentication option: sign in to YouTube in Chrome, enable the checkbox in Media Studio Settings, and close Chrome before starting a download if cookie database locking occurs. This does not bypass YouTube access controls; it uses the user's own browser session. Never share browser cookies or export them into a public repository.

The build is syntax-checked locally, but the Windows EXE must still be built and tested in GitHub Actions.
