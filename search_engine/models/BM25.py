import heapq
from collections import defaultdict
from utils.Loader import loadInvertedIndexes

# Load precomputed inverted index and document lengths
wordIndex, docIndex = loadInvertedIndexes()

# BM25 parameters
b = 0.75
k = 1.2
epsilon = 0.25
avgdl = sum(docIndex.values()) / len(docIndex) if docIndex else 0.0


def getDocs(query):
    """Return candidate document IDs initialized with 0.0 score for query terms."""
    candidates = set()
    for term in query:
        entry = wordIndex.get(term)
        if entry is not None:
            candidates.update(entry[1].keys())
    return dict.fromkeys(candidates, 0.0)


def BM25(query, top_k=50):
    """Score and rank documents using standard BM25 with length normalization."""
    if not query:
        return []

    scores = defaultdict(float)
    for term in query:
        entry = wordIndex.get(term)
        if entry is None:
            continue
        idf, postings = entry
        for doc_id, tf in postings.items():
            doc_len = docIndex.get(doc_id, avgdl)
            denom = tf + k * (1.0 - b + b * (doc_len / avgdl)) if avgdl else (tf + k)
            scores[doc_id] += idf * ((tf * (k + 1.0)) / denom)

    return sort(scores, top_k=top_k)


def BM25F_with_scores(query, top_k=50):
    """Score and rank documents using BM25F with multi-term query coverage boost.

    Returns a list of (doc_id, score) tuples sorted by descending score.
    """
    if not query:
        return []

    unique_terms = list(dict.fromkeys(query))
    scores = defaultdict(float)
    matched_counts = defaultdict(int)

    for term in query:
        entry = wordIndex.get(term)
        if entry is None:
            continue
        idf, postings = entry
        for doc_id, tf in postings.items():
            scores[doc_id] += idf * (tf / (k + tf))

    for term in unique_terms:
        entry = wordIndex.get(term)
        if entry is None:
            continue
        for doc_id in entry[1]:
            matched_counts[doc_id] += 1

    if not scores:
        return []

    num_unique = len(unique_terms)
    if num_unique > 1:
        for doc_id in list(scores.keys()):
            coverage = matched_counts[doc_id] / num_unique
            # Reward documents containing all query terms over single-term matches.
            scores[doc_id] *= 0.65 + 0.70 * coverage

    return heapq.nlargest(top_k, scores.items(), key=lambda item: item[1])


def BM25F(query, top_k=50):
    """Score and rank documents using field-weighted TF saturation (BM25F)."""
    return [doc_id for doc_id, _ in BM25F_with_scores(query, top_k=top_k)]


def sort(docs, top_k=50):
    """Return the top_k document IDs ordered by descending score."""
    if not docs:
        return []
    top_items = heapq.nlargest(top_k, docs.items(), key=lambda item: item[1])
    return [doc_id for doc_id, _ in top_items]
