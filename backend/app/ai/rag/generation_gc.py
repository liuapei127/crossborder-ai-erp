"""Run python -m app.ai.rag.generation_gc to preview; --apply starts/advances GC."""

import argparse
from contextlib import closing
import json
import logging
import re
from time import time

from filelock import FileLock

from . import library, milvus_store as store

log = logging.getLogger(__name__)
GRACE = 86400
LIMIT = 10
GENERATION = re.compile(
    re.escape(store.MANAGED_COLLECTION) + r"_[0-9a-f]{16}_[a-zA-Z0-9_]+_[0-9a-f]{12}"
)


def _registry():
    path = library.root() / "generation-ownership.json"
    if not path.exists():
        return path, {}
    owned = json.loads(path.read_text("utf-8"))
    if not isinstance(owned, dict):
        raise ValueError("invalid generation registry")
    for name, since in owned.items():
        if not GENERATION.fullmatch(name) or (
            since is not None and (type(since) is not int or since <= 0)
        ):
            raise ValueError("invalid generation ownership record")
    return path, owned


def register_generation(name: str) -> None:
    """Publisher calls this under publish.lock only after successful creation."""
    if not GENERATION.fullmatch(name):
        raise ValueError("not a managed generation")
    library.root().mkdir(parents=True, exist_ok=True)
    path, owned = _registry()
    owned[name] = None
    library.atomic_write(path, owned)
    log.info("Registered generation %s", name)


def _references() -> set[str]:
    # Recovery can complete a pending publication. Never accept the missing-file
    # fallback from catalog() as evidence that the library is empty.
    docs = library.catalog_under_lock()
    path = library.root() / "catalog.json"
    if not isinstance(docs, dict) or docs != json.loads(path.read_text("utf-8")):
        raise ValueError("invalid or inconsistent catalog")
    refs = set()
    for doc in docs.values():
        versions = doc.get("versions") if isinstance(doc, dict) else None
        if not isinstance(versions, list) or not versions:
            raise ValueError("invalid catalog versions")
        for i, version in enumerate(versions, 1):
            if not isinstance(version, dict) or version.get("number") != i or not version.get("key"):
                raise ValueError("invalid catalog version")
            name = version.get("vector_collection")
            if name is None or name == "":
                continue
            if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", name):
                raise ValueError("invalid vector collection")
            refs.add(name)
    return refs


def gc_managed_generations(*, dry_run: bool = True, grace_seconds: int = GRACE,
                           max_drops: int = LIMIT) -> dict:
    """Only explicit runs persist observations. Never infer ownership from a prefix."""
    if type(dry_run) is not bool or type(grace_seconds) is not int or grace_seconds < 1:
        raise ValueError("expected boolean dry_run and positive grace_seconds")
    if type(max_drops) is not int or not 1 <= max_drops <= 100:
        raise ValueError("max_drops must be between 1 and 100")
    report = dict(dry_run=dry_run, protected=[], waiting=[], eligible=[], dropped=[])
    try:
        with FileLock(str(library.root() / "publish.lock"), timeout=1):
            refs = _references()
            path, owned = _registry()
            now = int(time())
            for name, since in sorted(owned.items()):
                if name in refs:
                    owned[name] = None
                    report["protected"].append(name)
                elif since is not None and now - since >= grace_seconds:
                    report["eligible"].append(name)
                else:
                    if since is None or since > now:
                        owned[name] = now
                    report["waiting"].append(name)

            if not dry_run and owned:
                library.atomic_write(path, owned)
                candidates = report["eligible"][:max_drops]
                if candidates:
                    with closing(store.connect(store.settings.rag_database)) as client:
                        for name in candidates:
                            if name in _references():
                                owned[name] = None
                                report["protected"].append(name)
                                report["eligible"].remove(name)
                            else:
                                client.drop_collection(collection_name=name, timeout=10)
                                report["dropped"].append(name)
                                del owned[name]
                            library.atomic_write(path, owned)
    except Exception:
        log.exception("Generation GC stopped: %s", report)
        raise
    log.info("Generation GC: %s", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="record observations and drop eligible generations")
    parser.add_argument("--grace-seconds", type=int, default=GRACE)
    parser.add_argument("--max-drops", type=int, default=LIMIT)
    args = parser.parse_args(argv)
    print(json.dumps(gc_managed_generations(dry_run=not args.apply, grace_seconds=args.grace_seconds,
                                            max_drops=args.max_drops)))


if __name__ == "__main__":
    main()
