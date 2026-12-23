#!/usr/bin/env python3
"""Make a puzzle's 5 vocal clips: pick songs, download, cut, separate vocals, review, approve.

    python scripts/make_clips.py run "Billie Joe Armstrong"      # everything, separation on this CPU
    (open content/work/billie-joe-armstrong/review.html and listen)
    python scripts/make_clips.py redo billie-joe-armstrong --clip 3 --at 1:02
    python scripts/make_clips.py approve billie-joe-armstrong --date 2026-12-20

Run it with the tools venv (see README): %LOCALAPPDATA%\\vocle\\venv\\Scripts\\python.

How the clips are chosen
  * Songs: the singer's Spotify catalog plus their bands' catalogs, with total streams from
    Kworb. Live/demo/remix/acoustic versions are dropped, other versions of the same song
    (remasters, edits) are merged, and songs they're only featured on are skipped.
  * Clip 5 is the most-streamed song. Clips 1-4 aim for fixed stream counts, so "obscure"
    means the same for every artist however big they are: ~5M, ~15M, ~50M, ~150M streams
    (--depth, in millions). Each takes the song closest to its target (on a log scale), so an
    artist with a small catalog gets their deepest songs. --deepest N picks by rank instead.
    --before YEAR skips songs released in or after YEAR (e.g. a band's songs with a later
    singer); --chorus starts every clip at a chorus (for bands where someone else sings or
    raps the verses).
  * Only songs from the artist's prime are used: the years their biggest songs came out (weighted
    by streams, plus a little slack), so no 2021 single for a band that peaked in 1999.
    --era 1997-2005 sets it by hand; --era off turns it off. --ban TITLE: never pick that song.
  * Timing comes from synced lyrics (LRCLIB). Clip 5 starts at the chorus (the most repeated
    lyric line); clips 1-4 start at a verse line. The YouTube upload is matched to the lyrics by
    duration so the timestamps line up.
  * The window is exactly the 5 s that will play, starting just before that lyric line. Check
    and adjust the windows in the editor first; the RoFormer model then separates just those 5 s.

Commands
  run ARTIST...        prepare + separate (this CPU) + finish
  batch ARTIST...      overnight version of run: skips artists already prepared, keeps going past
                       failures, separates every prepared window, keeps the PC awake; re-run to resume
  prepare ARTIST...    pick songs, download, find lyrics, cut windows to content/work/<id>/windows
  separate [ARTIST...] run the vocal model on this computer (all prepared artists if none given)
  pack [ARTIST...]     zip prepared windows for the Colab notebook (colab/separate_vocals.ipynb)
  unpack ZIP           read the notebook's vocals zip, then finish those artists
  finish ARTIST...     pick the best 5 s, level, fade, encode MP3, write review.html
  redo ARTIST --clip N [--song TITLE | --rank R] [--at M:SS] [--video YOUTUBE_ID]
  rechoose ARTIST... [--clips 1,2,3,4] [--ban TITLE]   pick the songs again (e.g. after changing
                       the rules); clips whose song stays the same are kept as they are
  swap ARTIST A B      swap the songs of clips A and B (also in the editor: the arrows)
  era ARTIST...        show each artist's prime years and which picks fall outside them
  approve ARTIST [--date YYYY-MM-DD] [--replace]
  songs ARTIST         list the ranked catalog (to pick --song / --rank)
"""

from __future__ import annotations

import argparse
import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_artists import ROW as RANKING_ROW, fetch_page, norm  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "content" / "work"
KWORB_CACHE = ROOT / ".kworb-cache"
ARTISTS = ROOT / "public" / "data" / "artists.json"
PUZZLES = ROOT / "content" / "puzzles.json"
TOOLS = Path(os.environ.get("VOCLE_TOOLS") or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "vocle")
MODEL_DIR = TOOLS / "models"
MODEL = "model_bs_roformer_ep_317_sdr_12.9755.ckpt"
USER_AGENT = "SingerGameClipTool/0.1 (prototype)"

CLIP = 5.0          # final clip length (s)
LEAD = 0.25         # the 5 s window starts this long before its lyric line (timestamps run late)
FALLBACK_AT = 0.3   # no usable lyrics: the window starts this far into the song (check it by ear)
SONGS_FRESH_DAYS = 7
DEPTH = [5e6, 15e6, 50e6, 150e6]  # target total streams for clips 1-4 (clip 5 = biggest hit)
LABELS = ["Deep cut", "Lesser-known song", "Known song", "Popular song", "Biggest hit"]

VARIANT = re.compile(
    r"\b(live|demo|acoustic|remix|mix|reanimation|re(?=:)|instrumental|karaoke|sessions?|commentary|interview|"
    r"a ?cappella|unplugged|rehearsal|bbc|stripped|orchestral|piano version|sped up|slowed)\b", re.I)
HOLIDAY = re.compile(r"christmas|xmas|santa|rudolph|silent night|jingle|mistletoe|snowman|sleigh|"
                     r"winter wonderland|holiday|noel|hallelujah|o holy|let it snow|frosty|reindeer", re.I)
TRIBUTE = re.compile(r"karaoke|tribute|originally performed|made famous|in the style of|lullaby|"
                     r"renditions?|performs|instrumental|cover|piano version|string quartet", re.I)
COLLAB = re.compile(r"[(\[]\s*(feat|ft|with)\b|\bfeat\.", re.I)  # another singer on the track
SKIP_TITLE = re.compile(r"\b(intro|interlude|skit|outro|prelude|reprise)\b", re.I)
BAD_UPLOAD = re.compile(
    r"\b(live|karaoke|cover|instrumental|8d|slowed|sped|nightcore|reverb|remix|acoustic|"
    r"reaction|tutorial|lesson|drumless|backing track|bass boosted)\b", re.I)
SONG_ROW = re.compile(
    r'<tr><td class="text"><div>(\* )?<a href="https://open\.spotify\.com/track/(\w+)"[^>]*>(.*?)</a>'
    r'</div></td><td>([\d,]+)</td>')
LRC_LINE = re.compile(r"^((?:\[\d+:\d+(?:[.:]\d+)?\])+)(.*)$")
LRC_TIME = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")

sys.stdout.reconfigure(errors="replace")


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def log(*args):
    print(*args, flush=True)


def http_get(url: str, *, as_json: bool = False, timeout: int = 30):
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as res:
                data = res.read().decode("utf-8")
            return json.loads(data) if as_json else data
        except urllib.error.HTTPError as err:
            if err.code == 404:
                return None
            if attempt == 2:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(2 * (attempt + 1))


def run_cmd(args: list[str]) -> str:
    res = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        raise RuntimeError(f"{Path(args[0]).name} failed: {res.stderr.strip()[-600:]}")
    return res.stdout


def fmt_time(sec: float | None) -> str:
    if sec is None:
        return "-"
    return f"{int(sec // 60)}:{sec % 60:04.1f}"


def parse_time(text: str) -> float:
    if ":" in text:
        m, s = text.split(":", 1)
        return int(m) * 60 + float(s)
    return float(text)


def similar(a: str, b: str) -> float:
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if a in b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------------------
# artist -> Spotify catalogs
# ---------------------------------------------------------------------------

def load_artists() -> list[dict]:
    return json.loads(ARTISTS.read_text(encoding="utf-8"))


def resolve_artist(query: str, artists: list[dict]) -> dict:
    key = norm(query)
    for a in artists:
        if a["id"] == query or norm(a["name"]) == key:
            return a
    by_band = [a for a in artists if any(norm(b) == key for b in a.get("bands", []))]
    if len(by_band) == 1:
        return by_band[0]
    if by_band:
        names = ", ".join(f'{a["name"]} ({a["id"]})' for a in by_band)
        raise SystemExit(f'"{query}" is a band with several singers: {names}. Pick one.')
    raise SystemExit(f'"{query}" is not in public/data/artists.json.')


def spotify_ranking() -> dict[str, tuple[str, int]]:
    """normalized name -> (spotify id, listeners), most listeners wins on a name clash."""
    pages = sorted(KWORB_CACHE.glob("listeners*.html"))
    texts = [p.read_text(encoding="utf-8") for p in pages]
    if not texts:
        page = 1
        while True:
            text = fetch_page(page, KWORB_CACHE)
            if not text or not RANKING_ROW.search(text):
                break
            texts.append(text)
            page += 1
    out: dict[str, tuple[str, int]] = {}
    for text in texts:
        for sp, name, n in RANKING_ROW.findall(text):
            k = norm(html.unescape(name))
            listeners = int(n.replace(",", ""))
            if k not in out or out[k][1] < listeners:
                out[k] = (sp, listeners)
    return out


def find_sources(artist: dict, overrides: list[str] | None) -> list[dict]:
    ranking = spotify_ranking()
    sources = []
    for name in [artist["name"], *artist.get("bands", [])]:
        hit = ranking.get(norm(name))
        if hit:
            sources.append({"name": name, "spotify_id": hit[0], "listeners": hit[1]})
    for sp in overrides or []:
        if not any(s["spotify_id"] == sp for s in sources):
            sources.append({"name": artist["name"], "spotify_id": sp, "listeners": 0})
    if not sources:
        raise SystemExit(f'No Spotify artist found on Kworb for {artist["name"]} or their bands. '
                         "Pass --spotify-id (from the artist's open.spotify.com URL).")
    return sources


