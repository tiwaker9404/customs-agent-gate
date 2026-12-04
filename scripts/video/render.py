# Render the demo: eased camera moves over crisp stills, a spotlight on what matters, short titles, voice-over.
#   python render.py            full render to out/customs-demo.mp4
#   python render.py frames     a few full-size test frames to out/check_*.jpg
import json, math, subprocess, sys
from PIL import Image, ImageDraw, ImageFont, ImageFilter
import qrcode
from script import SCENES

W, H, FPS = 1920, 1080, 30
SW, SH = 3200, 1800                       # still size (1600x900 at 2x)
LEAD, TAIL, XF = 0.45, 0.75, 0.45         # silence before/after each line, crossfade
PAPER, SHEET, INK, INK2, INK3, HAIR = "#efece6", "#f8f6f1", "#141414", "#4a4845", "#5f5c57", "#c9c4ba"
GREEN, RED, BLUE = "#1d6b40", "#b3261e", "#1d5aa0"
FOCUS = BLUE
F = "/home/claude/demo/fonts/"
URL = "customs-api-wuy4.onrender.com"


def font(name, size):
    return ImageFont.truetype(F + name, size)


SANS = lambda s, w=500: font(f"space-grotesk-{w}-latin.ttf", s)
MONO = lambda s, w=400: font(f"ibm-plex-mono-{w}-latin.ttf", s)

BOXES = json.load(open("shots/shots.json"))
LENS = json.load(open("voice/lengths.json"))


# ---------------- cards (drawn at still size so they go through the same camera), in the desk's own world ----------------
def matrix(d, x, y, w, h, bad=7):
    """The 3x3 CLEARANCE grid; `bad` is the index of the check that failed."""
    c, ch_ = w / 3, h / 3
    for i, ch in enumerate("CLEARANCE"):
        cx, cy = x + (i % 3) * c, y + (i // 3) * ch_
        on = i == bad
        d.rectangle((cx, cy, cx + c, cy + ch_), fill=INK if on else SHEET, outline=INK, width=6)
        d.text((cx + 34, cy + 30), ch, font=SANS(130, 700), fill=SHEET if on else INK)
        names = ["Consent", "Lineage", "Evidence", "Addressee", "Records", "Approval", "Numbers", "Confidential", "Exposure"]
        d.text((cx + 34, cy + ch_ - 30), names[i], font=MONO(40, 500), fill="#d9d4ca" if on else INK2, anchor="ls")
        r = 26
        d.ellipse((cx + c - 34 - 2 * r, cy + 34, cx + c - 34, cy + 34 + 2 * r), fill=RED if on else GREEN, outline=SHEET if on else INK, width=6)


def stamp(im, text, color, xy, size=150):
    f = SANS(size, 700)
    tw = f.getlength(text) + 30 * len(text) * 0
    pad = 50
    lay = Image.new("RGBA", (int(tw + 2 * pad + 40), int(size * 1.6)), (0, 0, 0, 0))
    d = ImageDraw.Draw(lay)
    W_, H_ = lay.size
    d.rectangle((6, 6, W_ - 6, H_ - 6), outline=color, width=10)
    d.rectangle((26, 26, W_ - 26, H_ - 26), outline=color, width=5)
    d.text((W_ / 2, H_ / 2 + 6), text, font=f, fill=color, anchor="mm")
    lay = lay.rotate(9, resample=Image.BICUBIC, expand=True)
    im.paste(lay, xy, lay)


def base_card():
    im = Image.new("RGB", (SW, SH), PAPER)
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, SW - 1, SH - 1), outline=INK, width=8)
    d.line((0, 300, SW, 300), fill=INK, width=8)
    d.text((140, 150), "Customs", font=SANS(110, 700), fill=INK, anchor="lm")
    d.text((140, 238), "Inspection desk", font=MONO(52, 500), fill=INK3, anchor="lm")
    return im, d


def title_card():
    im, d = base_card()
    d.text((140, 960), "Every agent action", font=SANS(158, 700), fill=INK, anchor="ls")
    d.text((140, 1140), "clears customs first.", font=SANS(158, 700), fill=INK, anchor="ls")
    d.text((146, 1290), "Nine checks on every email, refund, payment and", font=MONO(66), fill=INK2, anchor="ls")
    d.text((146, 1380), "record write an AI agent tries.", font=MONO(66), fill=INK2, anchor="ls")
    d.text((146, 1660), "Built by Ashwin Tiwari for the super{set} hackathon, December 2026", font=MONO(50), fill=INK3, anchor="ls")
    matrix(d, 2150, 296, SW - 2150, SH - 296, bad=7)
    stamp(im, "DENIED", RED, (1150, 420))
    return im


