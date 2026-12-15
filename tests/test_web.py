"""Web UI (Django) on synthetic data in the test schema. The LLM is mocked."""

import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

django = pytest.importorskip("django")
os.environ["DJANGO_SETTINGS_MODULE"] = "ragplay_web.settings"
os.environ["RAGPLAY_WEB_SCHEMA"] = "ragplay_test"
django.setup()

from django.conf import settings  # noqa: E402
from django.test import Client  # noqa: E402
from django.test.utils import setup_test_environment  # noqa: E402

setup_test_environment()  # records response.context

from ragplay import agent, budgets, categorize, db, ingest, stats, store, text2sql, trace  # noqa: E402
from ragplay.agent import AgentAnswer, ToolCall  # noqa: E402
from ragplay.categorize import Classification  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
D = Decimal


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    out = tmp_path_factory.mktemp("fake")
    subprocess.run([sys.executable, ROOT / "scripts/make_fake_statements.py", "--months", "3",
                    "--end", "2026-01", "--out", out], check=True, capture_output=True)
    truth = [t for js in sorted(out.glob("*.json")) for t in json.loads(js.read_text())["transactions"]]
    cats = {t["description"].split()[0]: t["category"] for t in truth}
    db.migrate(db.TEST_SCHEMA)
    c = db.connect_owner(db.TEST_SCHEMA)
    c.execute("TRUNCATE statements, merchant_aliases, merchant_categories, budgets CASCADE")
    for pdf in sorted(out.glob("*.pdf")):
        assert ingest.ingest_file(c, pdf).status == "loaded"
    mp = pytest.MonkeyPatch()
    mp.setattr(categorize, "llm_classify", lambda key, raw, model=None: Classification(
        key.split()[0].title(), cats.get(raw.split()[0]) or "other", "x", "llm"))
    categorize.categorize(c)
    mp.undo()
    budgets.set_budget(c, "dining", D("1"))
    yield c, truth
    c.execute("TRUNCATE statements, merchant_aliases, merchant_categories, budgets CASCADE")
    c.close()


@pytest.fixture
def client(tmp_path, monkeypatch):
    assert settings.RAG_SCHEMA == db.TEST_SCHEMA
    monkeypatch.setattr(settings, "SESSION_FILE_PATH", str(tmp_path))
    monkeypatch.setattr(trace, "TRACES", tmp_path / "traces")
    return Client(HTTP_HOST="127.0.0.1")


def spent(truth, month, cat=None):
    return sum((D(t["amount"]) for t in truth if t["txn_date"].startswith(month)
                and t["type"] in ("purchase", "refund") and (cat is None or t["category"] == cat)), D(0))


def test_dashboard_numbers_match_ground_truth(data, client):
    c, truth = data
    r = client.get("/?month=2025-12")
    assert r.status_code == 200
    ctx = r.context
    assert ctx["cur"].spent == spent(truth, "2025-12") and ctx["cur"].complete
    assert dict((k, a) for k, a, _ in ctx["cats"])["groceries"] == spent(truth, "2025-12", "groceries")
    assert ctx["over"] == 1  # dining budget of $1
    assert ctx["chart"]["labels"][-1] == "2025-12" and ctx["chart"]["labels"][0] == min(stats.months(c))
    assert b'id="trend-data"' in r.content


def test_dashboard_top_purchases_are_the_months_five_largest(data, client):
    _, truth = data
    r = client.get("/?month=2025-12")
    rows = r.context["top_purchases"]
    biggest = sorted((D(t["amount"]) for t in truth
                      if t["txn_date"].startswith("2025-12") and t["type"] == "purchase"), reverse=True)[:5]
    assert [p.amount for p in rows] == biggest
    assert all(p.merchant for p in rows)
    assert b"Biggest purchases" in r.content and str(biggest[0]).encode() in r.content.replace(b",", b"")


def test_dashboard_defaults_to_latest_month_and_flags_partial(data, client):
    c, _ = data
    r = client.get("/?month=not-a-month")
    assert r.context["month"] == stats.months(c)[0]
    assert not r.context["cur"].complete and b"isn't complete yet" in r.content


def test_attention_loads(data, client):
    assert client.get("/attention?month=2025-12").status_code == 200


