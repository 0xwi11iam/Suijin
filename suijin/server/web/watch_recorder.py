"""Engagement screen recorder.

Renders an engagement's live view in a headless browser and captures it the
way a screen recorder would: a JPEG frame every half second, deduplicated so
identical frames cost nothing, assembled into a playing webm by ffmpeg.

Run per engagement:
    python3 -m suijin.server.web.watch_recorder <session-id> <out-dir> [--url base]

The console spawns this when an engagement starts and kills it on stop or
delete. Files land in <out-dir>/ (the engagement folder's recording/):
    frame-NNNNNNN.jpg   the changed frames, in order
    manifest.json       frame index: {name, ts, wall} per frame
    recording.webm      the video (rewritten on each clean stop; also
                        refreshed every 30 s while live)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

FRAME_INTERVAL = 0.5  # seconds between captures
HEARTBEAT = 1.0  # seconds; a frame is kept even if unchanged this often
VIDEO_EVERY = 30.0  # seconds between video rebuilds while live
WIDTH, HEIGHT, QUALITY = 1440, 900, 72


def _diff_bytes(prev: bytes, new: bytes) -> bool:
    """True when the new frame differs enough from the previous one."""
    from io import BytesIO

    a = Image.open(BytesIO(prev)).convert("L").resize((WIDTH // 4, HEIGHT // 4))
    b = Image.open(BytesIO(new)).convert("L").resize((WIDTH // 4, HEIGHT // 4))
    pa, pb = a.tobytes(), b.tobytes()
    changed = sum(1 for x, y in zip(pa, pb, strict=False) if abs(x - y) > 8)
    return changed > len(pa) * 0.002  # >0.2 % of pixels moved


def _encode(frames_dir: Path, out: Path) -> None:
    """Assemble the frame sequence into a 2 fps webm (ffmpeg -framerate)."""
    frames = sorted(frames_dir.glob("frame-*.jpg"))
    if not frames:
        return
    first = frames[0]
    tmp = out.with_suffix(".tmp.webm")
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-framerate", "2", "-i", str(first),
        "-c:v", "libvpx-vp9", "-b:v", "600k",
        "-vf", f"scale={WIDTH}:{HEIGHT}",
        str(tmp),
    ]
    # -i needs a pattern; use the numbered sequence
    cmd[6:8] = ["-i", str(frames_dir / "frame-%07d.jpg")]
    try:
        subprocess.run(cmd, check=True, timeout=120)
        tmp.replace(out)
    except Exception:
        tmp.unlink(missing_ok=True)


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    base = "http://127.0.0.1:8790"
    for a in sys.argv[1:]:
        if a.startswith("--url="):
            base = a.split("=", 1)[1]
    if len(args) < 2:
        print("usage: watch_recorder <session-id> <out-dir> [--url=base]", file=sys.stderr)
        return 2
    session, out_dir = args[0], Path(args[1])
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "recorder.pid").write_text(str(os.getpid()))
    frames_dir = out_dir / "frames"
    frames_dir.mkdir(exist_ok=True)
    manifest_path = out_dir / "manifest.json"
    video_path = out_dir / "recording.webm"

    from playwright.sync_api import sync_playwright

    manifest: list[dict] = []
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text())
        except Exception:
            manifest = []
    seq = len(manifest)
    last_kept: bytes | None = None
    last_kept_at = 0.0
    last_video = 0.0

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_context(viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=1).new_page()
        page.goto(f"{base}/watch/{session}", wait_until="domcontentloaded")
        try:
            while True:
                now = time.time()
                shot = page.screenshot(type="jpeg", quality=QUALITY)
                changed = last_kept is None or _diff_bytes(last_kept, shot)
                heartbeat = (now - last_kept_at) >= HEARTBEAT
                if changed or heartbeat:
                    seq += 1
                    name = f"frame-{seq:07d}.jpg"
                    (frames_dir / name).write_bytes(shot)
                    manifest.append({"name": name, "ts": round(now, 3), "wall": time.strftime("%H:%M:%S")})
                    manifest_path.write_text(json.dumps(manifest[-20000:]))
                    last_kept = shot
                    last_kept_at = now
                if now - last_video >= VIDEO_EVERY and seq:
                    _encode(frames_dir, video_path)
                    last_video = now
                time.sleep(FRAME_INTERVAL)
        except KeyboardInterrupt:
            pass
        finally:
            if seq:
                _encode(frames_dir, video_path)
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
