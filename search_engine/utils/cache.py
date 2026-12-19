from collections import OrderedDict
from threading import RLock


class Cache:
    """Thread-safe in-memory LRU cache for query -> document ID lists."""

    def __init__(self, max_size=128):
        self.max_size = max_size
        self._cache = OrderedDict()
        self._lock = RLock()

    def get_cached_query(self, query):
        with self._lock:
            if query not in self._cache:
                return None
            self._cache.move_to_end(query)
            return list(self._cache[query])

    def add_query_to_cache(self, query, doc_ids):
        with self._lock:
            if query in self._cache:
                self._cache.move_to_end(query)
            self._cache[query] = list(doc_ids)
            while len(self._cache) > self.max_size:
                self._cache.popitem(last=False)

    def clear(self):
        with self._lock:
            self._cache.clear()
