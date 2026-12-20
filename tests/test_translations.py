import re

import pytest
from flask import g


@pytest.fixture
def translator(client, db_conn):
    uid = db_conn.execute("""INSERT INTO app_user(username,email,password_hash,role,is_approved)
        VALUES('translation-test','translation@example.invalid','unused','admin',true)
        RETURNING user_id""").fetchone()["user_id"]
    db_conn.commit()
    with client.session_transaction() as s:
        s["user_id"] = uid
    yield client
    db_conn.execute("DELETE FROM translation_jobs WHERE owner_id=%s", (uid,))
    db_conn.execute("DELETE FROM translation_revision WHERE actor_id=%s", (uid,))
    db_conn.execute("DELETE FROM app_user WHERE user_id=%s", (uid,))
    db_conn.commit()


def test_translation_center_and_preview(translator, app):
    assert translator.get("/translations/").status_code == 200
    assert translator.get("/translation-jobs").status_code == 200
    assert translator.post("/translations/").status_code == 403
    preview = translator.get("/en/translations/")
    assert preview.status_code == 200
    assert preview.headers["X-Robots-Tag"] == "noindex"
    assert b"/en/translation-jobs" in preview.data
    anon = app.test_client()
    assert anon.get("/translations/").status_code == 403
    assert anon.get("/en/").status_code == 302
    assert anon.get("/zz/").status_code == 404


def test_profile_language_selector(translator, app, monkeypatch):
    from app.services import translations as tx
    rows = [{"live_status": "current", "public": True}, {"live_status": "missing"}]
    monkeypatch.setattr(tx, "sections", lambda *_: rows)

    def selector(prefix):
        response = translator.get(prefix + "/cities/montreal")
        if prefix:
            assert response.headers["X-Robots-Tag"] == "noindex"
        return response.get_data(as_text=True).split('class="locale-switch">')[1].split("</nav>")[0]

    assert "aperçu" in selector("/en")
    rows[1].update(live_status="current", public=True)
    for prefix, code in (("/en", "en"), ("", "fr")):
        nav = selector(prefix)
        assert "aperçu" not in nav and "preview" not in nav
        first = nav.split("</a>")[0]
        assert f'hreflang="{code}"' in first and 'aria-current="page"' in first
        assert nav.count('aria-current="page"') == 1
    rows[1]["live_status"] = "stale"
    assert "aperçu" in selector("/en")
    assert app.test_client().get("/en/cities/montreal").status_code == 302


def test_city_preview_and_pdf(translator):
    page = translator.get("/en/cities/montreal")
    assert page.status_code == 200
    assert b"/en/translations/" in page.data
    pdf = translator.get("/en/cities/montreal/export/pdf")
    assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF-")
    assert pdf.headers["Content-Language"] == "en"


def test_english_starter_is_manual_and_preserves_history(translator, db_conn, monkeypatch):
    from app.services import translations as tx
    monkeypatch.setattr(tx.ai_service, "chat_completion", lambda *a, **k: pytest.fail("Paid call"))
    url = "/translations/?lang=en"
    page = translator.get(url).get_data(as_text=True)
    digest = re.search(r'name="preview" value="([a-f0-9]+)"', page)[1]
    with translator.session_transaction() as s:
        form = dict(csrf=s["translation_token"], lang="en", kind="ui", ident=0,
                    action="english_starter", preview=digest)
    query = "SELECT * FROM translation_revision WHERE lang='en' AND kind='ui'"
    assert not db_conn.execute(query).fetchall()
    assert translator.post(url, data={**form, "lang": "fr"}).status_code == 403
    translator.post(url, data={**form, "preview": "expired"})
    assert not db_conn.execute(query).fetchall()
    response = translator.post(url, data=form)
    assert "status=pending" in response.location
    rows = db_conn.execute(query).fetchall()
    assert all(r["action"] == "ai" and r["tokens"] == 0 and r["agent"] for r in rows)
    assert any(r["source"] == "Villes" and r["target"] == "Cities" for r in rows)
    assert b'value="english_starter"' not in translator.get(url).data
    translator.post(url, data=form)
    assert len(db_conn.execute(query).fetchall()) == len(rows)


