import json
from unittest.mock import Mock

import pytest
from filelock import FileLock, Timeout

from app.ai.rag import generation_gc as gc, library, milvus_store as store


def generation(i):
    return store.managed_collection_name("kb_abcd_v1_123456789abc", f"{i:012x}")


@pytest.fixture
def env(tmp_path, monkeypatch):
    clock = [1000000]
    client = Mock()
    monkeypatch.setattr(gc, "time", lambda: clock[0])
    monkeypatch.setattr(library, "root", lambda: tmp_path)
    monkeypatch.setattr(store, "connect", Mock(return_value=client))
    path = tmp_path / "catalog.json"
    path.write_text("{}")

    def recover():
        with pytest.raises(Timeout):
            with FileLock(str(tmp_path / "publish.lock"), timeout=0):
                pytest.fail("catalog read outside publish lock")
        return json.loads(path.read_text())

    monkeypatch.setattr(library, "catalog_under_lock", recover, raising=False)
    return path, clock, client


def references(*names):
    versions = [{"key": f"v{i}", "number": i, "vector_collection": name}
                for i, name in enumerate(names, 1)]
    return {"abc": {"archived": True, "active": 1, "versions": versions}}


def test_dry_run_and_bounded_cleanup(env):
    path, clock, client = env
    for i in range(4):
        gc.register_generation(generation(i))
    path.write_text(json.dumps(references(generation(0), generation(1), None, "")))
    client.list_collections.return_value = [generation(i) for i in range(5)]
    gc.gc_managed_generations()
    store.connect.assert_not_called()
    clock[0] += 90000
    assert not gc.gc_managed_generations(dry_run=False)["dropped"]
    clock[0] += 86400
    assert gc.gc_managed_generations()["eligible"] == [generation(2), generation(3)]
    client.drop_collection.assert_not_called()
    for i in (2, 3):
        result = gc.gc_managed_generations(dry_run=False, max_drops=1)
        assert result["dropped"] == [generation(i)]
    assert client.drop_collection.call_count == 2
    assert client.close.call_count == 2


@pytest.mark.parametrize("bad", [None, "[", "[]", "{\"abc\":{}}", json.dumps(references(42))])
def test_invalid_catalog_blocks_drop(env, bad):
    path, clock, client = env
    gc.register_generation(generation(1))
    gc.gc_managed_generations(dry_run=False)
    clock[0] += 90000
    if bad is None:
        path.unlink()
    else:
        path.write_text(bad)
    with pytest.raises((ValueError, OSError)):
        gc.gc_managed_generations(dry_run=False)
    client.drop_collection.assert_not_called()


def test_recheck_resets_grace(env):
    path, clock, client = env
    name = generation(7)
    gc.register_generation(name)
    gc.gc_managed_generations(dry_run=False)
    clock[0] += 90000

    def switched(database):
        path.write_text(json.dumps(references(name)))
        return client

    store.connect.side_effect = switched
    assert gc.gc_managed_generations(dry_run=False)["protected"] == [name]
    store.connect.side_effect = None
    path.write_text("{}")
    gc.gc_managed_generations(dry_run=False)
    client.drop_collection.assert_not_called()


def test_cli_and_retry_after_failure(env, capsys):
    path, clock, client = env
    name = generation(8)
    gc.register_generation(name)
    gc.main([])
    assert json.loads(capsys.readouterr().out)["dry_run"] is True
    gc.main(["--apply"])
    clock[0] += 90000
    client.drop_collection.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        gc.gc_managed_generations(dry_run=False)
    client.close.assert_called_once()
    client.drop_collection.side_effect = None
    assert gc.gc_managed_generations(dry_run=False)["dropped"] == [name]
    client.drop_collection.assert_called_with(collection_name=name, timeout=10)


def test_reject_non_generations_and_unsafe_options(env):
    for name in (store.MANAGED_COLLECTION, "erp_knowledge_manual", "unknown"):
        with pytest.raises(ValueError):
            gc.register_generation(name)
    for options in ({"grace_seconds": 0}, {"max_drops": 0}, {"dry_run": None}):
        with pytest.raises(ValueError):
            gc.gc_managed_generations(**options)
