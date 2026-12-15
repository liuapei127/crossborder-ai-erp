from io import BytesIO
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.ai.rag import hybrid_rag, milvus_store
from app.core.config import settings
from app.core.database import SessionLocal
from app.main import app
from app.models.entities import AuditLog, AIAnalysis

DOCS = "/api/ai/knowledge/documents"
SEARCH = "/api/ai/knowledge/search"
ADMIN = {"X-Demo-User": "u-admin"}
BUYER = {"X-Demo-User": "u-buyer"}
FINANCE = {"X-Demo-User": "u-finance"}


def test_milvus_writers_do_not_close_reader_connections(monkeypatch):
    monkeypatch.setitem(sys.modules, "pymilvus", SimpleNamespace(MilvusClient=lambda **kwargs: kwargs))
    reader = milvus_store.connect(settings.rag_database)
    writer = milvus_store.connect(settings.rag_database)
    assert writer["db_name"] == reader["db_name"] == "crossborder_erp_test"
    assert writer["alias"] != reader["alias"]


@pytest.fixture
def client(fresh_demo_db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "knowledge_dir", tmp_path)
    monkeypatch.setattr(settings, "dashscope_api_key", "")
    with TestClient(app) as c:
        yield c


def upload(client, name="核查.md", text="海星核验流程使用星图编号 HT8473，须由业务负责人复核。", **kw):
    fields = {"title": "海星核验", "roles": ["buyer"], **kw}
    return client.post(DOCS, headers=ADMIN, data=fields, files={"file": (name, text)})


def test_lifecycle_preserves_late_policy_condition(client):
    filler = "流程说明与记录要求。" * 18
    condition = "单笔退款超过500元，未经财务主管审批不得直接退款。"
    doc = upload(client, "refund-policy.md", "# 退款审批流程\n普通退款先核对订单和凭证。\n" + filler + condition).json()

    search = client.get(SEARCH, params={"q": "退款流程有哪些审批要求？"}, headers=BUYER).json()
    hit = next(item for item in search["hits"] if item["chunk_id"].startswith(f"kb_{doc['id']}"))
    assert condition in hit["snippet"]

    response = client.post("/api/ai/chat", headers=BUYER, json={"question": "退款流程有哪些审批要求？"}).json()
    assert response["model_used"] == "local-document-extract"
    assert condition in response["summary"]
    evidence = next(item for item in response["evidence"] if item["source_id"] == hit["chunk_id"])
    assert condition in evidence["value"]


def test_lifecycle(client):
    assert client.get(DOCS).status_code == 401
    assert client.get(DOCS, headers={"X-Demo-User": ""}).status_code == 401
    assert client.post(DOCS, headers=BUYER).status_code == 403
    doc = upload(client).json()
    url = DOCS + "/" + doc["id"]
    assert doc["active"] == 1 and doc["chunks"] == 1
    assert upload(client).status_code == 409
    assert client.get(url, headers=FINANCE).status_code == 404
    assert doc["id"] not in client.get(DOCS, headers=FINANCE).text
    assert client.get(url, headers=BUYER).json()["versions"] == []
    assert client.patch(url, headers=BUYER, json={"action": "archive", "revision": 1}).status_code == 403

    def find(headers, q="HT8473"):
        return client.get(SEARCH, params={"q": q}, headers=headers).text

    assert "星图编号" in find(BUYER)
    assert "星图编号" not in find(FINANCE) + find({})
    response = client.post("/api/ai/chat", headers=BUYER,
                           json={"question": "海星核验流程是什么？", "session_id": "kb-chat"}).json()
    assert "星图编号" in response["summary"]
    assert response["model_used"] == "local-document-extract"
    assert "星图编号" not in client.get("/api/ai/traces", headers=BUYER).text
    history = client.get("/api/ai/chat/sessions/kb-chat", headers=BUYER)
    assert history.status_code == 200
    assert "星图编号" not in history.text
    assert "知识库检索记录" in history.text
    with SessionLocal() as db:
        record = db.scalar(select(AIAnalysis).where(AIAnalysis.trace_id == response["trace_id"]))
        assert "星图编号" not in record.response_json

    assert upload(client, doc_id=doc["id"], revision=1).status_code == 409
    second = upload(client, "v2.txt", "海星核验流程改用北斗编号 BD5481。", doc_id=doc["id"], revision=1).json()
    assert second["active"] == 2
    assert "北斗编号" in find(BUYER, "BD5481")
    assert "星图编号" not in find(BUYER)
    assert client.get(url + "?version=1", headers=BUYER).status_code == 403
    assert "星图编号" in client.get(url + "?version=1", headers=ADMIN).text

    def change(action, revision, **kwargs):
        return client.patch(url, headers=ADMIN, json=dict(action=action, revision=revision, **kwargs))

    assert change("access", 1, roles=["finance"]).status_code == 409
    assert change("access", 2, roles=["unknown"]).status_code == 422
    assert change("access", 2, roles=["finance"]).status_code == 200
    assert change("activate", 3, version=1).status_code == 200
    assert "星图编号" in find(FINANCE)
    assert "星图编号" not in find(BUYER)
    assert change("archive", 4).status_code == 200
    assert "星图编号" not in find(FINANCE) + find(ADMIN)
    assert client.get(url, headers=FINANCE).status_code == 404
    assert change("restore", 5).status_code == 200
    assert "星图编号" in find(FINANCE)
    with SessionLocal() as db:
        assert len(db.scalars(select(AuditLog).where(AuditLog.resource_id == doc["id"])).all()) == 6


