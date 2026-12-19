import re
import unicodedata
import nltk
from nltk.corpus import stopwords
from nltk.stem import SnowballStemmer


def _ensure_nltk_resources():
    for path, name in (
        ('corpora/stopwords', 'stopwords'),
        ('tokenizers/punkt', 'punkt'),
        ('tokenizers/punkt_tab', 'punkt_tab'),
    ):
        try:
            nltk.data.find(path)
        except LookupError:
            nltk.download(name, quiet=True)


_ensure_nltk_resources()

_EXCLUDED_STOPWORDS = {'how', 'once', 'again', 'against'}
_MULTILINGUAL_LANGS = (
    'english', 'arabic', 'french', 'spanish', 'german',
    'italian', 'portuguese', 'russian', 'turkish',
)


def _load_stopword_sets():
    en_stops = {w for w in stopwords.words('english') if w not in _EXCLUDED_STOPWORDS}
    all_stops = set(en_stops)
    for lang in _MULTILINGUAL_LANGS:
        if lang == 'english':
            continue
        try:
            all_stops.update(stopwords.words(lang))
        except Exception:
            pass
    return en_stops, all_stops


stopWords, multilingualStopWords = _load_stopword_sets()
_STEMMER = SnowballStemmer('english')
# Matches contiguous runs of Unicode letters/digits (preserving Arabic, CJK, Cyrillic, accented Latin, etc.)
_UNICODE_TOKEN_RE = re.compile(r'[^\W_]+', re.UNICODE)
_ASCII_RE = re.compile(r'^[a-z0-9]+$')


def strip_accents(text):
    """Fold Latin diacritics (e.g., Amélie -> Amelie) while preserving non-Latin scripts."""
    normalized = unicodedata.normalize('NFKD', text)
    return ''.join(ch for ch in normalized if not unicodedata.combining(ch))


def normalize_unicode(text, fold_accents=False):
    """Normalize Unicode text (NFKC) and optionally fold Latin diacritics."""
    text = unicodedata.normalize('NFKC', str(text or '')).lower()
    return strip_accents(text) if fold_accents else text


def tokenize_unicode(text, fold_accents=True):
    """Extract Unicode alphanumeric tokens across all scripts (including CJK bi-grams for long runs)."""
    norm = normalize_unicode(text, fold_accents=fold_accents)
    tokens = []
    for tok in _UNICODE_TOKEN_RE.findall(norm):
        # For CJK / Thai-like scripts without spaces, emit single tokens plus 2-char shingles when long
        if len(tok) > 3 and any('\u4e00' <= c <= '\u9fff' or '\u3040' <= c <= '\u30ff' or '\uac00' <= c <= '\ud7af' for c in tok):
            tokens.append(tok)
            for i in range(len(tok) - 1):
                tokens.append(tok[i:i + 2])
        else:
            tokens.append(tok)
    return tokens


def cleanText(text_data, stopwordss=True, stemming=True):
    """Tokenize, normalize, filter stopwords, and stem ASCII English tokens while keeping all Unicode scripts."""
    if not text_data:
        return []

    tokens = tokenize_unicode(text_data, fold_accents=True)
    corpus = []

    for tok in tokens:
        if stopwordss and tok in multilingualStopWords:
            continue
        if stemming and _ASCII_RE.match(tok):
            tok = _STEMMER.stem(tok)
            if stopwordss and tok in stopWords:
                continue
        if len(tok) > 1 or not tok.isascii():
            corpus.append(tok)

    return corpus
