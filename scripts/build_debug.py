#!/usr/bin/env python3
"""Build the local debug puzzles: one puzzle for every finished singer in content/work/.

Each singer whose five clips are done (content/work/<artist>/clips/1.mp3 ... 5.mp3) gets a
puzzle on a made-up day in 2099, built exactly like the real ones (see build_puzzles.py):
answer hashed, titles and photo scrambled, clip metadata stripped. Written to

  public/debug/puzzles.json   {"v": 1, "puzzles": {day: puzzle}, "artists": [{id, name, day}]}
  public/debug/clips/, public/debug/photos/

public/debug/ is gitignored (its artist list names every answer), so it never reaches the
repo or the live site. The site only looks for it when running locally, where a "Debug"
picker in the corner lets you play any of these singers as if it were their day.

Usage:  python scripts/build_debug.py
"""

import hashlib
import json
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_puzzles import ARTISTS, CREDITS, NUM_CLIPS, PHOTOS, ROOT, answer_hash, clean_audio, scramble, scramble_titles  # noqa: E402

WORK = ROOT / "content" / "work"
OUT = ROOT / "public" / "debug"
FIRST_DAY = date(2099, 1, 1)


def main() -> int:
    artists = {a["id"]: a for a in json.loads(ARTISTS.read_text(encoding="utf-8"))}
    credits = json.loads(CREDITS.read_text(encoding="utf-8")) if CREDITS.exists() else {}

    ready = []
    for plan_path in sorted(WORK.glob("*/plan.json")):
        artist = plan_path.parent.name
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        clips = sorted(plan.get("clips", []), key=lambda c: c.get("n", 0))
        files = [plan_path.parent / "clips" / f"{n}.mp3" for n in range(1, NUM_CLIPS + 1)]
        if len(clips) != NUM_CLIPS or any(c.get("status") != "done" for c in clips) or not all(f.is_file() for f in files):
            print(f"skip {artist}: its {NUM_CLIPS} clips aren't all finished")
            continue
        if artist not in artists:
            print(f"skip {artist}: not in {ARTISTS.relative_to(ROOT)}")
            continue
        ready.append((artist, [c.get("title", "") for c in clips], files))

    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "clips").mkdir(parents=True)
    (OUT / "photos").mkdir()

    puzzles, index = {}, []
    for i, (artist, titles, files) in enumerate(ready):
        day = (FIRST_DAY + timedelta(days=i)).isoformat()
        urls = []
        for f in files:
            data, _ = clean_audio(f.read_bytes(), f.suffix.lower())
            name = hashlib.sha256(data).hexdigest()[:20] + f.suffix.lower()
            (OUT / "clips" / name).write_bytes(data)
            urls.append(f"debug/clips/{name}")
        puzzle = {"h": answer_hash(day, artist), "clips": urls, "t": scramble_titles(day, artist, titles)}
        photo = PHOTOS / f"{artist}.jpg"
        if photo.is_file():
            data = photo.read_bytes()
            name = hashlib.sha256(data).hexdigest()[:20] + ".jpg"
            (OUT / "photos" / name).write_bytes(data)
            credit = credits.get(artist, {})
            puzzle["p"] = scramble("photo", day, artist, {
                "src": f"debug/photos/{name}",
                "author": credit.get("author", ""), "license": credit.get("license", ""), "page": credit.get("page", ""),
            })
        puzzles[day] = puzzle
        index.append({"id": artist, "name": artists[artist]["name"], "day": day})

    (OUT / "puzzles.json").write_text(json.dumps({"v": 1, "puzzles": puzzles, "artists": index}, indent=1) + "\n", encoding="utf-8")
    print(f"Built {len(puzzles)} debug puzzles -> {OUT.relative_to(ROOT)}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