def fetch_songs(spotify_id: str) -> str:
    KWORB_CACHE.mkdir(exist_ok=True)
    path = KWORB_CACHE / f"songs_{spotify_id}.html"
    if path.exists() and time.time() - path.stat().st_mtime < SONGS_FRESH_DAYS * 86400:
        return path.read_text(encoding="utf-8")
    text = http_get(f"https://kworb.net/spotify/artist/{spotify_id}_songs.html")
    if not text:
        raise RuntimeError(f"Kworb has no songs page for {spotify_id}")
    path.write_text(text, encoding="utf-8")
    time.sleep(1)
    return text


def split_title(title: str) -> tuple[str, bool]:
    """'Holiday - Live at X' -> ('Holiday', True). Returns (base title, is a variant version)."""
    base, extra = title, []
    m = re.match(r"^(.*?)\s*[(\[](?:feat|ft|with)\b[^)\]]*$", base, re.I)  # cut off by Kworb: "(feat. A, B, The Ameri"
    if m:
        base, extra = m.group(1), ["feat"]
    m = re.match(r"^(.*?)\s+[-\u2013\u2014]\s+(.*)$", base)  # "Song - Live", "Song \u2013 string version"
    if m:
        base, extra = m.group(1), [m.group(2)]
    while True:  # trailing (feat. X) / [Remastered 2009] / (Live) ...
        m = re.match(r"^(.*?)\s*[(\[]([^()\[\]]*)[)\]]\s*$", base)
        if not m or not re.search(r"\b(feat|ft|with|remaster|live|demo|version|edit|remix|mix|mono|"
                                  r"stereo|acoustic|instrumental|session|deluxe|bonus|from|taylor|reanimation|re(?=:))",
                                  m.group(2), re.I):
            break
        base, extra = m.group(1), extra + [m.group(2)]
    variant = any(VARIANT.search(e) for e in extra)
    return base.strip() or title, variant


def build_catalog(sources: list[dict], include_features: bool) -> list[dict]:
    groups: dict[str, dict] = {}
    for src in sources:
        text = fetch_songs(src["spotify_id"])
        for feat, track, raw, streams in SONG_ROW.findall(text):
            if feat and not include_features:
                continue
            title = html.unescape(raw)
            base, variant = split_title(title)
            if SKIP_TITLE.search(base) or " / " in base:  # interludes, medleys ("Holiday / Boulevard of...")
                continue
            key = norm(base)
            if not key:
                continue
            n = int(streams.replace(",", ""))
            g = groups.setdefault(key, {"title": base, "streams": 0, "versions": []})
            g["streams"] += n
            g["versions"].append({"title": title, "track": track, "streams": n, "variant": variant,
                                  "source": src["name"], "feature": bool(feat)})
    songs = []
    for g in groups.values():
        studio = [v for v in g["versions"] if not v["variant"]]
        if not studio:
            continue
        best = max(studio, key=lambda v: v["streams"])
        songs.append({"title": g["title"], "streams": g["streams"], "track": best["track"],
                      "source": best["source"], "feature": best["feature"], "versions": len(g["versions"]),
                      "collab": bool(COLLAB.search(best["title"]))})
    songs.sort(key=lambda s: -s["streams"])
    for i, s in enumerate(songs, 1):
        s["rank"] = i
    return songs


_CREDITS: dict[str, list[str]] | None = None


def track_credits(track_id: str) -> list[str]:
    """Artists credited on a Spotify track (Kworb doesn't show co-artists). [] if unknown."""
    global _CREDITS
    path = KWORB_CACHE / "spotify_credits.json"
    if _CREDITS is None:
        _CREDITS = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if track_id not in _CREDITS:
        try:
            text = http_get(f"https://open.spotify.com/track/{track_id}") or ""
        except Exception:  # noqa: BLE001
            return []
        m = re.search(r'music:musician_description" content="([^"]*)"', text)
        _CREDITS[track_id] = [html.unescape(x).strip() for x in m.group(1).split(",")] if m else []
        KWORB_CACHE.mkdir(exist_ok=True)
        save_json(path, _CREDITS)
        time.sleep(0.3)
    return _CREDITS[track_id]


_LENGTHS: dict[str, int | None] | None = None


def track_length(track_id: str) -> int | None:
    """Length in seconds of a Spotify track (from its public page), cached. None if unknown."""
    global _LENGTHS
    path = KWORB_CACHE / "spotify_lengths.json"
    if _LENGTHS is None:
        _LENGTHS = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not track_id:
        return None
    if track_id not in _LENGTHS:
        try:
            text = http_get(f"https://open.spotify.com/track/{track_id}") or ""
        except Exception:  # noqa: BLE001
            return None
        m = re.search(r'music:duration" content="(\d+)"', text)
        _LENGTHS[track_id] = int(m.group(1)) if m else None
        KWORB_CACHE.mkdir(exist_ok=True)
        save_json(path, _LENGTHS)
        time.sleep(0.3)
    return _LENGTHS[track_id]


def target_indices(songs: list[dict], depth: list[float]) -> list[int]:
    """Clip 1..5 catalog indices: clips 1-4 the song nearest each target stream count (on a
    log scale), clip 5 the top song. Kept distinct and getting deeper toward clip 1."""
    streams = [max(1, s["streams"]) for s in songs]
    idx = [min(range(len(streams)), key=lambda i: abs(math.log(streams[i] / w))) for w in depth] + [0]
    for k in range(3, -1, -1):
        idx[k] = max(idx[k], idx[k + 1] + 1)
    idx[0] = min(idx[0], len(songs) - 1)  # a small catalog: keep them inside it, still distinct
    for k in range(1, 4):
        idx[k] = min(idx[k], idx[k - 1] - 1)
    return idx


_DATES: dict[str, str] | None = None


def track_year(track_id: str) -> int | None:
    """Release year of a Spotify track (from its public page), cached. None if unknown."""
    global _DATES
    path = KWORB_CACHE / "spotify_dates.json"
    if _DATES is None:
        _DATES = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not track_id:
        return None
    if track_id not in _DATES:
        try:
            text = http_get(f"https://open.spotify.com/track/{track_id}") or ""
        except Exception:  # noqa: BLE001
            return None
        m = re.search(r'music:release_date" content="(\d{4})', text)
        _DATES[track_id] = m.group(1) if m else ""
        KWORB_CACHE.mkdir(exist_ok=True)
        save_json(path, _DATES)
        time.sleep(0.3)
    return int(_DATES[track_id]) if _DATES[track_id] else None


_YEARS: dict[str, int | None] | None = None
_RELEASED: dict[str, str | None] | None = None


def _itunes_first_release(title: str, artist: str) -> tuple[bool, str | None]:
    """(answered, earliest release date YYYY-MM-DD of that title by that artist) from iTunes."""
    want, who = norm(title), norm(artist)
    url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(
        {"term": f"{artist} {title}", "entity": "song", "limit": 50, "country": "US"})
    data = None
    for wait in (0, 20, 60):  # it allows ~20 searches a minute
        time.sleep(wait)
        try:
            data = http_get(url, as_json=True)
            break
        except Exception:  # noqa: BLE001
            continue
    time.sleep(3)
    if data is None:
        return False, None
    def theirs(r: dict) -> bool:
        name, track = r.get("artistName", ""), r.get("trackName", "")
        if TRIBUTE.search(f"{name} {track} {r.get('collectionName', '')}"):
            return False
        names = [norm(x) for x in re.split(r"\s*(?:&|,| and | x | feat\.? | with )\s*", name, flags=re.I)]
        featured = re.search(r"[(\[]\s*(?:feat|ft|with)\b[^)\]]*" + re.escape(artist), track, re.I)
        return who in names or bool(featured)

    dates = [r["releaseDate"][:10] for r in data.get("results", [])
             if r.get("releaseDate") and norm(split_title(r.get("trackName", ""))[0]) == want and theirs(r)]
    return True, min(dates) if dates else None


def _load_year_caches() -> None:
    global _YEARS, _RELEASED
    if _YEARS is None:
        path = KWORB_CACHE / "release_years.json"
        _YEARS = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if _RELEASED is None:
        path = KWORB_CACHE / "release_dates.json"
        _RELEASED = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _year_key(title: str, artist: str, track: str) -> str:
    return track or f"{norm(artist)}|{norm(title)}"


def song_date(title: str, artist: str, track: str = "", fetch: bool = True) -> str | None:
    """Date a song first came out (YYYY-MM-DD), from iTunes; cached. fetch=False: cache only."""
    _load_year_caches()
    key = _year_key(title, artist, track)
    if key in _RELEASED or not fetch:
        return _RELEASED.get(key)
    answered, first = _itunes_first_release(title, artist)
    if answered:
        _RELEASED[key] = first
        save_json(KWORB_CACHE / "release_dates.json", _RELEASED)
    return first