def test_offline_passes_cover_public_interface_without_overwriting(translator, db_conn, monkeypatch):
    from app.services import translations as tx
    monkeypatch.setattr(tx.ai_service, "chat_completion", lambda *a, **k: pytest.fail("Paid call"))
    url = "/translations/?lang=en&kind=ui"

    def import_pass(action):
        page = translator.get(url).get_data(as_text=True)
        assert f'value="{action}"' in page
        digest = re.search(r'name="preview" value="([a-f0-9]+)"', page)[1]
        with translator.session_transaction() as session:
            data = dict(csrf=session["translation_token"], lang="en", kind="ui", ident=0,
                        action=action, preview=digest)
        assert "status=pending" in translator.post(url, data=data).location
        return data

    import_pass("english_starter")
    query = "SELECT section, id, action, agent, tokens FROM translation_revision WHERE lang='en' AND kind='ui'"
    first = {r["section"]: r["id"] for r in db_conn.execute(query)}
    second = import_pass("english_second")
    translator.post(url, data=second)
    rows = db_conn.execute(query).fetchall()
    assert len(rows) == len({r["section"] for r in rows})
    assert {r["section"]: r["id"] for r in rows if r["section"] in first} == first
    assert all(r["action"] == "ai" and not r["tokens"] for r in rows)
    assert any(r["section"] == "pdf.narrative" and r["agent"].endswith("v2") for r in rows)
    with translator.application.test_request_context():
        required = {key for key in tx.sources("ui", 0) if key.startswith(("pdf.", "web.dashboard."))}
    assert required <= {r["section"] for r in rows}
    assert b'value="english_second"' not in translator.get(url).data
    third = import_pass("english_third")
    translator.post(url, data=third)
    complete = db_conn.execute(query).fetchall()
    assert len(complete) == len({r["section"] for r in complete})
    assert {r["id"] for r in rows} <= {r["id"] for r in complete}
    assert all(r["action"] == "ai" and not r["tokens"] for r in complete)
    with translator.application.test_request_context():
        catalog = tx.sources("ui", 0)
        public = {key for key in catalog if key.startswith(("web.map.", "web.gallery.", "web.cities.",
                  "web.regions.", "web.countries.", "web.geo_coverage.", "web.reference_population.",
                  "directory.", "city.overview")) or "_detail." in key}
    assert public <= {r["section"] for r in complete}
    assert b'value="english_third"' not in translator.get(url).data
    fourth = import_pass("english_fourth")
    translator.post(url, data=fourth)
    final = db_conn.execute(query).fetchall()
    assert len(final) == len(catalog)
    assert {r["section"] for r in final} == set(catalog)
    assert {r["id"] for r in complete} <= {r["id"] for r in final}
    assert all(r["action"] == "ai" and not r["tokens"] for r in final)
    page = translator.get(url).get_data(as_text=True)
    assert 'value="english_fourth"' not in page
    snapshot = re.search(r'name="snapshot" value="([a-f0-9]+)"', page)[1]
    translator.post(url, data=dict(fourth, action="approve_all_ui", snapshot=snapshot))
    with translator.application.test_request_context():
        assert all(r["status"] == "current" for r in tx.sections("en", "ui", 0))
    assert not db_conn.execute("SELECT 1 FROM translation_revision WHERE kind <> 'ui'").fetchone()


def test_approve_all_ui_across_pages(translator, db_conn, monkeypatch):
    from app.services import translations as tx
    from app.services import english_starter

    url = "/translations/?lang=en&kind=ui&status=pending&q=web.base"
    with translator.session_transaction() as session:
        session["translation_token"] = "test"
        uid = session["user_id"]
    form = dict(csrf="test", lang="en", kind="ui", ident=0, action="approve_all_ui")
    with translator.application.test_request_context():
        g.user = dict(user_id=uid, username="translation-test", role="admin", is_active=True, is_approved=True)
        _, digest = english_starter.preview(tx.sections("en", "ui", 0))
        count = english_starter.import_proposals(digest)
    assert count > 500
    page = translator.get(url).get_data(as_text=True)
    assert f"Tout valider ({count})" in page
    form["snapshot"] = re.search(r'name="snapshot" value="([a-f0-9]+)"', page)[1]
    assert translator.post(url, data={**form, "kind": "city", "ident": 1}).status_code == 403
    with monkeypatch.context() as patch:
        patch.setattr(tx, "can_review", lambda _: False)
        assert translator.post(url, data=form).status_code == 403
    query = "SELECT * FROM translation_revision WHERE action='approve' AND actor_id=%s"
    translator.post(url, data={**form, "snapshot": "expired"})
    assert not db_conn.execute(query, (uid,)).fetchall()
    translator.post(url, data=form)
    rows = db_conn.execute(query, (uid,)).fetchall()
    assert len(rows) == count
    assert all(r["lang"] == "en" and r["kind"] == "ui" and r["parent_id"] for r in rows)
    assert b"approve_all_ui" not in translator.get(url).data


