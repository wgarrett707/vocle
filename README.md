# Vocle

A daily guess-the-singer game. Each day there is one singer and up to 5 clips of their isolated
vocals, each from a different song: clip 1 is one of their least popular songs and clip 5 one of
their biggest hits. Guess or skip on each clip, then share a spoiler-free result.

The site is plain HTML/CSS/JS with no build step and no dependencies. The scripts need only
Python 3.10+ (standard library).

## Run it locally

```sh
python -m http.server 8000 -d public
```

Open http://localhost:8000. Serve the `public/` folder, not the repo root, because `content/` holds
the unscrambled answers. A server is needed because ES modules and `fetch` don't work from `file://`.

To test on a phone, open `http://<your-computer's-LAN-IP>:8000` on the same Wi-Fi.

Testing helpers (on while `ALLOW_DEBUG_PARAMS` is `true` in `public/js/config.js`):

- `?date=2026-12-05` plays another day's puzzle. The three sample puzzles are dated 2026-12-04 to 2026-12-06.
- `?reset=1` clears your saved progress for that day.
- `python scripts/build_debug.py` builds a debug puzzle for every singer whose five clips are finished
  (into `public/debug/`, which is gitignored). Locally, a menu in the bottom-left corner then plays any
  of them as if it were their day. Those games are never saved, so they don't touch your stats or account.

Debug-date games still count toward stats. Turn the flag off before launch.

## Layout

```
public/                      ← deploy this folder to any static host
  index.html, css/, js/
  data/artists.json          guessable singers (search list)
  data/puzzles.json          GENERATED: scrambled puzzles
  clips/                     GENERATED: clips with opaque names
content/                     ← source data, never deployed
  puzzles.json               date → answer artist id → 5 clips (file + song title)
  clips/                     your source clips (any file names)
  band_singers.json          hand-edited band → lead singer(s) mapping
  work/                      clip-making scratch space (git-ignored)
colab/separate_vocals.ipynb  vocal separation on a Colab GPU, for batches
scripts/
  make_clips.py              artist → 5 vocal clips → review → puzzle
  separate_vocals.py         BS-RoFormer vocal separation (used by make_clips.py)
  build_puzzles.py           content/ → public/data/puzzles.json + public/clips/
  build_artists.py           Kworb ranking + band_singers.json → public/data/artists.json
  make_placeholder_clips.py  regenerates the sample tone clips
```

## Adding a puzzle

1. Put the 5 clips (≈5 s of isolated vocals each) anywhere under `content/`, e.g. `content/clips/`.
2. Add an entry to `content/puzzles.json`, with clips ordered least popular → most popular:
   ```json
   "2026-12-07": {
     "answer": "freddie-mercury",
     "clips": [
       {"file": "clips/fm-1.mp3", "title": "Mustapha"},
       ...5 entries
     ]
   }
   ```
   `answer` must be an `id` from `public/data/artists.json`.
3. Run `python scripts/build_puzzles.py`. It validates everything, strips ID3 tags (MP3) and LIST/INFO
   chunks (WAV) so the file doesn't reveal the song, copies each clip to
   `public/clips/<hash>.<ext>`, and writes `public/data/puzzles.json`. For other formats (m4a, ogg),
   strip tags yourself first, for example `ffmpeg -i in.m4a -map_metadata -1 -c copy out.m4a`.

## Making clips (automatic)

`scripts/make_clips.py` builds a puzzle from an artist name:

```sh
set PY=%LOCALAPPDATA%\vocle\venv\Scripts\python
%PY% scripts/make_clips.py run "Billie Joe Armstrong"     # ~15 min on a laptop CPU
%PY% scripts/make_clips.py batch "SZA" "Drake" "Kesha"    # overnight: resumable, skips artists already
                                                          # prepared, keeps going past failures, keeps the PC awake
# open content/work/billie-joe-armstrong/review.html and listen
%PY% scripts/make_clips.py redo billie-joe-armstrong --clip 3 --at 1:02     # another moment
%PY% scripts/make_clips.py redo billie-joe-armstrong --clip 3 --rank 12     # another song
%PY% scripts/make_clips.py approve billie-joe-armstrong --date 2026-12-20
```

1. **Songs.** It takes the artist's Spotify catalog, plus their bands' catalogs, with total streams from
   Kworb. It drops live, demo, remix, acoustic and medley versions, merges remasters and other copies
   of a song, and skips songs where they're only a featured artist. Clip 5 is the most-streamed song.
   Clip 1 is about the 40th (set with `--deepest`), and clips 2–4 sit in between (ranks 16, 6, 3).
   `songs ARTIST` lists the ranked catalog.
2. **Audio.** It downloads from YouTube with yt-dlp, preferring YouTube Music's official tracks,
   which match the streaming versions.