def test_ask_keeps_conversation_and_passes_history(data, client, monkeypatch):
    seen = []

    def fake_ask(conn, question, *, model, history):
        seen.append(list(history))
        standalone = question if not history else "Groceries in January 2026?"
        return AgentAnswer(question, standalone, text=f"answer {len(seen)}",
                           calls=[ToolCall("query_database", {"routed": "calculation"}, ["total"],
                                           [(D("12.50"),)], "SELECT 1")], seconds=1.0)

    monkeypatch.setattr(agent, "ask", fake_ask)
    r = client.post("/ask/send", {"q": "Groceries in December 2025?", "mode": "agent"}, HTTP_HX_REQUEST="true")
    assert r.status_code == 200 and b"answer 1" in r.content and b"query_database" in r.content
    r = client.post("/ask/send", {"q": "and January?", "mode": "agent"}, HTTP_HX_REQUEST="true")
    assert b"Understood as: Groceries in January 2026?" in r.content
    assert seen[1] == [("Groceries in December 2025?", "answer 1")]
    page = client.get("/ask")
    assert page.content.count(b'class="turn"') == 2
    # traced with this schema and a web session id
    entries = trace.recent(10)
    assert [e["schema"] for e in entries] == [db.TEST_SCHEMA] * 2
    assert entries[0]["session"].startswith("web-") and entries[0]["session"] == entries[1]["session"]
    client.post("/ask/new")
    assert b'class="turn"' not in client.get("/ask").content


def test_ask_sql_only_mode(data, client, monkeypatch):
    called = {}

    def fake_sql(conn, question, *, model):
        called["q"] = question
        return text2sql.Answer(question, [text2sql.Attempt("SELECT 2", columns=["n"], rows=[(2,)])],
                               text="2", seconds=0.5)

    monkeypatch.setattr(text2sql, "ask", fake_sql)
    monkeypatch.setattr(agent, "ask", lambda *a, **k: pytest.fail("agent must not run"))
    r = client.post("/ask/send", {"q": "How many?", "mode": "sql"}, HTTP_HX_REQUEST="true")
    assert called["q"] == "How many?" and b"text2sql" in r.content and b"SQL only" in r.content


def test_empty_question_does_nothing(data, client):
    assert client.post("/ask/send", {"q": "  "}).status_code == 204


def test_history_shows_only_this_schema(data, client):
    a = AgentAnswer("synthetic q", "synthetic q", text="x")
    trace.record(a, system="agent", model="m", schema=db.TEST_SCHEMA)
    trace.record(AgentAnswer("real q", "real q", text="y"), system="agent", model="m", schema=db.SCHEMA)
    body = client.get("/history").content
    assert b"synthetic q" in body and b"real q" not in body


