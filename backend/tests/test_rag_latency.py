from threading import Barrier
from types import SimpleNamespace

import pytest

from app.ai.rag import milvus_store as store
from app.ai.rag.query_rewrite import expand_query
from app.ai.rag.timing import measure


@pytest.mark.parametrize('question,term', [
    ('供应商多送了三箱，仓库怎么入库？', '超收'),
    ('采购单写了 80 件，司机卸下 86 件，多出来的能一起上架吗？', '超收'),
    ('广告日限额想从 40 美元提到 55，送审的草稿要写哪些依据？', '预算变更'),
    ('投放日预算报批时需要填写什么材料？', '预算变更'),
    ('广告日限额的审批上限是多少，送审要填什么？', None),
    ('供应商多收了货款怎么办？', None),
    ('不是问采购超收，是问报价', None),
])
def test_business_hints(question, term):
    expanded = expand_query(question)
    assert expanded.startswith(question)
    assert term in expanded[len(question):] if term else expanded == question


def test_manual_and_managed_search_overlap(monkeypatch):
    gate = Barrier(2, timeout=3)
    name = store.managed_collection_name('a')

    def search(collection, **kwargs):
        gate.wait()
        return [[{'chunk_id': 'a#1' if collection == name else 'm', 'distance': .8}]]

    client = SimpleNamespace(search=search, query=lambda *a, **kw: [{'chunk_id': 'm'}])
    monkeypatch.setattr(store, 'connect', lambda *_: client)
    monkeypatch.setattr(store, 'encoder_for_process', lambda *_: SimpleNamespace(query=lambda _: [1.0]))
    monkeypatch.setattr(store, '_query_cache', store._QueryCache(capacity=4, ttl=60))
    index = store.MilvusIndex([SimpleNamespace(chunk_id='m', heading='h', content='c')])
    with measure() as times:
        scores = index.search('test', 1, [SimpleNamespace(chunk_id='a#1', vector_collection=name)])
    assert scores == {0: .8, 1: .8} and not scores.fallback_rows
    assert {'manual_search', 'managed_search'} <= times.keys()
