import datetime
from threading import Lock
from typing import Optional
from weakref import WeakSet

from dylathleen.api.abstract.cache import MemoryCache, MemoryCacheFactory


class DefaultMemoryCache(MemoryCache):
    """
    A synchronized cache implementation
    """

    def __init__(self, expiration_time: int):
        super(DefaultMemoryCache, self).__init__()
        self.expiration_time = expiration_time
        self._cache = {}
        self.lock = Lock()

    def is_enabled(self):
        return self.expiration_time < 0 or self.expiration_time > 0

    def add(self, key: str, val: object):
        if key and self.is_enabled():
            self.lock.acquire()
            self._add(key, val)
            self.lock.release()

    def _add(self, key: str, val: object):
        if key:
            self._cache[key] = {'val': val, 'expires_at': datetime.datetime.utcnow() + datetime.timedelta(seconds=self.expiration_time) if self.expiration_time > 0 else None}

    def add_non_existing(self, key: str, val: object):
        if key and self. is_enabled():
            self.lock.acquire()
            cur_val = self.get(key, lock=False)

            if cur_val is None:
                self._add(key, val)

            self.lock.release()

    def get(self, key: str, lock: bool = True):
        if lock:
            with self.lock:
                return self.get(key, lock=False)
        if key and self.is_enabled():
            val = self._cache.get(key)

            if val:
                expiration = val.get('expires_at')

                if expiration and expiration <= datetime.datetime.utcnow():
                    del self._cache[key]

                    return None

                return val['val']

    def delete(self, key):
        with self.lock:
            self._cache.pop(key, None)

    def keys(self):
        with self.lock:
            return set(self._cache) if self.is_enabled() else set()

    def set_expiration(self, seconds):
        with self.lock:
            if self.expiration_time != seconds:
                self.expiration_time = seconds
                self._cache.clear()

    def clean_expired(self):
        if self.is_enabled():
            for key in self.keys():
                self.get(key)


class DefaultMemoryCacheFactory(MemoryCacheFactory):

    def __init__(self, expiration_time: int):
        """
        :param expiration_time: default expiration time for all instantiated caches
        """
        super(DefaultMemoryCacheFactory, self).__init__()
        self.expiration_time = expiration_time
        self._default_caches = WeakSet()

    def new(self, expiration: Optional[int] = None) -> MemoryCache:
        cache = DefaultMemoryCache(expiration if expiration is not None else self.expiration_time)
        if expiration is None:
            self._default_caches.add(cache)
        return cache

    def set_expiration(self, seconds):
        self.expiration_time = seconds
        for cache in self._default_caches:
            cache.set_expiration(seconds)
