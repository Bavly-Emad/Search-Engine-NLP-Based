import math
import os
import re
import sys

_SEARCH_ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
if _SEARCH_ENGINE_DIR not in sys.path:
    sys.path.insert(0, _SEARCH_ENGINE_DIR)

from Database import (
    getByIds,
    getMovieById,
    has_sqlite_movies,
    search_sqlite_fts,
)
from models.BM25 import BM25, BM25F, BM25F_with_scores
from models.BertModel import (
    ConsieSimilaritySearch,
    find_similar_movies,
    rerank_docs_semantically,
    search_in_FAISS_index,
    semantic_search_with_scores,
)
from utils.Preprocessing import cleanText, tokenize_unicode
from utils.cache import Cache
from utils.spellcheck import spellCheck, spellCheckWithDetails
from utils.watch_links import enrich_watch_links

_query_cache = Cache(max_size=128)
_YEAR_RE = re.compile(r'\b(18\d{2}|19\d{2}|20[0-2]\d)\b')
_NEG_PHRASE_RE = re.compile(r'-"([^"]+)"|-([^\s"]+)')

VALID_ERAS = ("all", "classic", "1970s", "1980s", "1990s", "2000s", "2010s")
VALID_SORTS = ("relevance", "rating", "popularity", "newest", "oldest")


def _normalize_mode(search_type):
    if search_type in ("s", "semantic"):
        return "s"
    if search_type in ("k", "keyword"):
        return "k"
    return "h"


def _normalize_text(text):
    return " ".join(tokenize_unicode(text or "", fold_accents=True))


def _parse_query_constraints(raw_query):
    """Extract positive query string, exact-phrase flag, and -excluded terms."""
    raw = (raw_query or "").strip()
    exact_phrase = len(raw) >= 2 and raw.startswith('"') and raw.endswith('"')
    if exact_phrase:
        return raw[1:-1].strip(), True, []

    excluded = []

    def _collect(match):
        term = (match.group(1) or match.group(2) or "").strip()
        if len(term) >= 2:
            excluded.append(term.lower())
        return " "

    positive = _NEG_PHRASE_RE.sub(_collect, raw)
    positive = " ".join(positive.split()).strip()
    return positive, False, excluded


def _matches_filters(doc, era="all", language="all", genre="all", max_runtime=0, min_rating=0.0, excluded_terms=None):
    year_val = doc.get("release_year")
    if not year_val:
        year_str = (doc.get("release_date") or "")[:4]
        year_val = int(year_str) if year_str.isdigit() else 0

    if era and era != "all":
        if not year_val:
            return False
        if era == "classic" and year_val >= 1970:
            return False
        if era == "1970s" and not (1970 <= year_val <= 1979):
            return False
        if era == "1980s" and not (1980 <= year_val <= 1989):
            return False
        if era == "1990s" and not (1990 <= year_val <= 1999):
            return False
        if era == "2000s" and not (2000 <= year_val <= 2009):
            return False
        if era == "2010s" and year_val < 2010:
            return False

    if language and language != "all":
        if (doc.get("original_language") or "").strip().lower() != language.strip().lower():
            return False

    if genre and genre != "all":
        if genre.strip().lower() not in (doc.get("genres") or "").lower():
            return False

    if max_runtime and int(max_runtime) > 0:
        rt = doc.get("runtime") or 0
        if not rt or int(rt) > int(max_runtime):
            return False

    if min_rating and float(min_rating) > 0:
        if float(doc.get("vote_average") or 0.0) < float(min_rating):
            return False

    if excluded_terms:
        haystack = " ".join([
            doc.get("title") or "",
            doc.get("original_title") or "",
            doc.get("genres") or "",
            doc.get("overview") or "",
        ]).lower()
        for neg in excluded_terms:
            if neg in haystack:
                return False

    return True


