#!/usr/bin/env python3
"""Build public/data/puzzles.json and public/clips/ from content/puzzles.json.

For every puzzle this:
  * checks the answer id exists in public/data/artists.json and there are exactly 5 clips,
  * strips tag metadata (ID3 in MP3, LIST/INFO chunks in WAV) so a downloaded clip
    can't reveal the song or artist,
  * copies each clip to public/clips/<opaque hash>.<ext>,
  * stores only a hash of the answer and the song titles scrambled with a key derived
    from the answer (see public/js/puzzle.js for the matching decoder),
  * if content/photos/<answer>.jpg exists (scripts/artist_photo.py), copies it to
    public/photos/<opaque hash>.jpg and stores its path and credit scrambled the same way.
Clips in public/clips/ and photos in public/photos/ that are no longer used are deleted.

Usage:  python scripts/build_puzzles.py
"""

import argparse
import base64
import hashlib
import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SRC = ROOT / "content" / "puzzles.json"
PUBLIC = ROOT / "public"
ARTISTS = PUBLIC / "data" / "artists.json"
OUT_JSON = PUBLIC / "data" / "puzzles.json"
OUT_CLIPS = PUBLIC / "clips"
OUT_PHOTOS = PUBLIC / "photos"
PHOTOS = ROOT / "content" / "photos"
CREDITS = PHOTOS / "credits.json"
NUM_CLIPS = 5
OPAQUE_NAME = re.compile(r"^[0-9a-f]{20}\.[a-z0-9]+$")


def answer_hash(day: str, artist_id: str) -> str:
    return hashlib.sha256(f"answer|{day}|{artist_id}".encode("utf-8")).hexdigest()


def scramble_titles(day: str, artist_id: str, titles: list[str]) -> str:
    return scramble("titles", day, artist_id, titles)


def scramble(kind: str, day: str, artist_id: str, value) -> str:
    """JSON, XORed with sha256 blocks of "<kind>|<day>|<artist id>|<block>"."""
    data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    key = f"{kind}|{day}|{artist_id}"
    stream = b""
    block = 0
    while len(stream) < len(data):
        stream += hashlib.sha256(f"{key}|{block}".encode("utf-8")).digest()
        block += 1
    return base64.b64encode(bytes(a ^ b for a, b in zip(data, stream))).decode("ascii")


def strip_mp3_tags(data: bytes) -> bytes:
    while data[:3] == b"ID3" and len(data) > 10:  # ID3v2 at the start (can repeat)
        size = (data[6] & 0x7F) << 21 | (data[7] & 0x7F) << 14 | (data[8] & 0x7F) << 7 | (data[9] & 0x7F)
        footer = 10 if data[5] & 0x10 else 0
        data = data[10 + size + footer:]
    if len(data) >= 128 and data[-128:-125] == b"TAG":  # ID3v1 at the end
        data = data[:-128]
    return data


def strip_wav_tags(data: bytes) -> bytes:
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return data
    keep = []
    pos = 12
    while pos + 8 <= len(data):
        chunk_id = data[pos:pos + 4]
        size = int.from_bytes(data[pos + 4:pos + 8], "little")
        end = pos + 8 + size + (size & 1)
        if chunk_id in (b"fmt ", b"data", b"fact"):
            keep.append(data[pos:end])
        pos = end
    body = b"WAVE" + b"".join(keep)
    return b"RIFF" + len(body).to_bytes(4, "little") + body


