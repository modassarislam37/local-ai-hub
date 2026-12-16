"""Knowledge base: folder indexing, uploads, hybrid search, chat citations, privacy and training material."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import time
import zipfile
from pathlib import Path

from hub.database.engine import session_scope
from hub.knowledge import extract as ex
from hub.knowledge import service as kb
from hub.providers import test_provider


def _kb(client, name="Docs", **kw):
    r = client.post("/api/knowledge", json={"name": name, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def _wait_scan(client, kb_id, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        k = client.get(f"/api/knowledge/{kb_id}").json()
        if k["sources"] and all(s["status"] in ("ready", "error") for s in k["sources"]):
            return k
        time.sleep(0.05)
    raise AssertionError("scan did not finish")


def _docx(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        paras = "".join(f"<w:p><w:r><w:t>{line}</w:t></w:r></w:p>" for line in text.split("\n"))
        z.writestr("word/document.xml", f'<w:document xmlns:w="x"><w:body>{paras}</w:body></w:document>')
    return buf.getvalue()


def _folder(tmp: Path) -> Path:
    root = tmp / "handbook"
    (root / "policies").mkdir(parents=True)
    (root / "policies" / "refunds.md").write_text(
        "# Refund policy\n\nCustomers can return damaged items within 30 days for a full refund.\n\n"
        "## Exceptions\n\nGift cards and opened software are never refundable.\n")
    (root / "shipping.txt").write_text("Orders ship from the Rotterdam warehouse within two business days.\n")
    (root / "contract.docx").write_bytes(_docx("Service contract\nThe annual fee is 1200 euros, paid in January."))
    (root / ".env").write_text("API_KEY=sk-should-never-be-indexed\n")
    (root / "node_modules" / "pkg").mkdir(parents=True)
    (root / "node_modules" / "pkg" / "readme.md").write_text("vendored junk about refunds\n")
    (root / "image.png").write_bytes(b"\x89PNG\r\n")
    return root


def test_chunking_keeps_headings_and_overlaps():
    text = "# Title\n\n" + "\n\n".join(f"Paragraph {i} " + "word " * 60 for i in range(12)) + "\n\n## Next\n\nShort."
    chunks = ex.chunk(text, size=600, overlap=100)
    assert len(chunks) > 3 and all(len(c.text) <= 700 for c in chunks)
    assert chunks[0].heading == "Title" and chunks[-1].heading == "Next" and chunks[-1].text == "Short."
    assert ex.is_secret(".env") and ex.is_secret("id_rsa") and ex.is_secret("my-secrets.txt")
    assert not ex.is_secret("tokenizer.py") and not ex.is_secret("notes.md")


def test_folder_is_indexed_searched_and_kept_in_sync(client, env):
    root = _folder(env["tmp"])
    k = _kb(client)
    r = client.post(f"/api/knowledge/{k['id']}/sources/folder", json={"path": str(root)})
    assert r.status_code == 202, r.text
    k = _wait_scan(client, k["id"])
    docs = client.get(f"/api/knowledge/{k['id']}/documents").json()
    names = sorted(Path(d["path"]).name for d in docs)
    assert names == ["contract.docx", "refunds.md", "shipping.txt"]  # no .env, node_modules or images
    assert k["documents"] == 3 and k["chunks"] >= 4

    hits = client.get("/api/knowledge/search", params={"q": "can I get a refund for a damaged item?"}).json()
    assert hits and hits[0]["title"] == "Refund policy" and "30 days" in hits[0]["text"]
    assert client.get("/api/knowledge/search", params={"q": "annual fee contract"}).json()[0]["path"].endswith(".docx")
    assert client.get("/api/knowledge/search", params={"q": "should-never-be-indexed"}).json() == []

    # edit one file, delete another, add a new one, then rescan
    f = root / "shipping.txt"
    f.write_text("Orders now ship from the Lisbon warehouse.\n")
    os.utime(f, (time.time() + 5, time.time() + 5))
    (root / "contract.docx").unlink()
    (root / "faq.md").write_text("# FAQ\n\nSupport is open on weekdays from 9 to 17.\n")
    with session_scope() as db:
        sid = db.scalar(__import__("sqlalchemy").select(kb.KnowledgeSource.id))
    out = kb.scan_source(sid)
    assert (out["added"], out["updated"], out["removed"], out["unchanged"]) == (1, 1, 1, 1), out
    assert not any("Rotterdam" in h["text"] for h in client.get("/api/knowledge/search",
                                                                 params={"q": "Rotterdam warehouse"}).json())
    assert "Lisbon" in client.get("/api/knowledge/search", params={"q": "warehouse ship"}).json()[0]["text"]


def test_folder_rules(client, env):
    k = _kb(client)
    for bad in ("relative/path", "/System", "/usr/lib", str(Path.home()), str(env["tmp"] / "missing")):
        r = client.post(f"/api/knowledge/{k['id']}/sources/folder", json={"path": bad})
        assert r.status_code == 422, (bad, r.text)
    root = _folder(env["tmp"])
    assert client.post(f"/api/knowledge/{k['id']}/sources/folder", json={"path": str(root)}).status_code == 202
    assert client.post(f"/api/knowledge/{k['id']}/sources/folder", json={"path": str(root)}).status_code == 409
    _wait_scan(client, k["id"])  # don't leave a scan running into the next test


def test_upload_and_text_sources(client):
    k = _kb(client)
    b64 = base64.b64encode(_docx("Warranty\nThe warranty lasts 24 months.")).decode()
    r = client.post(f"/api/knowledge/{k['id']}/sources/upload", json={"filename": "warranty.docx", "content_base64": b64})
    assert r.status_code == 201 and r.json()["chunks"] == 1
    r = client.post(f"/api/knowledge/{k['id']}/sources/text", json={"title": "Team", "content": "Mira leads design."})
    assert r.status_code == 201
    bad = client.post(f"/api/knowledge/{k['id']}/sources/upload",
                      json={"filename": "tool.exe", "content_base64": base64.b64encode(b"MZ").decode()})
    assert bad.status_code == 422
    secret = client.post(f"/api/knowledge/{k['id']}/sources/upload",
                         json={"filename": ".env", "content_base64": base64.b64encode(b"A=1").decode()})
    assert secret.status_code == 422
    assert client.get("/api/knowledge/search", params={"q": "who leads design"}).json()[0]["title"] == "Team"
    assert "24 months" in client.get("/api/knowledge/search", params={"q": "warranty months"}).json()[0]["text"]


def test_chat_gets_cited_passages_only_when_relevant(client, env):
    k = _kb(client)
    client.post(f"/api/knowledge/{k['id']}/sources/text",
                json={"title": "Refund policy", "content": "Damaged items can be returned within 30 days."})
    conv = client.post("/api/conversations", json={}).json()
    client.post(f"/api/conversations/{conv['id']}/messages", json={"content": "how many days to return damaged items?"})
    system = test_provider.calls[-1][0].content
    assert "From your knowledge base" in system and "[1] Refund policy" in system and "30 days" in system
    reply = client.get(f"/api/conversations/{conv['id']}").json()["messages"][-1]
    assert reply["meta"]["sources"][0]["title"] == "Refund policy"

    client.post(f"/api/conversations/{conv['id']}/messages", json={"content": "hello, how are you?"})
    assert "From your knowledge base" not in test_provider.calls[-1][0].content

    client.patch(f"/api/knowledge/{k['id']}", json={"auto_use": False})  # still searchable, not auto-added
    client.post(f"/api/conversations/{conv['id']}/messages", json={"content": "return damaged items days?"})
    assert "From your knowledge base" not in test_provider.calls[-1][0].content


def test_documents_are_withheld_from_cloud_models_unless_allowed(client):
    k = _kb(client)
    client.post(f"/api/knowledge/{k['id']}/sources/text", json={"title": "Plan", "content": "Launch codename Orchid."})
    with session_scope() as db:
        block, sources, note = kb.context_block(db, "launch codename", user=None, cloud=True)
        assert block == "" and sources == [] and "cloud" in note
    client.patch("/api/settings", json={"values": {"knowledge_cloud": True}})
    with session_scope() as db:
        block, sources, _ = kb.context_block(db, "launch codename", user=None, cloud=True)
        assert "Orchid" in block and len(sources) == 1


def test_semantic_index_and_cleanup(client):
    client.patch("/api/settings", json={"values": {"embedding_model": "scripted-test-model"}})
    k = _kb(client)
    client.post(f"/api/knowledge/{k['id']}/sources/text",
                json={"title": "Garden", "content": "Tomatoes need full sun and regular watering."})
    assert asyncio.run(kb.index_pending())["indexed"] == 1
    assert asyncio.run(kb.index_pending())["indexed"] == 0
    hit = client.get("/api/knowledge/search", params={"q": "tomatoes sun"}).json()[0]
    assert hit["match"] == ["keyword", "meaning"]
    assert client.get("/api/knowledge").json()[0]["embedded"] == 1

    assert client.delete(f"/api/knowledge/{k['id']}").status_code == 204
    from sqlalchemy import text

    with session_scope() as db:
        assert db.execute(text("SELECT COUNT(*) FROM knowledge_chunks")).scalar() == 0
        assert db.execute(text("SELECT COUNT(*) FROM embeddings WHERE kind='chunk'")).scalar() == 0
        assert db.execute(text("SELECT COUNT(*) FROM knowledge_fts WHERE knowledge_fts MATCH 'tomatoes'")).scalar() == 0


def test_agents_can_search_the_knowledge_base(client):
    k = _kb(client)
    client.post(f"/api/knowledge/{k['id']}/sources/text", json={"title": "Wifi", "content": "Guest wifi is OrangeBoat."})
    from hub.tools.memory_tools import KnowledgeSearch

    out = asyncio.run(KnowledgeSearch().run(KnowledgeSearch.Args(query="guest wifi"), None))
    assert out["results"][0]["source"] == "Wifi" and "OrangeBoat" in out["results"][0]["text"]


def test_training_teachers_write_from_the_documents(client, monkeypatch):
    from hub.training import service as training

    k = _kb(client)
    client.post(f"/api/knowledge/{k['id']}/sources/text",
                json={"title": "Refunds", "content": "# Refunds\n\nRefunds are paid within 5 working days by bank transfer."})
    prompts: dict[str, list[str]] = {}

    async def fake(member, system, user, *, purpose, json_mode=False, temperature=0.4):  # noqa: ANN001
        prompts.setdefault(purpose, []).append(user)
        if purpose == "training:curriculum":
            return json.dumps({"skills": ["refunds"]})
        if purpose == "training:exam":
            return json.dumps({"items": [{"prompt": "When are refunds paid?", "answer": "Within 5 days."}]})
        if purpose == "training:lessons":
            return json.dumps({"examples": [{"prompt": f"refund q{i}", "response": "5 working days"} for i in range(3)]})
        if purpose == "training:review":
            n = user.count("### Example")
            return json.dumps({"grades": [{"example": i + 1, "score": 9} for i in range(n)]})
        if purpose == "training:exam_grade":
            return json.dumps({"score": 6})
        return "answer"

    monkeypatch.setattr(training, "_complete", fake)
    p = client.post("/api/training/programs", json={
        "name": "Support", "goal": "answer refund questions", "trainee_model": "scripted-test-model",
        "method": "dataset", "teachers": [{"type": "model", "model": "scripted-test-model"}],
        "config": {"examples_per_skill": 3, "exam_per_skill": 1, "max_rounds": 1, "knowledge_base_id": k["id"]}}).json()
    client.post(f"/api/training/programs/{p['id']}/start")
    end = time.time() + 10
    while time.time() < end:
        q = client.get(f"/api/training/programs/{p['id']}").json()
        if q["rounds"] and q["rounds"][0]["status"] != "running":
            break
        time.sleep(0.05)
    assert q["rounds"][0]["status"] == "completed", q["rounds"][0]["error"]
    assert "Refunds" in prompts["training:curriculum"][0]  # outline of the documents
    assert "5 working days by bank transfer" in prompts["training:exam"][0]
    assert "SOURCE MATERIAL" in prompts["training:lessons"][0] and "bank transfer" in prompts["training:lessons"][0]