def song_year(title: str, artist: str, track: str = "", fetch: bool = True) -> int | None:
    """Year a song first came out. Spotify dates a track by its album, often a reissue or
    compilation (or Taylor's Version), so this asks the iTunes search for the earliest release
    of that title by that artist; Spotify's date is the fallback. Cached."""
    _load_year_caches()
    key = _year_key(title, artist, track)
    if key in _YEARS or not fetch:
        return _YEARS.get(key)
    first = song_date(title, artist, track)
    answered = key in _RELEASED
    year = int(first[:4]) if first else (track_year(track) if track and answered else None)
    if answered:
        _YEARS[key] = year
        KWORB_CACHE.mkdir(exist_ok=True)
        save_json(KWORB_CACHE / "release_years.json", _YEARS)
    return year


def year_of(song: dict) -> int | None:
    return song_year(song["title"], song.get("source", ""), song.get("track", ""))


ERA_SLACK = 2  # years either side of the prime that still count


def prime_era(songs: list[dict]) -> tuple[int, int] | None:
    """The years an artist's biggest songs came out: the stream-weighted 10th-90th percentile
    of the release years of the songs making up 75% of their top-40 streams, plus ERA_SLACK."""
    top = songs[:40]
    total = sum(s["streams"] for s in top)
    core, acc = [], 0
    for s in top:
        core.append(s)
        acc += s["streams"]
        if acc >= 0.75 * total and len(core) >= 8:
            break
    dated = sorted((y, s["streams"]) for s in core if (y := year_of(s)))
    if len(dated) < 3:
        return None
    weight = sum(w for _, w in dated)

    def pct(q: float) -> int:
        acc = 0
        for y, w in dated:
            acc += w
            if acc >= q * weight:
                return y
        return dated[-1][0]

    return pct(0.10) - ERA_SLACK, pct(0.90) + ERA_SLACK


def plan_era(plan: dict, songs: list[dict]) -> tuple[int, int] | None:
    era = plan.get("options", {}).get("era")
    if era == "off":
        return None
    if era:
        return tuple(era)
    auto = prime_era(songs)
    plan["era_auto"] = list(auto) if auto else None
    return auto


def target_ranks(n_songs: int, deepest: int) -> list[int]:
    """Clip 1..5 target ranks, geometric from `deepest` down to 1 (e.g. 40, 16, 6, 3, 1)."""
    d = max(1, min(n_songs, deepest))
    ranks = [max(1, round(d ** ((4 - k) / 4))) for k in range(5)]
    for k in range(3, -1, -1):  # keep them distinct and increasing toward clip 1
        ranks[k] = max(ranks[k], ranks[k + 1] + 1)
    return ranks


# ---------------------------------------------------------------------------
# YouTube + lyrics
# ---------------------------------------------------------------------------

def ydl_opts(**extra) -> dict:
    opts = {"quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True}
    if shutil.which("deno") is None and shutil.which("node"):
        opts["js_runtimes"] = {"node": {}}
    opts.update(extra)
    return opts


def yt_candidates(artist: str, title: str, length: int | None = None, avoid: set[str] | None = None) -> list[dict]:
    """YouTube uploads of the song, most trustworthy first. With `length` (Spotify's, in s):
    official tracks within 5 s, the artist's own channel (e.g. the music video) within 10 s, and
    other uploads within 4 s; the rest (live, extended, re-recorded...) are dropped."""
    from yt_dlp import YoutubeDL
    out, seen = [], set(avoid or ())
    queries = [f"https://music.youtube.com/search?q={urllib.parse.quote(f'{artist} {title}')}#songs",
               f"ytsearch8:{artist} {title} official audio",
               f"ytsearch8:{artist} {title}"]
    with YoutubeDL(ydl_opts(extract_flat="in_playlist", skip_download=True)) as ydl, \
            YoutubeDL(ydl_opts(skip_download=True)) as details:
        for q in queries:
            try:
                info = ydl.extract_info(q, download=False)
            except Exception as err:  # noqa: BLE001
                log(f"    search failed ({q[:40]}...): {err}")
                continue
            looked_up = 0
            for e in (info or {}).get("entries") or []:
                vid = e.get("id")
                if not vid or vid in seen or len(vid) != 11:
                    continue
                seen.add(vid)
                ytitle = e.get("title") or ""
                if BAD_UPLOAD.search(ytitle) and not BAD_UPLOAD.search(title):
                    continue
                if similar(title, ytitle) < 0.75:
                    continue
                if not e.get("duration"):  # YouTube Music results carry no channel/duration: look them up
                    if looked_up >= 3:
                        continue
                    looked_up += 1
                    try:
                        e = {**e, **details.extract_info(f"https://www.youtube.com/watch?v={vid}",
                                                         download=False, process=False)}
                    except Exception:  # noqa: BLE001
                        continue
                channel = e.get("channel") or e.get("uploader") or ""
                if not (similar(artist, channel) >= 0.8 or similar(artist, ytitle) >= 0.8):
                    continue
                out.append({"id": vid, "title": ytitle, "channel": channel,
                            "duration": e.get("duration"),
                            "official": q.startswith("https://music") or channel.endswith(" - Topic")})
    def tier(c: dict) -> int | None:
        own = c["official"] or similar(artist, re.sub(r"(vevo| - topic)$", "", c["channel"], flags=re.I)) >= 0.8
        if length is None or not c["duration"]:
            return 0 if c["official"] else 1 if own else 2
        off = abs(c["duration"] - length)
        if c["official"] and off <= 5:
            return 0
        if own and off <= 10:
            return 1
        if off <= 4:
            return 2
        return None

    ranked = [(t, c) for c in out if (t := tier(c)) is not None]
    dropped = len(out) - len(ranked)
    if dropped:
        log(f"    ignored {dropped} upload(s) whose length doesn't match the record ({length} s)")
    ranked.sort(key=lambda x: x[0])  # stable within a tier
    return [c for _, c in ranked]


def parse_lrc(text: str) -> list[tuple[float, str]]:
    lines = []
    for raw in (text or "").splitlines():
        m = LRC_LINE.match(raw.strip())
        if not m:
            continue
        words = m.group(2).strip()
        for mm, ss in LRC_TIME.findall(m.group(1)):
            lines.append((int(mm) * 60 + float(ss.replace(":", ".")), words))
    lines.sort()
    return lines


def lyrics_candidates(artist: str, title: str) -> list[dict]:
    q = urllib.parse.urlencode({"artist_name": artist, "track_name": title})
    try:
        res = http_get(f"https://lrclib.net/api/search?{q}", as_json=True) or []
    except Exception as err:  # noqa: BLE001
        log(f"    lyrics search failed: {err}")
        return []
    out = []
    for r in res:
        if r.get("instrumental") or not r.get("syncedLyrics") or not r.get("duration"):
            continue
        if similar(title, r.get("trackName", "")) < 0.75:
            continue
        lines = parse_lrc(r["syncedLyrics"])
        if len(lines) >= 4:
            out.append({"id": r["id"], "duration": float(r["duration"]), "lines": lines})
    return out


def match_upload(yts: list[dict], lyrs: list[dict], forced: str | None) -> tuple[dict | None, dict | None, str]:
    """Pick a YouTube upload and a lyrics entry with the same duration (so timestamps line up)."""
    if forced:
        yts = [y for y in yts if y["id"] == forced] or [{"id": forced, "title": "", "channel": "",
                                                          "duration": None, "official": False}]
    for tol in (1.5, 3.0, 6.0):
        for y in yts:
            if not y["duration"]:
                continue
            near = [l for l in lyrs if abs(l["duration"] - y["duration"]) <= tol]
            if near:
                best = min(near, key=lambda l: abs(l["duration"] - y["duration"]))
                note = "" if tol <= 1.5 else "lyrics timing may be off by a second or two" if tol <= 3 \
                    else "lyrics timing may be off by a few seconds: check the window"
                return y, best, note
    if yts:
        return yts[0], None, "no synced lyrics matching this upload; clip picked by vocal loudness"
    return None, None, "no YouTube upload found"


def download(video_id: str, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    have = [p for p in dest.glob(f"{video_id}.*") if not p.name.endswith((".part", ".ytdl"))]
    if have:
        return have[0]
    from yt_dlp import YoutubeDL
    for attempt in range(3):  # YouTube answers 403 now and then; a retry usually works
        try:
            with YoutubeDL(ydl_opts(format="bestaudio/best", outtmpl=str(dest / f"{video_id}.%(ext)s"))) as ydl:
                ydl.download([f"https://www.youtube.com/watch?v={video_id}"])
            break
        except Exception:  # noqa: BLE001
            if attempt == 2:
                raise
            time.sleep(3 * (attempt + 1))
    have = [p for p in dest.glob(f"{video_id}.*") if not p.name.endswith((".part", ".ytdl"))]
    if not have:
        raise RuntimeError("download produced no file")
    return have[0]


def media_duration(path: Path) -> float:
    out = run_cmd(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)])
    return float(out.strip())


# ---------------------------------------------------------------------------
# where in the song
# ---------------------------------------------------------------------------

def sung_coverage(lines: list[tuple[float, str]], t0: float) -> float:
    """Rough share of [t0, t0 + CLIP] that is sung, from lyric timestamps (empty lines are breaks)."""
    covered = 0.0
    for j, (t, s) in enumerate(lines):
        if t >= t0 + CLIP:
            break
        if not norm(s):
            continue
        nxt = lines[j + 1][0] if j + 1 < len(lines) else t + 4
        end = t + min(nxt - t, 0.3 * len(s.split()) + 0.3)  # ~3 words a second, plus held notes
        covered += max(0.0, min(end, t0 + CLIP) - max(t, t0))
    return covered / CLIP