def _title_phrase_boost(doc, norm_query, query_words, query_years):
    title_norm = _normalize_text(doc.get("title") or doc.get("original_title"))
    orig_norm = _normalize_text(doc.get("original_title"))
    overview_norm = _normalize_text(doc.get("overview"))
    cast_dir_norm = _normalize_text(f"{doc.get('director') or ''} {doc.get('cast_names') or ''}")

    title_words = set(title_norm.split()) | set(orig_norm.split())
    doc_year = str(doc.get("release_year") or (doc.get("release_date") or "")[:4])

    boost = 0.0
    reasons = []

    if norm_query and (title_norm == norm_query or orig_norm == norm_query):
        boost += 2.6
        reasons.append("Exact Title")
    elif norm_query and len(norm_query) >= 2 and (title_norm.startswith(norm_query + " ") or orig_norm.startswith(norm_query + " ")):
        boost += 1.45
        reasons.append("Title Match")
    elif norm_query and len(norm_query) >= 3 and (norm_query in title_norm or norm_query in orig_norm):
        boost += 1.15
        reasons.append("Title Match")
    elif len(query_words) >= 2 and all(w in title_words for w in query_words):
        boost += 0.75
        reasons.append("Title Words")

    if norm_query and len(norm_query) >= 4 and norm_query in cast_dir_norm:
        boost += 0.9
        reasons.append("Cast / Director")

    if norm_query and len(norm_query) >= 4 and norm_query in overview_norm:
        boost += 0.4
        reasons.append("Plot Phrase")

    if query_years and doc_year in query_years:
        boost += 0.8
        reasons.append(f"Year {doc_year}")

    return boost, reasons


def _rank_candidates(
    raw_query,
    positive_query,
    exact_phrase,
    excluded_terms,
    mode,
    era="all",
    language="all",
    genre="all",
    max_runtime=0,
    min_rating=0.0,
    limit=30,
):
    pool_size = 150
    norm_query = _normalize_text(positive_query)
    query_words = [w for w in norm_query.split() if len(w) > 1 or not w.isascii()]
    query_years = set(_YEAR_RE.findall(raw_query))

    corrections = []
    kw_docs = {}
    kw_ranks = {}
    kw_scores = {}
    sem_ranks = {}
    sem_scores = {}

    use_sqlite = has_sqlite_movies()

    if mode in ("k", "h"):
        if use_sqlite:
            fts_results = search_sqlite_fts(
                positive_query,
                exact_phrase=exact_phrase,
                excluded_terms=excluded_terms,
                era=era,
                language=language,
                genre=genre,
                max_runtime=max_runtime,
                min_rating=min_rating,
                limit=pool_size,
            )
            # If zero/few FTS hits on an ASCII English query, try spellcheck fallback
            if len(fts_results) < 3 and not exact_phrase and positive_query.isascii():
                tokens = cleanText(positive_query)
                corrected_tokens, corr = spellCheckWithDetails(tokens)
                if corr:
                    corrections = corr
                    fts_results = search_sqlite_fts(
                        " ".join(corrected_tokens),
                        exact_phrase=False,
                        excluded_terms=excluded_terms,
                        era=era,
                        language=language,
                        genre=genre,
                        max_runtime=max_runtime,
                        min_rating=min_rating,
                        limit=pool_size,
                    )
            for rank, doc in enumerate(fts_results, start=1):
                mid = str(doc["_id"])
                kw_docs[mid] = doc
                kw_ranks[mid] = rank
                kw_scores[mid] = float(doc.pop("_fts_score", 0.0))
        else:
            if exact_phrase:
                tokens = cleanText(positive_query)
            else:
                tokens, corrections = spellCheckWithDetails(cleanText(positive_query))
            kw_ranked = BM25F_with_scores(tokens, top_k=pool_size)
            for rank, (mid, sc) in enumerate(kw_ranked, start=1):
                kw_ranks[mid] = rank
                kw_scores[mid] = sc

    if mode in ("s", "h") and positive_query != "*":
        sem_ranked = semantic_search_with_scores(positive_query, limit=pool_size)
        for rank, (mid, sc) in enumerate(sem_ranked, start=1):
            sem_ranks[mid] = rank
            sem_scores[mid] = sc

    candidate_ids = list(dict.fromkeys(list(kw_ranks.keys()) + list(sem_ranks.keys())))
    if not candidate_ids:
        return [], corrections

    # Fetch any semantic candidate docs not already loaded from SQLite FTS
    missing_ids = [mid for mid in candidate_ids if mid not in kw_docs]
    docs_by_id = dict(kw_docs)
    if missing_ids:
        for d in getByIds(missing_ids):
            docs_by_id[str(d["_id"])] = d

    # Live multilingual semantic scoring only for top 8 FTS matches when few candidates have FAISS scores
    if mode == "h" and use_sqlite and positive_query != "*":
        scored_in_faiss = sum(1 for mid in list(kw_ranks.keys())[:15] if mid in sem_scores)
        if scored_in_faiss < 5:
            missing_sem_docs = [
                docs_by_id[mid]
                for mid in list(kw_ranks.keys())[:8]
                if mid in docs_by_id and mid not in sem_scores
            ]
            if missing_sem_docs:
                live_sims = rerank_docs_semantically(positive_query, missing_sem_docs, max_docs=8)
                if live_sims:
                    live_sorted = sorted(live_sims.items(), key=lambda x: x[1], reverse=True)
                    for offset, (mid, sim) in enumerate(live_sorted, start=1):
                        sem_scores[mid] = sim
                        if sim > 0.28:
                            sem_ranks[mid] = min(pool_size, offset * 3)

    max_kw = max(kw_scores.values()) if kw_scores else 1.0
    if max_kw <= 0:
        max_kw = 1.0

    scored_entries = []
    rrf_k = 60.0

    for doc_id in candidate_ids:
        doc = docs_by_id.get(doc_id)
        if not doc:
            continue
        if not _matches_filters(
            doc,
            era=era,
            language=language,
            genre=genre,
            max_runtime=max_runtime,
            min_rating=min_rating,
            excluded_terms=excluded_terms,
        ):
            continue

        boost, reasons = _title_phrase_boost(doc, norm_query, query_words, query_years)
        in_kw = doc_id in kw_ranks
        in_sem = doc_id in sem_ranks
        vote_cnt = max(0, int(doc.get("vote_count") or 0))
        pop_val = max(0.0, float(doc.get("popularity") or 0.0))
        quality_bonus = math.log1p(vote_cnt) * 0.14 + math.log1p(pop_val) * 0.12
        if not (doc.get("release_year") or 0) and vote_cnt == 0 and not (doc.get("overview") or "").strip():
            quality_bonus -= 0.8

        if mode == "h":
            base = 0.0
            if in_kw:
                base += 1.20 / (rrf_k + kw_ranks[doc_id])
            if in_sem:
                base += 1.00 / (rrf_k + sem_ranks[doc_id])
            combined = base * 35.0 + boost + quality_bonus
            if in_kw and in_sem:
                reasons.insert(0, "Keyword + Semantic")
            elif in_kw and not reasons:
                reasons.append("Full-Text Match")
            elif in_sem and not reasons:
                reasons.append("Semantic Match")
        elif mode == "k":
            base = kw_scores[doc_id] / max_kw
            combined = base + boost + quality_bonus
            if not reasons:
                reasons.append("BM25 Match")
        else:
            combined = max(0.0, sem_scores.get(doc_id, 0.0)) + (0.4 * boost) + (quality_bonus * 0.25)
            if not reasons:
                reasons.append("Semantic Match")

        scored_entries.append((doc, combined, reasons))

    scored_entries.sort(key=lambda item: item[1], reverse=True)
    return scored_entries[: max(limit * 3, 90)], corrections