def end_card():
    im, d = base_card()
    q = qrcode.QRCode(border=0, box_size=1)
    q.add_data("https://" + URL)
    q.make()
    qi = q.make_image(fill_color="black", back_color="white").convert("RGB")
    side = 820
    qi = qi.resize((side, side), Image.NEAREST)
    qx, qy = SW - side - 260, 560
    d.rectangle((qx - 56, qy - 56, qx + side + 56, qy + side + 56), fill="white", outline=INK, width=8)
    im.paste(qi, (qx, qy))
    d.text((140, 720), "Nothing gets a clearance", font=SANS(128, 700), fill=INK, anchor="ls")
    d.text((140, 870), "until it passes every letter.", font=SANS(128, 700), fill=INK, anchor="ls")
    d.text((146, 1080), "Try it: watch real rulings, then send one yourself", font=MONO(62), fill=INK2, anchor="ls")
    d.text((146, 1190), URL, font=MONO(66, 600), fill=INK, anchor="ls")
    d.text((146, 1460), "Built solo by Ashwin Tiwari.", font=SANS(84, 700), fill=INK, anchor="ls")
    d.text((146, 1570), "Looking for FDE or GTM roles.", font=SANS(84, 700), fill=INK, anchor="ls")
    stamp(im, "CLEARED", GREEN, (2280, 30), size=110)
    return im


# ---------------- camera ----------------
def region(still, spec):
    if spec == "full":
        return (0, 0, SW, SH)
    bs = [BOXES[still].get(n) or next(v[n] for v in BOXES.values() if n in v) for n in spec.split("+")]
    x0 = min(b[0] for b in bs); y0 = min(b[1] for b in bs)
    x1 = max(b[0] + b[2] for b in bs); y1 = max(b[1] + b[3] for b in bs)
    return (x0, y0, x1, y1)


def frame_rect(still, spec, pad=90, min_w=1500):
    x0, y0, x1, y1 = region(still, spec)
    if spec == "full":
        return (0.0, 0.0, float(SW), float(SH))
    x0 -= pad; y0 -= pad; x1 += pad; y1 += pad
    w, h = x1 - x0, y1 - y0
    w = max(w, h * W / H, min_w)
    w = min(w, SW)
    h = w * H / W
    if h > SH:
        h = SH; w = h * W / H
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    left = min(max(cx - w / 2, 0), SW - w)
    top = min(max(cy - h / 2, 0), SH - h)
    return (left, top, w, h)


def ease(t):
    t = min(max(t, 0.0), 1.0)
    return t * t * t * (t * (t * 6 - 15) + 10)


def camera(scene, u):
    keys = scene["cam"]
    mw = scene.get("minw", 1500)
    rects = [(t, frame_rect(scene["still"], spec, min_w=mw if spec != keys[0][1] else 1500)) for t, spec in keys]
    if u <= rects[0][0]:
        return rects[0][1]
    for (t0, r0), (t1, r1) in zip(rects, rects[1:]):
        if u <= t1:
            k = ease((u - t0) / (t1 - t0)) if t1 > t0 else 1
            return tuple(a + (b - a) * k for a, b in zip(r0, r1))
    return rects[-1][1]


# ---------------- overlays ----------------
def rounded(d, box, r, **kw):
    d.rounded_rectangle(box, r, **kw)


def spotlight(img, rect, box, alpha):
    if alpha <= 0:
        return img
    left, top, w, h = rect
    s = W / w
    x0 = (box[0] - left) * s - 14; y0 = (box[1] - top) * s - 10
    x1 = (box[0] + box[2] - left) * s + 14; y1 = (box[1] + box[3] - top) * s + 10
    shade = Image.new("L", (W, H), int(95 * alpha))
    ImageDraw.Draw(shade).rectangle((x0, y0, x1, y1), fill=0)
    dark = Image.new("RGB", (W, H), "#141414")
    img = Image.composite(dark, img, shade)
    d = ImageDraw.Draw(img)
    c = tuple(int(int(FOCUS[i:i + 2], 16) * alpha + 255 * (1 - alpha) * 0) for i in (1, 3, 5))
    if alpha > 0.05:
        d.rectangle((x0, y0, x1, y1), outline=FOCUS, width=5)
    return img


