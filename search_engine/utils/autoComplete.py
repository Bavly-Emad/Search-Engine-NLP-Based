import os
import pickle
import sys
from threading import RLock
from fast_autocomplete import AutoComplete
from fast_autocomplete.loader import WordValue

_SEARCH_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SEARCH_ENGINE_DIR not in sys.path:
    sys.path.insert(0, _SEARCH_ENGINE_DIR)

from Database import getAllDocs, has_sqlite_movies, suggest_titles_sqlite

file_path = os.path.join(_SEARCH_ENGINE_DIR, 'data', 'autocomlist2')

words = {}
autocomplete = None
_title_lookup = []
_lock = RLock()


def _init_legacy_autocomplete():
    global words, autocomplete, _title_lookup
    if autocomplete is not None:
        return
    if os.path.exists(file_path):
        with open(file_path, 'rb') as fl:
            words = pickle.load(fl)
        autocomplete = AutoComplete(words=words)
        print('loaded autocomplete list')
    else:
        autocomplete = AutoComplete(words={})

    if not has_sqlite_movies():
        titles = sorted(
            {
                (doc.get('original_title') or '').strip()
                for doc in getAllDocs()
                if (doc.get('original_title') or '').strip()
            },
            key=len,
        )
        _title_lookup = [(t.lower(), t.lower()) for t in titles]


if not has_sqlite_movies():
    _init_legacy_autocomplete()


def getSuggestions(query, size=8):
    """Return up to `size` Unicode-safe movie/query suggestions."""
    if not query or not query.strip():
        return []

    if has_sqlite_movies():
        return suggest_titles_sqlite(query, size=size)

    _init_legacy_autocomplete()
    cleaned = query.strip().lower()
    with _lock:
        suggestions = [s[0] for s in autocomplete.search(word=cleaned, max_cost=3, size=size)]

    if len(suggestions) < size and len(cleaned) >= 2:
        seen = set(suggestions)
        for title_lower, display in _title_lookup:
            if cleaned in title_lower and display not in seen:
                suggestions.append(display)
                seen.add(display)
                if len(suggestions) >= size:
                    break
    return suggestions


def saveQuery(query):
    """Increment query popularity in legacy trie when ASCII-compatible (SQLite logs all searches)."""
    if not query or not query.strip() or has_sqlite_movies():
        return

    _init_legacy_autocomplete()
    cleaned = query.strip().lower()
    with _lock:
        try:
            if cleaned in autocomplete.words:
                query_count = autocomplete.get_count_of_word(cleaned) or 0
                new_count = query_count + 1
                autocomplete.insert_word_branch(word=cleaned, count=new_count)
                autocomplete.insert_word_callback(word=cleaned)
                autocomplete.words[cleaned] = WordValue(
                    context={}, display=cleaned, count=new_count, original_key=None
                )
            else:
                autocomplete.insert_word_branch(word=cleaned, count=1)
                autocomplete.insert_word_callback(word=cleaned)
                autocomplete.words[cleaned] = WordValue(
                    context={}, display=cleaned, count=1, original_key=None
                )
        except Exception:
            pass


def saveAutoCompleteIndex():
    """Atomically persist legacy autocomplete dictionary to disk if initialized."""
    if autocomplete is None or not words:
        return
    tmp_path = f"{file_path}.tmp"
    with _lock:
        with open(tmp_path, 'wb') as fout:
            pickle.dump(autocomplete.words, fout)
        os.replace(tmp_path, file_path)
    print('autocomplete list saved')