def clean_audio(data: bytes, ext: str) -> tuple[bytes, bool]:
    """Returns (data, whether metadata stripping is supported for this format)."""
    if ext == ".mp3":
        return strip_mp3_tags(data), True
    if ext == ".wav":
        return strip_wav_tags(data), True
    return data, False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--src", type=Path, default=DEFAULT_SRC, help="puzzle source file (default: content/puzzles.json)")
    args = parser.parse_args()

    src = json.loads(args.src.read_text(encoding="utf-8"))
    artist_ids = {a["id"] for a in json.loads(ARTISTS.read_text(encoding="utf-8"))}
    base_dir = args.src.parent

    errors: list[str] = []
    warned_formats: set[str] = set()
    out: dict[str, dict] = {}
    files: dict[str, bytes] = {}  # opaque name -> cleaned bytes
    photos: dict[str, bytes] = {}  # opaque name -> jpeg
    credits = json.loads(CREDITS.read_text(encoding="utf-8")) if CREDITS.exists() else {}

    for day in sorted(k for k in src if not k.startswith("_")):
        puzzle = src[day]
        try:
            date.fromisoformat(day)
        except ValueError:
            errors.append(f"{day}: key is not a YYYY-MM-DD date")
            continue
        answer = puzzle.get("answer")
        if answer not in artist_ids:
            errors.append(f"{day}: answer '{answer}' is not in {ARTISTS.relative_to(ROOT)}")
        clips = puzzle.get("clips", [])
        if len(clips) != NUM_CLIPS:
            errors.append(f"{day}: needs exactly {NUM_CLIPS} clips, found {len(clips)}")

        urls, titles = [], []
        for i, clip in enumerate(clips, 1):
            path = base_dir / clip.get("file", "")
            title = (clip.get("title") or "").strip()
            if not title:
                errors.append(f"{day} clip {i}: missing title")
            if not path.is_file():
                errors.append(f"{day} clip {i}: file not found: {path}")
                continue
            ext = path.suffix.lower()
            data, cleaned = clean_audio(path.read_bytes(), ext)
            if not cleaned and ext not in warned_formats:
                warned_formats.add(ext)
                print(f"warning: can't strip metadata from {ext} files; strip tags yourself "
                      f"(e.g. ffmpeg -i in{ext} -map_metadata -1 -c copy out{ext})")
            name = hashlib.sha256(data).hexdigest()[:20] + ext
            files[name] = data
            urls.append(f"clips/{name}")
            titles.append(title)

        if answer:
            out[day] = {"h": answer_hash(day, answer), "clips": urls, "t": scramble_titles(day, answer, titles)}
            photo = PHOTOS / f"{answer}.jpg"
            if photo.is_file():
                data = photo.read_bytes()
                name = hashlib.sha256(data).hexdigest()[:20] + ".jpg"
                photos[name] = data
                credit = credits.get(answer, {})
                out[day]["p"] = scramble("photo", day, answer, {
                    "src": f"photos/{name}",
                    "author": credit.get("author", ""), "license": credit.get("license", ""), "page": credit.get("page", ""),
                })
            else:
                print(f"note: {day} ({answer}) has no photo; run scripts/artist_photo.py {answer}")

    if errors:
        print("Not built; fix these first:", *errors, sep="\n  ", file=sys.stderr)
        return 1

    OUT_CLIPS.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        target = OUT_CLIPS / name
        if not target.exists():
            target.write_bytes(data)
    removed = 0
    for old in OUT_CLIPS.iterdir():
        if OPAQUE_NAME.match(old.name) and old.name not in files:
            old.unlink()
            removed += 1

    OUT_PHOTOS.mkdir(parents=True, exist_ok=True)
    for name, data in photos.items():
        if not (OUT_PHOTOS / name).exists():
            (OUT_PHOTOS / name).write_bytes(data)
    for old in OUT_PHOTOS.iterdir():
        if OPAQUE_NAME.match(old.name) and old.name not in photos:
            old.unlink()

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({"v": 1, "puzzles": out}, indent=1) + "\n", encoding="utf-8")
    print(f"Built {len(out)} puzzles, {len(files)} clips, {len(photos)} photos ({removed} stale clips removed) -> "
          f"{OUT_JSON.relative_to(ROOT)}, {OUT_CLIPS.relative_to(ROOT)}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
