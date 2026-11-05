"""Make a 2-beat job folder for a render test: two generated PNGs, two sine-tone voice clips, a
storyboard. No paid API is touched.   python3 make_test_job.py /tmp/au-test-job"""

import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

job = Path(sys.argv[1])
(job / "images").mkdir(parents=True, exist_ok=True)
(job / "audio").mkdir(exist_ok=True)
for i, (c1, c2) in enumerate([((20, 40, 90), (240, 180, 90)), ((60, 20, 70), (90, 200, 200))], 1):
    im = Image.new("RGB", (1920, 1080))
    d = ImageDraw.Draw(im)
    for y in range(1080):
        t = y / 1079
        d.line([(0, y), (1920, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(c1, c2)))
    d.ellipse([760, 240, 1160, 640], fill=(250, 240, 200))
    d.rectangle([880, 640, 1040, 900], fill=(15, 15, 25))
    d.text((60, 60), f"TEST BEAT {i}", fill=(255, 255, 255))
    im.save(job / "images" / f"beat_{i:02}.png")
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"sine=f={200 + i * 80}:d=3",
            "-ar",
            "48000",
            "-ac",
            "2",
            str(job / "audio" / f"vo_{i:02}.wav"),
        ],
        check=True,
    )
art = str(job / "images" / "beat_01.png")
json.dump(
    {
        "title": "Test Render Two Beats",
        "thumbnail_text": "TEST Two Beats",
        "description": "test",
        "tags": ["test"],
        "key_art": art,
        "beats": [
            {"narration": "First test beat.", "image": art, "motion": "zoom_in"},
            {"narration": "Second test beat.", "image": str(job / "images" / "beat_02.png"), "motion": "pan_left"},
        ],
    },
    open(job / "storyboard.json", "w"),
    indent=2,
)
print(f"test job ready: {job}")
