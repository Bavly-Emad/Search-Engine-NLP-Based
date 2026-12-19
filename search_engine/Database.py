import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from threading import RLock
from pymongo import MongoClient
from pymongo.errors import PyMongoError
from werkzeug.security import check_password_hash, generate_password_hash

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
LOCAL_MOVIES_PATH = os.path.join(DATA_DIR, 'moviesWithPostersADDED.json')
SQLITE_DB_PATH = os.path.join(DATA_DIR, 'reelscout.db')

_mongo_client = None
_mongo_checked = False
_mongo_available = False
_local_movies_cache = None
_sqlite_has_movies_cache = None
_lock = RLock()

_LANG_NAMES = {
    'en': 'English',
    'ar': 'Arabic',
    'ja': 'Japanese',
    'fr': 'French',
    'es': 'Spanish',
    'de': 'German',
    'ko': 'Korean',
    'hi': 'Hindi',
    'zh': 'Chinese',
    'cn': 'Cantonese',
    'it': 'Italian',
    'ru': 'Russian',
    'pt': 'Portuguese',
    'tr': 'Turkish',
    'sv': 'Swedish',
    'da': 'Danish',
    'nl': 'Dutch',
    'pl': 'Polish',
    'th': 'Thai',
    'fa': 'Persian',
    'id': 'Indonesian',
    'ta': 'Tamil',
    'te': 'Telugu',
    'ml': 'Malayalam',
    'el': 'Greek',
    'he': 'Hebrew',
    'fi': 'Finnish',
    'no': 'Norwegian',
    'cs': 'Czech',
    'hu': 'Hungarian',
    'ro': 'Romanian',
    'vi': 'Vietnamese',
    'uk': 'Ukrainian',
}

_FTS_TOKEN_RE = re.compile(r'[^\W_]+', re.UNICODE)


def get_language_label(code):
    code = (code or '').strip().lower()
    if not code:
        return 'Unknown'
    return _LANG_NAMES.get(code, code.upper())