def test_historical_title_repeats_start_year():
    from app.services.translations import validate_section
    key = "period.1800-1867.bullets"
    source = "1812-1814 : Guerre anglo-américaine\n3 millions en 1867"
    target = "1812–1814: War of 1812\n3 million in 1867"
    validate_section(key, source, target, lang="en")
    for invalid in (target.replace("1814", "1815"), target.replace("of 1812", "of 1814"),
                    target.replace("War of", "Population:"), target.replace("3 million", "4 million"),
                    target.replace(": War of 1812\n", "\nWar of 1812: ")):
        with pytest.raises(ValueError):
            validate_section(key, source, invalid, lang="en")


def test_translation_json_wrappers():
    import json
    from app.services.translations import _translation_reply
    expected = {"period.2000-2024.summary_text": 'Canada: "History" {year}'}
    text = json.dumps(expected)
    for reply in (text, f"Voici :\n```json\n{text}\n```", f"\ufeff{text}", json.dumps(text)):
        assert _translation_reply(reply) == expected
    for reply in ("", text[:-1], f"{text}\n{text}", '{"key":"a","key":"b"}', f"[{text}]"):
        with pytest.raises(ValueError):
            _translation_reply(reply)


def test_country_translation_preview_and_send(translator, db_conn, monkeypatch):
    from app.services import translations as tx
    ident = db_conn.execute("""INSERT INTO dim_country(country_name,country_slug)
        VALUES ('Canada','canada-preview') RETURNING country_id""").fetchone()["country_id"]
    db_conn.commit()
    texts = {"title": "Canada", "body": "Bonjour"}
    calls = []

    def simulate(key, model, prompt, **kwargs):
        calls.append(prompt)
        return {"success": True, "reply": '{"title":"Canada","body":"Hello"}'}

    monkeypatch.setattr(tx, "sources", lambda *_: texts)
    monkeypatch.setattr(tx.ai_service, "load_provider_settings", lambda *_: {"api_key": "mock"})
    monkeypatch.setattr(tx.ai_service, "chat_completion", simulate)
    url = f"/translations/?kind=country&ident={ident}&lang=en"
    try:
        html = translator.get(url).get_data(as_text=True)
        assert "Canada · English" in html and "Aucune traduction anglaise" in html
        assert len(re.findall(r'<details class="tx-section" data-key="[^"]+">', html)) == 2
        with translator.session_transaction() as session:
            form = dict(csrf=session["translation_token"], lang="en", kind="country", ident=ident,
                        action="generate_fiche", provider="openrouter", model="simulation")
        preview = translator.post(url, data=dict(form, phase="preview")).get_json()
        assert "Bonjour" in preview["prompts"][0] and not calls
        form.update(phase="send", digest=preview["digest"])
        texts["body"] = "Autre texte"
        assert translator.post(url, data=form).status_code == 400 and not calls
        texts["body"] = "Bonjour"
        assert translator.post(url, data=form).get_json() == {"count": 2, "failures": {}}
        assert calls == preview["prompts"]
        html = translator.get(url).get_data(as_text=True)
        assert "Aucune traduction validée" in html and "Hello" in html
        assert translator.post(url, data=form).status_code == 400 and len(calls) == 1
    finally:
        db_conn.execute("DELETE FROM dim_country WHERE country_id=%s", (ident,))
        db_conn.commit()