def search_with_metadata(
    query="",
    searchType="h",
    era="all",
    language="all",
    genre="all",
    max_runtime=0,
    min_rating=0.0,
    sort_by="relevance",
    country="US",
    exclude_ids=None,
    limit=30,
):
    """Run multilingual hybrid, keyword, or semantic movie search with filters & watch links."""
    raw_query = (query or "").strip()
    mode = _normalize_mode(searchType)
    era = era if era in VALID_ERAS else "all"
    sort_by = sort_by if sort_by in VALID_SORTS else "relevance"
    language = (language or "all").strip().lower() or "all"
    genre = (genre or "all").strip() or "all"
    max_runtime = int(max_runtime or 0)
    min_rating = float(min_rating or 0.0)
    exclude_set = {str(x) for x in (exclude_ids or ())}

    mode_label = {"h": "hybrid", "k": "keyword", "s": "semantic"}[mode]

    if not raw_query:
        return {
            "results": [],
            "corrections": [],
            "exact_phrase": False,
            "excluded_terms": [],
            "mode": mode_label,
            "mode_code": mode,
            "era": era,
            "language": language,
            "genre": genre,
            "max_runtime": max_runtime,
            "min_rating": min_rating,
            "sort_by": sort_by,
        }

    positive_query, exact_phrase, excluded_terms = _parse_query_constraints(raw_query)
    if not positive_query:
        positive_query = raw_query

    cache_key = (
        f"{mode}:{raw_query.lower()}:{era}:{language}:{genre}:{max_runtime}:{min_rating}"
    )

    cached = _query_cache.get_cached_query(cache_key)
    if cached is not None:
        scored_entries, corrections = cached
    else:
        scored_entries, corrections = _rank_candidates(
            raw_query=raw_query,
            positive_query=positive_query,
            exact_phrase=exact_phrase,
            excluded_terms=excluded_terms,
            mode=mode,
            era=era,
            language=language,
            genre=genre,
            max_runtime=max_runtime,
            min_rating=min_rating,
            limit=limit,
        )
        _query_cache.add_query_to_cache(cache_key, (scored_entries, corrections))

    if not scored_entries:
        return {
            "results": [],
            "corrections": corrections,
            "exact_phrase": exact_phrase,
            "excluded_terms": excluded_terms,
            "mode": mode_label,
            "mode_code": mode,
            "era": era,
            "language": language,
            "genre": genre,
            "max_runtime": max_runtime,
            "min_rating": min_rating,
            "sort_by": sort_by,
        }

    top_score = scored_entries[0][1] if scored_entries[0][1] > 0 else 1.0
    filtered_results = []

    for doc, score, reasons in scored_entries:
        mid = str(doc["_id"])
        if mid in exclude_set:
            continue
        item = dict(doc)
        if "Exact Title" in reasons:
            match_pct = 99
        else:
            ratio = max(0.0, min(1.0, score / top_score))
            match_pct = int(round(52 + 46 * ratio))
        item["match_score"] = round(score, 4)
        item["match_pct"] = match_pct
        item["match_reasons"] = reasons[:2]
        enrich_watch_links(item, country=country, fetch_providers=False)
        filtered_results.append(item)

    if sort_by == "rating":
        filtered_results.sort(key=lambda d: (float(d.get("vote_average") or 0.0), int(d.get("vote_count") or 0)), reverse=True)
    elif sort_by == "popularity":
        filtered_results.sort(key=lambda d: float(d.get("popularity") or 0.0), reverse=True)
    elif sort_by == "newest":
        filtered_results.sort(key=lambda d: d.get("release_date") or "", reverse=True)
    elif sort_by == "oldest":
        filtered_results.sort(key=lambda d: d.get("release_date") or "9999")

    return {
        "results": filtered_results[:limit],
        "corrections": corrections,
        "exact_phrase": exact_phrase,
        "excluded_terms": excluded_terms,
        "mode": mode_label,
        "mode_code": mode,
        "era": era,
        "language": language,
        "genre": genre,
        "max_runtime": max_runtime,
        "min_rating": min_rating,
        "sort_by": sort_by,
    }


