# The demo video

About 127 seconds, fifteen scenes, in the inspection-desk design. The story follows the Privacy track: a denial within the first
ten seconds, personal data kept out of models, erasure with a signed certificate, withdrawn consent, the GDPR Article 30
record.

1. Fresh offline server: `rm -f customs_local.db && PORT=8766 scripts/offline.sh` (the database persists between
   runs, and the capture erases Dana, so start clean every time).
2. `python capture.py` takes 1600x900 stills at 2x of each moment, with the boxes to zoom on (`OUT`, default
   `/home/claude/demo/shots`, plus `shots.json`).
3. Voice: Kokoro af_heart at 1.05 (`pip install kokoro-onnx soundfile`, model files from
   huggingface.co/fastrtc/kokoro-onnx), `KOKORO_DIR=<models> python voice.py [scene ...]`, writing `voice/` and
   `lengths.json`.
4. From the folder holding `shots/` and `voice/`: `python render.py frames [scene ...]` for check frames, then
   `python render.py` for `out/customs-demo.mp4` and `out/customs-demo.srt`.

Fonts are the app's own (Space Grotesk, IBM Plex Mono), converted from `customs/static/fonts` to TTF.
The opening number is Salt Security's "State of Agentic AI and API Security, 2H 2026": 49.8% of 380+ organizations
confirmed or suspected an AI agent took an action they did not intend or authorize in the past year.

Captions are burned in, in a band under the picture: the picture is scaled down whole (1632x918) so no caption or
title ever covers it, and each scene's title sits in a strip above it. The same timed captions go to the `.srt`.