def test_csrf_and_host_are_enforced(data, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SESSION_FILE_PATH", str(tmp_path))
    strict = Client(HTTP_HOST="127.0.0.1", enforce_csrf_checks=True)
    assert strict.post("/ask/send", {"q": "x"}).status_code == 403
    assert Client(HTTP_HOST="evil.example").get("/").status_code == 400


def test_pages_set_security_headers(data, client):
    r = client.get("/ask")
    assert "script-src 'self'" in r["Content-Security-Policy"] and r["X-Frame-Options"] == "DENY"


# ---------------------------------------------------------------- PR 2: spending, insights, budgets

def test_spending_filters_match_ground_truth(data, client):
    _, truth = data
    r = client.get("/spending?category=groceries&from=2025-12-01&to=2025-12-31")
    want = [t for t in truth if t["category"] == "groceries" and t["txn_date"].startswith("2025-12")
            and t["type"] in ("purchase", "refund")]
    assert r.context["count"] == len(want) and r.context["total"] == spent(truth, "2025-12", "groceries")
    assert not r.context["ranked"]


def test_spending_card_filter(data, client):
    c, _ = data
    last4 = stats.accounts(c)[0][0]
    everything = client.get("/spending").context["count"]
    assert client.get(f"/spending?card={last4}").context["count"] == everything  # one account in the fake data
    assert store.find(c, account="0000") == []  # an account with no statements matches nothing
    r = client.get("/spending?card=0000")  # unknown card in the URL is ignored, not an error
    assert r.context["f"]["card"] == "" and r.context["count"] == everything


def test_spending_paginates_newest_first(data, client):
    r = client.get("/spending")
    rows = r.context["rows"]
    assert len(rows) == 50 and r.context["pages"] > 1
    assert [h.txn_date for h in rows] == sorted((h.txn_date for h in rows), reverse=True)
    assert client.get("/spending?page=999").context["page"] == r.context["pages"]


def test_spending_text_search_is_ranked(data, client, monkeypatch):
    from ragplay import store
    got = {}
    monkeypatch.setattr(store, "find", lambda conn, **kw: got.update(kw) or [])
    r = client.get("/spending?q=coffee&category=nope&min=abc")
    assert got["text"] == "coffee" and got["k"] == 50 and got["category"] is None and got["min_amount"] is None
    assert r.context["ranked"]


def test_insight_tabs(data, client, monkeypatch):
    for path in ("/insights", "/insights/subscriptions?all=1&changed=1", "/insights/duplicates?days=3",
                 "/insights/duplicates?days=99", "/insights/unusual?from=2025-12-01", "/insights/review"):
        assert client.get(path).status_code == 200, path
    assert client.get("/insights/nope").status_code == 404
    assert client.get("/insights/duplicates?days=99").context["days"] == 0
    monkeypatch.setattr(agent, "review", lambda conn, month, model: (
        {"month": "2025-12", "total_spend": D("10")}, "- **Dining** went up", []))
    r = client.get("/insights/review/run?month=2025-12")
    assert b"<li><strong>Dining</strong> went up</li>" in r.content


def test_budget_edit_flow(data, client):
    c, _ = data
    hx = {"HTTP_HX_REQUEST": "true"}
    r = client.post("/budgets/set", {"category": "groceries", "amount": "$1,250", "month": "2025-12"}, **hx)
    assert dict(budgets.list_budgets(c))["groceries"] == D("1250.00") and b'id="budgets"' in r.content
    r = client.post("/budgets/set", {"category": "groceries", "amount": "lots", "month": "2025-12"}, **hx)
    assert r.context["error"] and dict(budgets.list_budgets(c))["groceries"] == D("1250.00")
    r = client.post("/budgets/set", {"category": "made-up", "amount": "5"}, **hx)
    assert "unknown category" in r.context["error"]
    assert "groceries" not in client.get("/budgets").context["addable"]
    r = client.post("/budgets/remove", {"category": "groceries", "month": "2025-12"})
    assert r.status_code == 302 and "groceries" not in dict(budgets.list_budgets(c))


def test_md_filter_escapes_model_output():
    from ragplay_web.templatetags.ragfmt import md
    html = md("Hi <script>x</script> **$5**\n- one\n- **two**\n\nend")
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert html == ("<p>Hi &lt;script&gt;x&lt;/script&gt; <strong>$5</strong></p>"
                    "<ul><li>one</li><li><strong>two</strong></li></ul><p>end</p>")


def test_review_facts_include_difference(data):
    from ragplay import anomalies
    c, _ = data
    f = anomalies.monthly_review(c, "2026-01")
    assert f["difference_from_average"] == f["total_spend"] - f["previous_3_months_average"]


# ---------------------------------------------------------------- PR 3: categories, import

def test_categories_page_and_inline_change(data, client):
    c, _ = data
    r = client.get("/categories")
    assert r.status_code == 200 and r.context["count"] == len(categorize.merchants(c))
    name, cat = r.context["rows"][0][0], r.context["rows"][0][1]
    new = "travel" if cat != "travel" else "home"
    r = client.post("/categories/set", {"merchant": name, "category": new}, HTTP_HX_REQUEST="true")
    assert r.status_code == 200 and b"saved" in r.content
    row = next(m for m in categorize.merchants(c) if m[0] == name)
    assert row[1] == new and row[2] == "manual"
    assert c.execute("SELECT DISTINCT category FROM transactions WHERE merchant = %s", (name,)).fetchall() == [(new,)]
    assert client.post("/categories/set", {"merchant": name, "category": "nonsense"}).status_code == 400
    categorize.set_category(c, name, cat)  # put it back (still manual)
    assert client.get(f"/categories?category={cat}&source=manual").context["count"] >= 1


def test_review_queue_keep_change_skip(data, client):
    c, _ = data
    queue = [m[0] for m in categorize.merchants(c, source="llm")]
    assert len(queue) >= 3
    r = client.get("/categories/review")
    assert r.context["r"][0] == queue[0] and r.context["left"] == len(queue)
    hx = {"HTTP_HX_REQUEST": "true"}
    r = client.post("/categories/review/answer", {"merchant": queue[0], "action": "keep"}, **hx)
    assert r.context["r"][0] == queue[1]
    r = client.post("/categories/review/answer", {"merchant": queue[1], "action": "skip"}, **hx)
    assert r.context["r"][0] == queue[2] and r.context["skipped"] == 1
    r = client.post("/categories/review/answer", {"merchant": queue[2], "action": "charity"}, **hx)
    srcs = {m[0]: (m[1], m[2]) for m in categorize.merchants(c)}
    assert srcs[queue[0]][1] == "manual" and srcs[queue[1]][1] == "llm" and srcs[queue[2]] == ("charity", "manual")
    assert client.get("/categories/review?restart=1").context["skipped"] == 0


def test_import_upload_validates_and_loads(data, client, monkeypatch, tmp_path):
    from django.core.files.uploadedfile import SimpleUploadedFile
    from ragplay_web import jobs
    c, _ = data
    out = tmp_path / "new"
    subprocess.run([sys.executable, ROOT / "scripts/make_fake_statements.py", "--months", "1",
                    "--end", "2026-04", "--out", out], check=True, capture_output=True)
    pdf = next(out.glob("*.pdf"))
    monkeypatch.setattr(settings, "IMPORT_DIR", tmp_path / "uploads")
    monkeypatch.setattr(jobs, "RUN_ASYNC", False)
    monkeypatch.setattr(categorize, "llm_classify", lambda key, raw, model=None: Classification(
        key.split()[0].title(), "other", "x", "llm"))
    embedded = []
    monkeypatch.setattr(store, "embed_transactions", lambda conn, model=None: embedded.append(1) or (5, 3))
    n_before = c.execute("SELECT count(*) FROM statements").fetchone()[0]

    def upload(*files):
        return client.post("/import/upload", {"pdfs": list(files)})

    r = upload(SimpleUploadedFile("notes.txt", b"hello"), SimpleUploadedFile("fake.pdf", b"not a pdf"))
    assert r.context["job"] is None and len(r.context["problems"]) == 2

    r = upload(SimpleUploadedFile("../../evil name.pdf", pdf.read_bytes()))
    job = r.context["job"]
    assert job.stage == "done" and job.files[0].status == "loaded" and job.files[0].transactions > 0
    assert [s for _, s in job.steps] == ["ok", "ok", "ok"] and embedded == [1]
    saved = list((tmp_path / "uploads").iterdir())
    assert [p.name for p in saved] == ["evil_name.pdf"]  # path parts stripped, name sanitised
    assert c.execute("SELECT count(*) FROM statements").fetchone()[0] == n_before + 1

    r = upload(SimpleUploadedFile("again.pdf", pdf.read_bytes()))  # same content: skipped
    job = r.context["job"]
    assert job.files[0].status == "skipped" and [s for _, s in job.steps] == ["ok", "skip", "skip"]
    poll = client.get(f"/import/job/{job.id}")
    assert poll.status_code == 286  # finished: htmx stops polling
    page = client.get("/import")
    assert len(page.context["statements"]) == n_before + 1
    # leave the shared test data as it was
    c.execute("DELETE FROM statements WHERE source_file = 'evil_name.pdf'")


def test_import_refuses_a_second_job(data, client, monkeypatch, tmp_path):
    from django.core.files.uploadedfile import SimpleUploadedFile
    from ragplay_web import jobs
    monkeypatch.setattr(settings, "IMPORT_DIR", tmp_path)
    running = jobs.Job("x", db.TEST_SCHEMA, [], stage="ingest")
    monkeypatch.setattr(jobs, "_jobs", {"x": running})
    monkeypatch.setattr(jobs, "_current", "x")
    r = client.post("/import/upload", {"pdfs": [SimpleUploadedFile("a.pdf", b"%PDF-1.4 x")]})
    assert "already running" in r.context["error"]
