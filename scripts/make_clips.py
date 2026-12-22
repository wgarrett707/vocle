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
  * Clip 5 is the most-streamed song and clip 1 a deep cut (about the 40th most streamed, see
    --deepest); clips 2-4 are spaced between them. They play in that order.
  * Timing comes from synced lyrics (LRCLIB). Clip 5 starts at the chorus (the most repeated
    lyric line); clips 1-4 start at a verse line. The YouTube upload is matched to the lyrics by
    duration so the timestamps line up.
  * Only a ~12 s window around that point goes through the RoFormer model, and the final 5 s is
    the part of it with the most singing.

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
  approve ARTIST [--date YYYY-MM-DD] [--replace]
  songs ARTIST         list the ranked catalog (to pick --song / --rank)
"""

from __future__ import annotations

import argparse
import html
import json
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
PAD_BEFORE = 2.0    # window around the lyric line that goes through the model (10 s in all)
PAD_AFTER = 3.0
FALLBACK_WINDOW = 16.0  # no usable lyrics: separate this much and take the most-sung 5 s
SONGS_FRESH_DAYS = 7
LABELS = ["Deep cut", "Lesser-known song", "Known song", "Popular song", "Biggest hit"]

VARIANT = re.compile(
    r"\b(live|demo|acoustic|remix|mix|instrumental|karaoke|sessions?|commentary|interview|"
    r"a ?cappella|unplugged|rehearsal|bbc|stripped|orchestral|piano version|sped up|slowed)\b", re.I)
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
    m = re.match(r"^(.*?)\s+-\s+(.*)$", base)
    if m:
        base, extra = m.group(1), [m.group(2)]
    while True:  # trailing (feat. X) / [Remastered 2009] / (Live) ...
        m = re.match(r"^(.*?)\s*[(\[]([^()\[\]]*)[)\]]\s*$", base)
        if not m or not re.search(r"\b(feat|ft|with|remaster|live|demo|version|edit|remix|mix|mono|"
                                  r"stereo|acoustic|instrumental|session|deluxe|bonus|from|taylor)",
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


def yt_candidates(artist: str, title: str) -> list[dict]:
    from yt_dlp import YoutubeDL
    out, seen = [], set()
    queries = [f"https://music.youtube.com/search?q={urllib.parse.quote(f'{artist} {title}')}#songs",
               f"ytsearch8:{artist} {title} official audio"]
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
    out.sort(key=lambda c: not c["official"])  # stable: YouTube Music tracks (= streaming masters) first
    return out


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
    for tol in (1.5, 3.0):
        for y in yts:
            if not y["duration"]:
                continue
            near = [l for l in lyrs if abs(l["duration"] - y["duration"]) <= tol]
            if near:
                best = min(near, key=lambda l: abs(l["duration"] - y["duration"]))
                note = "" if tol <= 1.5 else "lyrics timing may be off by a second or two"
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
    yts = yt_candidates(source, title)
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
    near = sorted((abs(l["duration"] - duration), i) for i, l in enumerate(lyrs) if abs(l["duration"] - duration) <= 3.0)
    lyr = lyrs[near[0][1]] if near else None
    if lyr is None:
        note = "no synced lyrics match this upload; clip picked by vocal loudness" if at is None else ""
    else:
        note = "" if near[0][0] <= 1.5 else "lyrics timing may be off by a second or two"
    lines = lyr["lines"] if lyr else []
    chorus = clip["n"] == 5
    if at is not None:
        anchor, how = at, "set by hand"
    else:
        anchor, how = pick_anchor(lines, chorus) if lines else (None, "")
    if anchor is None:
        anchor, how = None, "loudest vocals"
        start = min(max(0.0, duration * 0.3), max(0.0, duration - FALLBACK_WINDOW))
        length = FALLBACK_WINDOW
    else:
        start = max(0.0, anchor - PAD_BEFORE)
        length = min(anchor + CLIP + PAD_AFTER, duration) - start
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


EDIT_WINDOW = PAD_BEFORE + CLIP + PAD_AFTER  # 10 s: the window the editor lets you move


def set_window(plan: dict, clip: dict, start: float) -> None:
    """Move a clip's window to start..start+10 s of the same song (no new download).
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
        "anchor": round(start + (length - CLIP) / 2, 3),  # the 5 s clip is picked near the middle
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
            "prepared": datetime.now(timezone.utc).isoformat(timespec="seconds"), "clips": []}
    targets = target_ranks(len(songs), args.deepest)
    used: set[str] = set()
    for n in range(5, 0, -1):  # biggest hit first: it must not lose its song to a neighbour
        clip = {"n": n}
        target = targets[n - 1] - 1
        # songs credited "feat./with" someone come last: the clip could catch the other singer
        penalty = max(3, target // 2)
        near = sorted(range(len(songs)), key=lambda i: (abs(i - target), i))
        for i in near[:3] if n == 5 else near[:12]:  # look up co-artists of the likely picks
            if len(track_credits(songs[i]["track"])) > 1:
                songs[i]["collab"] = True
                songs[i]["credits"] = track_credits(songs[i]["track"])
        order = sorted(range(len(songs)), key=lambda i: (abs(i - target) + penalty * songs[i].get("collab", False), i))
        tried = 0
        for i in order:
            song = songs[i]
            if norm(song["title"]) in used:
                continue
            if n == 5 and i > 2:
                continue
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
        if clip.get("status") != "prepared":
            clip.update({"status": "failed", "notes": ["no usable song near this rank"]})
        plan["clips"].append(clip)
    plan["clips"].sort(key=lambda c: c["n"])
    save_plan(plan)
    return artist["id"]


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
    video = args.video or ((clip.get("youtube") or {}).get("id") if same_song else None)
    if not prepare_song(plan, clip, song, at=at, video=video):
        raise SystemExit("Couldn't prepare that song.")
    save_plan(plan)
    order = [c for c in plan["clips"] if c.get("streams")]
    if any(x["streams"] > y["streams"] for x, y in zip(order, order[1:])):
        log("  note: clips are no longer in order of popularity")
    if args.colab:
        cmd_pack([aid])
        return
    cmd_separate([aid])
    cmd_finish([aid])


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

def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def prep_args(sp):
        sp.add_argument("artists", nargs="+", help="artist id, name, or band name")
        sp.add_argument("--deepest", type=int, default=40, help="catalog rank of clip 1 (default 40)")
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
    elif args.cmd == "songs":
        cmd_songs(args.artist, args.limit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