def get_sqlite_connection():
    """Open a thread-safe SQLite connection configured with WAL and row dict factory."""
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(SQLITE_DB_PATH, check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_sqlite_schema():
    """Create application tables (movies, FTS5, users, watchlist, feedback, analytics)."""
    with _lock:
        conn = get_sqlite_connection()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS movies (
                    id TEXT PRIMARY KEY,
                    tmdb_id TEXT,
                    imdb_id TEXT,
                    title TEXT NOT NULL,
                    original_title TEXT,
                    overview TEXT,
                    tagline TEXT,
                    genres TEXT,
                    keywords TEXT,
                    cast_names TEXT,
                    director TEXT,
                    original_language TEXT,
                    spoken_languages TEXT,
                    release_date TEXT,
                    release_year INTEGER,
                    runtime INTEGER,
                    vote_average REAL,
                    vote_count INTEGER,
                    popularity REAL,
                    poster_path TEXT,
                    backdrop_path TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_movies_lang ON movies(original_language);
                CREATE INDEX IF NOT EXISTS idx_movies_year ON movies(release_year);
                CREATE INDEX IF NOT EXISTS idx_movies_pop ON movies(popularity DESC);
                CREATE INDEX IF NOT EXISTS idx_movies_rating ON movies(vote_average DESC);
                CREATE INDEX IF NOT EXISTS idx_movies_imdb ON movies(imdb_id);

                CREATE VIRTUAL TABLE IF NOT EXISTS movies_fts USING fts5(
                    title,
                    original_title,
                    overview,
                    genres,
                    keywords,
                    cast_names,
                    director,
                    tagline,
                    content='movies',
                    content_rowid='rowid',
                    tokenize='unicode61 remove_diacritics 2'
                );

                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    email TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS watchlist (
                    user_id INTEGER NOT NULL,
                    movie_id TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'want',
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, movie_id),
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    firstname TEXT,
                    lastname TEXT,
                    mailid TEXT,
                    country TEXT,
                    subject TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS search_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    query TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    era TEXT,
                    language TEXT,
                    genre TEXT,
                    results_count INTEGER DEFAULT 0,
                    clicked_movie_id TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_search_logs_query ON search_logs(query);
                CREATE INDEX IF NOT EXISTS idx_search_logs_created ON search_logs(created_at DESC);

                CREATE TABLE IF NOT EXISTS watch_providers_cache (
                    tmdb_id TEXT NOT NULL,
                    country TEXT NOT NULL,
                    providers_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (tmdb_id, country)
                );
                """
            )
            conn.commit()
        finally:
            conn.close()


init_sqlite_schema()


def has_sqlite_movies(force_refresh=False):
    """Return True if the SQLite catalog has at least one movie indexed."""
    global _sqlite_has_movies_cache
    if _sqlite_has_movies_cache is not None and not force_refresh:
        return _sqlite_has_movies_cache
    conn = get_sqlite_connection()
    try:
        row = conn.execute("SELECT 1 FROM movies LIMIT 1").fetchone()
        _sqlite_has_movies_cache = row is not None
        return _sqlite_has_movies_cache
    finally:
        conn.close()


def _normalize_movie_row(row):
    doc = dict(row)
    doc['_id'] = str(doc['id'])
    if not doc.get('original_title'):
        doc['original_title'] = doc.get('title') or ''
    if not doc.get('title'):
        doc['title'] = doc.get('original_title') or ''
    doc['language_name'] = get_language_label(doc.get('original_language'))
    return doc


def connectDB():
    mongo_driver = (
        'mongodb://localhost:27017/?readPreference=primary'
        '&appname=MongoDB%20Compass&directConnection=true&ssl=false'
    )
    return MongoClient(mongo_driver, serverSelectionTimeoutMS=500)


def _get_collections():
    global _mongo_client, _mongo_checked, _mongo_available
    with _lock:
        if not _mongo_checked:
            _mongo_checked = True
            try:
                client = connectDB()
                client.admin.command('ping')
                db = client['testDB']
                if db['movies'].count_documents({}, limit=1) > 0:
                    _mongo_client = client
                    _mongo_available = True
            except (PyMongoError, Exception):
                _mongo_available = False

        if _mongo_available and _mongo_client is not None:
            db = _mongo_client['testDB']
            return db['movies'], db['testCollection']
    return None, None


def _load_local_movies():
    """Fallback loader for the legacy 5,143 JSON dataset when SQLite catalog is empty."""
    global _local_movies_cache
    with _lock:
        if _local_movies_cache is not None:
            return _local_movies_cache

        movies = {}
        if os.path.exists(LOCAL_MOVIES_PATH):
            with open(LOCAL_MOVIES_PATH, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    doc = json.loads(line)
                    doc['id'] = str(doc['_id'])
                    doc['_id'] = str(doc['_id'])
                    doc.setdefault('title', doc.get('original_title', ''))
                    doc.setdefault('original_language', 'en')
                    doc['language_name'] = get_language_label(doc.get('original_language'))
                    movies[str(doc['_id'])] = doc
        _local_movies_cache = movies
        return _local_movies_cache


def InsertUrlObject(url_obj):
    mycollection, _ = _get_collections()
    if mycollection is not None:
        mycollection.insert_one(url_obj)


def isExistInDB(url):
    _, crawlercollection = _get_collections()
    if crawlercollection is not None:
        return crawlercollection.find_one({"url": url}) is not None
    return False


def getDocsByIds(docsIds):
    return getByIds(docsIds)


def getByIds(docsIds):
    """Fetch movie documents matching docsIds while preserving ranking order."""
    if not docsIds:
        return []

    ordered_ids = list(dict.fromkeys(map(str, docsIds)))

    if has_sqlite_movies():
        conn = get_sqlite_connection()
        try:
            docs_by_id = {}
            chunk_size = 500
            for start in range(0, len(ordered_ids), chunk_size):
                chunk = ordered_ids[start:start + chunk_size]
                placeholders = ','.join('?' for _ in chunk)
                rows = conn.execute(
                    f"SELECT * FROM movies WHERE id IN ({placeholders})",
                    chunk,
                ).fetchall()
                for row in rows:
                    doc = _normalize_movie_row(row)
                    docs_by_id[doc['_id']] = doc
            return [docs_by_id[doc_id] for doc_id in ordered_ids if doc_id in docs_by_id]
        finally:
            conn.close()

    mycollection, _ = _get_collections()
    if mycollection is not None:
        stack = []
        for i in range(len(ordered_ids), 0, -1):
            rec = {"$cond": [{"$eq": ["$_id", ordered_ids[i - 1]]}, i]}
            if not stack:
                rec["$cond"].append(i + 1)
            else:
                rec["$cond"].append(stack.pop())
            stack.append(rec)

        pipeline = [
            {"$match": {"_id": {"$in": ordered_ids}}},
            {"$project": {
                "weight": stack[0],
                "original_title": 1,
                "overview": 1,
                "release_date": 1,
                "poster_path": 1,
                "imdb_id": 1,
            }},
            {"$sort": {"weight": 1}},
        ]
        return list(mycollection.aggregate(pipeline))

    movies = _load_local_movies()
    return [movies[doc_id] for doc_id in ordered_ids if doc_id in movies]


def getMovieById(movie_id):
    results = getByIds([str(movie_id)])
    return results[0] if results else None


def getAllDocs(limit=None):
    if has_sqlite_movies():
        conn = get_sqlite_connection()
        try:
            sql = "SELECT * FROM movies ORDER BY popularity DESC"
            if limit:
                sql += f" LIMIT {int(limit)}"
            rows = conn.execute(sql).fetchall()
            return [_normalize_movie_row(r) for r in rows]
        finally:
            conn.close()

    mycollection, _ = _get_collections()
    if mycollection is not None:
        return list(mycollection.find())
    docs = list(_load_local_movies().values())
    return docs[:limit] if limit else docs


def _build_fts_where_clauses(era="all", language="all", genre="all", max_runtime=0, min_rating=0.0):
    clauses = []
    params = []

    if era == "classic":
        clauses.append("m.release_year > 0 AND m.release_year < 1970")
    elif era == "1970s":
        clauses.append("m.release_year BETWEEN 1970 AND 1979")
    elif era == "1980s":
        clauses.append("m.release_year BETWEEN 1980 AND 1989")
    elif era == "1990s":
        clauses.append("m.release_year BETWEEN 1990 AND 1999")
    elif era == "2000s":
        clauses.append("m.release_year BETWEEN 2000 AND 2009")
    elif era == "2010s":
        clauses.append("m.release_year >= 2010")

    if language and language != "all":
        clauses.append("LOWER(m.original_language) = ?")
        params.append(language.strip().lower())

    if genre and genre != "all":
        clauses.append("LOWER(m.genres) LIKE ?")
        params.append(f"%{genre.strip().lower()}%")

    if max_runtime and int(max_runtime) > 0:
        clauses.append("m.runtime > 0 AND m.runtime <= ?")
        params.append(int(max_runtime))

    if min_rating and float(min_rating) > 0:
        clauses.append("m.vote_average >= ?")
        params.append(float(min_rating))

    return clauses, params


def search_sqlite_fts(
    query,
    exact_phrase=False,
    excluded_terms=None,
    era="all",
    language="all",
    genre="all",
    max_runtime=0,
    min_rating=0.0,
    limit=150,
):
    """Run multilingual Unicode61 FTS5 BM25 search (or '*' browse) across SQLite catalog."""
    if not has_sqlite_movies():
        return []

    raw = (query or "").strip()
    clauses, params = _build_fts_where_clauses(era, language, genre, max_runtime, min_rating)

    for neg in (excluded_terms or []):
        neg_clean = neg.strip().lower()
        if neg_clean:
            clauses.append(
                "(LOWER(COALESCE(m.title,'')) NOT LIKE ? "
                "AND LOWER(COALESCE(m.genres,'')) NOT LIKE ? "
                "AND LOWER(COALESCE(m.overview,'')) NOT LIKE ?)"
            )
            pat = f"%{neg_clean}%"
            params.extend([pat, pat, pat])

    if raw == "*":
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        conn = get_sqlite_connection()
        try:
            rows = conn.execute(
                f"SELECT m.*, 1.0 AS fts_rank FROM movies m {where_sql} ORDER BY COALESCE(m.popularity, 0) DESC, COALESCE(m.vote_count, 0) DESC LIMIT ?",
                params + [int(limit)],
            ).fetchall()
            return [_normalize_movie_row(r) for r in rows]
        finally:
            conn.close()

    tokens = _FTS_TOKEN_RE.findall(raw)
    if not tokens:
        return []

    if exact_phrase:
        expr_primary = '"' + " ".join(tokens) + '"'
        expr_fallback = None
    elif len(tokens) == 1:
        expr_primary = f'"{tokens[0]}"'
        expr_fallback = f'"{tokens[0]}" OR {tokens[0]}*'
    else:
        # Try fast AND first so multi-word queries resolve in milliseconds without noisy partial hits.
        expr_primary = " ".join(f'"{tok}"' for tok in tokens)
        expr_fallback = " OR ".join(f'"{tok}"' for tok in tokens)

    where_extra = (" AND " + " AND ".join(clauses)) if clauses else ""

    sql = f"""
        SELECT
            m.*,
            bm25(movies_fts, 10.0, 10.0, 2.0, 4.0, 4.0, 5.0, 6.0, 2.0) AS fts_rank
        FROM movies_fts
        JOIN movies m ON movies_fts.rowid = m.rowid
        WHERE movies_fts MATCH ? {where_extra}
        ORDER BY (bm25(movies_fts, 10.0, 10.0, 2.0, 4.0, 4.0, 5.0, 6.0, 2.0) - 0.18 * ln(1.0 + COALESCE(m.vote_count, 0))) ASC,
                 COALESCE(m.popularity, 0) DESC
        LIMIT ?
    """

    conn = get_sqlite_connection()
    try:
        rows = conn.execute(sql, [expr_primary] + params + [int(limit)]).fetchall()
        if expr_fallback and len(rows) < 20:
            seen_row_ids = {r['id'] for r in rows}
            more_rows = conn.execute(sql, [expr_fallback] + params + [int(limit)]).fetchall()
            rows = list(rows) + [r for r in more_rows if r['id'] not in seen_row_ids]
            rows = rows[:int(limit)]

        # Fallback substring search for unspaced CJK/non-Latin queries if FTS5 yielded nothing
        if not rows and any(not ch.isascii() for ch in query):
            like_pat = f"%{query.strip()}%"
            like_sql = f"""
                SELECT m.*, -1.0 AS fts_rank
                FROM movies m
                WHERE (m.title LIKE ? OR m.original_title LIKE ? OR m.overview LIKE ?)
                {where_extra}
                ORDER BY COALESCE(m.popularity, 0) DESC
                LIMIT ?
            """
            rows = conn.execute(
                like_sql,
                [like_pat, like_pat, like_pat] + params + [int(limit)],
            ).fetchall()

        results = []
        for r in rows:
            doc = _normalize_movie_row(r)
            # SQLite bm25() returns negative scores (more negative = better match)
            raw_bm25 = abs(float(doc.pop('fts_rank', 0.0) or 0.0))
            doc['_fts_score'] = raw_bm25
            results.append(doc)
        return results
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def suggest_titles_sqlite(prefix, size=8):
    """Return popular movie title & historical search suggestions matching any Unicode script."""
    q = (prefix or "").strip()
    if not q:
        return []

    conn = get_sqlite_connection()
    try:
        suggestions = []
        seen = set()

        # 1. Popular matching user queries from search_logs
        log_rows = conn.execute(
            """
            SELECT LOWER(query) AS q, COUNT(*) AS cnt
            FROM search_logs
            WHERE LOWER(query) LIKE ?
            GROUP BY LOWER(query)
            ORDER BY cnt DESC
            LIMIT ?
            """,
            (f"{q.lower()}%", int(size)),
        ).fetchall()
        for row in log_rows:
            val = row['q']
            if val not in seen:
                suggestions.append(val)
                seen.add(val)

        if has_sqlite_movies() and len(suggestions) < size:
            # 2. Fast indexed prefix match on title or original_title ordered by popularity
            prefix_rows = conn.execute(
                """
                SELECT title, original_title
                FROM movies
                WHERE title LIKE ? COLLATE NOCASE OR original_title LIKE ? COLLATE NOCASE
                ORDER BY COALESCE(popularity, 0) DESC, COALESCE(vote_count, 0) DESC
                LIMIT ?
                """,
                (f"{q}%", f"{q}%", int(size) * 2),
            ).fetchall()
            for row in prefix_rows:
                candidate = (row['title'] or row['original_title'] or '').strip()
                key = candidate.lower()
                if candidate and key not in seen:
                    suggestions.append(candidate)
                    seen.add(key)
                    if len(suggestions) >= size:
                        break

        if has_sqlite_movies() and len(suggestions) < size and len(q) >= 2:
            # 3. Fast FTS5 word-prefix lookup (avoids full table scan on 900k+ movies)
            tokens = _FTS_TOKEN_RE.findall(q)
            if tokens:
                if len(tokens) == 1:
                    fts_prefix = f'{{title original_title}} : "{tokens[0]}"*'
                else:
                    fts_prefix = '{title original_title} : ' + ' '.join(f'"{t}"' for t in tokens[:-1]) + f' "{tokens[-1]}"*'
                try:
                    sub_rows = conn.execute(
                        """
                        SELECT m.title, m.original_title
                        FROM movies_fts
                        JOIN movies m ON movies_fts.rowid = m.rowid
                        WHERE movies_fts MATCH ?
                        ORDER BY COALESCE(m.popularity, 0) DESC, COALESCE(m.vote_count, 0) DESC
                        LIMIT ?
                        """,
                        (fts_prefix, int(size) * 2),
                    ).fetchall()
                    for row in sub_rows:
                        candidate = (row['title'] or row['original_title'] or '').strip()
                        key = candidate.lower()
                        if candidate and key not in seen:
                            suggestions.append(candidate)
                            seen.add(key)
                            if len(suggestions) >= size:
                                break
                except sqlite3.OperationalError:
                    pass

        return suggestions[:size]
    finally:
        conn.close()


def get_catalog_facets():
    """Return top languages, genres, and total film count for UI filters & insights."""
    if not has_sqlite_movies():
        movies = _load_local_movies()
        return {
            "total_movies": len(movies),
            "languages": [{"code": "en", "name": "English", "count": len(movies)}],
            "genres": ["Action", "Adventure", "Animation", "Comedy", "Crime", "Drama", "Family", "Fantasy", "Horror", "Romance", "Science Fiction", "Thriller"],
        }

    conn = get_sqlite_connection()
    try:
        total = conn.execute("SELECT COUNT(*) AS c FROM movies").fetchone()['c']
        lang_rows = conn.execute(
            """
            SELECT LOWER(original_language) AS code, COUNT(*) AS cnt
            FROM movies
            WHERE original_language IS NOT NULL AND original_language != ''
            GROUP BY LOWER(original_language)
            ORDER BY cnt DESC
            LIMIT 25
            """
        ).fetchall()
        languages = [
            {"code": r['code'], "name": get_language_label(r['code']), "count": r['cnt']}
            for r in lang_rows
        ]
        genres = [
            "Action", "Adventure", "Animation", "Comedy", "Crime", "Documentary",
            "Drama", "Family", "Fantasy", "History", "Horror", "Music",
            "Mystery", "Romance", "Science Fiction", "Thriller", "War", "Western",
        ]
        return {"total_movies": total, "languages": languages, "genres": genres}
    finally:
        conn.close()


# ---- User Accounts & Watchlist ----

def create_user(username, email, password):
    username = (username or '').strip()
    email = (email or '').strip().lower()
    if len(username) < 2 or not email or len(password or '') < 6:
        return None, "Provide a username (2+ chars), valid email, and password (6+ chars)."

    conn = get_sqlite_connection()
    try:
        pw_hash = generate_password_hash(password)
        now = datetime.now(timezone.utc).isoformat()
        cur = conn.execute(
            "INSERT INTO users (username, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
            (username, email, pw_hash, now),
        )
        conn.commit()
        return {"id": cur.lastrowid, "username": username, "email": email}, None
    except sqlite3.IntegrityError:
        return None, "An account with that username or email already exists."
    finally:
        conn.close()


def authenticate_user(identifier, password):
    identifier = (identifier or '').strip()
    if not identifier or not password:
        return None
    conn = get_sqlite_connection()
    try:
        row = conn.execute(
            "SELECT * FROM users WHERE LOWER(username) = ? OR LOWER(email) = ?",
            (identifier.lower(), identifier.lower()),
        ).fetchone()
        if row and check_password_hash(row['password_hash'], password):
            return {"id": row['id'], "username": row['username'], "email": row['email']}
        return None
    finally:
        conn.close()


def get_user_by_id(user_id):
    if not user_id:
        return None
    conn = get_sqlite_connection()
    try:
        row = conn.execute(
            "SELECT id, username, email, created_at FROM users WHERE id = ?",
            (int(user_id),),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def set_watchlist_status(user_id, movie_id, status):
    """Set watchlist status ('want', 'watched', or 'remove')."""
    conn = get_sqlite_connection()
    try:
        if status == 'remove':
            conn.execute(
                "DELETE FROM watchlist WHERE user_id = ? AND movie_id = ?",
                (int(user_id), str(movie_id)),
            )
            conn.commit()
            return None
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """
            INSERT INTO watchlist (user_id, movie_id, status, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, movie_id) DO UPDATE SET status=excluded.status, created_at=excluded.created_at
            """,
            (int(user_id), str(movie_id), status, now),
        )
        conn.commit()
        return status
    finally:
        conn.close()


def get_user_watchlist_map(user_id):
    if not user_id:
        return {}
    conn = get_sqlite_connection()
    try:
        rows = conn.execute(
            "SELECT movie_id, status FROM watchlist WHERE user_id = ?",
            (int(user_id),),
        ).fetchall()
        return {str(r['movie_id']): r['status'] for r in rows}
    finally:
        conn.close()


def get_user_watchlist_movies(user_id, status=None):
    if not user_id:
        return []
    conn = get_sqlite_connection()
    try:
        if status in ('want', 'watched'):
            rows = conn.execute(
                "SELECT movie_id, status, created_at FROM watchlist WHERE user_id = ? AND status = ? ORDER BY created_at DESC",
                (int(user_id), status),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT movie_id, status, created_at FROM watchlist WHERE user_id = ? ORDER BY created_at DESC",
                (int(user_id),),
            ).fetchall()
    finally:
        conn.close()

    if not rows:
        return []
    status_by_id = {str(r['movie_id']): r['status'] for r in rows}
    movies = getByIds(list(status_by_id.keys()))
    for m in movies:
        m['watchlist_status'] = status_by_id.get(str(m['_id']), 'want')
    return movies


# ---- Feedback & Search Analytics ----

def save_feedback(firstname, lastname, mailid, country, subject):
    conn = get_sqlite_connection()
    try:
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "INSERT INTO feedback (firstname, lastname, mailid, country, subject, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (firstname, lastname, mailid, country, subject, now),
        )
        conn.commit()
    finally:
        conn.close()


def log_search_event(query, mode, era="all", language="all", genre="all", results_count=0):
    q = (query or "").strip()
    if not q:
        return
    conn = get_sqlite_connection()
    try:
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """
            INSERT INTO search_logs (query, mode, era, language, genre, results_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (q, mode, era, language, genre, int(results_count), now),
        )
        conn.commit()
    finally:
        conn.close()


def log_click_event(movie_id, query=""):
    conn = get_sqlite_connection()
    try:
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "INSERT INTO search_logs (query, mode, results_count, clicked_movie_id, created_at) VALUES (?, 'click', 1, ?, ?)",
            ((query or '').strip(), str(movie_id), now),
        )
        conn.commit()
    finally:
        conn.close()


def get_analytics_summary():
    conn = get_sqlite_connection()
    try:
        total_searches = conn.execute(
            "SELECT COUNT(*) AS c FROM search_logs WHERE mode != 'click'"
        ).fetchone()['c']
        total_clicks = conn.execute(
            "SELECT COUNT(*) AS c FROM search_logs WHERE clicked_movie_id IS NOT NULL"
        ).fetchone()['c']
        total_users = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()['c']
        total_feedback = conn.execute("SELECT COUNT(*) AS c FROM feedback").fetchone()['c']
        top_queries = [
            dict(r)
            for r in conn.execute(
                """
                SELECT LOWER(query) AS query, COUNT(*) AS count, ROUND(AVG(results_count), 1) AS avg_results
                FROM search_logs
                WHERE mode != 'click'
                GROUP BY LOWER(query)
                ORDER BY count DESC
                LIMIT 10
                """
            ).fetchall()
        ]
        zero_result_queries = [
            dict(r)
            for r in conn.execute(
                """
                SELECT LOWER(query) AS query, COUNT(*) AS count
                FROM search_logs
                WHERE mode != 'click' AND results_count = 0
                GROUP BY LOWER(query)
                ORDER BY count DESC
                LIMIT 10
                """
            ).fetchall()
        ]
        top_clicked_rows = conn.execute(
            """
            SELECT clicked_movie_id AS movie_id, COUNT(*) AS clicks
            FROM search_logs
            WHERE clicked_movie_id IS NOT NULL
            GROUP BY clicked_movie_id
            ORDER BY clicks DESC
            LIMIT 8
            """
        ).fetchall()
    finally:
        conn.close()

    top_clicked_movies = []
    if top_clicked_rows:
        clicks_map = {str(r['movie_id']): r['clicks'] for r in top_clicked_rows}
        for m in getByIds(list(clicks_map.keys())):
            m['clicks'] = clicks_map.get(str(m['_id']), 0)
            top_clicked_movies.append(m)

    facets = get_catalog_facets()
    return {
        "total_movies": facets["total_movies"],
        "top_languages": facets["languages"][:12],
        "total_searches": total_searches,
        "total_clicks": total_clicks,
        "total_users": total_users,
        "total_feedback": total_feedback,
        "top_queries": top_queries,
        "zero_result_queries": zero_result_queries,
        "top_clicked_movies": top_clicked_movies,
    }