def chip(img, text, alpha, slide):
    if alpha <= 0:
        return img
    f = SANS(44, 700)
    tw = f.getlength(text)
    pad_x, h = 30, 84
    x0, y1 = 64, H - 64 + int(18 * (1 - slide))
    box = (x0, y1 - h, x0 + 18 + pad_x + tw + pad_x, y1)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    a = int(255 * alpha)
    d.rectangle(box, fill=(248, 246, 241, a), outline=(20, 20, 20, a), width=4)
    d.rectangle((box[0], box[1], box[0] + 12, box[3]), fill=(20, 20, 20, a))
    d.text((box[0] + 18 + pad_x, (box[1] + box[3]) / 2 + 1), text, font=f, fill=(20, 20, 20, a), anchor="lm")
    img = img.convert("RGBA")
    img.alpha_composite(layer)
    return img.convert("RGB")


def fade(u_sec, start, end, ramp=0.3):
    if u_sec < start or u_sec > end:
        return 0.0
    return min(1.0, (u_sec - start) / ramp, (end - u_sec) / ramp)


# ---------------- timeline ----------------
STILLS = {}


def still(name):
    if name not in STILLS:
        STILLS[name] = {"title": title_card, "end": end_card}.get(name, lambda: Image.open(f"shots/{name}.jpg").convert("RGB"))()
    return STILLS[name]


def plan():
    t, out = 0.0, []
    for s in SCENES:
        dur = LEAD + LENS[s["id"]] + TAIL
        if s["id"] == "title":
            dur += 0.3
        if s["id"] == "end":
            dur += 2.2
        out.append(dict(s, start=t, dur=dur))
        t += dur - XF
    return out, t + XF


def render_scene(s, ts):
    """Frame at ts seconds into scene s."""
    u = ts / s["dur"]
    if "card" in s:
        im = still(s["card"])
        z = 1.0 + 0.035 * ease(u)
        w, h = SW / z, SH / z
        return im.resize((W, H), Image.BICUBIC, box=((SW - w) / 2, (SH - h) / 2, (SW + w) / 2, (SH + h) / 2))
    rect = camera(s, u)
    left, top, w, h = rect
    box = (left, top, left + w, top + h)
    img = still(s["still"]).resize((W, H), Image.BICUBIC, box=box)
    if s.get("still2"):
        k = min(max((u - s["swap"]) / 0.06, 0), 1)
        if k > 0:
            s2 = still(s["still2"]).resize((W, H), Image.BICUBIC, box=box)
            img = Image.blend(img, s2, k)
    for a, b, name in s.get("spot", []):
        bx = BOXES[s.get("still2") if s.get("still2") and u >= s["swap"] and name in BOXES[s["still2"]] else s["still"]].get(name)
        if bx:
            img = spotlight(img, rect, bx, fade(ts, a * s["dur"], b * s["dur"] + (0.5 if b == 1 else 0), 0.35))
    return img  # the title is drawn above the picture (framed), never over it


def frame_at(scenes, t):
    live = [s for s in scenes if s["start"] <= t < s["start"] + s["dur"]]
    if not live:
        live = [scenes[-1]]
    a = render_scene(live[0], t - live[0]["start"])
    if len(live) > 1:
        b = render_scene(live[1], t - live[1]["start"])
        k = ease((t - live[1]["start"]) / XF)
        a = Image.blend(a, b, k)
    return a


# ---------------- captions: burned into a band under the picture, so nothing in the picture is covered ----------------
TOP = 78                                   # the scene's title, above the picture
PW, PH = 1632, 918                         # the picture, scaled whole (16:9), never overlaid
PX, PY = (W - PW) // 2, TOP
BAND_Y = PY + PH


def cues(scenes):
    """Each voice line split into short captions (a clause or a sentence), timed by their share of the line."""
    import re
    out = []
    for s in scenes:
        parts, cur = [], ""
        for bit in re.split(r"(?<=[.,;:?!])\s+", s["say"]):
            if cur and len(cur) + len(bit) + 1 > 78 and not (len(cur) < 24 and len(cur) + len(bit) < 96):
                parts.append(cur); cur = bit
            else:
                cur = f"{cur} {bit}".strip()
        if cur:
            if parts and len(cur) < 24 and len(parts[-1]) + len(cur) < 96:
                parts[-1] = f"{parts[-1]} {cur}"
            else:
                parts.append(cur)
        t, total = s["start"] + LEAD, sum(len(x) for x in parts)
        for x in parts:
            d = LENS[s["id"]] * len(x) / total
            out.append((t, t + d, x))
            t += d
    return out


