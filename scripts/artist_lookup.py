"""Who is a person, who is a group, and who sings in each group.

Used by build_artists.py. Two open (CC0) sources:
  Wikidata     Spotify artist ID -> person or group, plus its MusicBrainz ID.
               One bulk SPARQL query per few hundred artists, so this is quick.
  MusicBrainz  For each group: its members and their roles ("lead vocals", "guitar", ...).
               For each person who was in a band: the bands they sang in.
               MusicBrainz allows 1 request per second, so the first run takes a while.

Every answer is cached in content/lookup_cache.json (one entry per line, so diffs stay readable).
Keep that file: later runs only look up artists that are new or whose entry has gone stale.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

# MusicBrainz asks clients to identify themselves, ideally with contact details:
# https://musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting . Put your site or email here.
USER_AGENT = "SingerGameArtistBuilder/0.2 (prototype)"

WIKIDATA_URL = "https://query.wikidata.org/sparql"
MB_URL = "https://musicbrainz.org/ws/2"
MB_DELAY = 1.1  # seconds between MusicBrainz requests
WIKIDATA_CHUNK = 250
WIKIDATA_MAX_AGE = 30  # days
MB_MAX_AGE = 180  # days

SPARQL = """
SELECT ?sp ?mbid ?human ?group ?inband ?typeLabel WHERE {
  VALUES ?sp { %s }
  ?item wdt:P1902 ?sp .
  OPTIONAL { ?item wdt:P434 ?mbid }
  BIND(EXISTS { ?item wdt:P31 wd:Q5 } AS ?human)
  BIND(EXISTS { ?item wdt:P31/wdt:P279* wd:Q2088357 } AS ?group)
  BIND(EXISTS { ?item wdt:P463 ?band . ?band wdt:P31/wdt:P279* wd:Q2088357 } AS ?inband)
  OPTIONAL { ?item wdt:P31 ?type . ?type rdfs:label ?typeLabel FILTER(lang(?typeLabel) = "en") }
}"""


def _today() -> str:
    return date.today().isoformat()


def _stale(entry: dict | None, max_age_days: int) -> bool:
    if not entry or "checked" not in entry:
        return True
    return date.fromisoformat(entry["checked"]) < date.today() - timedelta(days=max_age_days)


def _is_latin(text: str) -> bool:
    return all(ord(c) < 0x250 or not c.isalpha() for c in text)


class Lookup:
    def __init__(self, cache_path: Path, log=print):
        self.path = cache_path
        self.log = log
        data = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
        self.wikidata: dict[str, dict] = data.get("wikidata", {})  # spotify id -> {...}
        self.mb: dict[str, dict] = data.get("musicbrainz", {})  # mbid -> {...}
        self.mb_by_spotify: dict[str, dict] = data.get("mb_by_spotify", {})  # spotify id -> {...}
        self.english: dict[str, dict] = data.get("english_names", {})  # mbid -> {"name", "checked"}
        self._last_mb = 0.0

    # ----------------------------------------------------------------- storage

    def save(self) -> None:
        sections = {
            "wikidata": self.wikidata,
            "mb_by_spotify": self.mb_by_spotify,
            "musicbrainz": self.mb,
            "english_names": self.english,
        }
        parts = []
        for name, entries in sections.items():
            lines = ",\n".join(f"  {json.dumps(k)}: {json.dumps(v, ensure_ascii=False, separators=(',', ':'))}"
                               for k, v in sorted(entries.items()))
            parts.append(f'"{name}": {{\n{lines}\n}}')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text("{\n" + ",\n".join(parts) + "\n}\n", encoding="utf-8")
        tmp.replace(self.path)

    # ---------------------------------------------------------------- Wikidata

    def resolve_wikidata(self, spotify_ids: list[str]) -> None:
        todo = [s for s in spotify_ids if _stale(self.wikidata.get(s), WIKIDATA_MAX_AGE)]
        if not todo:
            return
        self.log(f"  Wikidata: looking up {len(todo)} artists")
        for start in range(0, len(todo), WIKIDATA_CHUNK):
            chunk = todo[start:start + WIKIDATA_CHUNK]
            rows = self._sparql(SPARQL % " ".join(f'"{s}"' for s in chunk))
            found: dict[str, dict] = {}
            for row in rows:
                sp = row["sp"]["value"]
                rec = found.setdefault(sp, {"kind": "other", "types": []})
                if row.get("mbid"):
                    rec["mbid"] = row["mbid"]["value"]
                if row["human"]["value"] == "true":
                    rec["kind"] = "person"
                    if row["inband"]["value"] == "true":
                        rec["inband"] = True
                elif row["group"]["value"] == "true":
                    rec["kind"] = "group"
                if row.get("typeLabel") and row["typeLabel"]["value"] not in rec["types"]:
                    rec["types"].append(row["typeLabel"]["value"])
            for sp in chunk:
                rec = found.get(sp, {"kind": "unknown"})
                if rec["kind"] != "other":
                    rec.pop("types", None)
                rec["checked"] = _today()
                self.wikidata[sp] = rec
            self.log(f"    {min(start + WIKIDATA_CHUNK, len(todo))}/{len(todo)}")
            self.save()
            time.sleep(1)

    def _sparql(self, query: str) -> list[dict]:
        body = urllib.parse.urlencode({"query": query}).encode()
        for attempt in range(5):
            request = urllib.request.Request(WIKIDATA_URL, data=body, headers={
                "Accept": "application/sparql-results+json", "User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(request, timeout=120) as response:
                    return json.load(response)["results"]["bindings"]
            except (urllib.error.URLError, TimeoutError) as err:
                wait = 10 * (attempt + 1)
                self.log(f"    Wikidata error ({err}); retrying in {wait}s")
                time.sleep(wait)
        raise RuntimeError("Wikidata query kept failing")

    # ------------------------------------------------------------- MusicBrainz

    def _mb_get(self, path: str, params: dict) -> dict | None:
        """GET from MusicBrainz at <=1 request/second. None on 404."""
        url = f"{MB_URL}/{path}?{urllib.parse.urlencode({**params, 'fmt': 'json'})}"
        for attempt in range(6):
            wait = self._last_mb + MB_DELAY - time.time()
            if wait > 0:
                time.sleep(wait)
            self._last_mb = time.time()
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    return json.load(response)
            except urllib.error.HTTPError as err:
                if err.code == 404:
                    return None
                if err.code in (429, 500, 502, 503, 504):
                    time.sleep(5 * (attempt + 1))
                    continue
                raise
            except (urllib.error.URLError, TimeoutError):
                time.sleep(5 * (attempt + 1))
        raise RuntimeError(f"MusicBrainz kept failing for {url}")

    def resolve_mb_by_spotify(self, spotify_ids: list[str]) -> None:
        """For artists Wikidata doesn't know: find them on MusicBrainz by their Spotify URL."""
        todo = [s for s in spotify_ids if _stale(self.mb_by_spotify.get(s), MB_MAX_AGE)]
        if not todo:
            return
        self.log(f"  MusicBrainz: matching {len(todo)} artists by Spotify link (~{len(todo) * MB_DELAY / 60:.0f} min)")
        for i, sp in enumerate(todo, 1):
            data = self._mb_get("url", {"resource": f"https://open.spotify.com/artist/{sp}", "inc": "artist-rels"})
            rec: dict = {"checked": _today()}
            artists = [r["artist"] for r in (data or {}).get("relations", []) if r.get("artist")]
            if len(artists) == 1:  # a link shared by several artists is ambiguous; skip it
                rec["mbid"] = artists[0]["id"]
                rec["kind"] = {"Person": "person", "Group": "group"}.get(artists[0].get("type"), "other")
            self.mb_by_spotify[sp] = rec
            if i % 50 == 0 or i == len(todo):
                self.log(f"    {i}/{len(todo)}")
                self.save()

    def resolve_mb_artists(self, mbids: list[str], label: str) -> None:
        """Fetch each artist's band-membership relations (members of a group, or bands of a person)."""
        todo = [m for m in dict.fromkeys(mbids) if _stale(self.mb.get(m), MB_MAX_AGE)]
        if not todo:
            return
        self.log(f"  MusicBrainz: fetching {len(todo)} {label} (~{len(todo) * MB_DELAY / 60:.0f} min)")
        for i, mbid in enumerate(todo, 1):
            data = self._mb_get(f"artist/{mbid}", {"inc": "artist-rels"})
            rec: dict = {"checked": _today()}
            if data:
                rec["name"] = data.get("name")
                rec["type"] = data.get("type")
                if data.get("life-span", {}).get("begin"):
                    rec["begin"] = data["life-span"]["begin"]
                links = []
                for rel in data.get("relations", []):
                    if rel.get("type") != "member of band" or not rel.get("artist"):
                        continue
                    links.append({
                        "dir": "member" if rel["direction"] == "backward" else "band",
                        "mbid": rel["artist"]["id"],
                        "name": rel["artist"]["name"],
                        "attrs": rel.get("attributes", []),
                        "begin": rel.get("begin"),
                        "end": rel.get("end"),
                        "ended": rel.get("ended", False),
                    })
                rec["links"] = links
            self.mb[mbid] = rec
            if i % 50 == 0 or i == len(todo):
                self.log(f"    {i}/{len(todo)}")
                self.save()

    def resolve_english_names(self, mbids: list[str]) -> None:
        """Names in non-Latin scripts get their English alias (e.g. 정국 -> Jung Kook), if MusicBrainz has one."""
        todo = [m for m in dict.fromkeys(mbids) if _stale(self.english.get(m), MB_MAX_AGE)]
        if not todo:
            return
        self.log(f"  MusicBrainz: English names for {len(todo)} artists")
        for i, mbid in enumerate(todo, 1):
            data = self._mb_get(f"artist/{mbid}", {"inc": "aliases"}) or {}
            best = None
            for alias in data.get("aliases", []):
                if alias.get("locale") == "en" and alias.get("primary"):
                    best = alias["name"]
                    break
                if best is None and alias.get("locale") == "en":
                    best = alias["name"]
            if best is None:
                latin = [a["name"] for a in data.get("aliases", []) if _is_latin(a["name"]) and a.get("type") != "Search hint"]
                best = latin[0] if latin else None
            self.english[mbid] = {"name": best, "checked": _today()}
            if i % 50 == 0 or i == len(todo):
                self.save()

    # ----------------------------------------------------------------- queries

    def identity(self, spotify_id: str) -> tuple[str, str | None]:
        """(kind, mbid) for a Kworb artist: kind is person, group, other or unknown."""
        wd = self.wikidata.get(spotify_id, {})
        if wd.get("kind") in ("person", "group"):
            return wd["kind"], wd.get("mbid")
        if any(word in t for t in wd.get("types", []) for word in ("duo", "trio", "band", "group", "ensemble")):
            return "group", wd.get("mbid")
        mb = self.mb_by_spotify.get(spotify_id, {})
        if mb.get("kind"):
            return mb["kind"], mb.get("mbid")
        return wd.get("kind", "unknown"), wd.get("mbid")

    def in_band(self, spotify_id: str) -> bool:
        """Whether Wikidata says this person was a member of a musical group."""
        return bool(self.wikidata.get(spotify_id, {}).get("inband"))

    def display_name(self, mbid: str, fallback: str) -> str:
        if _is_latin(fallback):
            return fallback
        english = self.english.get(mbid, {}).get("name")
        return english or fallback
