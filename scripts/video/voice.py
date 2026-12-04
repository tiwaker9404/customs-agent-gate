# Voice-over: one Kokoro (af_heart) line per scene in script.py, written to voice/ with lengths.json.
import json, os, sys
import soundfile as sf
from kokoro_onnx import Kokoro
from script import SCENES

MODEL = os.getenv("KOKORO_DIR", "/home/claude/tts")
k = Kokoro(f"{MODEL}/kokoro-v1.0.onnx", f"{MODEL}/voices-v1.0.bin")
os.makedirs("voice", exist_ok=True)
lens = json.load(open("voice/lengths.json")) if os.path.exists("voice/lengths.json") else {}
only = set(sys.argv[1:])  # regenerate just these scenes, or every scene when none are named
for s in SCENES:
    if only and s["id"] not in only:
        continue
    audio, sr = k.create(s["say"], voice="af_heart", speed=1.05, lang="en-us")
    sf.write(f"voice/{s['id']}.wav", audio, sr)
    lens[s["id"]] = round(len(audio) / sr, 3)
    print(s["id"], lens[s["id"]])
json.dump(lens, open("voice/lengths.json", "w"), indent=1)
