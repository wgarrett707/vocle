#!/usr/bin/env python3
"""Build the guessable-singer list (public/data/artists.json).

Steps:
  1. Download Kworb's Spotify monthly-listeners ranking (https://kworb.net/spotify/listeners.html,
     listeners2.html, ...; 2,500 artists per page) down to --min-listeners (default 1,000,000).
  2. Work out who is a person and who is a group, and who sings lead in each group, from Wikidata
     and MusicBrainz (see artist_lookup.py; answers are cached in content/lookup_cache.json).
     Each group is replaced by an entry per lead singer, with the band listed under the name.
     People also get the bands they sang in, so Justin Timberlake shows "*NSYNC".
  3. Apply the hand-edited overrides in content/band_singers.json.
  4. Keep every puzzle answer from content/puzzles.json, carrying it over from the previous
     artists.json if it has dropped below the threshold.
  5. Write the list, most listeners first, and print what still needs a human look.

The first run takes a while because MusicBrainz allows 1 request per second. Later runs reuse the cache.
Run it about once a week, then run scripts/build_puzzles.py.

Usage:  python scripts/build_artists.py [--cache .kworb-cache] [--offline] [--min-listeners N]
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

from artist_lookup import Lookup

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "public" / "data" / "artists.json"
DEFAULT_MAPPING = ROOT / "content" / "band_singers.json"
DEFAULT_PUZZLES = ROOT / "content" / "puzzles.json"
DEFAULT_LOOKUP_CACHE = ROOT / "content" / "lookup_cache.json"
KWORB_URL = "https://kworb.net/spotify/listeners{}.html"
KWORB_USER_AGENT = "Mozilla/5.0 (compatible; singer-list-builder/1.0)"
ROW = re.compile(r'<a href="artist/(\w+?)_songs\.html">(.*?)</a></div></td><td>([\d,]+)</td>')
SPECIAL = str.maketrans({"ø": "o", "æ": "ae", "œ": "oe", "ß": "ss", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "ı": "i"})

LEAD, VOCAL, NONE = 2, 1, 0
BRIEF_STINT_YEARS = 3  # a past lead singer who stayed less than this is dropped (unless famous on their own)
THIS_YEAR = date.today().year


def norm(text: str) -> str:
    """Matching key: lowercase, no accents or punctuation. Mirrors normalize() in public/js/search.js."""
    text = unicodedata.normalize("NFD", text.lower())
    text = "".join(c for c in text if not unicodedata.category(c).startswith("M")).translate(SPECIAL)
    text = re.sub(r"['’‘`´]", "", text)
    return re.sub(r"[\W_]+", " ", text).strip()


def slug(name: str) -> str:
    s = norm(name).replace(" ", "-")
    return s or "artist-" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]


# ---------------------------------------------------------------------------
# Kworb
# ---------------------------------------------------------------------------

def fetch_page(page: int, cache: Path | None) -> str | None:
    suffix = "" if page == 1 else str(page)
    cached = cache / f"listeners{suffix}.html" if cache else None
    if cached and cached.exists() and time.time() - cached.stat().st_mtime < 12 * 3600:
        return cached.read_text(encoding="utf-8")
    url = KWORB_URL.format(suffix)
    print(f"  fetching {url}")
    request = urllib.request.Request(url, headers={"User-Agent": KWORB_USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read().decode("utf-8")
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return None
        raise
    if cached:
        cache.mkdir(parents=True, exist_ok=True)
        cached.write_text(text, encoding="utf-8")
    time.sleep(1.5)  # be polite
    return text


def fetch_ranking(min_listeners: int, cache: Path | None, max_pages: int) -> list[tuple[str, str, int]]:
    """[(spotify id, artist name, monthly listeners)], most listeners first, all >= min_listeners."""
    ranking: list[tuple[str, str, int]] = []
    for page in range(1, max_pages + 1):
        text = fetch_page(page, cache)
        rows = [(sp, html.unescape(name), int(n.replace(",", ""))) for sp, name, n in ROW.findall(text or "")]
        if not rows:
            if page == 1:
                raise SystemExit("Couldn't read any artists from Kworb; the page layout may have changed (see ROW).")
            break
        ranking += [r for r in rows if r[2] >= min_listeners]
        if rows[-1][2] < min_listeners:
            break
    return ranking


# ---------------------------------------------------------------------------
# Who sings in a group
# ---------------------------------------------------------------------------

def vocal_level(attrs: list[str]) -> int:
    if "lead vocals" in attrs:
        return LEAD
    if any(("vocals" in a and "background" not in a) or a == "rap" for a in attrs):
        return VOCAL
    return NONE


def _year(value: str | None) -> int | None:
    return int(value[:4]) if value and value[:4].isdigit() else None


def _merge_links(links: list[dict]) -> dict[str, dict]:
    """MusicBrainz lists one relation per role/period; fold them into one record per artist."""
    merged: dict[str, dict] = {}
    for link in links:
        rec = merged.setdefault(link["mbid"], {"mbid": link["mbid"], "name": link["name"], "level": NONE, "spans": []})
        rec["level"] = max(rec["level"], vocal_level(link["attrs"]))
        rec["spans"].append((_year(link.get("begin")), _year(link.get("end")), link.get("ended", False)))
    return merged


def _brief_past_stint(rec: dict) -> bool:
    """True if every stint is over and together they lasted under BRIEF_STINT_YEARS (when dates are known)."""
    total = 0
    for begin, end, ended in rec["spans"]:
        if not ended:
            return False
        if begin is None or end is None:
            return False
        total += end - begin
    return total < BRIEF_STINT_YEARS


def group_singers(lookup: Lookup, group_mbid: str, notable: set[str]) -> list[dict]:
    """Lead singers of a group as [{mbid, name}]. Falls back to anyone credited with vocals."""
    rec = lookup.mb.get(group_mbid) or {}
    members = _merge_links([l for l in rec.get("links", []) if l["dir"] == "member"])
    best = max((m["level"] for m in members.values()), default=NONE)
    if best == NONE:
        return []
    chosen = [m for m in members.values() if m["level"] == best]
    kept = [m for m in chosen if m["mbid"] in notable or not _brief_past_stint(m)]
    return kept or chosen


def person_bands(lookup: Lookup, person_mbid: str) -> list[dict]:
    """Bands a person sang in (lead or credited vocals, not just backing vocals) as [{mbid, name}]."""
    rec = lookup.mb.get(person_mbid) or {}
    bands = _merge_links([l for l in rec.get("links", []) if l["dir"] == "band"])
    return [b for b in bands.values() if b["level"] != NONE]


# ---------------------------------------------------------------------------
# Merge
# ---------------------------------------------------------------------------

class Singers:
    """Singer entries keyed by MusicBrainz ID when known, else by normalized name."""

    def __init__(self):
        self.entries: dict[str, dict] = {}
        self.by_name: dict[str, str] = {}
        self.redirect: dict[str, str] = {}

    def get(self, mbid: str | None, name: str, listeners: int) -> dict:
        key = mbid or f"name:{norm(name)}"
        key = self.redirect.get(key, key)
        if key not in self.entries:
            existing = self.by_name.get(norm(name))
            # Same name and at least one side has no MusicBrainz ID: assume it's the same person.
            if existing and (key.startswith("name:") or existing.startswith("name:")):
                self.redirect[key] = existing
                key = existing
            else:
                self.entries[key] = {"name": name, "listeners": 0, "bands": {}}
                self.by_name.setdefault(norm(name), key)
        entry = self.entries[key]
        entry["listeners"] = max(entry["listeners"], listeners)
        return entry


def build(ranking, mapping: dict, lookup: Lookup) -> tuple[list[dict], dict]:
    overrides = {norm(band): (band, singers) for band, singers in mapping.get("bands", {}).items()}
    exclude = {norm(name) for name in mapping.get("exclude", [])}
    solo = {norm(name) for name in mapping.get("solo", [])}
    aliases = {norm(name): names for name, names in mapping.get("aliases", {}).items()}

    kworb_by_mbid: dict[str, tuple[str, int, str]] = {}  # mbid -> (Kworb name, listeners, kind)
    for sp, name, listeners in ranking:
        kind, mbid = lookup.identity(sp)
        if mbid and mbid not in kworb_by_mbid:
            kworb_by_mbid[mbid] = (name, listeners, kind)
    notable = {m for m, (_, _, kind) in kworb_by_mbid.items() if kind == "person"}

    def singer_name(mbid: str | None, fallback: str) -> str:
        if mbid and mbid in kworb_by_mbid and kworb_by_mbid[mbid][2] == "person":
            return kworb_by_mbid[mbid][0]
        return lookup.display_name(mbid, fallback) if mbid else fallback

    singers = Singers()
    report = {"no_singer": [], "unclassified": [], "auto_bands": 0, "overridden": 0}
    seen_overrides = set()

    for sp, name, listeners in ranking:
        key = norm(name)
        if key in exclude:
            continue
        kind, mbid = lookup.identity(sp)
        if key in solo:
            kind = "person"

        if key in overrides:
            seen_overrides.add(key)
            report["overridden"] += 1
            for member in overrides[key][1]:
                singers.get(None, member, listeners)["bands"][name] = listeners
            continue

        if kind == "group":
            members = group_singers(lookup, mbid, notable) if mbid else []
            if members:
                report["auto_bands"] += 1
                for m in members:
                    entry = singers.get(m["mbid"], singer_name(m["mbid"], m["name"]), listeners)
                    entry["bands"][name] = max(entry["bands"].get(name, 0), listeners)
                continue
            report["no_singer"].append((name, listeners))  # keep the band itself as a guess
        elif kind not in ("person", "group"):
            report["unclassified"].append((name, listeners))

        singers.get(mbid if kind == "person" else None, name, listeners)

    # Bands people sang in, including bands below the listener threshold (Justin Timberlake -> *NSYNC).
    for sp, name, listeners in ranking:
        if norm(name) in exclude:
            continue
        kind, mbid = lookup.identity(sp)
        if kind != "person" or not mbid:
            continue
        entry = singers.get(mbid, name, listeners)
        for band in person_bands(lookup, mbid):
            band_name, band_listeners = band["name"], 0
            if band["mbid"] in kworb_by_mbid:
                band_name, band_listeners = kworb_by_mbid[band["mbid"]][:2]
            if norm(band_name) in overrides:
                continue  # the override decides who sings in that band
            entry["bands"][band_name] = max(entry["bands"].get(band_name, 0), band_listeners)

    # Overridden bands that aren't on Kworb still show under singers who made the list.
    for key, (band_name, members) in overrides.items():
        if key not in seen_overrides:
            for member in members:
                existing = singers.by_name.get(norm(member))
                if existing:
                    singers.entries[existing]["bands"].setdefault(band_name, 0)

    result, used_ids = [], set()
    for entry in sorted(singers.entries.values(), key=lambda e: -e["listeners"]):
        artist_id = base = slug(entry["name"])
        n = 2
        while artist_id in used_ids:
            artist_id = f"{base}-{n}"
            n += 1
        used_ids.add(artist_id)
        item = {"id": artist_id, "name": entry["name"]}
        bands = [b for b in sorted(entry["bands"], key=lambda b: -entry["bands"][b]) if norm(b) != norm(entry["name"])]
        if bands:
            item["bands"] = bands
        if norm(entry["name"]) in aliases:
            item["aliases"] = aliases[norm(entry["name"])]
        result.append(item)
    return result, report


def gather_lookups(ranking, lookup: Lookup, offline: bool, fallback_limit: int) -> None:
    if offline:
        return
    lookup.resolve_wikidata([sp for sp, _, _ in ranking])
    unknown = [sp for sp, _, _ in ranking[:fallback_limit] if lookup.identity(sp)[0] == "unknown"]
    lookup.resolve_mb_by_spotify(unknown)

    groups = [mbid for sp, _, _ in ranking for kind, mbid in [lookup.identity(sp)] if kind == "group" and mbid]
    lookup.resolve_mb_artists(groups, "groups")
    in_bands = [mbid for sp, _, _ in ranking for kind, mbid in [lookup.identity(sp)]
                if kind == "person" and mbid and lookup.in_band(sp)]
    lookup.resolve_mb_artists(in_bands, "people who were in bands")

    notable = {mbid for sp, _, _ in ranking for kind, mbid in [lookup.identity(sp)] if kind == "person" and mbid}
    non_latin = [m["mbid"] for g in groups for m in group_singers(lookup, g, notable)
                 if m["mbid"] not in notable and lookup.display_name(m["mbid"], m["name"]) == m["name"]
                 and not all(ord(c) < 0x250 or not c.isalpha() for c in m["name"])]
    lookup.resolve_english_names(non_latin)
    lookup.save()


def load_json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output file (default: public/data/artists.json)")
    parser.add_argument("--previous", type=Path, help="previous list to carry answers over from (default: --out)")
    parser.add_argument("--mapping", type=Path, default=DEFAULT_MAPPING)
    parser.add_argument("--puzzles", type=Path, default=DEFAULT_PUZZLES)
    parser.add_argument("--lookup-cache", type=Path, default=DEFAULT_LOOKUP_CACHE)
    parser.add_argument("--min-listeners", type=int, default=1_000_000)
    parser.add_argument("--cache", type=Path, help="folder to cache downloaded Kworb pages in (reused for 12 hours)")
    parser.add_argument("--max-pages", type=int, default=20)
    parser.add_argument("--offline", action="store_true", help="use only cached Wikidata/MusicBrainz answers")
    parser.add_argument("--fallback-limit", type=int, default=6000,
                        help="search MusicBrainz by Spotify link for artists Wikidata doesn't know, among the top N")
    args = parser.parse_args()
    sys.stdout.reconfigure(errors="replace")  # non-Latin names on a Windows console

    previous = load_json(args.previous or args.out, [])
    mapping = load_json(args.mapping, {})
    puzzles = load_json(args.puzzles, {})

    print("Downloading Kworb listener ranking…")
    ranking = fetch_ranking(args.min_listeners, args.cache, args.max_pages)
    print(f"  {len(ranking)} Kworb artists with >= {args.min_listeners:,} monthly listeners")

    print("Looking up people, groups and lead singers…")
    lookup = Lookup(args.lookup_cache)
    gather_lookups(ranking, lookup, args.offline, args.fallback_limit)

    artists, report = build(ranking, mapping, lookup)
    ids = {a["id"] for a in artists}

    # Puzzle answers must always be guessable.
    previous_by_id = {a["id"]: a for a in previous}
    missing = []
    for day, puzzle in sorted(puzzles.items()):
        answer = puzzle.get("answer") if isinstance(puzzle, dict) else None
        if not answer or answer in ids:
            continue
        if answer in previous_by_id:
            artists.append(previous_by_id[answer])
            ids.add(answer)
            print(f"  kept {answer} (answer for {day}) from the previous list")
        else:
            missing.append(f"{day}: {answer}")
    if missing:
        print("These puzzle answers aren't in the new or previous list; add the singer to band_singers.json "
              "or fix the id in puzzles.json:", *missing, sep="\n  ", file=sys.stderr)
        return 1

    print(f"\n{report['auto_bands']} bands resolved to their singers automatically, {report['overridden']} by hand.")
    if report["no_singer"]:
        print(f"{len(report['no_singer'])} groups have no known singer and stay listed under the band name. "
              f"Add the biggest to band_singers.json:")
        for name, n in report["no_singer"][:30]:
            print(f"  {n:>12,}  {name}")
    if report["unclassified"]:
        print(f"{len(report['unclassified'])} artists aren't classified as a person or group (kept as-is). Biggest:")
        for name, n in report["unclassified"][:15]:
            print(f"  {n:>12,}  {name}")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    lines = ",\n".join("  " + json.dumps(a, ensure_ascii=False) for a in artists)
    args.out.write_text(f"[\n{lines}\n]\n", encoding="utf-8")
    with_bands = sum(1 for a in artists if a.get("bands"))
    print(f"\nWrote {len(artists)} singers ({with_bands} with bands) to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
