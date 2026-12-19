from rapidfuzz import process as rapidfuzz_process
from models.BM25 import wordIndex

try:
    from rapidfuzz.distance import Levenshtein
    _levenshtein_scorer = Levenshtein.distance
except ImportError:
    from rapidfuzz.string_metric import levenshtein as _levenshtein_scorer

index = list(wordIndex.keys())
index_set = set(index)

threshold = 2  # max Levenshtein edit distance


def spellCheckWithDetails(query):
    """Correct out-of-vocabulary ASCII English tokens and return (corrected_tokens, changed_pairs)."""
    if not query:
        return [], []

    corrected = list(query)
    corrections = []

    for i, term in enumerate(corrected):
        # Skip non-ASCII scripts, short tokens (<= 2 chars), and numbers so multilingual queries & years aren't mangled.
        if not term.isascii() or len(term) <= 2 or term.isdigit():
            continue
        if term not in index_set:
            max_dist = 1 if len(term) <= 4 else threshold
            match = rapidfuzz_process.extractOne(
                term,
                index,
                scorer=_levenshtein_scorer,
                score_cutoff=max_dist,
            )
            if match is not None:
                suggested_word, score, _ = match
                if score <= max_dist and suggested_word != term:
                    corrected[i] = suggested_word
                    corrections.append((term, suggested_word))

    return corrected, corrections


def spellCheck(query):
    """Correct misspelled query terms against the inverted index vocabulary."""
    corrected, _ = spellCheckWithDetails(query)
    return corrected