def chorus_line(lines: list[tuple[float, str]], keys: list[str], counts: Counter) -> list[int]:
    """Index of the line that opens the chorus.

    Repeated lines are grouped into runs (consecutive repeated lines). The chorus is the run whose
    lines are sung the most times, counting only lines that come back in another run: this beats a
    pre-chorus that repeats less, and a bridge that only repeats a line within itself. The hook is that run's most repeated line (earliest on a tie).
    Returns every place the hook is sung inside a run of 2+ lines (not a stray copy in an intro).
    """
    runs: list[list[int]] = []
    for i, k in enumerate(keys):
        if counts[k] < 2:
            continue
        if runs and runs[-1][-1] == i - 1 and lines[i][0] - lines[i - 1][0] < 8.0:
            runs[-1].append(i)
        else:
            runs.append([i])
    spread = Counter(k for run in runs for k in {keys[i] for i in run})  # in how many runs a line appears
    # a line counts for every extra time it's sung, if it comes back in another part of the song
    scored = [(sum(counts[keys[i]] - 1 for i in run if spread[keys[i]] >= 2), -run[0], run) for run in runs]
    scored = [x for x in scored if x[0] > 0]
    if not scored:
        return []
    run = max(scored)[2]
    hook = keys[max(run, key=lambda i: (counts[keys[i]], -i))]
    return [i for r in runs if len(r) >= 2 for i in r if keys[i] == hook] or [run[0]]


def pick_anchor(raw: list[tuple[float, str]], chorus: bool) -> tuple[float | None, str]:
    lines = [(t, s) for t, s in raw if norm(s)]
    if len(lines) < 4:
        return None, ""
    keys = [norm(s) for _, s in lines]
    counts = Counter(keys)

    def score(i: int) -> float:  # most singing in the next 5 s, earlier is slightly better
        return sung_coverage(raw, lines[i][0]) - 0.003 * lines[i][0]

    if chorus:
        places = chorus_line(lines, keys, counts)
        if places:
            return lines[max(places, key=score)][0], "chorus"
    cands = [i for i, (t, _) in enumerate(lines) if t >= 8.0] or list(range(len(lines)))
    verses = [i for i in cands if counts[keys[i]] == 1] or cands
    best = max(verses, key=score)
    return lines[best][0], "verse" if not chorus else "first full line"


def lyric_text(lines: list[tuple[float, str]], start: float, end: float) -> list[str]:
    out = []
    for i, (t, s) in enumerate(lines):
        nxt = lines[i + 1][0] if i + 1 < len(lines) else t + 4
        if s.strip() and t < end and nxt > start:
            out.append(s.strip())
    return out


# ---------------------------------------------------------------------------
# per-artist state
# ---------------------------------------------------------------------------

def work_dir(artist_id: str) -> Path:
    return WORK / artist_id


def load_plan(artist_id: str) -> dict:
    path = work_dir(artist_id) / "plan.json"
    if not path.exists():
        raise SystemExit(f"No work for {artist_id} yet; run `prepare` first.")
    return json.loads(path.read_text(encoding="utf-8"))


def save_plan(plan: dict) -> None:
    save_json(work_dir(plan["artist"]["id"]) / "plan.json", plan)


def plan_id(query: str) -> str:
    """Accept an id with existing work, else resolve through artists.json."""
    if (WORK / query / "plan.json").exists():
        return query
    return resolve_artist(query, load_artists())["id"]


def prepare_song(plan: dict, clip: dict, song: dict, *, at: float | None = None,
                 video: str | None = None, strict_lyrics: bool = False) -> bool:
    """Find audio + lyrics for `song`, choose the moment, cut the window. Fills `clip`. False = unusable."""
    wd = work_dir(plan["artist"]["id"])
    title, source = song["title"], song["source"]
    log(f"  clip {clip['n']}: {title} ({source}, rank {song['rank']}, {song['streams']:,} streams)")
    avoid = set(plan.get("options", {}).get("bad_videos", []))
    yts = yt_candidates(source, title, track_length(song.get("track", "")), avoid)
    flat = lambda t: t.lower().replace("\u2019", "'").replace("\u2018", "'")  # noqa: E731  curly quotes
    words = [flat(w) for w in plan.get("options", {}).get("avoid_upload", [])]
    yts = [y for y in yts if not any(w in flat(y["title"]) for w in words)]
    lyrs = lyrics_candidates(source, title)
    upload, lyr, note = match_upload(yts, lyrs, video)
    if upload is None:
        log(f"    skipped: {note}")
        return False
    if strict_lyrics and lyr is None and at is None:
        log("    skipped: no synced lyrics that match an upload")
        return False
    audio = None
    for alt in [upload] + [y for y in yts if y["id"] != upload["id"]][:3]:
        try:
            audio = download(alt["id"], wd / "audio")
            upload = alt
            break
        except Exception as err:  # noqa: BLE001
            log(f"    download of {alt['id']} failed: {str(err)[:100]}")
    if audio is None:
        log("    skipped: no upload could be downloaded")
        return False
    duration = media_duration(audio)
    # re-match against the real file length (the search's duration is rounded, or unknown for --video)
    near = sorted((abs(l["duration"] - duration), i) for i, l in enumerate(lyrs) if abs(l["duration"] - duration) <= 6.0)
    lyr = lyrs[near[0][1]] if near else None
    if lyr is None:
        note = "no synced lyrics match this upload; clip picked by vocal loudness" if at is None else ""
    else:
        note = "" if near[0][0] <= 1.5 else "lyrics timing may be off by a second or two" if near[0][0] <= 3 \
            else "lyrics timing may be off by a few seconds: check the window"
    lines = lyr["lines"] if lyr else []
    # a song they're only featured on: they usually sing the hook, so start at a chorus
    chorus = clip["n"] == 5 or bool(plan.get("options", {}).get("chorus")) or bool(song.get("feature"))
    if at is not None:
        anchor, how = at, "set by hand"
    else:
        anchor, how = pick_anchor(lines, chorus) if lines else (None, "")
    if anchor is None:
        anchor, how = None, "loudest vocals"
        start = min(max(0.0, duration * FALLBACK_AT), max(0.0, duration - CLIP))
        length = min(CLIP, duration)
    else:
        start = min(max(0.0, anchor - LEAD), max(0.0, duration - CLIP))
        length = min(CLIP, duration)
    win = cut_window(wd, clip["n"], audio, start, length)
    clip.clear()
    clip.update({
        "n": int(win.stem), "label": LABELS[int(win.stem) - 1], "title": title, "source": source,
        "rank": song["rank"], "streams": song["streams"], "spotify_track": song["track"],
        "youtube": upload, "audio": audio.name, "duration": round(duration, 2),
        "lyrics_id": lyr["id"] if lyr else None, "lines": lines,
        "anchor": anchor, "how": how, "window_start": round(start, 3), "window_length": round(length, 3),
        "credits": song.get("credits") or [],
        "notes": [n for n in [note, "also credited: " + ", ".join(song.get("credits", [])[1:]) if song.get("collab")
                              and song.get("credits") else ""] if n], "status": "prepared",
    })
    log(f"    {upload['channel'] or 'YouTube'}: {upload['title']} [{fmt_time(duration)}], "
        f"start {fmt_time(anchor)} ({how})")
    return True