3. **Where.** Synced lyrics from LRCLIB, matched to the download by length so the timestamps line up.
   Clip 5 starts at the chorus (the most repeated line). Clips 1–4 start at a verse line. With no
   matching lyrics, it takes the most-sung 5 s of a 16 s stretch and flags it.
4. **Vocals.** Only a 9 s window around that point goes through BS-RoFormer
   (`model_bs_roformer_ep_317_sdr_12.9755.ckpt`). Then the 5 s with the most singing is leveled,
   faded and saved as a 160 kbps MP3.
5. **Review.** `review.html` plays each clip next to the same 5 s of the original mix and shows the
   lyrics sung, the rank, streams and any warnings.
6. **Approve.** This copies the clips to `content/clips/<date>/`, adds the day to
   `content/puzzles.json`, and runs `build_puzzles.py`. The default date is the first free day from
   today (UTC).

Work files (downloads, windows, vocals) go in `content/work/`, which git ignores.

**Separating on Colab instead.** On a CPU each window takes about 2.5 minutes. For a batch, prepare
several artists, then let a free Colab GPU do the separation in seconds:

```sh
%PY% scripts/make_clips.py prepare "Adele" "Freddie Mercury" "Chester Bennington"
%PY% scripts/make_clips.py pack                  # -> content/work/colab_upload.zip
# open colab/separate_vocals.ipynb in Colab, Runtime > Run all, upload the zip, get vocals.zip
%PY% scripts/make_clips.py unpack Downloads/vocals.zip   # finishes and writes the review pages
```

YouTube downloads stay on your computer, because YouTube often blocks Colab's servers.

**Setup (once).** Create the venv outside OneDrive so its ~1 GB isn't synced:

```sh
python -m venv %LOCALAPPDATA%\vocle\venv
%LOCALAPPDATA%\vocle\venv\Scripts\python -m pip install torch --index-url https://download.pytorch.org/whl/cpu
%LOCALAPPDATA%\vocle\venv\Scripts\python -m pip install -r scripts/requirements-clips.txt
```

It also needs `ffmpeg` on PATH. The model (~640 MB) downloads to `%LOCALAPPDATA%\vocle\models` on
first use.

**Rights.** The clips are excerpts of commercial recordings. Publishing them on a public site needs
the right to do so, so check this before launch.

### Artist photos

