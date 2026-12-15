from pipewright.util.cache import LRUCache


def test_lru_evicts_least_recently_used():
    cache = LRUCache(maxsize=2)
    cache.set("a", 1)
    cache.set("b", 2)
    assert cache.get("a") == 1
    cache.set("c", 3)
    assert cache.get("b", "gone") == "gone"
    assert cache.get("c") == 3