def cut_window(wd: Path, n: int, audio: Path, start: float, length: float) -> Path:
    """Cut the part of the song that goes through the vocal model; drops that clip's old results."""
    win = wd / "windows" / f"{n}.wav"
    win.parent.mkdir(parents=True, exist_ok=True)
    run_cmd(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{length:.3f}",
             "-i", str(audio), "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(win)])
    for old in (wd / "vocals" / f"{n}.wav", wd / "clips" / f"{n}.mp3", wd / "clips" / f"{n}-mix.mp3"):
        old.unlink(missing_ok=True)
    return win


EDIT_WINDOW = CLIP  # the editor's box is exactly the 5 s that plays


def set_window(plan: dict, clip: dict, start: float) -> None:
    """Move a clip's 5 s window to start..start+5 s of the same song (no new download).
    The clip is left 'prepared': separate + finish it next. Used by scripts/editor.py."""
    wd = work_dir(plan["artist"]["id"])
    audio = wd / "audio" / clip["audio"]
    duration = clip.get("duration") or media_duration(audio)
    length = min(EDIT_WINDOW, duration)
    start = min(max(0.0, start), max(0.0, duration - length))
    cut_window(wd, clip["n"], audio, start, length)
    for key in ("start", "voiced", "sung"):
        clip.pop(key, None)
    clip.update({
        "window_start": round(start, 3), "window_length": round(length, 3),
        "anchor": round(start, 3),  # the window is the clip
        "how": "set in editor", "status": "prepared",
        "notes": [x for x in clip.get("notes", []) if not x.startswith("only ")],
    })


def cmd_prepare(queries: list[str], args, *, keep_going: bool = False) -> list[str]:
    artists = load_artists()
    done = []
    for q in queries:
        if not keep_going:
            aid = prepare_artist(q, args, artists)
        else:
            try:
                aid = prepare_artist(q, args, artists)
            except (Exception, SystemExit) as err:  # noqa: BLE001  one bad artist must not stop a batch
                log(f"  {q}: failed: {err}")
                aid = None
        if aid:
            done.append(aid)
    return done


def prepare_artist(q: str, args, artists: list[dict]) -> str | None:
    artist = resolve_artist(q, artists)
    log(f"\n{artist['name']} ({artist['id']})")
    sources = find_sources(artist, args.spotify_id)
    log("  catalogs: " + ", ".join(f"{s['name']} ({s['listeners']:,} listeners)" for s in sources))
    songs = build_catalog(sources, args.features)
    if len(songs) < 5:
        log(f"  only {len(songs)} usable songs; skipped")
        return None
    others = [a["name"] for a in artists if a["id"] != artist["id"]
              and set(a.get("bands", [])) & set(artist.get("bands", []))]
    wd = work_dir(artist["id"])
    save_json(wd / "catalog.json", songs)
    plan = {"artist": artist, "sources": sources, "shared_with": others,
            "prepared": datetime.now(timezone.utc).isoformat(timespec="seconds"), "clips": [],
            "options": {"depth": args.depth, "deepest": args.deepest, "era": args.era,
                        "before": args.before, "chorus": args.chorus, "features": args.features}}
    for clip in choose_clips(plan, songs, [5, 4, 3, 2, 1], set()):
        plan["clips"].append(clip)
    plan["clips"].sort(key=lambda c: c["n"])
    save_plan(plan)
    return artist["id"]


def clip_targets(plan: dict, songs: list[dict]) -> list[int]:
    opts = plan.get("options", {})
    if opts.get("deepest"):
        return [r - 1 for r in target_ranks(len(songs), opts["deepest"])]
    return target_indices(songs, opts.get("depth") or DEPTH)


def choose_clips(plan: dict, songs: list[dict], numbers: list[int], used: set[str],
                 keep: dict[int, dict] | None = None) -> list[dict]:
    """Pick and prepare a song for each clip number (biggest hit first, so it keeps its song).
    `used`: titles (normalised) other clips already have. `keep`: current clips; one whose song
    would be picked again is returned unchanged (with any window set in the editor)."""
    targets = clip_targets(plan, songs)
    before = plan.get("options", {}).get("before")
    banned = {norm(t) for t in plan.get("options", {}).get("ban", [])}
    era = plan_era(plan, songs)
    if era:
        log(f"  prime: {era[0]}-{era[1]}")
    out = []
    for n in sorted(numbers, reverse=True):
        clip = {"n": n}
        target = targets[n - 1]
        hits_in_era = 0  # clip 5: one of the top 3 songs (of their prime, when an era is set)
        # songs credited "feat./with" someone come last: the clip could catch the other singer
        penalty = max(3, target // 2)
        near = sorted(range(len(songs)), key=lambda i: (abs(i - target), i))
        for i in near[:3] if n == 5 else near[:12]:  # look up co-artists of the likely picks
            if len(track_credits(songs[i]["track"])) > 1:
                songs[i]["collab"] = True
                songs[i]["credits"] = track_credits(songs[i]["track"])
        # featured songs, when allowed, are collabs by nature: no penalty (they start at a chorus)
        order = sorted(range(len(songs)), key=lambda i: (
            abs(i - target) + penalty * (songs[i].get("collab", False) and not songs[i].get("feature")), i))
        tried = 0
        for i in order:
            song = songs[i]
            if norm(song["title"]) in used:
                continue
            if n == 5 and not era and i > 2:
                continue
            if norm(song["title"]) in banned:
                continue
            if before and (year_of(song) or 0) >= before:
                log(f"    skipped {song['title']}: released {year_of(song)}")
                continue
            year = year_of(song) if era else None
            if era and not year and plan.get("options", {}).get("era") not in (None, "off"):
                log(f"    skipped {song['title']}: release year unknown")
                continue
            if plan.get("options", {}).get("no_holiday") and HOLIDAY.search(song["title"]):
                continue
            if era and year and not era[0] <= year <= era[1]:
                log(f"    skipped {song['title']}: {year}, outside their prime")
                continue
            if n == 5 and era:
                hits_in_era += 1
                if hits_in_era > 3:
                    break
            old = (keep or {}).get(n)
            wd = work_dir(plan["artist"]["id"])
            have = (wd / "vocals" / f"{n}.wav").exists() if (old or {}).get("status") == "done" \
                else (wd / "windows" / f"{n}.wav").exists()
            if old and have and old.get("status") in ("prepared", "done") and norm(old.get("title") or "") == norm(song["title"]):
                log(f"  clip {n}: keeps {song['title']}")
                clip = old
                used.add(norm(song["title"]))
                break
            strict = n < 5 and tried < 3  # for clips 1-4, prefer songs with synced lyrics
            tried += 1
            try:
                ok = prepare_song(plan, clip, song, strict_lyrics=strict)
            except Exception as err:  # noqa: BLE001
                log(f"    failed: {str(err)[:200]}")
                ok = False
            if ok:
                used.add(norm(song["title"]))
                break
            if tried >= 8:
                break
        if clip.get("status") not in ("prepared", "done"):
            clip.update({"status": "failed", "notes": ["no usable song near this rank"]})
        out.append(clip)
    return out


# ---------------------------------------------------------------------------
# separation (local CPU, or Colab via pack/unpack)
# ---------------------------------------------------------------------------

def pending_windows(ids: list[str]) -> list[tuple[str, Path]]:
    out = []
    for aid in ids:
        wd = work_dir(aid)
        for c in load_plan(aid)["clips"]:
            # a vocals file from an interrupted run counts (re-preparing a clip deletes its old one)
            if c.get("status") == "prepared" and not (wd / "vocals" / f"{c['n']}.wav").exists():
                out.append((aid, wd / "windows" / f"{c['n']}.wav"))
    return out


def all_prepared() -> list[str]:
    return sorted(p.parent.name for p in WORK.glob("*/plan.json")
                  if any(c.get("status") == "prepared" for c in json.loads(p.read_text(encoding="utf-8"))["clips"]))


def keep_awake() -> None:
    """Ask Windows not to sleep while this process runs (released automatically when it exits)."""
    if os.name == "nt":
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)  # CONTINUOUS | SYSTEM_REQUIRED


def cmd_batch(queries: list[str], args) -> None:
    """Overnight: prepare artists that have no plan yet, then separate every prepared window,
    finishing each artist as soon as its last clip is done. Safe to re-run; it resumes."""
    keep_awake()
    log(f"Batch started {datetime.now():%Y-%m-%d %H:%M}")
    todo = [q for q in queries if not (work_dir(resolve_artist(q, load_artists())["id"]) / "plan.json").exists()]
    cmd_prepare(todo, args, keep_going=True)
    ids = [plan_id(q) for q in queries if (work_dir(plan_id(q)) / "plan.json").exists()]
    ids = list(dict.fromkeys(all_prepared() + ids))
    cmd_separate(ids, finish_each=True)
    for aid in ids:  # also re-finish artists whose clips were all separated before this run
        if not pending_windows([aid]):
            cmd_finish([aid])
    log(f"Batch finished {datetime.now():%Y-%m-%d %H:%M}")


def cmd_separate(ids: list[str], *, finish_each: bool = False) -> None:
    for aid in ids:
        mark_separated(aid)
    jobs = pending_windows(ids)
    if not jobs:
        log("Nothing to separate.")
        return
    from separate_vocals import Separation
    t0 = time.time()
    log(f"Separating {len(jobs)} windows (about {len(jobs) * 2.5:.0f} min on this CPU)")
    with Separation(MODEL_DIR, MODEL) as sep:
        for k, (aid, win) in enumerate(jobs):
            out = work_dir(aid) / "vocals" / win.name
            t = time.time()
            try:
                sep.run(win, out)
                log(f"  [{k + 1}/{len(jobs)}] separated {aid} clip {win.stem} in {time.time() - t:.0f}s")
            except Exception as err:  # noqa: BLE001
                log(f"  [{k + 1}/{len(jobs)}] {aid} clip {win.stem} failed: {str(err)[:200]}")
            mark_separated(aid)
            if finish_each and not any(a == aid for a, _ in jobs[k + 1:]):
                try:
                    cmd_finish([aid])
                except Exception as err:  # noqa: BLE001
                    log(f"  finishing {aid} failed: {str(err)[:200]}")
    log(f"Separated {len(jobs)} windows in {time.time() - t0:.0f}s")
    for aid in dict.fromkeys(a for a, _ in jobs):
        mark_separated(aid)


def mark_separated(aid: str) -> None:
    plan = load_plan(aid)
    for c in plan["clips"]:
        if c.get("status") == "prepared" and (work_dir(aid) / "vocals" / f"{c['n']}.wav").exists():
            c["status"] = "separated"
    save_plan(plan)


def cmd_pack(ids: list[str]) -> None:
    jobs = pending_windows(ids or all_prepared())
    if not jobs:
        log("Nothing to pack.")
        return
    out = WORK / "colab_upload.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for aid, win in jobs:
            z.write(win, f"{aid}/{win.name}")
    log(f"Wrote {out} ({len(jobs)} windows, {out.stat().st_size / 1e6:.1f} MB). Upload it in "
        f"colab/separate_vocals.ipynb, then: make_clips.py unpack <downloaded vocals.zip>")


def cmd_unpack(zip_path: Path) -> list[str]:
    ids = set()
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            m = re.match(r"^(?:.*/)?([a-z0-9-]+)/([1-5])\.wav$", name)
            if not m or not (WORK / m.group(1) / "plan.json").exists():
                continue
            dest = WORK / m.group(1) / "vocals" / f"{m.group(2)}.wav"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(z.read(name))
            ids.add(m.group(1))
    for aid in sorted(ids):
        mark_separated(aid)
    log(f"Imported vocals for: {', '.join(sorted(ids)) or 'nothing'}")
    return sorted(ids)


# ---------------------------------------------------------------------------
# finish: best 5 s, level, fades, MP3, review page
# ---------------------------------------------------------------------------

def best_start(vocals, sr: int, anchor: float | None) -> tuple[float, float, float]:
    """(start s, voiced fraction, rms dB of voiced frames) of the 5 s with the most singing."""
    import numpy as np
    mono = vocals.mean(axis=1) if vocals.ndim > 1 else vocals
    hop = int(sr * 0.02)
    frames = len(mono) // hop
    rms = np.sqrt(np.mean(mono[: frames * hop].reshape(frames, hop) ** 2, axis=1) + 1e-12)
    db = 20 * np.log10(rms)
    thr = max(db.max() - 30.0, -50.0)
    voiced = db > thr
    per = int(CLIP / 0.02)
    if frames <= per:
        return 0.0, float(voiced.mean()), float(db[voiced].mean() if voiced.any() else db.mean())
    csum = np.concatenate([[0], np.cumsum(voiced)])
    frac = (csum[per:] - csum[:-per]) / per  # voiced fraction for each start frame
    starts = np.arange(len(frac)) * 0.02
    if anchor is not None:  # lyric timestamps can be a few seconds off, so look across the whole window
        want = max(0.0, anchor - 0.25)
        score = frac - 0.04 * np.abs(starts - want)
    else:
        score = frac
    i = int(np.argmax(score))
    seg = voiced[i: i + per]
    level = float(db[i: i + per][seg].mean()) if seg.any() else float(db.max())
    return float(starts[i]), float(frac[i]), level


def finish_clip(plan: dict, clip: dict) -> None:
    import numpy as np
    import soundfile as sf
    wd = work_dir(plan["artist"]["id"])
    n = clip["n"]
    vocals, sr = sf.read(str(wd / "vocals" / f"{n}.wav"), always_2d=True)
    anchor_in = clip["anchor"] - clip["window_start"] if clip.get("anchor") is not None else None
    start, frac, level = best_start(vocals, sr, anchor_in)
    if clip["window_length"] > CLIP + 0.05:  # an older 10 s window (or a no-lyrics one): keep just the 5 s
        a, b = int(start * sr), int((start + CLIP) * sr)
        sf.write(str(wd / "vocals" / f"{n}.wav"), vocals[a:b], sr)
        win, wsr = sf.read(str(wd / "windows" / f"{n}.wav"), always_2d=True)
        sf.write(str(wd / "windows" / f"{n}.wav"), win[int(start * wsr): int((start + CLIP) * wsr)], wsr, subtype="PCM_16")
        clip["window_start"] = round(clip["window_start"] + start, 3)
        clip["window_length"] = CLIP
        clip["anchor"] = clip["window_start"]
        vocals = vocals[a:b]
        start, frac, level = best_start(vocals, sr, 0.0)
    seg = vocals[int(start * sr): int((start + CLIP) * sr)]
    peak_db = 20 * np.log10(max(float(np.abs(seg).max()), 1e-6))
    gain = min(-20.0 - level, -1.0 - peak_db)  # voiced parts at ~-20 dBFS, peaks under -1 dBFS
    out = wd / "clips" / f"{n}.mp3"
    out.parent.mkdir(exist_ok=True)
    fade = (f"volume={gain:.2f}dB,afade=t=in:st=0:d=0.04,"
            f"afade=t=out:st={CLIP - 0.2:.2f}:d=0.2")
    run_cmd(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{CLIP}",
             "-i", str(wd / "vocals" / f"{n}.wav"), "-af", fade, "-map_metadata", "-1",
             "-c:a", "libmp3lame", "-b:a", "160k", str(out)])
    # the same 5 s of the full mix, for checking in the review page (never published)
    abs_start = clip["window_start"] + start
    run_cmd(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{abs_start:.3f}", "-t", f"{CLIP}",
             "-i", str(wd / "audio" / clip["audio"]), "-af", "afade=t=in:d=0.04,afade=t=out:st=4.8:d=0.2",
             "-map_metadata", "-1", "-c:a", "libmp3lame", "-b:a", "128k", str(wd / "clips" / f"{n}-mix.mp3")])
    clip.update({"start": round(abs_start, 2), "voiced": round(frac, 2),
                 "sung": lyric_text(clip.get("lines") or [], abs_start, abs_start + CLIP), "status": "done"})
    clip["notes"] = [x for x in clip.get("notes", []) if not x.startswith("only ")]
    if frac < 0.6:
        clip["notes"].append(f"only {frac:.0%} of the clip has singing")