def test_validation_and_safe_publish(client, monkeypatch):
    for name, value in [("a.exe", "text"), ("a.txt", b"\xff"), ("a.md", " "), ("bad.docx", "xx"),
                        ("a.pdf", "invalid"), ("../bad.txt", "xx"), ("long.txt", "资料" * 25001)]:
        assert upload(client, name, value).status_code == 422
    monkeypatch.setattr(hybrid_rag, "_use_milvus", lambda: True)
    def offline(chunks):
        raise TimeoutError()
    monkeypatch.setattr(milvus_store, "publish_vectors", offline)
    assert upload(client).status_code == 503
    assert "海星核验" not in client.get(DOCS, headers=ADMIN).text


def test_docx_and_long_text(client):
    from docx import Document

    doc = Document()
    doc.add_heading("海星核验")
    doc.add_paragraph("如何核验" * 300)
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "表格测试"
    data = BytesIO()
    doc.save(data)
    result = upload(client, "manual.docx", data.getvalue(), roles=["*"]).json()
    assert result["chunks"] >= 3
    assert "表格测试" in client.get(DOCS + "/" + result["id"], headers=FINANCE).text


def test_text_pdf_and_public_manual(client):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    pdf = PdfWriter()
    page = pdf.add_blank_page(300, 300)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})
    })
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 10 Tf 12 210 Td (Return ID FR3820) Tj ET")
    page[NameObject("/Contents")] = content
    buf = BytesIO()
    pdf.write(buf)
    row = upload(client, "return.pdf", buf.getvalue()).json()
    assert client.get(DOCS + "/" + row["id"], headers=BUYER).json()["text"] == "Return ID FR3820"
    manual = next(d for d in client.get(DOCS, headers=ADMIN).json()["items"] if d["builtin"])
    res = client.patch(DOCS + "/" + manual["id"], headers=ADMIN, json={"action":"archive","revision":1})
    assert res.status_code == 404


def test_health_rag_chunks_matches_active_documents(client):
    def active_chunk_total():
        items = client.get(DOCS, headers=ADMIN).json()["items"]
        return sum(item["chunks"] for item in items if not item["archived"])

    base_chunks = active_chunk_total()
    assert base_chunks > 0
    assert client.get("/api/health").json()["rag_chunks"] == base_chunks

    doc = upload(client).json()
    url = DOCS + "/" + doc["id"]
    assert client.get("/api/health").json()["rag_chunks"] == base_chunks + doc["chunks"] == active_chunk_total()

    assert client.patch(url, headers=ADMIN, json={"action": "archive", "revision": 1}).status_code == 200
    assert client.get("/api/health").json()["rag_chunks"] == base_chunks == active_chunk_total()

    assert client.patch(url, headers=ADMIN, json={"action": "restore", "revision": 2}).status_code == 200
    assert client.get("/api/health").json()["rag_chunks"] == base_chunks + doc["chunks"] == active_chunk_total()
