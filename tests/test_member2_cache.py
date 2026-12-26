"""Tests for SQLite snapshot cache isolation, expiration, and metadata KV."""

import time

from axiom.storage.cache import SnapshotCache


def test_cache_isolates_by_auth_scope_and_run_id():
    cache = SnapshotCache(":memory:", ttl_seconds=60)
    try:
        cache.put(
            url="https://site.example/doc",
            final_url="https://site.example/doc",
            auth_scope="auth_user1",
            run_id="run1",
            render_mode="http",
            status_code=200,
            raw_html="<p>Secret for user1</p>",
            published_date=None,
            document_json={"title": "Doc", "slices": []},
            warnings=[],
        )
        assert cache.get("https://site.example/doc", auth_scope="anon", run_id="run1") is None
        assert cache.get("https://site.example/doc", auth_scope="auth_user2", run_id="run1") is None
        assert cache.get("https://site.example/doc", auth_scope="auth_user1", run_id="run2") is None
        hit = cache.get("https://site.example/doc", auth_scope="auth_user1", run_id="run1")
        assert hit is not None
        assert "Secret for user1" in hit.raw_html
    finally:
        cache.close()


def test_cache_ttl_and_invalidation():
    cache = SnapshotCache(":memory:", ttl_seconds=5)
    try:
        cache.put(
            url="https://site.example/page",
            final_url="https://site.example/page",
            auth_scope="anon",
            run_id="r",
            render_mode="http",
            status_code=200,
            raw_html="<p>Old</p>",
            published_date=None,
            document_json={"title": "Old", "slices": []},
            warnings=[],
            fetched_at=time.time() - 10,
        )
        assert cache.get("https://site.example/page", auth_scope="anon", run_id="r") is None

        cache.put(
            url="https://site.example/page",
            final_url="https://site.example/page",
            auth_scope="anon",
            run_id="r",
            render_mode="http",
            status_code=200,
            raw_html="<p>Fresh</p>",
            published_date=None,
            document_json={"title": "Fresh", "slices": []},
            warnings=[],
        )
        assert cache.get("https://site.example/page", auth_scope="anon", run_id="r") is not None
        assert cache.invalidate("https://site.example/page", auth_scope="anon", run_id="r") == 1
        assert cache.get("https://site.example/page", auth_scope="anon", run_id="r") is None
    finally:
        cache.close()


def test_meta_cache_roundtrip():
    cache = SnapshotCache(":memory:")
    try:
        cache.put_meta("embeddings", "doc1", [0.1, 0.2, 0.3], auth_scope="anon", run_id="r1")
        assert cache.get_meta("embeddings", "doc1", auth_scope="anon", run_id="r1") == [0.1, 0.2, 0.3]
        assert cache.get_meta("embeddings", "doc1", auth_scope="auth_a", run_id="r1") is None
    finally:
        cache.close()