def cmd_finish(ids: list[str]) -> None:
    for aid in ids:
        plan = load_plan(aid)
        for c in plan["clips"]:
            if c.get("status") in ("separated", "done") and (work_dir(aid) / "vocals" / f"{c['n']}.wav").exists():
                finish_clip(plan, c)
        save_plan(plan)
        page = write_review(plan)
        log(f"\n{plan['artist']['name']}: review {page}")
        for c in plan["clips"]:
            if c.get("status") == "done":
                flag = f"  !! {'; '.join(c['notes'])}" if c["notes"] else ""
                log(f"  {c['n']}. {c['title']:<40} #{c['rank']:<4} {fmt_time(c['start'])}  "
                    f"{c['voiced']:.0%} sung  {c['how']}{flag}")
            else:
                log(f"  {c['n']}. {c.get('title', '-')}: {c.get('status')} {'; '.join(c.get('notes', []))}")


def write_review(plan: dict) -> Path:
    a = plan["artist"]
    wd = work_dir(a["id"])
    rows = []
    for c in plan["clips"]:
        e = html.escape
        if c.get("status") != "done":
            rows.append(f'<section class="clip bad"><h2>{c["n"]}. {e(LABELS[c["n"] - 1])}</h2>'
                        f'<p>{e(c.get("status", ""))}: {e("; ".join(c.get("notes", [])))}</p></section>')
            continue
        yt = c["youtube"]
        notes = "".join(f'<li>{e(x)}</li>' for x in c["notes"])
        sung = " / ".join(e(x) for x in c.get("sung", [])) or "<i>no lyrics</i>"
        rows.append(f"""
<section class="clip{' warn' if c['notes'] else ''}">
  <h2>{c['n']}. {e(c['label'])} <span>{e(c['title'])}</span></h2>
  <p class="meta">{e(c['source'])} · rank {c['rank']} · {c['streams']:,} streams · starts {fmt_time(c['start'])}
    ({e(c['how'])}) · {c['voiced']:.0%} sung ·
    <a href="https://www.youtube.com/watch?v={e(yt['id'])}&t={int(c['start'])}s">{e(yt['channel'] or 'YouTube')}</a></p>
  <p class="lyrics">“{sung}”</p>
  <div class="players">
    <label>Vocals (what players hear)<audio controls preload="auto" src="clips/{c['n']}.mp3"></audio></label>
    <label>Original mix, same 5 s<audio controls preload="none" src="clips/{c['n']}-mix.mp3"></audio></label>
  </div>
  {f'<ul class="notes">{notes}</ul>' if notes else ''}
</section>""")
    shared = (f'<p class="shared">Also sings in these bands: {html.escape(", ".join(plan["shared_with"]))}. '
              f"Check that each clip is {html.escape(a['name'])}.</p>") if plan.get("shared_with") else ""
    page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Review: {html.escape(a['name'])}</title>
