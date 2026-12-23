#!/usr/bin/env python3
"""Fetch a freely licensed photo of an artist for the results card.

The photo comes from Wikimedia Commons: the image on the artist's Wikidata entry (P18).
Everything on Commons is free to reuse with credit, so the photographer and licence are
saved as well and shown under the card.

For each artist this writes
  content/photos/<artist-id>.jpg   black and white, 3:4 (600x800), no metadata
  content/photos/credits.json      <artist-id> -> {file, author, license, page}
and build_puzzles.py then publishes it under an opaque name, scrambled like the titles.

The artist is found by their Spotify id when the clip plan has it (most reliable), else by
their exact English name among people on Wikidata who have a Spotify id (i.e. musicians).

Usage (needs Pillow, e.g. the tools venv):
  python scripts/artist_photo.py taylor-swift adele
  python scripts/artist_photo.py taylor-swift --file "Taylor Swift 2023.jpg"   # pick the Commons file
  python scripts/artist_photo.py taylor-swift --focus 0.5,0.3                 # crop centre (x,y fractions)
  python scripts/artist_photo.py --all            # every puzzle answer that has no photo yet
"""

from __future__ import annotations

import argparse
import html
import io
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parent.parent
ARTISTS = ROOT / "public" / "data" / "artists.json"
PUZZLES = ROOT / "content" / "puzzles.json"
WORK = ROOT / "content" / "work"
PHOTOS = ROOT / "content" / "photos"
CREDITS = PHOTOS / "credits.json"
USER_AGENT = "VocleBuild/0.1 (personal game prototype; artist photo fetcher)"
SPARQL = "https://query.wikidata.org/sparql"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
SIZE = (600, 800)  # 3:4, portrait


def get(url: str, *, data: bytes | None = None, accept: str = "application/json") -> bytes:
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, "Accept": accept})
            with urllib.request.urlopen(req, timeout=40) as res:
                return res.read()
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))
    raise RuntimeError("unreachable")


def sparql(query: str) -> list[dict]:
    body = urllib.parse.urlencode({"query": query, "format": "json"}).encode()
    res = json.loads(get(SPARQL, data=body, accept="application/sparql-results+json"))
    return res["results"]["bindings"]


def own_spotify_id(artist: dict) -> str | None:
    """The artist's own Spotify id from their clip plan (not a band's)."""
    plan = WORK / artist["id"] / "plan.json"
    if not plan.exists():
        return None
    for src in json.loads(plan.read_text(encoding="utf-8")).get("sources", []):
        if src.get("name", "").casefold() == artist["name"].casefold():
            return src.get("spotify_id")
    return None


def find_commons_file(artist: dict) -> str | None:
    sp = own_spotify_id(artist)
    if sp:
        rows = sparql(f'SELECT ?img WHERE {{ ?item wdt:P1902 "{sp}"; wdt:P18 ?img. }} LIMIT 1')
        if rows:
            return rows[0]["img"]["value"]
    name = artist["name"].replace("\\", "").replace('"', '\\"')
    rows = sparql(f'''SELECT ?item ?img WHERE {{
  {{ ?item rdfs:label "{name}"@en }} UNION {{ ?item skos:altLabel "{name}"@en }}
  ?item wdt:P31 wd:Q5; wdt:P1902 ?spotify; wdt:P18 ?img.
}} LIMIT 5''')
    items = {r["item"]["value"] for r in rows}
    if len(items) > 1:
        print(f"  note: {len(items)} people named {artist['name']} on Wikidata; using the first. "
              f"Check the photo, or pass --file.")
    return rows[0]["img"]["value"] if rows else None