def find_similar_with_metadata(movie_id, country="US", limit=12):
    """Return anchor movie metadata plus top semantically & genre-aligned similar movies."""
    anchor = getMovieById(movie_id)
    if not anchor:
        return None
    anchor_copy = dict(anchor)
    enrich_watch_links(anchor_copy, country=country, fetch_providers=True)

    neighbors = find_similar_movies(anchor_copy, limit=max(limit * 4, 48))
    if not neighbors:
        return {"anchor": anchor_copy, "results": []}

    neighbor_ids = [mid for mid, _ in neighbors]
    sim_by_id = dict(neighbors)
    docs = getByIds(neighbor_ids)

    anchor_genres = {g.strip().lower() for g in (anchor_copy.get("genres") or "").split(",") if g.strip()}
    anchor_director = (anchor_copy.get("director") or "").strip().lower()

    scored = []
    for doc in docs:
        item = dict(doc)
        sim = max(0.0, min(1.0, sim_by_id.get(str(item["_id"]), 0.5)))
        item_genres = {g.strip().lower() for g in (item.get("genres") or "").split(",") if g.strip()}
        genre_jaccard = (
            len(anchor_genres & item_genres) / len(anchor_genres | item_genres)
            if anchor_genres and item_genres else 0.0
        )
        same_director = bool(anchor_director and anchor_director == (item.get("director") or "").strip().lower())
        vote_cnt = max(0, int(item.get("vote_count") or 0))
        combined = sim + (0.22 * genre_jaccard) + (0.12 if same_director else 0.0) + (0.025 * math.log1p(vote_cnt))

        reasons = ["Vector Neighbor"]
        if genre_jaccard >= 0.4:
            reasons.append("Shared Genres")
        if same_director:
            reasons.append("Same Director")

        item["match_pct"] = min(99, int(round((sim * 0.75 + genre_jaccard * 0.25) * 100)))
        item["match_reasons"] = reasons
        enrich_watch_links(item, country=country, fetch_providers=False)
        scored.append((combined, item))

    scored.sort(key=lambda x: x[0], reverse=True)
    return {"anchor": anchor_copy, "results": [item for _, item in scored[:limit]]}


def search(query="", searchType="h"):
    """Search movies by hybrid ('h'), keyword ('k'), or semantic ('s') and return ordered docs."""
    return search_with_metadata(query=query, searchType=searchType)["results"]