<style>
body{{margin:0;padding:32px 20px 60px;background:#05080e;color:#e6edf7;font:15px/1.5 system-ui,sans-serif}}
main{{max-width:760px;margin:auto}} h1{{margin:0 0 4px;font-size:26px}} a{{color:#2ad4ff}}
.sub{{color:#8796ad;margin:0 0 24px}} .shared{{color:#ffcf5a}}
.clip{{border:1px solid #1d2838;border-radius:14px;padding:16px 18px;margin:14px 0;background:#0a0f18}}
.clip.warn{{border-color:#6b5a1d}} .clip.bad{{border-color:#6b1d2a}}
h2{{margin:0;font-size:16px;color:#2ad4ff}} h2 span{{color:#e6edf7;margin-left:6px}}
.meta{{color:#8796ad;font-size:13px;margin:4px 0}} .lyrics{{font-style:italic;margin:6px 0 10px}}
.players{{display:grid;grid-template-columns:1fr 1fr;gap:12px}} label{{font-size:12px;color:#8796ad}}
audio{{width:100%;margin-top:4px}} .notes{{color:#ffcf5a;font-size:13px;margin:10px 0 0;padding-left:18px}}
pre{{background:#0a0f18;border:1px solid #1d2838;border-radius:10px;padding:12px;overflow:auto;font-size:13px}}
@media (max-width:600px){{.players{{grid-template-columns:1fr}}}}
</style></head><body><main>
<h1>{html.escape(a['name'])}</h1>
<p class="sub">Clips play in this order, least to most popular. Catalogs: {html.escape(", ".join(s['name'] for s in plan['sources']))}.</p>
{shared}
{''.join(rows)}
<h2 style="margin-top:28px">Change a clip</h2>
<pre>python scripts/make_clips.py redo {a['id']} --clip 3 --at 1:02      # different moment
python scripts/make_clips.py redo {a['id']} --clip 3 --rank 12       # different song (see `songs {a['id']}`)
python scripts/make_clips.py approve {a['id']} --date YYYY-MM-DD</pre>
</main></body></html>
"""
    out = wd / "review.html"
    out.write_text(page, encoding="utf-8")
    return out


# ---------------------------------------------------------------------------
# redo / approve / songs
# ---------------------------------------------------------------------------

def cmd_redo(args) -> None:
    aid = plan_id(args.artist)
    plan = load_plan(aid)
    clip = next(c for c in plan["clips"] if c["n"] == args.clip)
    songs = json.loads((work_dir(aid) / "catalog.json").read_text(encoding="utf-8"))
    if args.song or args.rank:
        if args.rank:
            song = songs[args.rank - 1]
        else:
            song = max(songs, key=lambda s: similar(args.song, s["title"]))
            if similar(args.song, song["title"]) < 0.75:
                raise SystemExit(f'"{args.song}" is not in the catalog; see `songs {aid}`.')
    elif clip.get("title"):
        song = next(s for s in songs if norm(s["title"]) == norm(clip["title"]))
    else:
        raise SystemExit("This clip has no song yet; pass --song or --rank.")
    others = [c for c in plan["clips"] if c["n"] != clip["n"] and c.get("title")]
    if any(norm(c["title"]) == norm(song["title"]) for c in others):
        raise SystemExit(f'"{song["title"]}" is already used by another clip.')
    at = parse_time(args.at) if args.at else None
    same_song = norm(clip.get("title") or "") == norm(song["title"])
    if args.bad_video:  # never use the current upload (or the given ones) again
        bad = plan.setdefault("options", {}).setdefault("bad_videos", [])
        for vid in args.bad_video:
            vid = (clip.get("youtube") or {}).get("id") if vid == "current" else vid
            if vid and vid not in bad:
                bad.append(vid)
    video = args.video or ((clip.get("youtube") or {}).get("id") if same_song and not args.bad_video else None)
    if not prepare_song(plan, clip, song, at=at, video=video):
        raise SystemExit("Couldn't prepare that song.")
    save_plan(plan)
    order = [c for c in plan["clips"] if c.get("streams")]
    if any(x["streams"] > y["streams"] for x, y in zip(order, order[1:])):
        log("  note: clips are no longer in order of popularity")
    if args.colab:
        cmd_pack([aid])
    elif args.separate:
        cmd_separate([aid])
        cmd_finish([aid])
    else:
        log("  prepared: check it in the editor, then run the vocal model")


def cmd_rechoose(args) -> None:
    """Pick songs again for some clips of already-prepared artists, with the current rules.
    Clips whose song doesn't change are kept as they are."""
    numbers = sorted({int(x) for x in args.clips.split(",")})
    for q in args.artists:
        try:
            rechoose_artist(q, numbers, args)
        except (Exception, SystemExit) as err:  # noqa: BLE001  keep going with the others
            log(f"  {q}: failed: {err}")


def rechoose_artist(q: str, numbers: list[int], args) -> None:
    aid = plan_id(q)
    plan = load_plan(aid)
    opts = plan.setdefault("options", {})
    opts.pop("deep_streams", None)  # the old single-target rule
    for key in ("depth", "before", "chorus", "features", "era", "no_holiday"):
        if getattr(args, key) is not None:
            opts[key] = getattr(args, key)
    for word in args.avoid_upload or []:
        if word.lower() not in [w.lower() for w in opts.setdefault("avoid_upload", [])]:
            opts["avoid_upload"].append(word)
    for title in args.ban or []:
        if norm(title) not in {norm(t) for t in opts.setdefault("ban", [])}:
            opts["ban"].append(title)
    if args.depth is not None:
        opts["deepest"] = None
    log(f"\n{plan['artist']['name']} ({aid}): choosing clips {numbers}")
    songs = build_catalog(plan["sources"], bool(opts.get("features")))
    save_json(work_dir(aid) / "catalog.json", songs)
    current = {c["n"]: c for c in plan["clips"]}
    used = {norm(c["title"]) for c in plan["clips"] if c["n"] not in numbers and c.get("title")}
    for clip in choose_clips(plan, songs, numbers, used, keep=current):
        if clip.get("status") == "failed" and current.get(clip["n"], {}).get("title"):
            log(f"  clip {clip['n']}: no new song found; keeping {current[clip['n']]['title']}")
            continue
        current[clip["n"]] = clip
    plan["clips"] = [current[n] for n in sorted(current)]
    save_plan(plan)


def swap_clips(plan: dict, a: int, b: int) -> None:
    """Swap the songs (and all their files) of clips a and b."""
    if a == b:
        return
    wd = work_dir(plan["artist"]["id"])
    ca = next(c for c in plan["clips"] if c["n"] == a)
    cb = next(c for c in plan["clips"] if c["n"] == b)
    for pat in ("windows/{}.wav", "vocals/{}.wav", "clips/{}.mp3", "clips/{}-mix.mp3"):
        pa, pb = wd / pat.format(a), wd / pat.format(b)
        tmp = wd / pat.format(f"swap-{a}")
        if pa.exists():
            pa.replace(tmp)
        if pb.exists():
            pb.replace(pa)
        if tmp.exists():
            tmp.replace(pb)
    da = {k: v for k, v in ca.items() if k not in ("n", "label")}
    db = {k: v for k, v in cb.items() if k not in ("n", "label")}
    for c, d, n in ((ca, db, a), (cb, da, b)):
        c.clear()
        c.update({"n": n, "label": LABELS[n - 1], **d})
    plan["clips"].sort(key=lambda c: c["n"])


def cmd_era(ids: list[str]) -> None:
    for aid in ids:
        plan = load_plan(aid)
        songs = json.loads((work_dir(aid) / "catalog.json").read_text(encoding="utf-8"))
        era = plan_era(plan, songs)
        name = plan["artist"]["name"]
        print(f"\n{name}: prime {era[0]}-{era[1]}" if era else f"\n{name}: prime unknown")
        for c in plan["clips"]:
            y = song_year(c.get("title") or "", c.get("source") or "", c.get("spotify_track") or "")
            flag = "  << outside" if era and y and not era[0] <= y <= era[1] else ""
            print(f"  {c['n']}. {c.get('title')}  ({y or '?'}, {c.get('source')}){flag}")


def cmd_dates(ids: list[str]) -> None:
    """Look up the release date of every clip's song (shown in the editor)."""
    for aid in ids:
        plan = load_plan(aid)
        for c in plan["clips"]:
            if c.get("title"):
                d = song_date(c["title"], c.get("source") or "", c.get("spotify_track") or "")
                log(f"  {plan['artist']['name']} {c['n']}. {c['title']}: {d or '?'}")


def cmd_trim(ids: list[str]) -> None:
    """Cut prepared windows longer than 5 s (older runs) down to the 5 s from their lyric line."""
    for aid in ids:
        plan = load_plan(aid)
        wd = work_dir(aid)
        changed = 0
        for c in plan["clips"]:
            if c.get("status") != "prepared" or (c.get("window_length") or 0) <= CLIP + 0.05:
                continue
            lo, hi = c["window_start"], c["window_start"] + c["window_length"] - CLIP
            want = c["anchor"] - LEAD if c.get("anchor") is not None else lo + (hi - lo) / 2
            start = min(max(lo, want), hi)
            cut_window(wd, c["n"], wd / "audio" / c["audio"], start, CLIP)
            c.update({"window_start": round(start, 3), "window_length": CLIP})
            changed += 1
        save_plan(plan)
        log(f"{plan['artist']['name']}: {changed} window(s) trimmed to {CLIP:g} s")


def cmd_songs(query: str, limit: int) -> None:
    aid = plan_id(query)
    path = work_dir(aid) / "catalog.json"
    if not path.exists():
        artist = resolve_artist(query, load_artists())
        save_json(path, build_catalog(find_sources(artist, None), False))
    for s in json.loads(path.read_text(encoding="utf-8"))[:limit]:
        log(f"{s['rank']:>4}. {s['streams']:>15,}  {s['title']}  ({s['source']})")


def is_taken(puzzles: dict, day: str) -> bool:
    """A day with a real puzzle. Filler days (a stand-in puzzle repeated until real ones
    exist, marked "filler": true) count as free."""
    return day in puzzles and not puzzles[day].get("filler")


def puzzle_today() -> date:
    """Today's puzzle date: the game switches days at midnight New York time
    (RESET_TIME_ZONE in public/js/config.js)."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/New_York")).date()
    except Exception:  # no time zone data (Windows without the tzdata package): EST
        return (datetime.now(timezone.utc) - timedelta(hours=5)).date()


def next_free_date(puzzles: dict) -> str:
    d = puzzle_today()
    while is_taken(puzzles, d.isoformat()):
        d = date.fromordinal(d.toordinal() + 1)
    return d.isoformat()


def write_puzzles(puzzles: dict) -> None:
    parts = []
    for key, val in puzzles.items():
        if key.startswith("_"):
            parts.append(f"  {json.dumps(key)}: {json.dumps(val, ensure_ascii=False, indent=2).replace(chr(10), chr(10) + '  ')}")
            continue
        clips = ",\n".join(f"      {json.dumps(c, ensure_ascii=False)}" for c in val["clips"])
        filler = '    "filler": true,\n' if val.get("filler") else ""
        parts.append(f'  {json.dumps(key)}: {{\n    "answer": {json.dumps(val["answer"])},\n{filler}'
                     f'    "clips": [\n{clips}\n    ]\n  }}')
    PUZZLES.write_text("{\n" + ",\n".join(parts) + "\n}\n", encoding="utf-8")


def cmd_approve(args) -> None:
    aid = plan_id(args.artist)
    plan = load_plan(aid)
    clips = sorted(plan["clips"], key=lambda c: c["n"])
    bad = [c["n"] for c in clips if c.get("status") != "done"]
    if len(clips) != 5 or bad:
        raise SystemExit(f"Clips not finished: {bad}. Fix them with `redo` first.")
    puzzles = json.loads(PUZZLES.read_text(encoding="utf-8"))
    day = args.date or next_free_date(puzzles)
    date.fromisoformat(day)
    if is_taken(puzzles, day) and not args.replace:
        raise SystemExit(f"{day} already has a puzzle ({puzzles[day]['answer']}); pass --replace or another --date.")
    dest = ROOT / "content" / "clips" / day
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    entry = {"answer": aid, "clips": []}
    for c in clips:
        shutil.copyfile(work_dir(aid) / "clips" / f"{c['n']}.mp3", dest / f"{c['n']}.mp3")
        entry["clips"].append({"file": f"clips/{day}/{c['n']}.mp3", "title": c["title"]})
    puzzles[day] = entry
    keys = sorted(k for k in puzzles if not k.startswith("_"))
    puzzles = {**{k: v for k, v in puzzles.items() if k.startswith("_")}, **{k: puzzles[k] for k in keys}}
    write_puzzles(puzzles)
    plan["approved"] = day
    save_plan(plan)
    log(f"Added {plan['artist']['name']} as the puzzle for {day}.")
    if not (ROOT / "content" / "photos" / f"{aid}.jpg").exists():  # the results card's photo; not fatal
        subprocess.run([sys.executable, str(ROOT / "scripts" / "artist_photo.py"), aid])
    subprocess.run([sys.executable, str(ROOT / "scripts" / "build_puzzles.py")], check=True)


# ---------------------------------------------------------------------------

def era_arg(text: str):
    if text.lower() == "off":
        return "off"
    m = re.fullmatch(r"(\d{4})-(\d{4})", text.strip())
    if not m:
        raise argparse.ArgumentTypeError("use YEAR-YEAR, e.g. 1997-2005, or 'off'")
    return [int(m.group(1)), int(m.group(2))]


def depth_arg(text: str) -> list[float]:
    vals = [float(x) * 1e6 for x in text.split(",")]
    if len(vals) != 4:
        raise argparse.ArgumentTypeError("give 4 numbers (millions of streams for clips 1-4)")
    return vals


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def prep_args(sp):
        sp.add_argument("artists", nargs="+", help="artist id, name, or band name")
        sp.add_argument("--depth", type=depth_arg, help="target streams for clips 1-4 in millions (default 5,15,50,150)")
        sp.add_argument("--deepest", type=int, help="pick clip 1 by catalog rank instead (old behaviour)")
        sp.add_argument("--before", type=int, help="skip songs released in or after this year")
        sp.add_argument("--chorus", action="store_true", help="start every clip at a chorus, not a verse")
        sp.add_argument("--era", type=era_arg, help="only songs from these years, e.g. 1997-2005 (default: their prime; 'off')")
        sp.add_argument("--features", action="store_true", help="also use songs they're only featured on")
        sp.add_argument("--spotify-id", action="append", help="extra Spotify artist id to take songs from")

    prep_args(sub.add_parser("run", help="prepare + separate + finish"))
    prep_args(sub.add_parser("prepare", help="pick songs, download, cut windows"))
    prep_args(sub.add_parser("batch", help="overnight: prepare new artists, separate everything, resumable"))
    sub.add_parser("separate", help="separate prepared windows on this CPU").add_argument("artists", nargs="*")
    sub.add_parser("pack", help="zip prepared windows for Colab").add_argument("artists", nargs="*")
    sub.add_parser("unpack", help="import vocals zip from Colab, then finish").add_argument("zip", type=Path)
    sub.add_parser("finish", help="trim, level, encode, review page").add_argument("artists", nargs="+")
    r = sub.add_parser("redo", help="redo one clip")
    r.add_argument("artist")
    r.add_argument("--clip", type=int, required=True, choices=range(1, 6))
    r.add_argument("--song", help="use this song title instead")
    r.add_argument("--rank", type=int, help="use the song at this catalog rank instead")
    r.add_argument("--at", help="start time in the song, e.g. 1:02.5")
    r.add_argument("--video", help="YouTube video id to use")
    r.add_argument("--colab", action="store_true", help="pack for Colab instead of separating here")
    r.add_argument("--separate", action="store_true", help="also run the vocal model now")
    r.add_argument("--bad-video", action="append", help="never use this YouTube upload ('current' = the one it has now)")
    rc = sub.add_parser("rechoose", help="pick songs again for some clips (keeps unchanged ones)")
    rc.add_argument("artists", nargs="+")
    rc.add_argument("--clips", default="1,2,3,4", help="clip numbers, e.g. 1,2,3,4 (default)")
    rc.add_argument("--depth", type=depth_arg, help="target streams for clips 1-4 in millions, e.g. 5,15,50,150")
    rc.add_argument("--before", type=int, help="skip songs released in or after this year")
    rc.add_argument("--chorus", action="store_true", default=None, help="start every clip at a chorus")
    rc.add_argument("--features", action="store_true", default=None, help="also use songs they're only featured on")
    rc.add_argument("--era", type=era_arg, help="only songs from these years, e.g. 1997-2005, or 'off'")
    rc.add_argument("--ban", action="append", help="never use this song (repeatable)")
    rc.add_argument("--no-holiday", action="store_true", default=None, help="skip Christmas/holiday songs")
    rc.add_argument("--avoid-upload", action="append", help="skip YouTube uploads with this in the title, e.g. \"Taylor's Version\"")
    sw = sub.add_parser("swap", help="swap the songs of two clips")
    sw.add_argument("artist")
    sw.add_argument("a", type=int, choices=range(1, 6))
    sw.add_argument("b", type=int, choices=range(1, 6))
    sub.add_parser("era", help="show prime years and picks outside them").add_argument("artists", nargs="*")
    sub.add_parser("trim", help="cut prepared windows down to 5 s").add_argument("artists", nargs="*")
    sub.add_parser("dates", help="look up each clip's release date").add_argument("artists", nargs="*")
    a = sub.add_parser("approve", help="add the clips as a day's puzzle")
    a.add_argument("artist")
    a.add_argument("--date", help="YYYY-MM-DD (default: first free day from today, UTC)")
    a.add_argument("--replace", action="store_true", help="overwrite that day's puzzle")
    s = sub.add_parser("songs", help="list an artist's ranked catalog")
    s.add_argument("artist")
    s.add_argument("--limit", type=int, default=60)
    args = p.parse_args()

    if args.cmd in ("run", "prepare"):
        ids = cmd_prepare(args.artists, args)
        if args.cmd == "run" and ids:
            cmd_separate(ids)
            cmd_finish(ids)
    elif args.cmd == "batch":
        cmd_batch(args.artists, args)
    elif args.cmd == "separate":
        ids = [plan_id(x) for x in args.artists] or all_prepared()
        cmd_separate(ids)
        cmd_finish(ids)
    elif args.cmd == "pack":
        cmd_pack([plan_id(x) for x in args.artists])
    elif args.cmd == "unpack":
        cmd_finish(cmd_unpack(args.zip))
    elif args.cmd == "finish":
        cmd_finish([plan_id(x) for x in args.artists])
    elif args.cmd == "redo":
        cmd_redo(args)
    elif args.cmd == "approve":
        cmd_approve(args)
    elif args.cmd == "swap":
        plan = load_plan(plan_id(args.artist))
        swap_clips(plan, args.a, args.b)
        save_plan(plan)
        write_review(plan)
        log(f"swapped clips {args.a} and {args.b}")
    elif args.cmd == "era":
        cmd_era([plan_id(x) for x in args.artists] or [d.parent.name for d in sorted(WORK.glob("*/plan.json"))])
    elif args.cmd == "dates":
        cmd_dates([plan_id(x) for x in args.artists] or [d.parent.name for d in sorted(WORK.glob("*/plan.json"))])
    elif args.cmd == "trim":
        cmd_trim([plan_id(x) for x in args.artists] or [d.parent.name for d in sorted(WORK.glob("*/plan.json"))])
    elif args.cmd == "rechoose":
        cmd_rechoose(args)
    elif args.cmd == "songs":
        cmd_songs(args.artist, args.limit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
