# ReelScout — Global Multilingual Cinema Search & Discovery Engine

**ReelScout** is a production-ready hybrid movie search and discovery application built with Python, Flask + Waitress WSGI, SQLite FTS5, and Multilingual SentenceTransformers + FAISS. It indexes a full historical multilingual TMDB movie catalog across all world languages and decades (`1880s–present`), combining Unicode full-text search, cross-lingual semantic search, vector-neighbor similarity, localized streaming links, user watchlists, and search analytics.

---

## Key Features

- **Full Multilingual Historical Catalog (`SQLite + FTS5`)**:
  - Ingested via `build_catalog.py` into `app/search_engine/data/reelscout.db` from `TMDB_movie_dataset_v11.csv` + `TMDB_10k_movies.csv` (cast/director enrichment) + legacy `moviesWithPostersADDED.json`.
  - Uses SQLite FTS5 (`unicode61 remove_diacritics 2`) with weighted columns (`title`, `original_title`, `director`, `cast_names`, `genres`, `keywords`, `overview`, `tagline`) and CJK/non-Latin fallback substring matching.
- **Cross-Lingual Semantic Search & Hybrid RRF**:
  - Uses `paraphrase-multilingual-MiniLM-L12-v2` (`384`-d embeddings across 50+ languages) + normalized `faiss.IndexFlatIP` (`multilingual_faiss.index`) balanced across the top 35 languages, plus live semantic re-ranking of top FTS candidates.
  - Fuses lexical BM25 and semantic rankings via **Reciprocal Rank Fusion (RRF)** alongside exact title, `original_title`, cast/director, plot-phrase, release-year, and popularity boosts.
- **Advanced Search Controls & Negative Constraints**:
  - **Modes**: `Hybrid (Smart)` (`h`), `Keyword (Full-Text)` (`k`), `Semantic (Multilingual AI)` (`s`).
  - **Negative constraints**: Exclude terms/genres with `-term` (e.g., `space adventure -horror`).
  - **Exact phrase**: Wrap queries in double quotes (`"goldeneye"`).
  - **Facet Filters & Sorting**: Era (`< 1970`, `1970s`, `1980s`, `1990s`, `2000s`, `2010s+`), Original Language, Genre, Max Runtime (`<= 90m`, `<= 120m`, `<= 150m`), Minimum Rating (`6.0+`, `7.0+`, `8.0+`), Hide Watched toggle, and Sort (`Best Match`, `Highest Rated`, `Most Popular`, `Newest`, `Oldest`).
- **"More Like This" Vector Recommendations**:
  - Every movie card links to `/similar/<movie_id>`, returning the top 12 semantically similar films across all languages.
- **"Where to Watch" Localized Streaming Links**:
  - Select your region (`US`, `EG`, `GB`, `CA`, `DE`, `FR`, `ES`, `IT`, `JP`, `IN`, `SA`, `AE`, `BR`, `AU`) to open localized TMDB Watch / JustWatch / IMDb links. Set `TMDB_API_KEY` optionally to fetch and cache live streaming provider data.
- **User Accounts, Watchlists & Search Insights**:
  - Sign up / sign in (`/register`, `/login`) to save films to **Want to Watch** or **Watched** (`/watchlist`) and hide already-watched titles from search results.
  - Live **Search & Catalog Analytics** dashboard at `/insights` (`/api/analytics`) tracking catalog language distribution, popular queries, zero-result gaps, and outbound clicks.
- **Production Serving & Rate Limiting**:
  - Runs on **Waitress** WSGI (`threads=8`) by default with sliding-window IP rate limiting on `/api/search` and `/api/similar`.

---

## Project Structure

