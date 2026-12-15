from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from filelock import FileLock
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.ai.rag import library as lib, milvus_store, router
from app.models.entities import AuditLog


@pytest.fixture
def audit_sessions(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'audit.db').as_posix()}")
    try:
        AuditLog.__table__.create(engine)
        sessions = sessionmaker(bind=engine)
        monkeypatch.setattr(lib, 'SessionLocal', sessions)
        yield sessions
    finally:
        engine.dispose()


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(lib, 'root', lambda: tmp_path)
    monkeypatch.setattr(lib.hybrid_rag, '_use_milvus', lambda: True)
    monkeypatch.setattr(milvus_store, 'publish_vectors', lambda chunks: 'fresh')
    version = dict(key='kb_test', number=1, filename='test.md', chunks=1, digest='old',
                   index='milvus', vector_collection='original')
    doc = dict(id='test', title='test', versions=[version], revision=1, roles=['*'], active=1, archived=False)
    lib.atomic_write(tmp_path / 'catalog.json', {'test': doc})
    lib.atomic_write(tmp_path / 'kb_test.json', {'pieces': [dict(heading='title', content='example')]})
    return SimpleNamespace(user_id='u-admin', role='admin', display_name='admin', explicit_identity=True)


def generation():
    return lib.current(lib.catalog()['test'])['vector_collection']


def test_chunk_metadata(store):
    part = dict(heading='section', content='example', parent_context='ancestry')
    for index, expected in [('local', ''), ('milvus', None)]:
        chunk, = lib.to_chunks({'title': 'test'}, dict(number=1, key='key', index=index), [part])
        assert chunk.vector_collection == expected
        assert chunk.parent_context == 'ancestry' and 'ancestry' in chunk.tokens


def test_gc_recovers_committed_reindex(store, audit_sessions, monkeypatch):
    from app.ai.rag import generation_gc as gc

    name = milvus_store.managed_collection_name('kb_test', fingerprint='a' * 16)

    def publish(chunks):
        gc.register_generation(name)
        return name

    replace = lib._replace

    def interrupt(source, target):
        if target.name == 'catalog.json':
            raise OSError('publication interrupted')
        replace(source, target)

    monkeypatch.setattr(milvus_store, 'publish_vectors', publish)
    monkeypatch.setattr(milvus_store, 'connect', Mock(side_effect=AssertionError('unexpected connection')))
    with audit_sessions() as db, monkeypatch.context() as patch:
        patch.setattr(lib, '_replace', interrupt)
        with pytest.raises(OSError, match='publication interrupted'):
            router.change('test', router.Change(action='reindex', revision=1), db, store)

    assert list(lib.root().glob('*.pending'))
    assert gc.gc_managed_generations()['protected'] == [name]
    assert generation() == name
    assert not list(lib.root().glob('*.pending'))


def test_recovery_under_publish_lock(store, monkeypatch):
    with FileLock(str(lib.root() / 'publish.lock')):
        docs = lib.catalog()
        docs['test']['archived'] = True
        for committed in (False, True):
            lib.atomic_write(lib.root() / 'catalog.aud-123.pending', docs)
            monkeypatch.setattr(lib, '_committed', lambda marker: committed and marker == 'aud-123')
            assert lib.catalog_under_lock()['test']['archived'] is committed
            assert lib.catalog()['test']['archived'] is committed
            assert not list(lib.root().glob('*.pending'))


def test_recheck_archive(store, monkeypatch):
    def search(query, top_k, extra):
        docs = lib.catalog()
        docs['test']['archived'] = True
        lib.atomic_write(lib.root() / 'catalog.json', docs)
        return {'found': True, 'hits': [{'chunk_id': extra[0].chunk_id}]}

    monkeypatch.setattr(lib.hybrid_rag, 'search', search)
    assert lib.search_library('example', store) == {'found': False, 'hits': []}


@pytest.mark.parametrize('committed', [False, True])
def test_uncertain_commit(store, monkeypatch, committed):
    db = Mock()
    db.commit.side_effect = OSError('lost ack')
    lookup = Mock(return_value=committed)
    monkeypatch.setattr(lib, '_committed', lookup)
    change = router.Change(action='reindex', revision=1)
    if committed:
        router.change('test', change, db, store)
    else:
        with pytest.raises(OSError, match='lost ack'):
            router.change('test', change, db, store)
    lookup.assert_called_once_with(db.add.call_args.args[0].id)
    assert generation() == ('fresh' if committed else 'original')


def test_unavailable_audit_retains_pending(store, monkeypatch):
    db = Mock()
    db.commit.side_effect = OSError('lost ack')
    monkeypatch.setattr(lib, '_committed', Mock(side_effect=[OSError('offline'), True]))
    with pytest.raises(OSError, match='offline'):
        router.change('test', router.Change(action='reindex', revision=1), db, store)
    assert list(lib.root().glob('*.pending'))
    assert 'fresh' not in (lib.root() / 'catalog.json').read_text('utf8')
    assert generation() == 'fresh'


def test_upload_sections(store):
    pieces = lib.split_text('Manual', '# Shipping\n\nCheck packing slip.')
    assert pieces and all('parent_context' in piece for piece in pieces)


@pytest.mark.parametrize('outcome', ['success', 'rollback', 'lost_ack'])
def test_db_reindex(store, audit_sessions, monkeypatch, outcome):
    with audit_sessions() as db:
        commit = db.commit

        def finish():
            assert 'fresh' not in (lib.root() / 'catalog.json').read_text('utf8')
            assert list(lib.root().glob('*.pending'))
            if outcome != 'rollback':
                commit()
            if outcome != 'success':
                raise OSError('commit')

        monkeypatch.setattr(db, 'commit', finish)
        change = router.Change(action='reindex', revision=1)
        if outcome == 'rollback':
            with pytest.raises(OSError, match='commit'):
                router.change('test', change, db, store)
        else:
            router.change('test', change, db, store)
        assert generation() == ('original' if outcome == 'rollback' else 'fresh')
        assert not list(lib.root().glob('*.pending'))


@pytest.mark.parametrize('target', ['version', 'catalog'])
def test_db_write_failure(store, audit_sessions, monkeypatch, target):
    write = lib.atomic_write

    def fail(path, data):
        if path.name.startswith('catalog') == (target == 'catalog'):
            raise OSError('disk')
        write(path, data)

    monkeypatch.setattr(lib, 'atomic_write', fail)
    with audit_sessions() as db:
        query = select(AuditLog.id).where(AuditLog.resource_id == 'test')
        before = set(db.scalars(query))
        with pytest.raises(OSError, match='disk'):
            with router.editing(db, store, 'version', 'test', 1) as (_, doc):
                lib.new_version(doc, 'next.md', 'new version', store)
        assert not db.in_transaction()
        assert set(db.scalars(query)) == before
        assert generation() == 'original'