def plain(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def commons_info(file_name: str) -> dict:
    params = {
        "action": "query", "format": "json", "prop": "imageinfo", "titles": f"File:{file_name}",
        "iiprop": "url|extmetadata", "iiurlwidth": "960",  # a standard thumbnail size (others get rate-limited)
    }
    pages = json.loads(get(f"{COMMONS_API}?{urllib.parse.urlencode(params)}"))["query"]["pages"]
    page = next(iter(pages.values()))
    if "imageinfo" not in page:
        raise SystemExit(f"Commons has no file named {file_name!r}")
    info = page["imageinfo"][0]
    meta = info.get("extmetadata", {})
    value = lambda k: plain(meta.get(k, {}).get("value", ""))  # noqa: E731
    return {
        "url": info.get("thumburl") or info["url"],
        "original": info["url"],
        "file": file_name,
        "author": value("Artist") or value("Credit") or "Unknown",
        "license": value("LicenseShortName") or "see source",
        "page": info.get("descriptionurl") or f"https://commons.wikimedia.org/wiki/File:{urllib.parse.quote(file_name)}",
    }


def make_card_photo(data: bytes, focus: tuple[float, float]) -> bytes:
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("L")
    w, h = img.size
    tw, th = SIZE
    # largest 3:4 box that fits, centred on the focus point (faces tend to sit high)
    cw, ch = (w, round(w * th / tw)) if w * th / tw <= h else (round(h * tw / th), h)
    x = min(max(0, round(focus[0] * w - cw / 2)), w - cw)
    y = min(max(0, round(focus[1] * h - ch / 2)), h - ch)
    img = img.crop((x, y, x + cw, y + ch)).resize(SIZE, Image.LANCZOS)
    img = ImageOps.autocontrast(img, cutoff=1)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=84, optimize=True, progressive=True)  # no EXIF is written
    return out.getvalue()


def fetch(artist: dict, file_name: str | None, focus: tuple[float, float]) -> bool:
    if not file_name:
        url = find_commons_file(artist)
        if not url:
            print(f"{artist['name']}: no photo on Wikidata. Find one on commons.wikimedia.org and pass --file.")
            return False
        file_name = urllib.parse.unquote(url.rsplit("/", 1)[-1]).replace("_", " ")
    info = commons_info(file_name)
    thumb, original = info.pop("url"), info.pop("original")
    data = None
    # a thumbnail Commons hasn't made yet can be refused (429): try other standard sizes, then the file
    tries = [thumb] + [re.sub(r"/\d+px-", f"/{w}px-", thumb) for w in (1280, 500) if "px-" in thumb] + [original]
    for i, url in enumerate(dict.fromkeys(tries)):
        try:
            data = get(url, accept="image/*")
            break
        except urllib.error.HTTPError as err:
            if err.code != 429 or i == len(tries) - 1:
                raise
            time.sleep(5)
    photo = make_card_photo(data, focus)
    PHOTOS.mkdir(parents=True, exist_ok=True)
    (PHOTOS / f"{artist['id']}.jpg").write_bytes(photo)
    credits = json.loads(CREDITS.read_text(encoding="utf-8")) if CREDITS.exists() else {}
    credits[artist["id"]] = info
    CREDITS.write_text(json.dumps(credits, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{artist['name']}: {info['file']} ({info['author']}, {info['license']}) -> "
          f"{(PHOTOS / (artist['id'] + '.jpg')).relative_to(ROOT)}")
    return True


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("artists", nargs="*", help="artist ids (from public/data/artists.json)")
    p.add_argument("--all", action="store_true", help="every puzzle answer without a photo yet")
    p.add_argument("--file", help="Commons file name to use instead of the Wikidata image")
    p.add_argument("--focus", default="0.5,0.35", help="crop centre as x,y fractions (default 0.5,0.35)")
    args = p.parse_args()

    by_id = {a["id"]: a for a in json.loads(ARTISTS.read_text(encoding="utf-8"))}
    ids = list(args.artists)
    if args.all:
        answers = [v["answer"] for k, v in json.loads(PUZZLES.read_text(encoding="utf-8")).items() if not k.startswith("_")]
        ids += [a for a in answers if not (PHOTOS / f"{a}.jpg").exists() and a not in ids]
    if not ids:
        p.error("name at least one artist id, or pass --all")
    if args.file and len(ids) != 1:
        p.error("--file needs exactly one artist")
    focus = tuple(float(v) for v in args.focus.split(","))
    ok = True
    for aid in ids:
        if aid not in by_id:
            print(f"{aid}: not in {ARTISTS.relative_to(ROOT)}")
            ok = False
            continue
        try:
            ok &= fetch(by_id[aid], args.file, focus)
        except Exception as err:  # keep going with the others
            print(f"{aid}: failed: {err}")
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