def test_partial_profile_keeps_valid_sections_across_requests(translator, monkeypatch):
    import json
    from app.services import translations as tx
    texts = {f"fiche.{i}": f"Année 2020 {'texte ' * 24}" for i in range(73)}
    monkeypatch.setattr(tx, "sources", lambda *_: texts)
    monkeypatch.setattr(tx.ai_service, "load_provider_settings", lambda *_: {"api_key": "mock"})

    def simulate(key, model, prompt, **kwargs):
        data = json.loads(prompt.split("\nTextes : ")[1])
        reply = {k: "Year 2020" for k in data}
        if "fiche.1" in reply:
            reply["fiche.1"] = "Year 2021"
        return {"success": True, "reply": json.dumps(reply)}

    monkeypatch.setattr(tx.ai_service, "chat_completion", simulate)
    url = "/translations/?kind=city&ident=1&lang=en"
    translator.get(url)
    with translator.session_transaction() as session:
        form = dict(csrf=session["translation_token"], lang="en", kind="city", ident=1,
                    action="generate_fiche", provider="openrouter", model="simulation")
    groups = translator.post(url, data=dict(form, phase="preview")).get_json()["groups"]
    assert len(groups) == 2
    for group in groups:
        result = translator.post(url, data=dict(form, phase="send", section=group["keys"],
                                                digest=group["digest"])).get_json()
        if "fiche.1" in group["keys"]:
            assert "2021" in result["failures"]["fiche.1"]
            assert result["count"] == len(group["keys"]) - 1
        else:
            assert result["count"] == len(group["keys"])
    retry = translator.post(url, data=dict(form, phase="preview")).get_json()
    assert retry["groups"][0]["keys"] == ["fiche.1"]
    html = translator.get(url).get_data(as_text=True)
    assert "✓ À réviser" in html and "Aucune traduction validée" in html


def test_profile_retry_and_filtered_approval(translator, db_conn, monkeypatch):
    import hashlib
    from app.services import translations as tx
    texts = {f"fiche.{i}": f"Texte {i}" for i in range(30)}
    monkeypatch.setattr(tx, "sources", lambda *_: texts)
    monkeypatch.setattr(tx.ai_service, "load_provider_settings", lambda *_: {"api_key": "mock"})
    monkeypatch.setattr(tx.ai_service, "chat_completion", lambda *args, **kwargs: {
        "success": True, "reply": '```json\n{"fiche.0":"New text 0"}\n```'})
    url = "/translations/?kind=city&ident=1&lang=en"
    translator.get(url)
    with translator.session_transaction() as session:
        base = dict(csrf=session["translation_token"], lang="en", kind="city", ident=1)
    for key, text in texts.items():
        version = "0:" + hashlib.sha256(text.encode()).hexdigest()
        translator.post(url, data=dict(base, action="edit", key=key, version=version,
                                       target=text.replace("Texte", "Text")))
    texts["fiche.29"] = "Texte modifié 29"
    html = translator.get(url).get_data(as_text=True)
    assert html.count('value="retry_section"') == 30
    version = re.search(r'name="version" value="([^"]+)"', html)[1]
    snapshot = re.search(r'name="snapshot" value="([^"]+)"', html)[1]
    retry = dict(base, action="retry_section", key="fiche.0", version=version,
                 provider="openrouter", model="simulation")
    preview = translator.post(url, data=dict(retry, phase="preview")).get_json()
    assert list(preview["labels"]) == ["fiche.0"]
    retry.update(phase="send", digest=preview["digest"])
    assert translator.post(url, data=retry).get_json()["count"] == 1
    assert translator.post(url, data=retry).status_code == 400
    review = dict(base, phase="review", action="approve_profile", snapshot=snapshot)
    assert translator.post(url, data=review).status_code == 400
    filtered = url + "&q=fiche.28"
    html = translator.get(filtered).get_data(as_text=True)
    review["snapshot"] = re.search(r'name="snapshot" value="([^"]+)"', html)[1]
    assert translator.post(filtered, data=review).get_json()["saved"]
    approved = db_conn.execute("""SELECT section,target FROM translation_revision
        WHERE kind='city' AND ident=1 AND lang='en' AND action='approve'""").fetchall()
    assert len(approved) == 29
    assert not any(r["section"] == "fiche.29" for r in approved)
    assert any(r["target"] == "New text 0" for r in approved)


def test_translation_publication(app, translator, monkeypatch):
    from app.services import translations as tx
    texts = {"title": "Bonjour 2020"}
    monkeypatch.setattr(tx, "sources", lambda *_: texts)
    monkeypatch.setattr(tx.ai_service, "load_provider_settings", lambda *_: {"api_key": "mock"})
    monkeypatch.setattr(tx.ai_service, "chat_completion", lambda *a, **k: {
        "success": True, "reply": '{"title":"Hello 2020"}', "tokens": 14, "model": "simulation"})
    with app.test_request_context("/en/"):
        with translator.session_transaction() as s:
            uid = s["user_id"]
        g.user = dict(user_id=uid, username="translation-test", role="admin", is_approved=True, is_active=True)
        g.locale = "en"
        args = ("en", "city", 1)
        assert tx.generate(*args, ["title"], "openrouter", "simulation") == 14
        assert tx.published("city", 1) == {}
        item = tx.sections(*args)[0]
        assert item["last"]["provider"] == "openrouter"
        revision = {"title": item["version"]}
        g.user["role"] = "editeur"
        with pytest.raises(PermissionError):
            tx.record(*args, "approve", revision)
        g.user["role"] = "admin"
        tx.record(*args, "approve", revision)
        texts["title"] = "Bienvenue 2020"
        assert tx.sections(*args)[0]["status"] == "stale"
        assert tx.published("city", 1)["title"][1] == "Hello 2020"
        with pytest.raises(ValueError):
            tx.record(*args, "edit", revision, {"title": "Welcome 2020"})
        with pytest.raises(ValueError):
            tx.validate("Bonjour 2020", "Hello 1990")


