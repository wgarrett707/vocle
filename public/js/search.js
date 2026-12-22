// Forgiving artist search: matches singer names, band names and aliases;
// case-, accent- and punctuation-insensitive; a leading "The" is optional.

const SPECIAL = { ø: 'o', æ: 'ae', œ: 'oe', ß: 'ss', ł: 'l', đ: 'd', ð: 'd', þ: 'th', ı: 'i' };

export function normalize(text) {
  return text
    .toLowerCase()
    .normalize('NFD')
    .replace(/\p{M}/gu, '') // accents and other combining marks
    .replace(/[øæœßłđðþı]/g, (c) => SPECIAL[c])
    .replace(/['’‘`´]/g, '') // "Guns N' Roses" -> "guns n roses"
    .replace(/[^\p{L}\p{N}]+/gu, ' ') // "AC/DC" -> "ac dc"
    .trim();
}

const stripThe = (s) => s.replace(/^the /, '');

/** Every searchable form of one name: as written, without "The", without spaces. */
function variants(text) {
  const full = normalize(text);
  const noThe = stripThe(full);
  return { forms: noThe === full ? [full] : [full, noThe], compact: full.replace(/ /g, '') };
}

function scoreField(field, queries, compactQueries) {
  let best = 0;
  for (const f of field.forms) {
    for (const q of queries) {
      if (f === q) return 100;
      if (f.startsWith(q)) best = Math.max(best, 80);
      else if (f.includes(` ${q}`)) best = Math.max(best, 60);
      else if (f.includes(q)) best = Math.max(best, 40);
    }
  }
  if (!best && compactQueries.some((q) => field.compact.includes(q))) best = 20; // "acdc", "jayz"
  return best;
}

export class ArtistIndex {
  /** @param artists array of {id, name, bands?, aliases?}, most popular first */
  constructor(artists) {
    this.entries = artists.map((artist, rank) => ({
      artist,
      rank,
      names: [artist.name, ...(artist.aliases || [])].map(variants),
      bands: (artist.bands || []).map(variants),
    }));
  }

  search(query, { exclude = new Set(), limit = 8 } = {}) {
    const q = normalize(query);
    if (!q) return [];
    const queries = [...new Set([q, stripThe(q) || q])];
    const compactQueries = [...new Set(queries.map((s) => s.replace(/ /g, '')))];

    const hits = [];
    for (const e of this.entries) {
      if (exclude.has(e.artist.id)) continue;
      // Singer and band names count equally; equal scores fall back to popularity, so
      // "green" ranks Billie Joe Armstrong (Green Day) above lesser-known "Green…" acts.
      let score = 0;
      for (const f of e.names) score = Math.max(score, scoreField(f, queries, compactQueries));
      for (const f of e.bands) score = Math.max(score, scoreField(f, queries, compactQueries));
      if (score > 0) hits.push({ score, rank: e.rank, artist: e.artist });
    }
    hits.sort((a, b) => b.score - a.score || a.rank - b.rank);
    return hits.slice(0, limit).map((h) => h.artist);
  }
}