The results screen shows the answer as a card with a black and white photo. Photos come
from Wikimedia Commons (the image on the artist's Wikidata entry), which are free to use
with credit; the photographer and licence are shown under the card.

`make_clips.py approve` fetches the photo automatically. To fetch or replace one by hand:

```sh
python scripts/artist_photo.py --all                    # every puzzle answer without a photo
python scripts/artist_photo.py <artist-id> --file "<Commons file name>.jpg"
python scripts/artist_photo.py <artist-id> --focus 0.5,0.25   # move the 3:4 crop (x,y fractions)
python scripts/build_puzzles.py
```

Photos are kept in `content/photos/` (credits in `credits.json`). The build copies each one to
`public/photos/` under an opaque name and stores the path scrambled with the answer, like the
titles, so the photo can't be found before the puzzle is solved. Run these with the tools venv
(it needs Pillow).

### How hidden is the answer?

`public/data/puzzles.json` holds only a SHA-256 hash of the answer, song titles XOR-scrambled with a
key derived from the answer, and opaque clip names. The browser checks a guess by hashing it.
After the game ends, it finds the answer by hashing every artist in the list. Nothing in the
network tab spells out the answer. Someone could still brute-force the hash against the public
artist list from the console, which is the limit of a static site. Real secrecy needs a small
server that checks guesses.

## The singer list

`public/data/artists.json` lists every Spotify artist with 1M+ monthly listeners (about 14,500), with
bands replaced by their singers. Rebuild it weekly with:

```sh
python scripts/build_artists.py --cache .kworb-cache
```

1. **Kworb:** downloads the monthly-listeners ranking, 2,500 artists per page, with each artist's Spotify ID.
2. **Wikidata:** says whether each Spotify ID is a person or a group, and gives its MusicBrainz ID.
3. **MusicBrainz:** lists each group's members and their roles. A group is replaced by its
   **lead vocals** members, or by anyone credited with vocals if no lead is listed. Background
   vocalists are skipped, and so are short past stints (under 3 years) by singers who aren't famous
   on their own. People who were in bands get those bands too, so Justin Timberlake shows
   "\*NSYNC". For artists Wikidata doesn't know, the script searches MusicBrainz by Spotify link,
   among the top `--fallback-limit` artists (default 6,000).
4. **`content/band_singers.json`:** your hand-edited overrides, which always win. `bands` sets a band's
   singers, `solo` forces a name to count as one artist, `exclude` drops non-singers, and `aliases`
   adds other names that search should match.
5. **Puzzle answers** are always kept, carried over from the previous list if they fall under 1M.

MusicBrainz allows 1 request per second, so the first run takes about two hours. Every answer is
cached in `content/lookup_cache.json`, so keep that file (commit it). Weekly runs then only look up
new artists, and cached entries are refreshed after 30 days (Wikidata) or 180 days (MusicBrainz).
`--offline` rebuilds from the cache alone. Set your contact details in `USER_AGENT` in
`scripts/artist_lookup.py`, as MusicBrainz asks.

At the end the script prints the biggest groups it couldn't find a singer for. Those stay
guessable under the band's own name. Add the important ones to `band_singers.json`. Then re-run
`build_puzzles.py`.

Each entry has the form `{"id", "name", "bands"?, "aliases"?}`. IDs come from the name
(`Beyoncé` → `beyonce`). Puzzles refer to these IDs, so don't rename an ID that a puzzle uses.

Search ignores case, accents, punctuation and a leading "The". It matches singer names, band names
and aliases, and ranks ties by popularity.

## Hosting (Vercel)

The site is the static `public/` folder; there is no build step on Vercel. `vercel.json` sets
the output directory to `public` and the caching (clips and photos have content-hashed names,
so they are cached forever; `data/*.json` is always revalidated so a new puzzle shows up).

1. Import the GitHub repo in Vercel (Add New > Project). Framework preset: Other. Leave the
   build and install commands empty; `vercel.json` already points it at `public/`.
2. Add the domain (vocle.io) under the project's Settings > Domains.
3. To publish puzzles, run `scripts/build_puzzles.py` locally and push the updated
   `public/data/puzzles.json`, `public/clips/` and `public/photos/`.

`?date=`, `?reset=1` and the Reset button only work on localhost (see `public/js/config.js`).
If accounts are turned on, add the Vercel domain to Firebase Auth's authorized domains.

## Accounts (sign in with Google)

Optional. Signed-in players keep their stats and streak in their account and can carry on from
any device (today's progress too). Without it, everything stays on each device as before, and
the sign-in button is hidden. It uses Firebase (free tier); there is no server of our own.

1. https://console.firebase.google.com: **Add project** (Google Analytics not needed).
2. **Build > Authentication > Get started > Sign-in method > Google**: enable, pick a support email, save.
3. **Build > Firestore Database > Create database** (production mode, any location).
   Then **Rules**: paste the contents of `firestore.rules` (repo root) and **Publish**, or with
   the Firebase CLI (needs Node 22+): `npx firebase-tools deploy --only firestore:rules`
   (`firebase.json` and `.firebaserc` point it at the rules file and the project).
4. **Project settings > General > Your apps > Web (`</>`)**: register an app (no hosting needed),
   and copy the `firebaseConfig` values into `FIREBASE_CONFIG` in `public/js/config.js`.
5. **Authentication > Settings > Authorized domains**: add the domain the site is served from
   (`vocle.io`, `www.vocle.io`). `localhost` is there already, so it works locally as is.
6. On vocle.io, sign-in runs through the site's own domain: `vercel.json` passes `/__/auth/*` and
   `/__/firebase/*` on to `<project>.firebaseapp.com`, and `config.js` sets `authDomain` to the
   site's host there. Browsers that block third-party storage (Safari, iOS) need this. For it,
   **Google Cloud console > APIs & Services > Credentials > the "Web client (auto created by
   Google Service)" OAuth client > Authorized redirect URIs**: add
   `https://vocle.io/__/auth/handler` and `https://www.vocle.io/__/auth/handler`.

The config values are not secret (they end up in every visitor's browser anyway); the rules
are what keep each player's data private: a player can only read and write their own document,
`users/{uid}` = `{ games, results, updated }`. No names or emails are stored.

How syncing works: stats are counted from one small result per finished day (`results`), so
two devices are combined by taking the union of their days, with no double counting. For a day
played on both, the copy that got further wins. Every sync is a Firestore transaction (read,
merge, write), run after each guess, on sign-in and when the tab comes back into view.

## Renaming the game

Change `GAME_NAME` in `public/js/config.js` and the two `Vocle` strings in
`public/index.html` (`<title>` and `<h1>`). Leave `STORAGE_PREFIX` alone once players have
stats, because changing it resets them.

## Other settings (`public/js/config.js`)

- `EPOCH_DATE`: the date of puzzle #1, used for share numbers.
- `RESET_HOUR_UTC`: the hour when everyone switches to the next puzzle. Default 00:00 UTC.
- `CLIP_SECONDS`, `MAX_ATTEMPTS`, `CLIP_LABELS`.

## Notes

- Audio: clips are downloaded ahead of time as blobs (every unlocked clip plus the next one) and
  played through an `<audio>` element. `play()` is called directly inside the tap handler, which
  iOS requires, and Skip or a wrong guess autoplays the next clip. An `<audio>` element also plays
  with the iPhone's silent switch on, which Web Audio doesn't.
- Progress and stats are saved in `localStorage`: played, win %, current and max streak, and wins
  by clip. A streak lapses if you miss a day.
