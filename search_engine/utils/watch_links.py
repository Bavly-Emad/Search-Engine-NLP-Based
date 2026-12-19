import json
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import quote_plus
import requests
from Database import get_sqlite_connection

_JUSTWATCH_COUNTRY_SLUGS = {
    'US': 'us',
    'GB': 'uk',
    'EG': 'eg',
    'CA': 'ca',
    'DE': 'de',
    'FR': 'fr',
    'ES': 'es',
    'IT': 'it',
    'JP': 'jp',
    'IN': 'in',
    'SA': 'sa',
    'AE': 'ae',
    'BR': 'br',
    'AU': 'au',
    'TR': 'tr',
}

SUPPORTED_WATCH_COUNTRIES = [
    ('US', 'United States'),
    ('EG', 'Egypt'),
    ('GB', 'United Kingdom'),
    ('CA', 'Canada'),
    ('DE', 'Germany'),
    ('FR', 'France'),
    ('ES', 'Spain'),
    ('IT', 'Italy'),
    ('JP', 'Japan'),
    ('IN', 'India'),
    ('SA', 'Saudi Arabia'),
    ('AE', 'UAE'),
    ('BR', 'Brazil'),
    ('AU', 'Australia'),
]


def _get_cached_tmdb_providers(tmdb_id, country):
    api_key = os.environ.get('TMDB_API_KEY', '').strip()
    if not api_key or not tmdb_id:
        return []

    conn = get_sqlite_connection()
    try:
        row = conn.execute(
            "SELECT providers_json, updated_at FROM watch_providers_cache WHERE tmdb_id = ? AND country = ?",
            (str(tmdb_id), country.upper()),
        ).fetchone()
        if row:
            try:
                updated = datetime.fromisoformat(row['updated_at'])
                if datetime.now(timezone.utc) - updated < timedelta(days=7):
                    return json.loads(row['providers_json'])
            except Exception:
                pass

        try:
            resp = requests.get(
                f"https://api.themoviedb.org/3/movie/{tmdb_id}/watch/providers",
                params={"api_key": api_key},
                timeout=3,
            )
            if resp.ok:
                data = resp.json().get("results", {}).get(country.upper(), {})
                providers = []
                for tier, label in (("flatrate", "Stream"), ("free", "Free"), ("rent", "Rent"), ("buy", "Buy")):
                    for p in data.get(tier, [])[:4]:
                        providers.append({
                            "name": p.get("provider_name"),
                            "type": label,
                            "logo_path": p.get("logo_path"),
                        })
                now = datetime.now(timezone.utc).isoformat()
                conn.execute(
                    """
                    INSERT INTO watch_providers_cache (tmdb_id, country, providers_json, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(tmdb_id, country) DO UPDATE SET providers_json=excluded.providers_json, updated_at=excluded.updated_at
                    """,
                    (str(tmdb_id), country.upper(), json.dumps(providers), now),
                )
                conn.commit()
                return providers
        except Exception:
            pass
        return []
    finally:
        conn.close()


def enrich_watch_links(doc, country='US', fetch_providers=False):
    """Attach localized TMDB Watch, JustWatch, and IMDb links (plus optional TMDB providers)."""
    c = (country or 'US').upper()
    if c not in _JUSTWATCH_COUNTRY_SLUGS:
        c = 'US'

    title = (doc.get('title') or doc.get('original_title') or '').strip()
    tmdb_id = (doc.get('tmdb_id') or '').strip()
    imdb_id = (doc.get('imdb_id') or '').strip()

    jw_slug = _JUSTWATCH_COUNTRY_SLUGS[c]
    doc['watch_country'] = c
    doc['justwatch_url'] = f"https://www.justwatch.com/{jw_slug}/search?q={quote_plus(title)}" if title else ""
    doc['tmdb_watch_url'] = f"https://www.themoviedb.org/movie/{tmdb_id}/watch?locale={c}" if tmdb_id else ""
    doc['imdb_url'] = f"https://www.imdb.com/title/{imdb_id}/" if imdb_id else ""
    doc['watch_providers'] = _get_cached_tmdb_providers(tmdb_id, c) if fetch_providers else []
    return doc