def framed(img, t, cue_list, scenes=None):
    out = Image.new("RGB", (W, H), PAPER)
    out.paste(img.resize((PW, PH), Image.LANCZOS), (PX, PY))
    d = ImageDraw.Draw(out)
    d.rectangle((PX - 2, PY - 2, PX + PW + 1, PY + PH + 1), outline=INK, width=2)
    live = [s for s in (scenes or []) if s["start"] <= t < s["start"] + s["dur"]]
    if live and live[-1].get("chip"):
        s = live[-1]
        a = fade(t - s["start"], 0.15, s["dur"] - 0.1, 0.3)
        col = tuple(int(int(INK[i:i + 2], 16) * a + int(PAPER[i:i + 2], 16) * (1 - a)) for i in (1, 3, 5))
        d.rectangle((PX, 26, PX + 10, TOP - 16), fill=col)
        d.text((PX + 26, (TOP - 6) / 2 + 2), s["chip"], font=SANS(34, 700), fill=col, anchor="lm")
    text = next((c[2] for c in cue_list if c[0] <= t < c[1] + 0.12), None)
    if text:
        f = SANS(36, 500)
        d.text((W / 2, BAND_Y + (H - BAND_Y) / 2 + 1), text, font=f, fill=INK, anchor="mm")
    return out


def audio(scenes, total, path):
    inputs, filt = [], []
    for i, s in enumerate(scenes):
        inputs += ["-i", f"voice/{s['id']}.wav"]
        ms = int((s["start"] + LEAD) * 1000)
        filt.append(f"[{i}:a]adelay={ms}|{ms},apad[a{i}]")
    mix = "".join(f"[a{i}]" for i in range(len(scenes)))
    filt.append(f"{mix}amix=inputs={len(scenes)}:normalize=0,atrim=0:{total:.2f},loudnorm=I=-16:TP=-1.5:LRA=11[out]")
    subprocess.run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", ";".join(filt), "-map", "[out]",
                    "-ar", "48000", "-c:a", "aac", "-b:a", "160k", path], check=True)


def main():
    scenes, total = plan()
    if len(sys.argv) > 1 and sys.argv[1] == "frames":
        picks = sys.argv[2:] or None
        for s in scenes:
            if picks and s["id"] not in picks:
                continue
            for u in (0.1, 0.55, 0.92):
                t = s["start"] + XF + u * (s["dur"] - 2 * XF)
                framed(frame_at(scenes, t), t, cues(scenes), scenes).save(f"out/check_{s['id']}_{int(u * 100)}.jpg", quality=88)
        return
    cl = cues(scenes)
    n = int(total * FPS)
    enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
                            "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                            "-pix_fmt", "yuv420p", "out/video_tmp.mp4"], stdin=subprocess.PIPE)
    for i in range(n):
        enc.stdin.write(framed(frame_at(scenes, i / FPS), i / FPS, cl, scenes).tobytes())
        if i % 300 == 0:
            print(f"{i}/{n}", flush=True)
    enc.stdin.close()
    assert enc.wait() == 0
    audio(scenes, total, "out/voice.m4a")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", "out/video_tmp.mp4", "-i", "out/voice.m4a", "-map", "0:v", "-map", "1:a",
                    "-c:v", "copy", "-c:a", "copy", "-shortest", "-movflags", "+faststart", "out/customs-demo_tmp.mp4"], check=True)
    import os
    os.replace("out/customs-demo_tmp.mp4", "out/customs-demo.mp4")
    # captions file for players that show subtitles (LinkedIn, YouTube)
    def ts(x):
        return f"{int(x // 3600):02d}:{int(x % 3600 // 60):02d}:{int(x % 60):02d},{int(x * 1000 % 1000):03d}"
    with open("out/customs-demo.srt", "w") as fh:
        for i, (a, b, x) in enumerate(cl, 1):
            fh.write(f"{i}\n{ts(a)} --> {ts(b)}\n{x}\n\n")
    print("done", round(total, 1), "s")


if __name__ == "__main__":
    main()
