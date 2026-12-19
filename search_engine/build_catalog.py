"""Build the multilingual ReelScout SQLite + FTS5 movie catalog and FAISS semantic index."""

import argparse
import csv
import json
import os
import sys
import tempfile
import time
import urllib.request

import faiss
import numpy as np
from sentence_transformers import SentenceTransformer

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

SEARCH_ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
if SEARCH_ENGINE_DIR not in sys.path:
    sys.path.insert(0, SEARCH_ENGINE_DIR)

from Database import DATA_DIR, LOCAL_MOVIES_PATH, get_sqlite_connection, init_sqlite_schema

TMDB_V11_URL = "https://huggingface.co/datasets/ada-datadruids/full_tmdb_movies_dataset/resolve/main/TMDB_movie_dataset_v11.csv"
TMDB_10K_URL = "https://huggingface.co/datasets/bloc4488/TMDB-all-movies/resolve/main/TMDB_10k_movies.csv"
MULTILINGUAL_MODEL = "paraphrase-multilingual-MiniLM-L12-v2"

FAISS_INDEX_PATH = os.path.join(DATA_DIR, "multilingual_faiss.index")
SEMANTIC_IDS_PATH = os.path.join(DATA_DIR, "semantic_ids.json")


def _download_file(url, dest_path, label):
    if os.path.exists(dest_path) and os.path.getsize(dest_path) > 1024:
        print(f"Using cached {label}: {dest_path}", flush=True)
        return dest_path
    print(f"Downloading {label} from {url} ...", flush=True)
    t0 = time.perf_counter()
    req = urllib.request.Request(url, headers={"User-Agent": "ReelScout-Indexer/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp, open(dest_path, "wb") as out:
        downloaded = 0
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
            downloaded += len(chunk)
            if downloaded % (50 * 1024 * 1024) < 1024 * 1024:
                print(f"  {label}: {downloaded / 1e6:.1f} MB downloaded...", flush=True)
    print(f"Downloaded {label} ({os.path.getsize(dest_path) / 1e6:.1f} MB) in {time.perf_counter() - t0:.1f}s", flush=True)
    return dest_path


def _load_cast_director_lookup(csv_10k_path):
    """Map tmdb_id and imdb_id -> (cast_names, director) from TMDB_10k_movies.csv."""
    by_tmdb = {}
    by_imdb = {}
    csv.field_size_limit(10_000_000)
    with open(csv_10k_path, "r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            cast_raw = (row.get("cast") or "").strip()
            # Keep top 8 billed actors to keep FTS concise and relevant
            cast_short = ", ".join([c.strip() for c in cast_raw.split(",")[:8] if c.strip()])
            director = (row.get("director") or "").strip()
            if not cast_short and not director:
                continue
            tid = (row.get("id") or "").strip()
            iid = (row.get("imdb_id") or "").strip()
            if tid:
                by_tmdb[tid] = (cast_short, director)
            if iid:
                by_imdb[iid] = (cast_short, director)
    print(f"Loaded cast/director enrichment for {len(by_tmdb)} TMDB IDs", flush=True)
    return by_tmdb, by_imdb


def _safe_int(val, default=0):
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _safe_float(val, default=0.0):
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _extract_year(release_date):
    s = (release_date or "").strip()
    if len(s) >= 4 and s[:4].isdigit():
        return int(s[:4])
    return 0


def ingest_movies_to_sqlite(csv_v11_path, by_tmdb, by_imdb, max_rows=None):
    """Ingest full multilingual TMDB catalog + legacy JSON movies into SQLite FTS5."""
    init_sqlite_schema()
    conn = get_sqlite_connection()
    csv.field_size_limit(10_000_000)

    t0 = time.perf_counter()
    seen_ids = set()
    seen_imdb = set()
    batch = []
    inserted = 0

    try:
        conn.execute("DELETE FROM movies;")
        conn.commit()

        insert_sql = """
            INSERT OR REPLACE INTO movies (
                id, tmdb_id, imdb_id, title, original_title, overview, tagline,
                genres, keywords, cast_names, director, original_language,
                spoken_languages, release_date, release_year, runtime,
                vote_average, vote_count, popularity, poster_path, backdrop_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """

        with open(csv_v11_path, "r", encoding="utf-8", errors="replace", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if (row.get("adult") or "").strip().lower() == "true":
                    continue
                status = (row.get("status") or "").strip().lower()
                if status and status not in ("released", "in production", "post production"):
                    continue

                tmdb_id = (row.get("id") or "").strip()
                title = (row.get("title") or "").strip()
                original_title = (row.get("original_title") or "").strip() or title
                if not title:
                    title = original_title
                if not tmdb_id or not title:
                    continue
                if tmdb_id in seen_ids:
                    continue

                imdb_id = (row.get("imdb_id") or "").strip()
                cast_names, director = by_tmdb.get(tmdb_id) or by_imdb.get(imdb_id) or ("", "")
                release_date = (row.get("release_date") or "").strip()
                release_year = _safe_int(release_date[:4]) if len(release_date) >= 4 and release_date[:4].isdigit() else 0

                seen_ids.add(tmdb_id)
                if imdb_id:
                    seen_imdb.add(imdb_id)

                batch.append((
                    tmdb_id,
                    tmdb_id,
                    imdb_id,
                    title,
                    original_title,
                    (row.get("overview") or "").strip(),
                    (row.get("tagline") or "").strip(),
                    (row.get("genres") or "").strip(),
                    (row.get("keywords") or "").strip(),
                    cast_names,
                    director,
                    (row.get("original_language") or "").strip().lower(),
                    (row.get("spoken_languages") or "").strip(),
                    release_date,
                    release_year,
                    _safe_int(row.get("runtime")),
                    _safe_float(row.get("vote_average")),
                    _safe_int(row.get("vote_count")),
                    _safe_float(row.get("popularity")),
                    (row.get("poster_path") or "").strip(),
                    (row.get("backdrop_path") or "").strip(),
                ))

                if len(batch) >= 10_000:
                    conn.executemany(insert_sql, batch)
                    conn.commit()
                    inserted += len(batch)
                    batch.clear()
                    if inserted % 100_000 == 0:
                        print(f"  Inserted {inserted:,} movies...", flush=True)

                if max_rows and inserted + len(batch) >= max_rows:
                    break

        # Also preserve any movie from legacy moviesWithPostersADDED.json not already present
        if os.path.exists(LOCAL_MOVIES_PATH):
            with open(LOCAL_MOVIES_PATH, "r", encoding="utf-8") as jf:
                for line in jf:
                    line = line.strip()
                    if not line:
                        continue
                    doc = json.loads(line)
                    imdb_id = (doc.get("imdb_id") or "").strip()
                    legacy_id = f"legacy_{doc.get('_id')}"
                    if (imdb_id and imdb_id in seen_imdb) or legacy_id in seen_ids:
                        continue
                    title = (doc.get("original_title") or "").strip()
                    if not title:
                        continue
                    release_date = (doc.get("release_date") or "").strip()
                    batch.append((
                        legacy_id,
                        "",
                        imdb_id,
                        title,
                        title,
                        (doc.get("overview") or "").strip(),
                        "",
                        "",
                        "",
                        "",
                        "",
                        "en",
                        "English",
                        release_date,
                        _extract_year(release_date),
                        0,
                        0.0,
                        0,
                        1.0,
                        (doc.get("poster_path") or "").strip(),
                        "",
                    ))
                    seen_ids.add(legacy_id)

        if batch:
            conn.executemany(insert_sql, batch)
            conn.commit()
            inserted += len(batch)
            batch.clear()

        print(f"Inserted total {inserted:,} movies in {time.perf_counter() - t0:.1f}s. Building FTS5 & title indexes...", flush=True)
        t_fts = time.perf_counter()
        conn.execute("CREATE INDEX IF NOT EXISTS idx_movies_title_nocase ON movies(title COLLATE NOCASE);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_movies_origtitle_nocase ON movies(original_title COLLATE NOCASE);")
        conn.execute("INSERT INTO movies_fts(movies_fts) VALUES('rebuild');")
        conn.commit()
        print(f"FTS5 rebuild finished in {time.perf_counter() - t_fts:.1f}s", flush=True)
        return inserted
    finally:
        conn.close()


def build_multilingual_semantic_index(limit=12000):
    """Build an L2-normalized multilingual FAISS cosine index balanced across world languages."""
    if limit <= 0:
        return 0

    conn = get_sqlite_connection()
    try:
        # Step 1: Take top films per language across the top 35 languages so all languages have coverage
        lang_rows = conn.execute(
            """
            SELECT LOWER(original_language) AS lang
            FROM movies
            WHERE original_language IS NOT NULL AND original_language != ''
            GROUP BY LOWER(original_language)
            ORDER BY COUNT(*) DESC
            LIMIT 35
            """
        ).fetchall()

        selected = {}
        per_lang_cap = max(80, limit // 45)
        for lr in lang_rows:
            lang = lr["lang"]
            rows = conn.execute(
                """
                SELECT id, title, original_title, release_year, genres, director, cast_names, overview
                FROM movies
                WHERE LOWER(original_language) = ?
                  AND LENGTH(COALESCE(overview, '')) > 15
                ORDER BY COALESCE(vote_count, 0) DESC, COALESCE(popularity, 0) DESC
                LIMIT ?
                """,
                (lang, per_lang_cap),
            ).fetchall()
            for r in rows:
                selected[str(r["id"])] = dict(r)

        # Step 2: Fill remaining budget with globally highest-voted/popular films
        if len(selected) < limit:
            remaining = limit - len(selected)
            top_rows = conn.execute(
                """
                SELECT id, title, original_title, release_year, genres, director, cast_names, overview
                FROM movies
                WHERE LENGTH(COALESCE(overview, '')) > 15
                ORDER BY (COALESCE(vote_count, 0) * 2.0 + COALESCE(popularity, 0) * 10.0) DESC
                LIMIT ?
                """,
                (limit + len(selected),),
            ).fetchall()
            for r in top_rows:
                mid = str(r["id"])
                if mid not in selected:
                    selected[mid] = dict(r)
                    if len(selected) >= limit:
                        break
    finally:
        conn.close()

    records = list(selected.values())
    print(f"Encoding {len(records):,} multilingual films with {MULTILINGUAL_MODEL}...", flush=True)
    t0 = time.perf_counter()

    try:
        model = SentenceTransformer(MULTILINGUAL_MODEL, local_files_only=True)
    except Exception:
        model = SentenceTransformer(MULTILINGUAL_MODEL)

    texts = []
    ids = []
    for rec in records:
        ids.append(str(rec["id"]))
        title = rec["title"]
        orig = rec["original_title"]
        title_part = title if not orig or orig == title else f"{title} ({orig})"
        year_part = f"[{rec['release_year']}]" if rec.get("release_year") else ""
        meta_parts = [p for p in (rec.get("genres"), rec.get("director"), rec.get("cast_names")) if p]
        meta_str = " | ".join(meta_parts)
        texts.append(f"{title_part} {year_part} {meta_str}: {rec.get('overview', '')}".strip())

    embeddings = model.encode(
        texts,
        batch_size=128,
        show_progress_bar=False,
        convert_to_numpy=True,
        normalize_embeddings=True,
    )
    embeddings = np.ascontiguousarray(embeddings, dtype=np.float32)
    faiss.normalize_L2(embeddings)

    index = faiss.IndexFlatIP(embeddings.shape[1])
    index.add(embeddings)

    tmp_index = f"{FAISS_INDEX_PATH}.tmp"
    faiss.write_index(index, tmp_index)
    os.replace(tmp_index, FAISS_INDEX_PATH)

    tmp_ids = f"{SEMANTIC_IDS_PATH}.tmp"
    with open(tmp_ids, "w", encoding="utf-8") as f:
        json.dump(ids, f)
    os.replace(tmp_ids, SEMANTIC_IDS_PATH)

    print(
        f"Built multilingual FAISS index ({index.ntotal:,} x {embeddings.shape[1]}) "
        f"in {time.perf_counter() - t0:.1f}s",
        flush=True,
    )
    return index.ntotal


def main():
    parser = argparse.ArgumentParser(description="Build ReelScout multilingual movie catalog & semantic index")
    parser.add_argument("--max-rows", type=int, default=0, help="Optional cap on CSV movies ingested (0 = all)")
    parser.add_argument("--semantic-limit", type=int, default=12000, help="Number of movies in FAISS semantic index")
    parser.add_argument("--keep-csv", action="store_true", help="Keep downloaded CSV files after building DB")
    args = parser.parse_args()

    tmp_dir = os.path.join(DATA_DIR, "_tmp_ingest")
    os.makedirs(tmp_dir, exist_ok=True)
    v11_path = os.path.join(tmp_dir, "TMDB_movie_dataset_v11.csv")
    tenk_path = os.path.join(tmp_dir, "TMDB_10k_movies.csv")

    try:
        _download_file(TMDB_10K_URL, tenk_path, "TMDB 10k cast/director")
        _download_file(TMDB_V11_URL, v11_path, "Full TMDB historical catalog")
        by_tmdb, by_imdb = _load_cast_director_lookup(tenk_path)
        ingest_movies_to_sqlite(v11_path, by_tmdb, by_imdb, max_rows=args.max_rows or None)
        build_multilingual_semantic_index(limit=args.semantic_limit)
    finally:
        if not args.keep_csv:
            for p in (v11_path, tenk_path):
                if os.path.exists(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            try:
                os.rmdir(tmp_dir)
            except OSError:
                pass


if __name__ == "__main__":
    main()