```text
SEARCH ENGINE/
├── run.bat                                 # One-click Windows launcher
├── README.md                               # Project documentation & usage guide
└── app/
    ├── requirements.txt                    # Python dependencies (incl. waitress)
    ├── server.py                           # Flask app, Waitress WSGI entrypoint, & APIs
    ├── static/
    │   ├── cam.ico                         # Favicon
    │   ├── styles.css                      # Responsive warm cinema design system
    │   └── script.js                       # Autocomplete, watchlists, clicks, highlighting
    ├── templates/
    │   ├── layout.html                     # Base HTML5 template
    │   ├── _movie_card.html                # Shared movie card component
    │   ├── home.html                       # Hero search page
    │   ├── search.html                     # Search results + multi-facet filters
    │   ├── similar.html                    # "More Like This" neighbor recommendations
    │   ├── watchlist.html                  # User library (Want to Watch / Watched)
    │   ├── auth.html                       # Login & Registration forms
    │   ├── insights.html                   # Catalog & search analytics dashboard
    │   └── feedback.html                   # Feedback form
    └── search_engine/
        ├── build_catalog.py                # Full TMDB ingestion + multilingual FAISS builder
        ├── Search.py                       # Hybrid RRF, negative filters, similarity, LRU cache
        ├── Database.py                     # SQLite FTS5, users, watchlists, analytics, Mongo fallback
        ├── InvertedIndex.py                # Legacy inverted index builder
        ├── MultiThreadCrawler.py           # Optional web crawler
        ├── test.py                         # NLTK asset downloader
        ├── models/
        │   ├── BM25.py                     # Coverage-aware BM25/BM25F (legacy fallback)
        │   └── BertModel.py                # Multilingual MiniLM encoder + FAISS search & neighbors
        ├── utils/
        │   ├── Preprocessing.py            # Unicode normalization, accent folding, multilingual stopwords
        │   ├── spellcheck.py               # ASCII English Levenshtein fallback spellcheck
        │   ├── autoComplete.py             # Unicode SQLite prefix/FTS5 autocomplete
        │   ├── watch_links.py              # Localized TMDB Watch, JustWatch, IMDb & provider cache
        │   ├── cache.py                    # Thread-safe LRU query cache
        │   └── Loader.py                   # Legacy index loaders
        └── data/
            ├── reelscout.db                # SQLite FTS5 catalog, users, watchlists, & logs
            ├── multilingual_faiss.index    # Normalized 384-d multilingual FAISS index
            ├── semantic_ids.json           # Movie ID mapping for multilingual FAISS rows
            └── ...                         # Legacy JSON/CSV/index fallback files
```

---

## Setup & Running

1. **Create & activate virtual environment**:
   ```powershell
   py -3.11 -m venv venv
   .\venv\Scripts\Activate.ps1
   pip install -r app\requirements.txt
   ```

2. **(Optional) Rebuild / Refresh the Full Multilingual Catalog**:
   ```powershell
   .\venv\Scripts\python.exe app\search_engine\build_catalog.py --semantic-limit 12000
   ```

3. **Start ReelScout**:
   - Double-click `run.bat`, or run:
     ```powershell
     .\venv\Scripts\python.exe app\server.py
     ```
   - Open `http://127.0.0.1:5000/` in your browser.

### Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `HOST` | `127.0.0.1` | Bind address |
| `PORT` | `5000` | HTTP port |
| `FLASK_DEBUG` | `0` | `1` enables Flask debug server; `0` serves via Waitress WSGI (`threads=8`) |
| `SECRET_KEY` | dev default | Flask session signing key for user logins |
| `TMDB_API_KEY` | *(unset)* | Optional TMDB API v3 key to cache live streaming providers per country |
| `API_RATE_LIMIT_PER_MIN` | `120` | Per-IP rate limit on `/api/search` and `/api/similar` |

---

## Routes & API Reference

| Endpoint | Method(s) | Description |
| :--- | :--- | :--- |
| `/` | `GET` | Search home page |
| `/Search` | `GET`, `POST` | Search results (`search_box`/`q`, `select_box`/`type`, `era`, `lang`, `genre`, `max_runtime`, `min_rating`, `sort`, `country`, `hide_watched`) |
| `/api/search` | `GET` | JSON search API with all filter/sort parameters |
| `/similar/<movie_id>` | `GET` | "More Like This" HTML page |
| `/api/similar/<movie_id>` | `GET` | JSON similar-movies endpoint |
| `/autocomplete/<query>` | `GET`, `POST` | Unicode prefix/title suggestions and popularity logging |
| `/register`, `/login`, `/logout` | `GET`, `POST` | User authentication |
| `/watchlist` & `/api/watchlist` | `GET`, `POST` | Personal Want-to-Watch / Watched library |
| `/insights` & `/api/analytics` | `GET` | Catalog & search analytics dashboard / JSON |
| `/Feedback` | `GET`, `POST` | Feedback form saved to SQLite `feedback` table |
| `/health` | `GET` | Health status, active semantic model, and catalog count |

---

## License

ReelScout's source code is released under the [MIT License](LICENSE).

> **Data notice:** Movie metadata and poster images come from [TMDB](https://www.themoviedb.org/) datasets and are subject to TMDB's own terms of use and attribution requirements. This product uses the TMDB data but is not endorsed or certified by TMDB. The MIT License covers this project's code only, not third-party datasets or pretrained models (e.g. paraphrase-multilingual-MiniLM-L12-v2), which keep their own licenses.