def test_translation_batch_resume(translator, db_conn, monkeypatch):
    from app.services import translations as tx
    monkeypatch.setattr(tx, "sources", lambda *_: {"title": "Bonjour"})
    monkeypatch.setattr(tx.ai_service, "load_provider_settings", lambda *_: {"api_key": "mock"})
    monkeypatch.setattr(tx.ai_service, "chat_completion", lambda *a, **k: {
        "success": True, "reply": '{"title":"Hello"}', "tokens": 14, "model": "sim"})
    with translator.session_transaction() as session:
        session["translation_token"] = "test"
    preview = translator.post("/translation-jobs/preview", data=dict(
        csrf="test", provider="openrouter", model="sim", lang="en", kind="ui"))
    assert preview.status_code == 200
    job_id = int(preview.json["url"].split("job=")[1])
    revision = 0
    for action in ("start", "pause", "start", "step"):
        result = translator.post(f"/translation-jobs/{job_id}", data=dict(
            csrf="test", action=action, revision=revision))
        assert result.status_code == 200
        revision = result.json["revision"]
    assert result.json["state"] == "done"
    assert db_conn.execute("SELECT action FROM translation_revision WHERE batch_id=%s",
                           (job_id,)).fetchone()["action"] == "ai"


def test_third_language_activation(translator, db_conn, app, monkeypatch):
    from app.services import translations as tx
    monkeypatch.setattr(tx, "sources", lambda *_: {"page.login": "Connexion"})
    with translator.session_transaction() as session:
        session["translation_token"] = "test"

    def submit(action, **data):
        result = translator.post("/translations/", data=dict(
            csrf="test", action=action, lang="es", kind="ui", ident=0, **data))
        assert result.status_code == 302
        return result.location

    assert b'id="tx-spanish"' in translator.get("/translations/").data
    location = submit("create", code="es", name="Español", direction="ltr")
    try:
        assert "lang=es" in location and "kind=ui" in location
        center = translator.get(location).get_data(as_text=True)
        assert 'id="tx-spanish"' not in center and "Español · Préparation" in center
        assert "/translation-jobs?lang=es&amp;kind=ui" in center
        submit("state", state="active")
        guest = app.test_client()
        assert guest.get("/es/login").status_code == 302
        for action in ("edit", "approve"):
            with app.test_request_context():
                version = tx.sections("es", "ui", 0)[0]["version"]
            submit(action, version=version, key="page.login", target="Acceder")
        submit("state", state="active")
        page = guest.get("/es/login")
        assert page.status_code == 200 and b"Acceder" in page.data
        assert page.headers["Content-Language"] == "es"
        assert b"Acceder" not in guest.get("/login").data
    finally:
        db_conn.execute("DELETE FROM translation_revision WHERE lang='es'")
        db_conn.execute("DELETE FROM translation_language WHERE code='es'")
        db_conn.commit()


def test_dynamic_labels_follow_published_language(translator, monkeypatch):
    from app.services import translations as tx
    from app.services.translation_catalog import catalog
    with translator.application.app_context():
        key = next(k for k, text in catalog().items() if k.startswith("js.ui.") and text == "Mode clair")

    def publications(lang, kind, ids):
        records = {ident: {} for ident in ids}
        if lang == "en" and kind == "ui":
            records[0][key] = {"source": "Mode clair", "target": "Light mode"}
        return records

    monkeypatch.setattr(tx, "publications", publications)
    english = translator.get("/en/translation-jobs").get_data(as_text=True)
    assert '"Mode clair": "Light mode"' in english
    assert english.index("window.cityTr =") < english.index("js/ui.js")
    assert b"Light mode" not in translator.get("/translation-jobs").data
