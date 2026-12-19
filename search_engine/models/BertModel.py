import json
import os
import pickle
import threading
import faiss
import numpy as np
from sentence_transformers import SentenceTransformer

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data')
MULTILINGUAL_MODEL = 'paraphrase-multilingual-MiniLM-L12-v2'
LEGACY_MODEL = 'msmarco-distilbert-base-v4'

MULTILINGUAL_FAISS_PATH = os.path.join(DATA_DIR, 'multilingual_faiss.index')
SEMANTIC_IDS_PATH = os.path.join(DATA_DIR, 'semantic_ids.json')

top_k = 30

_model = None
_active_model_name = MULTILINGUAL_MODEL
_model_lock = threading.Lock()
_index_lock = threading.Lock()

index = None
sentence_embeddings = None
_semantic_ids = None
_id_to_faiss_idx = {}
_using_multilingual_index = False


def _load_index_resources():
    global index, sentence_embeddings, _semantic_ids, _id_to_faiss_idx, _using_multilingual_index, _active_model_name
    with _index_lock:
        if os.path.exists(MULTILINGUAL_FAISS_PATH) and os.path.exists(SEMANTIC_IDS_PATH):
            idx = faiss.read_index(MULTILINGUAL_FAISS_PATH)
            with open(SEMANTIC_IDS_PATH, 'r', encoding='utf-8') as f:
                s_ids = json.load(f)
            index = idx
            _semantic_ids = [str(x) for x in s_ids]
            _id_to_faiss_idx = {mid: i for i, mid in enumerate(_semantic_ids)}
            sentence_embeddings = None
            _using_multilingual_index = True
            _active_model_name = MULTILINGUAL_MODEL
            print(f"loaded multilingual FAISS index ({idx.ntotal:,} films)...")
            return

        # Legacy fallback when multilingual index hasn't been built yet
        legacy_pkl = os.path.join(DATA_DIR, 'mcroembeddings.pkl')
        if os.path.exists(legacy_pkl):
            with open(legacy_pkl, "rb") as f_in:
                raw_embeddings = pickle.load(f_in)
            embeddings = np.ascontiguousarray(raw_embeddings, dtype=np.float32)
            faiss.normalize_L2(embeddings)
            cosine_index = faiss.IndexFlatIP(embeddings.shape[1])
            cosine_index.add(embeddings)
            index = cosine_index
            sentence_embeddings = embeddings
            _semantic_ids = [str(i) for i in range(embeddings.shape[0])]
            _id_to_faiss_idx = {mid: i for i, mid in enumerate(_semantic_ids)}
            _using_multilingual_index = False
            _active_model_name = LEGACY_MODEL
            print("loaded legacy embeddings.......")


_load_index_resources()


def reload_semantic_index():
    """Reload FAISS index from disk (e.g. after running build_catalog.py)."""
    global _model
    prev_model = _active_model_name
    _load_index_resources()
    if _active_model_name != prev_model:
        with _model_lock:
            _model = None


def _get_model():
    """Lazily load the active SentenceTransformer encoder in a thread-safe manner."""
    global _model
    if _model is None:
        with _model_lock:
            if _model is None:
                model_name = _active_model_name
                try:
                    _model = SentenceTransformer(model_name, local_files_only=True)
                except Exception:
                    _model = SentenceTransformer(model_name)
    return _model


def is_model_ready():
    return _model is not None


def get_active_model_name():
    return _active_model_name


def warmup_model():
    thread = threading.Thread(target=_get_model, name="bert-warmup", daemon=True)
    thread.start()
    return thread


def _encode_texts(texts):
    model = _get_model()
    vecs = model.encode(
        texts,
        batch_size=64,
        show_progress_bar=False,
        convert_to_numpy=True,
        normalize_embeddings=True,
    )
    vecs = np.ascontiguousarray(vecs, dtype=np.float32)
    faiss.normalize_L2(vecs)
    return vecs


def semantic_search_with_scores(query, limit=top_k):
    """Encode query and return [(movie_id_str, cosine_similarity), ...] sorted descending."""
    if not query or not str(query).strip() or index is None:
        return []
    query_vec = _encode_texts([str(query).strip()])
    k = min(int(limit), index.ntotal)
    if k <= 0:
        return []
    scores, indices = index.search(query_vec, k)
    results = []
    for idx, score in zip(indices[0], scores[0]):
        if idx < 0:
            continue
        movie_id = _semantic_ids[idx] if _semantic_ids and idx < len(_semantic_ids) else str(int(idx))
        results.append((movie_id, float(score)))
    return results


def find_similar_movies(movie_doc, limit=12):
    """Return [(movie_id_str, cosine_similarity), ...] visually/thematically similar to movie_doc."""
    if not movie_doc or index is None:
        return []

    target_id = str(movie_doc.get('_id') or movie_doc.get('id') or '')
    if target_id in _id_to_faiss_idx:
        vec = index.reconstruct(_id_to_faiss_idx[target_id]).reshape(1, -1)
        vec = np.ascontiguousarray(vec, dtype=np.float32)
    else:
        title = movie_doc.get('title') or movie_doc.get('original_title') or ''
        orig = movie_doc.get('original_title') or ''
        title_part = title if not orig or orig == title else f"{title} ({orig})"
        year_part = f"[{movie_doc.get('release_year') or (movie_doc.get('release_date') or '')[:4]}]"
        meta = " | ".join(p for p in (movie_doc.get('genres'), movie_doc.get('director'), movie_doc.get('cast_names')) if p)
        text = f"{title_part} {year_part} {meta}: {movie_doc.get('overview') or ''}".strip()
        if not text:
            return []
        vec = _encode_texts([text])

    k = min(int(limit) + 5, index.ntotal)
    scores, indices = index.search(vec, k)
    results = []
    for idx, score in zip(indices[0], scores[0]):
        if idx < 0:
            continue
        mid = _semantic_ids[idx] if _semantic_ids and idx < len(_semantic_ids) else str(int(idx))
        if mid == target_id:
            continue
        results.append((mid, float(score)))
        if len(results) >= limit:
            break
    return results


def rerank_docs_semantically(query, docs, max_docs=25):
    """Score a small list of candidate docs against `query` on the fly in multilingual vector space."""
    if not query or not docs:
        return {}
    subset = docs[:max_docs]
    texts = []
    ids = []
    for doc in subset:
        ids.append(str(doc.get('_id') or doc.get('id')))
        title = doc.get('title') or doc.get('original_title') or ''
        genres = doc.get('genres') or ''
        overview = doc.get('overview') or ''
        texts.append(f"{title} {genres}: {overview}".strip())

    vecs = _encode_texts([query] + texts)
    q_vec = vecs[0]
    doc_vecs = vecs[1:]
    sims = doc_vecs @ q_vec
    return {mid: float(sim) for mid, sim in zip(ids, sims)}


def search_in_FAISS_index(query, limit=top_k):
    return [doc_id for doc_id, _ in semantic_search_with_scores(query, limit=limit)]


def ConsieSimilaritySearch(query, limit=top_k):
    return search_in_FAISS_index(query, limit=limit)
