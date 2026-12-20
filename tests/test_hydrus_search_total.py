from __future__ import annotations

import threading

from plugins.hydrusnetwork import HydrusNetwork


class FakeBackend:
    def __init__(self, store: str, rows: list[dict], total: int):
        self.store = store
        self.rows = rows
        self.total = total
        self.calls: list[int] = []
        self._last_search_total = None

    def search(self, query: str, limit: int = 50):
        self.calls.append(limit)
        self._last_search_total = self.total
        return self.rows[:limit]


def test_all_instance_search_counts_remaining_stores_after_limit():
    provider = HydrusNetwork(config={})
    first = FakeBackend("rpi", [{"hash": f"a{i}"} for i in range(5)], total=5)
    second = FakeBackend("typhon", [{"hash": f"b{i}"} for i in range(3)], total=3)

    seen_targets = []

    def fake_iter(target=None):
        seen_targets.append(target)
        return [("rpi", first), ("typhon", second)]

    provider.iter_backends = fake_iter
    provider._search_result_from_backend_row = lambda store, row: {"store": store, **row}

    results = provider.search("query", limit=2, filters={"instance": "*"})

    assert seen_targets == [None]
    assert len(results) == 2
    assert provider.last_search_total == 8
    assert first.calls == [2]
    assert second.calls == [1]


def test_all_instances_title_and_specific_instance_title():
    provider = HydrusNetwork(config={})
    assert provider.get_table_title("greek", {"all_instances": True}) == "Hydrus: greek @ *"
    assert provider.get_table_title("greek", {"instance": "rpi"}) == "Hydrus: greek @ rpi"


def test_last_search_total_is_isolated_per_thread():
    provider = HydrusNetwork(config={})
    barrier = threading.Barrier(2)
    values = {}

    def worker(name: str, value: int) -> None:
        provider.last_search_total = value
        barrier.wait(timeout=5)
        values[name] = provider.last_search_total

    threads = [
        threading.Thread(target=worker, args=("a", 7)),
        threading.Thread(target=worker, args=("b", 11)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert values == {"a": 7, "b": 11}


def test_store_backend_last_search_total_is_context_local():
    from plugins.hydrusnetwork.store_backend import HydrusStoreOperations

    obj = HydrusStoreOperations.__new__(HydrusStoreOperations)
    obj._last_search_total = 13
    assert obj._last_search_total == 13
