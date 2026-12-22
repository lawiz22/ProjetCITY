"""Route-level tests — verify that main pages respond correctly."""
from __future__ import annotations


class TestDashboard:
    def test_personal_photo_options(self, client, db_conn):
        from io import BytesIO
        from PIL import Image

        accounts = db_conn.execute("""INSERT INTO app_user(username,email,password_hash,role,is_approved)
            VALUES ('photo-reader','reader@example.invalid','unused','lecteur',true),
                   ('photo-admin','admin@example.invalid','unused','admin',true) RETURNING user_id""").fetchall()
        db_conn.commit()
        me, other = [r["user_id"] for r in accounts]
        try:
            with client.session_transaction() as session:
                session["user_id"] = me
            options = client.get("/options")
            assert b'profile-photo-form' in options.data and b'id="options-form"' not in options.data
            with client.session_transaction() as session:
                token = session["photo_token"]
            url = "/options/photo"
            assert client.post(url, data={"action": "remove"}).status_code == 403
            for fmt in ("JPEG", "PNG", "WEBP"):
                picture = BytesIO()
                Image.new("RGB", (320, 210), "teal").save(picture, format=fmt)
                picture.seek(0)
                assert client.post(url, data=dict(csrf=token, photo=(picture, "test."+fmt))).status_code == 302
                saved = client.get(url)
                assert saved.mimetype == "image/png" and Image.open(BytesIO(saved.data)).size == (192, 192)
            assert b'class="account-avatar"' in client.get("/").data
            for raw in (b"bad", b"x" * (5 * 1024 * 1024 + 1)):
                client.post(url, data=dict(csrf=token, photo=(BytesIO(raw), "bad.jpg")))
                assert client.get(url).data == saved.data
            with client.session_transaction() as session:
                session["user_id"] = other
            assert client.get(url).status_code == 404
            assert b'id="options-form"' in client.get("/options").data
            with client.session_transaction() as session:
                session["user_id"] = me
            client.post(url, data=dict(csrf=token, action="remove"))
            assert client.get(url).status_code == 404
        finally:
            db_conn.execute("DELETE FROM app_user WHERE user_id IN (%s,%s)", (me, other))
            db_conn.commit()

    def test_personal_contributions(self, client, db_conn):
        import re

        assert b'class="my-activity"' not in client.get("/").data
        users = db_conn.execute("""INSERT INTO app_user(username,email,password_hash,role,is_approved)
            VALUES ('author','author@example.invalid','unused','editeur',true),
                   ('reviewer','reviewer@example.invalid','unused','admin',true) RETURNING user_id""").fetchall()
        me, other = [row["user_id"] for row in users]
        try:
            db_conn.execute("""INSERT INTO audit_log(user_id,action,entity_type,entity_label) VALUES
                (%s,'import','city','Ville'),(%s,'import','city','Ville raffinée sauvegardée'),
                (%s,'login','user','author'),(%s,'create','annotation','Note'),(%s,'import','city','Autre')""",
                (me, me, me, me, other))
            for uid, section, action in [(me,'a','ai'), (me,'a','edit'), (me,'b','edit'),
                                         (other,'b','approve'), (me,'c','ai'), (other,'c','edit')]:
                db_conn.execute("""INSERT INTO translation_revision
                    (actor_id,actor,lang,kind,ident,section,source,target,action)
                    VALUES (%s,'test','en','city',1,%s,'Test','Test',%s)""", (uid, section, action))
            db_conn.commit()
            with client.session_transaction() as session:
                session["user_id"] = me
            html = client.get("/").get_data(as_text=True)
            panel = html.split('<details class="my-activity">')[1].split('</details>')[0]
            assert "author" in panel and "Éditeur" in panel
            assert re.findall(r"<b>(\d+)</b>", panel) == ["3", "2", "1"]
            row = panel.split('data-kind="city"')[1].split("</tr>")[0]
            assert re.findall(r"<td>(\d+)</td>", row) == ["2", "1", "1"]
        finally:
            db_conn.rollback()
            db_conn.execute("DELETE FROM translation_revision WHERE actor_id IN (%s,%s)", (me, other))
            db_conn.execute("DELETE FROM audit_log WHERE user_id IN (%s,%s)", (me, other))
            db_conn.execute("DELETE FROM app_user WHERE user_id IN (%s,%s)", (me, other))
            db_conn.commit()

    def test_dashboard_loads(self, client):
        resp = client.get("/")
        assert resp.status_code == 200
        assert b"Dashboard" in resp.data or b"dashboard" in resp.data.lower()

    def test_dashboard_with_country_filter(self, client):
        resp = client.get("/?country=Canada")
        assert resp.status_code == 200

    def test_dashboard_excludes_unknown_country(self, client, db_conn):
        try:
            db_conn.execute(
                """
                INSERT INTO dim_city (city_name, city_slug, region, country, source_file)
                VALUES ('Ville sans pays', 'ville-sans-pays', 'Unknown', 'Unknown', 'test')
                """
            )
            db_conn.commit()

            response = client.get("/")

            assert response.status_code == 200
            html = response.get_data(as_text=True)
            assert 'name="country" value="Unknown"' not in html
            assert 'alt="Unknown"' not in html
        finally:
            db_conn.execute("DELETE FROM dim_city WHERE city_slug = 'ville-sans-pays'")
            db_conn.commit()

    def test_dashboard_with_multiple_country_filters(self, client, db_conn):
        try:
            db_conn.execute(
                """
                INSERT INTO dim_country (country_name, country_slug)
                VALUES ('Canada', 'canada'), ('États-Unis', 'etats-unis'), ('France', 'france')
                ON CONFLICT (country_slug) DO UPDATE SET country_name = EXCLUDED.country_name
                """
            )
            db_conn.execute(
                """
                INSERT INTO app_setting (setting_key, setting_value)
                VALUES ('dashboard_settings', '{"countries":["Canada","United States","France"]}'::jsonb)
                ON CONFLICT (setting_key) DO UPDATE SET setting_value = EXCLUDED.setting_value
                """
            )
            db_conn.commit()

            response = client.get("/?countries_applied=1&country=Canada&country=France")

            assert response.status_code == 200
            html = response.get_data(as_text=True)
            assert "Canada" in html
            assert "France" in html
            assert "Boston" not in html
        finally:
            db_conn.execute("DELETE FROM app_setting WHERE setting_key = 'dashboard_settings'")
            db_conn.execute("DELETE FROM dim_country WHERE country_slug IN ('canada', 'etats-unis', 'france')")
            db_conn.commit()

    def test_dashboard_preserves_explicit_empty_country_selection(self, client):
        response = client.get("/?countries_applied=1")

        assert response.status_code == 200
        assert "Pays (0)" in response.get_data(as_text=True)

    def test_dashboard_preserves_explicit_empty_region_selection(self, client):
        response = client.get("/?regions_applied=1")

        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert "Régions (0)" in html
        assert 'class="dash-reset"' in html
        assert "data-chart-lazy='{\"datasets\": [], \"labels\": []}'" in html

    def test_saved_country_selection_filters_dashboard(self, client, db_conn):
        from werkzeug.security import generate_password_hash

        try:
            user_id = db_conn.execute(
                """
                INSERT INTO app_user (username, email, password_hash, role, is_approved)
                VALUES (%s, %s, %s, 'collaborateur', TRUE)
                RETURNING user_id
                """,
                ("dashboard-options", "dashboard-options@example.com", generate_password_hash("test")),
            ).fetchone()["user_id"]
            db_conn.execute(
                """
                INSERT INTO dim_country (country_name, country_slug)
                VALUES ('Canada', 'canada'), ('United States', 'united-states')
                ON CONFLICT (country_slug) DO NOTHING
                """
            )
            db_conn.commit()

            with client.session_transaction() as session:
                session["user_id"] = user_id

            response = client.post("/options/save", data={
                "api_key": "",
                "model": "gpt-4.1-mini",
                "dashboard_country": "Canada",
            })
            assert response.status_code == 302

            response = client.get("/")
            assert response.status_code == 200
            assert b"Montr" in response.data
            assert b"Boston" not in response.data
            assert b"Canada" in response.data
            assert b"United States" not in response.data
        finally:
            db_conn.execute("DELETE FROM app_setting WHERE setting_key IN ('dashboard_settings', 'mammouth_settings')")
            db_conn.execute("DELETE FROM dim_country WHERE country_slug IN ('canada', 'united-states')")
            db_conn.execute("DELETE FROM app_user WHERE username = 'dashboard-options'")
            db_conn.commit()

    def test_country_count_includes_selected_country_without_cities(self, client, db_conn):
        try:
            france_id = db_conn.execute(
                """
                INSERT INTO dim_country (country_name, country_slug)
                VALUES ('France', 'france')
                ON CONFLICT (country_slug) DO UPDATE SET country_name = EXCLUDED.country_name
                RETURNING country_id
                """
            ).fetchone()["country_id"]
            db_conn.execute(
                """
                INSERT INTO fact_country_population (country_id, time_id, year, population)
                VALUES (%s, 8, 2020, 68000000)
                ON CONFLICT (country_id, year) DO UPDATE SET population = EXCLUDED.population
                """,
                (france_id,),
            )
            db_conn.execute(
                """
                INSERT INTO dim_region (region_name, region_slug, country_name)
                VALUES ('Bretagne', 'bretagne', 'France')
                ON CONFLICT (region_slug) DO UPDATE SET country_name = EXCLUDED.country_name
                """
            )
            db_conn.execute(
                """
                INSERT INTO app_setting (setting_key, setting_value)
                VALUES ('dashboard_settings', '{"countries":["Canada","United States","France"]}'::jsonb)
                ON CONFLICT (setting_key) DO UPDATE SET setting_value = EXCLUDED.setting_value
                """
            )
            db_conn.commit()

            response = client.get("/")
            assert response.status_code == 200
            html = response.get_data(as_text=True)
            country_card = html.split('dashboard-metric--countries', 1)[1].split("</article>", 1)[0]
            assert "France" in country_card
            assert ">3<" in country_card or "\n            3\n" in country_card
            assert '"label": "France"' in html
            assert 'name="country" value="France" checked' in html
            assert 'value="Bretagne"' in html
            assert "Régions du dashboard" in html
        finally:
            db_conn.execute("DELETE FROM app_setting WHERE setting_key = 'dashboard_settings'")
            db_conn.execute("DELETE FROM dim_region WHERE region_slug = 'bretagne'")
            db_conn.execute("DELETE FROM dim_country WHERE country_slug = 'france'")
            db_conn.commit()


class TestGeoCoverage:
    def test_resolves_unknown_city_country_from_region(self, client, db_conn):
        from werkzeug.security import generate_password_hash

        try:
            user_id = db_conn.execute(
                """
                INSERT INTO app_user (username, email, password_hash, role, is_approved)
                VALUES ('geo-unknown', 'geo-unknown@example.com', %s, 'collaborateur', TRUE)
                RETURNING user_id
                """,
                (generate_password_hash("test"),),
            ).fetchone()["user_id"]
            db_conn.execute(
                """
                INSERT INTO dim_country (country_name, country_slug)
                VALUES ('Japon', 'japon')
                ON CONFLICT (country_slug) DO UPDATE SET country_name = EXCLUDED.country_name
                """
            )
            db_conn.execute(
                """
                INSERT INTO dim_region (region_name, region_slug, country_name)
                VALUES ('Kanagawa', 'kanagawa', 'Japon')
                ON CONFLICT (region_slug) DO UPDATE SET country_name = EXCLUDED.country_name
                """
            )
            db_conn.execute(
                """
                INSERT INTO dim_city (city_name, city_slug, region, country, source_file)
                VALUES ('Yokohama', 'yokohama-test', 'Kanagawa', 'Unknown', 'test')
                """
            )
            db_conn.commit()
            with client.session_transaction() as session:
                session["user_id"] = user_id

            response = client.get("/geo-coverage")

            assert response.status_code == 200
            html = response.get_data(as_text=True)
            assert "Yokohama" in html
            assert 'data-country="Japon"' in html
            assert ">Unknown<" not in html
            assert "/flags/countries/unknown.png" not in html
        finally:
            db_conn.execute("DELETE FROM dim_city WHERE city_slug = 'yokohama-test'")
            db_conn.execute("DELETE FROM dim_region WHERE region_slug = 'kanagawa'")
            db_conn.execute("DELETE FROM dim_country WHERE country_slug = 'japon'")
            db_conn.execute("DELETE FROM app_user WHERE username = 'geo-unknown'")
            db_conn.commit()

    def test_lists_all_dimension_countries_and_regions(self, client, db_conn):
        from werkzeug.security import generate_password_hash

        try:
            user_id = db_conn.execute(
                """
                INSERT INTO app_user (username, email, password_hash, role, is_approved)
                VALUES ('geo-coverage', 'geo-coverage@example.com', %s, 'collaborateur', TRUE)
                RETURNING user_id
                """,
                (generate_password_hash("test"),),
            ).fetchone()["user_id"]
            db_conn.execute(
                """
                INSERT INTO dim_country (country_name, country_slug)
                VALUES ('Canada', 'canada'), ('États-Unis', 'etats-unis'), ('France', 'france')
                ON CONFLICT (country_slug) DO UPDATE SET country_name = EXCLUDED.country_name
                """
            )
            db_conn.execute(
                """
                INSERT INTO dim_region (region_name, region_slug, country_name)
                VALUES ('Québec', 'quebec', 'Canada'),
                       ('Massachusetts', 'massachusetts', 'États-Unis'),
                       ('Bretagne', 'bretagne', 'France')
                ON CONFLICT (region_slug) DO UPDATE SET country_name = EXCLUDED.country_name
                """
            )
            db_conn.commit()

            with client.session_transaction() as session:
                session["user_id"] = user_id

            response = client.get("/geo-coverage")

            assert response.status_code == 200
            html = response.get_data(as_text=True)
            assert "Canada" in html
            assert "États-Unis" in html
            assert "France" in html
            assert "Bretagne" in html
            assert 'data-region="Bretagne" data-country="France"' in html
            assert "Générer 20 villes majeures" in html
        finally:
            db_conn.execute("DELETE FROM app_user WHERE username = 'geo-coverage'")
            db_conn.execute("DELETE FROM dim_region WHERE region_slug IN ('quebec', 'massachusetts', 'bretagne')")
            db_conn.execute("DELETE FROM dim_country WHERE country_slug IN ('canada', 'etats-unis', 'france')")
            db_conn.commit()

    def test_initial_reference_request_fetches_major_cities(self, client, db_conn, monkeypatch):
        import json
        from werkzeug.security import generate_password_hash

        captured = {}

        def fake_generate_city(api_key, model, city_input, prompt, **kwargs):
            captured["prompt"] = prompt
            return {
                "success": True,
                "reply": json.dumps([
                    {"city_name": "Rennes", "population": 225000, "rank": 1},
                    {"city_name": "Brest", "population": 140000, "rank": 2},
                ]),
            }

        monkeypatch.setattr("app.services.ai_service.load_settings", lambda: {"api_key": "test", "model": "test"})
        monkeypatch.setattr("app.services.ai_service.generate_city", fake_generate_city)

        try:
            user_id = db_conn.execute(
                """
                INSERT INTO app_user (username, email, password_hash, role, is_approved)
                VALUES ('geo-reference', 'geo-reference@example.com', %s, 'collaborateur', TRUE)
                RETURNING user_id
                """,
                (generate_password_hash("test"),),
            ).fetchone()["user_id"]
            db_conn.commit()
            with client.session_transaction() as session:
                session["user_id"] = user_id

            response = client.post("/geo-coverage/expand-ref", data={
                "country": "France",
                "region": "Bretagne",
            })

            assert response.status_code == 200
            assert response.get_json()["inserted"] == 2
            assert "20 villes les plus peuplées" in captured["prompt"]
            rows = db_conn.execute(
                "SELECT city_name, rank FROM ref_city WHERE country = 'France' AND region = 'Bretagne' ORDER BY rank"
            ).fetchall()
            assert [(row["city_name"], row["rank"]) for row in rows] == [("Rennes", 1), ("Brest", 2)]

            db_conn.execute(
                """
                INSERT INTO ref_city (city_name, region, country, population, rank)
                VALUES ('Los Angeles', 'Californie', 'États-Unis', 3800000, 1)
                """
            )
            db_conn.commit()
            captured.clear()

            alias_response = client.post("/geo-coverage/expand-ref", data={
                "country": "United States",
                "region": "California",
            })

            assert alias_response.status_code == 200
            assert "20 villes les plus peuplées" not in captured["prompt"]
            assert "los angeles" in captured["prompt"]
        finally:
            db_conn.execute("DELETE FROM ref_city WHERE country = 'France' AND region = 'Bretagne'")
            db_conn.execute("DELETE FROM ref_city WHERE country IN ('États-Unis', 'United States') AND region IN ('Californie', 'California')")
            db_conn.execute("DELETE FROM app_user WHERE username = 'geo-reference'")
            db_conn.commit()


class TestCityDirectory:
    def test_directory_loads(self, client):
        resp = client.get("/cities")
        assert resp.status_code == 200

    def test_directory_view_modes(self, client):
        for mode in ("large", "medium", "small", "compact"):
            resp = client.get(f"/cities?view={mode}")
            assert resp.status_code == 200

    def test_directory_invalid_view_falls_back(self, client):
        resp = client.get("/cities?view=INVALID")
        assert resp.status_code == 200


class TestPhotoSearch:
    def test_monument_matching_and_filtering(self, monkeypatch):
        from app.services import photo_search

        page = dict(title="Blessed Trinity Roman Catholic Church Buildings",
                    extract="Church in Buffalo", coordinates=[dict(lat=42.9325, lon=-78.834)],
                    original=dict(source="https://upload.wikimedia.org/wikipedia/commons/d/dc/Blessed_Trinity_Church.jpg"))
        pages = {"1": page}
        monkeypatch.setattr(photo_search, "_get", lambda *a, **kw: {"query": {"pages": pages}})
        find = photo_search.monument_image
        assert find("Blessed Trinity Church", "Buffalo", 42.9325, -78.834)
        # Parenthetical alternate name should still match cleanly
        assert find("Blessed Trinity Church (Historic Parish)", "Buffalo", 42.9325, -78.834)
        # Distant coordinates (>1.5 km) are rejected
        assert not find("Blessed Trinity Church", "Buffalo", 42.95, -78.834)
        # Wrong city is rejected
        assert not find("Blessed Trinity Church", "Chicago", None, None)
        # No city and no coordinates is rejected
        assert not find("Blessed Trinity Church", "", None, None)
        # Multiple matching pages pick the highest-scoring match instead of returning None
        pages["2"] = dict(page, title="Blessed Trinity Church")
        assert find("Blessed Trinity Church", "Buffalo", None, None)
        del pages["2"]
        # Non-photo boilerplate files (maps/logos/flags/SVGs) are rejected
        page["original"]["source"] = "https://upload.wikimedia.org/wikipedia/commons/a/ab/Buffalo_Map.jpg"
        assert not find("Blessed Trinity Church", "Buffalo", None, None)

    def test_monument_and_entities_resolve_via_wikidata_p18(self, monkeypatch):
        from app.services import photo_search

        def fake_get(url, **params):
            if "wikidata.org" in url and params.get("action") == "wbsearchentities":
                return {"search": [{"id": "Q5263510", "label": params["search"]}]}
            if "wikidata.org" in url and params.get("action") == "wbgetentities":
                return {"entities": {"Q5263510": {
                    "labels": {"en": {"value": "Des Moines City Hall"}},
                    "descriptions": {"en": {"value": "city hall in Des Moines, Iowa"}},
                    "claims": {
                        "P18": [{"mainsnak": {"datavalue": {"value": "Des Moines City Hall.jpg"}}}],
                        "P625": [{"mainsnak": {"datavalue": {"value": {"latitude": 41.5891, "longitude": -93.6161}}}}],
                    },
                }}}
            if "commons.wikimedia.org" in url and params.get("prop") == "imageinfo":
                return {"query": {"pages": {"1": {
                    "title": "File:Des Moines City Hall.jpg",
                    "imageinfo": [{
                        "url": "https://upload.wikimedia.org/wikipedia/commons/e/e0/Des_Moines_City_Hall.jpg",
                        "thumburl": "https://upload.wikimedia.org/wikipedia/commons/thumb/e/e0/Des_Moines_City_Hall.jpg/1280px-Des_Moines_City_Hall.jpg",
                        "width": 2848,
                        "height": 1846,
                        "descriptionurl": "https://commons.wikimedia.org/wiki/File:Des_Moines_City_Hall.jpg",
                    }],
                }}}}
            return {}

        monkeypatch.setattr(photo_search, "_get", fake_get)
        res = photo_search.monument_image("Des Moines City Hall (Municipal Building)", "Des Moines", 41.5882, -93.6152)
        assert res and res["title"] == "Des_Moines_City_Hall.jpg"
        assert photo_search.country_image("Canada")["title"] == "Des_Moines_City_Hall.jpg"
        assert photo_search.region_image("Iowa", "États-Unis")["title"] == "Des_Moines_City_Hall.jpg"
        assert photo_search.city_image("Des Moines", "Iowa", "États-Unis")["title"] == "Des_Moines_City_Hall.jpg"
        assert photo_search.event_image("Expo 67", year=1967, city="Montréal")["title"] == "Des_Moines_City_Hall.jpg"
        assert photo_search.person_image("René Lévesque", country="Canada")["title"] == "Des_Moines_City_Hall.jpg"
        assert photo_search.legend_image("La légende de la Chasse-galerie", country="Canada")["title"] == "Des_Moines_City_Hall.jpg"


class TestEntityRelations:
    def test_person_monument_matching_and_role_inference(self):
        from app.services.relation_service import (
            _infer_relation_type,
            _norm,
            _person_matches_architect_field,
            _person_mentions_monument_as_creator,
        )

        post_corpus = _norm(
            "George Browne Post est un architecte américain majeur. "
            "New York Stock Exchange Building, Equitable Life Building, Capitole de l'État du Wisconsin."
        )
        # Exact full name
        assert _person_matches_architect_field("George Browne Post", "George Browne Post", post_corpus, "Equitable Life Building")
        # Middle initial variant ("George B. Post & Sons")
        assert _person_matches_architect_field("George Browne Post", "George B. Post & Sons", post_corpus, "New York Stock Exchange Building")
        # First + Last without middle name
        assert _person_matches_architect_field("George Browne Post", "George Post", post_corpus, "Equitable Life Building")
        # Surname in firm name confirmed by monument in achievements
        assert _person_matches_architect_field("George Browne Post", "Post & Sons", post_corpus, "New York Stock Exchange Building")
        # Unrelated person is rejected
        assert not _person_matches_architect_field("Louis Riel", "George B. Post & Sons", _norm("Homme politique métis"), "New York Stock Exchange Building")
        # Reverse match when monument.architect is empty and achievements name the monument
        assert _person_mentions_monument_as_creator(post_corpus, post_corpus, "New York Stock Exchange Building", "")
        assert not _person_mentions_monument_as_creator(post_corpus, post_corpus, "New York Stock Exchange Building", "Someone Else")
        # Role inference
        assert _infer_relation_type("George B. Post", post_corpus) == "architect"
        assert _infer_relation_type("Gustave Eiffel (ingénieur)", _norm("Ingénieur français")) == "engineer"
        assert _infer_relation_type("Frédéric Auguste Bartholdi (sculpteur)", "") == "sculptor"
        assert _infer_relation_type("Frederick Law Olmsted", _norm("Architecte paysagiste américain")) == "landscape_architect"

    def test_monument_text_consulting_engineer_and_linkify(self):
        from app.services.relation_service import (
            _infer_relation_type,
            _norm,
            _person_matches_monument_text,
            linkify_monument_mentions,
        )

        mon_text = _norm(
            "The Equitable Life Assurance Building at 120 Broadway in Manhattan. "
            "Arthur Gilman and Edward H. Kendall designed the building, with George B. Post as a consulting engineer."
        )
        post_corpus = _norm("George Browne Post est un architecte américain majeur.")
        snippet = _person_matches_monument_text("George Browne Post", mon_text, post_corpus)
        assert snippet is not None
        assert _infer_relation_type("Arthur Gilman, Edward H. Kendall", post_corpus, local_context_norm=snippet) == "engineer"

        rendered = str(linkify_monument_mentions(
            "- Equitable Life Building, New York (1870) : premier immeuble de bureaux.",
            [{"monument_name": "Equitable Life Assurance Building", "monument_slug": "equitable-life-assurance-building"}],
            lambda slug: f"/monuments/{slug}",
        ))
        assert 'href="/monuments/equitable-life-assurance-building"' in rendered
        assert 'target="_blank"' in rendered
        assert "Equitable Life Building ↗</a>" in rendered

    def test_parse_achievements_items_splits_inline_bullets_and_extracts_ai_queries(self):
        from app.services.relation_service import parse_achievements_items

        text = (
            "- Equitable Life Building, New York (1870) : premier immeuble (détruit en 1912). "
            "- Western Union Telegraph Building, New York (1875) : l'un des premiers gratte-ciel (démoli en 1914). "
            "- New York World Building (Pulitzer Building), New York (1890) : siège du journal."
        )
        items = parse_achievements_items(
            text,
            [{"monument_name": "Equitable Life Assurance Building", "monument_slug": "equitable-life-assurance-building"}],
            [],
            lambda slug: f"/monuments/{slug}",
        )
        assert len(items) == 3
        assert items[0]["in_db"] is True
        assert items[0]["ai_monument_query"] == ""
        assert 'target="_blank"' in str(items[0]["html"])
        assert items[1]["in_db"] is False
        assert items[1]["ai_monument_query"] == "Western Union Telegraph Building, New York"
        assert items[2]["in_db"] is False
        assert items[2]["ai_monument_query"] == "New York World Building (Pulitzer Building), New York"

    def test_parse_achievements_items_matches_bilingual_monument_names(self):
        from app.services.relation_service import parse_achievements_items

        text = (
            "- Résidence de Cornelius Vanderbilt II, New York (1883, agrandie en 1893) : grande résidence. "
            "- Capitole de l'État du Wisconsin, Madison (1906-1917) : édifice gouvernemental."
        )
        related = [
            {"monument_name": "Cornelius Vanderbilt II House", "monument_slug": "cornelius-vanderbilt-ii-house"},
            {"monument_name": "Wisconsin State Capitol", "monument_slug": "wisconsin-state-capitol"},
        ]
        items = parse_achievements_items(text, related, [], lambda slug: f"/monuments/{slug}")
        assert len(items) == 2
        assert items[0]["in_db"] is True
        assert 'href="/monuments/cornelius-vanderbilt-ii-house"' in str(items[0]["html"])
        assert "Résidence de Cornelius Vanderbilt II ↗</a>" in str(items[0]["html"])
        assert items[1]["in_db"] is True
        assert 'href="/monuments/wisconsin-state-capitol"' in str(items[1]["html"])
        assert "Capitole de l&#39;État du Wisconsin ↗</a>" in str(items[1]["html"])

    def test_parse_achievements_items_handles_short_long_coarchitect_variants(self):
        from app.services.relation_service import parse_achievements_items

        text = (
            "- Opéra d'Odessa, Ukraine (1887).\n"
            "- Volkstheater de Vienne, Autriche (1889).\n"
            "- Conception de l'Opéra de Zurich (1891)."
        )
        related = [
            {
                "monument_name": "Théâtre d'opéra et de ballet d'Odessa",
                "monument_slug": "theatre-opera-ballet-odessa",
                "construction_year": 1887,
            },
            {
                "monument_name": "Deutsches Volkstheater (Vienne)",
                "monument_slug": "deutsches-volkstheater-vienne",
                "construction_year": 1889,
            },
        ]
        items = parse_achievements_items(text, related, [], lambda slug: f"/monuments/{slug}")
        assert len(items) == 3
        assert items[0]["in_db"] is True
        assert 'href="/monuments/theatre-opera-ballet-odessa"' in str(items[0]["html"])
        assert items[1]["in_db"] is True
        assert 'href="/monuments/deutsches-volkstheater-vienne"' in str(items[1]["html"])
        assert items[2]["in_db"] is False
        assert items[2]["ai_monument_query"] == "Opéra de Zurich"

    def test_generic_building_names_do_not_cross_match_different_cities(self):
        from app.services.relation_service import _match_monument_by_tokens

        quebec_court = [{"monument_id": 10, "monument_name": "Palais de Justice de Québec", "monument_slug": "palais-de-justice-de-quebec", "construction_year": 1871}]
        assert _match_monument_by_tokens("Palais de justice de Percé (Gaspé)", quebec_court) is None
        assert _match_monument_by_tokens("Palais de justice de Québec", quebec_court) is not None
        slovak_theater = [{"monument_id": 11, "monument_name": "Théâtre national slovaque", "monument_slug": "theatre-national-slovaque", "construction_year": 1886}]
        assert _match_monument_by_tokens("Théâtre national croate à Zagreb", slovak_theater) is None

    def test_parse_discovered_monuments_cross_checks_db_and_excludes_linked(self):
        from app.services.relation_service import parse_discovered_monuments

        raw = (
            "Equitable Life Assurance Building | New York, États-Unis | 1870 | Ingénieur | Déjà lié.\n"
            "St. Paul Building | New York, États-Unis | 1898 | Architecte | Gratteciel de 26 étages à Broadway.\n"
            "Prudential Building | Newark, États-Unis | 1892 | Architecte | Siège de la Prudential Insurance.\n"
        )
        related = [{"monument_id": 1, "monument_name": "Equitable Life Assurance Building", "monument_slug": "equitable-life"}]
        all_mons = related + [{"monument_id": 2, "monument_name": "St. Paul Building", "monument_slug": "st-paul-building"}]
        out = parse_discovered_monuments(raw, related, all_mons)
        assert len(out) == 2
        assert out[0]["name"] == "St. Paul Building"
        assert out[0]["in_db"] is True
        assert out[0]["monument_id"] == 2
        assert out[1]["name"] == "Prudential Building"
        assert out[1]["in_db"] is False
        assert out[1]["query"] == "Prudential Building, Newark, États-Unis"

    def test_monument_location_normalization_and_source_parsing(self):
        from app.services.relation_service import _norm_city, _norm_country, _parse_source_locations

        assert _norm_country("United States") == _norm_country("États-Unis")
        assert _norm_country("USA") == _norm_country("États-Unis")
        assert _norm_country("Austria") == _norm_country("Autriche")
        assert _norm_city("New York City") == _norm_city("New York")
        assert _norm_city("Vienna") == _norm_city("Vienne")
        assert _norm_city("Quebec City") == _norm_city("Québec")
        locs = _parse_source_locations(
            "MONUMENT_NAME = \"Test\"\n=== LIEUX ===\nNew York City, New York, United States, primary\n"
        )
        assert locs == [{"city_name": "New York City", "region": "New York", "country": "United States"}]

    def test_is_monument_creator_distinguishes_architects_from_historical_leaders(self):
        from app.services.relation_service import is_monument_creator, parse_achievements_event_items

        pierre_boucher = {
            "person_name": "Pierre Boucher",
            "summary": "Gouverneur de Trois-Rivières et fondateur de la seigneurie de Boucherville en Nouvelle-France.",
            "biography": "Colonisateur, diplomate et magistrat.",
        }
        george_post = {
            "person_name": "George Browne Post",
            "summary": "Architecte américain pionnier des gratte-ciel à New York.",
            "biography": "",
        }
        assert is_monument_creator(pierre_boucher, []) is False
        assert is_monument_creator(george_post, []) is True

        items = parse_achievements_event_items(
            "- Défense de Trois-Rivières, Trois-Rivières (1653) : commandement de la garnison.\n"
            "- Mission diplomatique en France, Paris (1661-1662) : représentation auprès de Louis XIV.",
            [],
            [{"event_id": 1, "event_name": "Défense de Trois-Rivières", "event_slug": "defense-trois-rivieres", "event_year": 1653}],
            lambda slug: f"/events/{slug}",
        )
        assert len(items) == 2
        assert items[0]["in_db"] is True
        assert 'href="/events/defense-trois-rivieres"' in str(items[0]["html"])
        assert items[1]["in_db"] is False
        assert "Mission diplomatique en France" in items[1]["ai_query"]

    def test_invention_and_creation_parsing_patents_subcategories_and_targets(self):
        from app.services.invention_service import build_patent_url, derive_period_label, parse_invention_text
        from app.services.creation_service import parse_creation_text
        from app.services.relation_service import detect_person_achievement_target

        inv = parse_invention_text("""INVENTION_NAME = "Téléphone"
INVENTION_DATE = "1876-03-07"
INVENTION_YEAR = 1876
INVENTOR = "Alexander Graham Bell"
INVENTION_CATEGORY = "communication"
INVENTION_LEVEL = 1

=== RÉSUMÉ ===
Appareil de transmission de la voix par fil électrique.

=== BREVETS ===
US174465 | USPTO | 1876-03-07 | Improvement in Telegraphy |

=== LIEUX ===
Boston, Massachusetts, États-Unis, primary
""")
        assert inv["invention_slug"] == "telephone"
        assert inv["period_label"] == "1800-1899"
        assert len(inv["patents"]) == 1
        assert inv["patents"][0]["patent_url"] == "https://patents.google.com/patent/US174465"
        assert build_patent_url("US 821,393") == "https://patents.google.com/patent/US821393"
        assert derive_period_label(1749) == "XVIIIe siècle (1700-1799)"

        cr = parse_creation_text("""CREATION_NAME = "The Dark Side of the Moon"
CREATION_YEAR = 1973
CREATOR = "Pink Floyd"
CREATION_CATEGORY = "musique"
CREATION_SUBCATEGORY = "album"
MOVEMENT_STYLE = "Rock progressif"
MEDIUM_OR_FORMAT = "Album LP"
LOCATION_KEPT = "Harvest Records"
CREATION_LEVEL = 1

=== RÉSUMÉ ===
Huitième album studio de Pink Floyd.

=== PISTES / PARTIES ===
- Speak to Me
- Breathe
- Time
- Money
""")
        assert cr["creation_slug"] == "the-dark-side-of-the-moon"
        assert cr["creation_category"] == "musique"
        assert cr["creation_subcategory"] == "album"
        assert cr["period_label"] == "1950-1999"
        assert "Time" in cr["tracklist_or_parts"]

        assert detect_person_achievement_target({"person_category": "culture_musique", "summary": "Compositeur baroque allemand (J.S. Bach)."}) == "creation"
        assert detect_person_achievement_target({"person_category": "culture_art", "summary": "Peintre impressionniste français (Claude Monet)."}) == "creation"
        assert detect_person_achievement_target({"person_category": "science", "summary": "Inventeur et ingénieur électricien détenteur de nombreux brevets."}) == "invention"
        assert detect_person_achievement_target({"person_category": "gouvernance", "summary": "Gouverneur de Trois-Rivières en Nouvelle-France."}) == "event"

    def test_numbered_musical_works_do_not_cross_match(self):
        from app.services.relation_service import parse_achievements_items

        beethoven_text = (
            "- Symphonie n° 3 en mi bémol majeur « Héroïque » (op. 55), Vienne (1804) : œuvre majeure.\n"
            "- Sonate pour piano n° 14 en ut dièse mineur « Clair de lune » (op. 27 n° 2), Vienne (1801) : sonate.\n"
            "- Fidelio (op. 72), Vienne (1805) : opéra.\n"
            "- Symphonie n° 5 en ut mineur (op. 67), Vienne (1808) : symphonie.\n"
            "- Symphonie n° 9 en ré mineur (op. 125), Vienne (1824) : symphonie avec chœur.\n"
            "- Missa Solemnis en ré majeur (op. 123), Vienne (1823) : messe solennelle."
        )
        db_creations = [{
            "monument_name": "Symphonie n° 9 en ré mineur, op. 125",
            "monument_slug": "symphonie-n-9-en-re-mineur-op-125",
            "construction_year": 1824,
        }]
        items = parse_achievements_items(beethoven_text, db_creations, [], lambda slug: f"/creations/{slug}")
        assert len(items) == 6
        assert items[0]["in_db"] is False  # Symphonie n° 3
        assert items[1]["in_db"] is False  # Sonate n° 14
        assert items[2]["in_db"] is False  # Fidelio
        assert items[3]["in_db"] is False  # Symphonie n° 5
        assert items[4]["in_db"] is True   # Symphonie n° 9
        assert items[5]["in_db"] is False  # Missa Solemnis

    def test_polymath_achievements_match_across_all_tables_and_classify_per_item(self):
        from app.services.relation_service import parse_person_achievements

        vinci_text = (
            "- La Joconde (Portrait de Mona Lisa), Florence (1503-1519) : tableau à l'huile sur panneau conservé au musée du Louvre.\n"
            "- La Cène, Milan (1495-1498) : fresque monumentale peinte sur le mur du réfectoire.\n"
            "- Vis aérienne, Milan (1487) : prototype de machine volante préfigurant l'hélicoptère.\n"
            "- Château de Chambord, Chambord (1519) : château royal à escalier à double révolution."
        )
        items = parse_person_achievements(
            vinci_text,
            default_target="monument",
            monuments=[],
            creations=[{"creation_name": "La Joconde", "creation_slug": "la-joconde", "creation_year": 1503}],
            inventions=[],
            events=[],
            url_builders={
                "monument": lambda s: f"/monuments/{s}",
                "creation": lambda s: f"/creations/{s}",
                "invention": lambda s: f"/inventions/{s}",
                "event": lambda s: f"/events/{s}",
            },
        )
        assert len(items) == 4
        assert items[0]["in_db"] is True
        assert items[0]["item_target"] == "creation"
        assert 'href="/creations/la-joconde"' in str(items[0]["html"])
        assert items[1]["in_db"] is False and items[1]["item_target"] == "creation"
        assert items[2]["in_db"] is False and items[2]["item_target"] == "invention"
        assert items[3]["in_db"] is False and items[3]["item_target"] == "monument"

    def test_generic_parenthetical_and_description_mentions_do_not_false_match(self):
        from app.services.relation_service import parse_person_achievements

        morricone_text = (
            "- Pour une poignée de dollars, Rome (1964) : bande originale du western spaghetti de Sergio Leone.\n"
            "- Le Bon, la Brute et le Truand, Rome (1966) : partition emblématique.\n"
            "- Mission, Londres (1986) : bande originale fusionnant musique liturgique.\n"
            "- Les Huit Salopards, Los Angeles (2015) : bande originale du western de Quentin Tarantino."
        )
        items = parse_person_achievements(
            morricone_text,
            default_target="creation",
            monuments=[],
            creations=[{"creation_name": "Le Bon, la Brute et le Truand (bande originale)", "creation_slug": "le-bon-la-brute-et-le-truand", "creation_year": 1966}],
            inventions=[],
            events=[],
            url_builders={
                "monument": lambda s: f"/monuments/{s}",
                "creation": lambda s: f"/creations/{s}",
                "invention": lambda s: f"/inventions/{s}",
                "event": lambda s: f"/events/{s}",
            },
        )
        assert len(items) == 4
        assert items[0]["in_db"] is False  # Pour une poignée de dollars
        assert items[1]["in_db"] is True   # Le Bon, la Brute et le Truand
        assert items[2]["in_db"] is False  # Mission
        assert items[3]["in_db"] is False  # Les Huit Salopards

    def test_monument_import_preserves_photo_and_skips_generic(self, client, db_conn, monkeypatch, tmp_path):
        from io import BytesIO
        from unittest.mock import Mock
        from PIL import Image
        from app.services import city_photos, monument_service, photo_search

        uid = db_conn.execute("""INSERT INTO app_user(username,email,password_hash,role,is_approved)
            VALUES('photo-test','monument@example.invalid','unused','editeur',true)
            RETURNING user_id""").fetchone()["user_id"]
        db_conn.commit()
        with client.session_transaction() as session:
            session["user_id"] = uid
        monkeypatch.setattr(monument_service, "MONUMENT_PHOTO_DIR", tmp_path)
        find = Mock(return_value=None)
        monkeypatch.setattr(photo_search, "monument_image", find)
        photo = BytesIO()
        Image.new("RGB", (640, 480), "teal").save(photo, format="JPEG")
        download = Mock(side_effect=[(b"bad", ".jpg"), (photo.getvalue(), ".jpg")])
        monkeypatch.setattr(city_photos, "download_web_image", download)
        text = """MONUMENT_NAME = "Blessed Trinity Church"
LATITUDE = 42.9325
LONGITUDE = -78.834
=== LIEUX ===
Buffalo, New York, États-Unis, primary"""

        def submit():
            return client.post("/monuments/import", data={"monument_text": text}).get_json()

        try:
            assert submit()["photo_status"] == "unmatched"
            find.assert_called_once_with("Blessed Trinity Church", "Buffalo", 42.9325, -78.834)
            download.assert_not_called()
            find.return_value = dict(url="original", thumb="thumb", source_page="source", title="Church")
            result = submit()
            assert result["photo_status"] == "imported"
            assert submit()["photo_status"] == "existing"
            assert find.call_count == 2
            rows = db_conn.execute("SELECT filename FROM dim_monument_photo WHERE monument_id=%s",
                                   (result["monument_id"],)).fetchall()
            assert len(rows) == 1
            assert (tmp_path / result["monument_slug"] / rows[0]["filename"]).read_bytes() == photo.getvalue()
        finally:
            db_conn.execute("DELETE FROM dim_monument WHERE created_by_user_id=%s", (uid,))
            db_conn.execute("DELETE FROM audit_log WHERE user_id=%s", (uid,))
            db_conn.execute("DELETE FROM app_user WHERE user_id=%s", (uid,))
            db_conn.commit()

    def test_annotation_keeps_place_when_relaxing_year(self, monkeypatch):
        from app.services import photo_search

        queries = []
        def search(query):
            queries.append(query)
            return []

        monkeypatch.setattr(photo_search, "_openverse", search)
        photo_search.geographic_images("Tacoma", label="Port de Tacoma (1918)", source="openverse")
        assert queries == ["Tacoma port 1918", "Tacoma port"]

    def test_tacoma_combines_sources_and_filters_licenses(self, monkeypatch):
        from app.services import photo_search

        def lookup(url, **params):
            if "openverse" in url:
                return {"results": [dict(url=f"https://example.org/{code}.jpg", license=code,
                                         foreign_landing_url="https://example.org/photo", source="flickr")
                                    for code in ("cc0", "pdm", "by", "by-nc", None)]}
            if "wikipedia" in url:
                assert params["titles"] == "Tacoma, Washington"
                assert params["redirects"] == 1
            return {"query": {"pages": {"1": {"title": "File:Tacoma.jpg", "imageinfo": [
                {"url": f"https://upload.wikimedia.org/Tacoma.jpg?utm_source={urlsplit(url).hostname}",
                 "width": 900, "height": 700, "descriptionurl": "https://commons.wikimedia.org/wiki/File:Tacoma.jpg"}
            ]}}}}

        from urllib.parse import urlsplit
        monkeypatch.setattr(photo_search, "_get", lookup)
        result = photo_search.geographic_images("Tacoma", "Washington", "États-Unis")
        assert not result["unavailable"]
        assert result["images"][0]["providers"] == ["wikipedia", "commons"]
        assert [i["license"] for i in result["images"][1:]] == ["cc0", "pdm"]

    def test_manual_search_keeps_other_sources_when_commons_fails(self, client, monkeypatch):
        from app.services import photo_search

        def lookup(url, **params):
            if "commons" in url:
                raise ValueError("busy")
            if "openverse" in url:
                return {"results": [dict(url="https://example.org/harbour.jpg", license="cc0",
                                         foreign_landing_url="https://example.org/photo",
                                         source="flickr", title=params["q"])]}
            return {}

        monkeypatch.setattr(photo_search, "_get", lookup)
        for root in ("cities/tacoma", "regions/washington", "countries/canada"):
            data = client.get(f"/{root}/annotations/manual-search?q=Tacoma+harbour").get_json()
            assert data["unavailable"] == ["commons"]
            assert data["images"][0]["title"] == "Tacoma harbour"


class TestCityDetail:
    def test_existing_city(self, client):
        resp = client.get("/cities/montreal")
        assert resp.status_code == 200
        assert "Montréal".encode() in resp.data or b"montreal" in resp.data.lower()

    def test_unknown_city_redirects(self, client):
        resp = client.get("/cities/nonexistent-city-xyz")
        assert resp.status_code in (302, 303)

    def test_city_detail_has_chart_data(self, client):
        resp = client.get("/cities/montreal")
        assert resp.status_code == 200
        # Chart payload is rendered as JSON in the template
        assert b"population" in resp.data.lower()


class TestCityDelete:
    def test_non_admin_cannot_delete_city(self, client, db_conn):
        from werkzeug.security import generate_password_hash

        try:
            user_id = db_conn.execute(
                """
                INSERT INTO app_user (username, email, password_hash, role, is_approved)
                VALUES ('city-editor', 'city-editor@example.com', %s, 'editeur', TRUE)
                RETURNING user_id
                """,
                (generate_password_hash("test"),),
            ).fetchone()["user_id"]
            db_conn.commit()
            with client.session_transaction() as session:
                session["user_id"] = user_id

            response = client.post("/cities/montreal/delete")

            assert response.status_code == 403
            assert db_conn.execute(
                "SELECT 1 FROM dim_city WHERE city_slug = 'montreal'"
            ).fetchone()
        finally:
            db_conn.execute("DELETE FROM app_user WHERE username = 'city-editor'")
            db_conn.commit()

    def test_admin_deletes_city_and_related_population(self, client, db_conn):
        from werkzeug.security import generate_password_hash

        try:
            user_id = db_conn.execute(
                """
                INSERT INTO app_user (username, email, password_hash, role, is_approved)
                VALUES ('city-admin', 'city-admin@example.com', %s, 'admin', TRUE)
                RETURNING user_id
                """,
                (generate_password_hash("test"),),
            ).fetchone()["user_id"]
            city_id = db_conn.execute(
                """
                INSERT INTO dim_city (city_name, city_slug, region, country, source_file)
                VALUES ('Ville à supprimer', 'ville-a-supprimer', 'Québec', 'Canada', 'test')
                RETURNING city_id
                """
            ).fetchone()["city_id"]
            db_conn.execute(
                """
                INSERT INTO fact_city_population (city_id, time_id, year, population, source_file)
                VALUES (%s, 8, 2020, 12345, 'test')
                """,
                (city_id,),
            )
            db_conn.commit()
            with client.session_transaction() as session:
                session["user_id"] = user_id

            response = client.post("/cities/ville-a-supprimer/delete")

            assert response.status_code == 302
            assert response.headers["Location"].endswith("/cities")
            assert db_conn.execute(
                "SELECT 1 FROM dim_city WHERE city_id = %s", (city_id,)
            ).fetchone() is None
            assert db_conn.execute(
                "SELECT 1 FROM fact_city_population WHERE city_id = %s", (city_id,)
            ).fetchone() is None
        finally:
            db_conn.execute("DELETE FROM dim_city WHERE city_slug = 'ville-a-supprimer'")
            db_conn.execute("DELETE FROM app_user WHERE username IN ('city-admin')")
            db_conn.commit()


class TestCompare:
    def test_compare_no_selection(self, client):
        resp = client.get("/compare")
        assert resp.status_code == 200

    def test_compare_with_cities(self, client):
        resp = client.get("/compare?city=montreal&city=calgary")
        assert resp.status_code == 200


class TestMap:
    def test_map_page(self, client):
        resp = client.get("/map")
        assert resp.status_code == 200

    def test_map_data_json(self, client):
        resp = client.get("/map/data")
        assert resp.status_code == 200
        data = resp.get_json()
        assert isinstance(data, list)
        assert len(data) >= 1  # at least one city with coordinates

    def test_map_time_travel(self, client):
        resp = client.get("/map/time-travel")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "years" in data
        assert "cities" in data


class TestSqlLab:
    def test_sql_lab_loads(self, client):
        resp = client.get("/sql-lab")
        assert resp.status_code == 200

    def test_sql_select_query(self, client):
        resp = client.post("/sql-lab", data={
            "query": "SELECT city_name FROM dim_city LIMIT 3",
        })
        # POST may redirect (303) or render inline (200)
        assert resp.status_code in (200, 302, 303)

    def test_sql_write_blocked_by_default(self, client):
        resp = client.post("/sql-lab", data={
            "query": "DELETE FROM dim_city WHERE city_slug = 'test'",
        })
        assert resp.status_code == 200
        # Should show an error / not execute the delete
        assert b"error" in resp.data.lower() or b"interdit" in resp.data.lower() or b"read" in resp.data.lower()


class TestDashboardPdf:
    def test_pdf_export(self, client, db_conn):
        from werkzeug.security import generate_password_hash

        try:
            user_id = db_conn.execute(
                """
                INSERT INTO app_user (username, email, password_hash, role, is_approved)
                VALUES ('dashboard-pdf', 'dashboard-pdf@example.com', %s, 'collaborateur', TRUE)
                RETURNING user_id
                """,
                (generate_password_hash("test"),),
            ).fetchone()["user_id"]
            db_conn.commit()
            with client.session_transaction() as session:
                session["user_id"] = user_id

            resp = client.get("/export/dashboard.pdf")
            assert resp.status_code == 200
            assert resp.content_type == "application/pdf"
            assert resp.data[:4] == b"%PDF"
        finally:
            db_conn.execute("DELETE FROM app_user WHERE username = 'dashboard-pdf'")
            db_conn.commit()


class TestCityPdf:
    def test_city_pdf_export(self, client):
        resp = client.get("/cities/montreal/export/pdf")
        assert resp.status_code == 200
        assert resp.content_type == "application/pdf"

    def test_city_pdf_unknown_redirects(self, client):
        resp = client.get("/cities/nonexistent/export/pdf")
        assert resp.status_code in (302, 303)


class TestAiProviders:
    def test_lab_suggestions(self, client, db_conn, monkeypatch):
        from unittest.mock import Mock
        from app.services import ai_service

        uid = db_conn.execute("""INSERT INTO app_user(username,email,password_hash,role,is_approved)
            VALUES('suggest-test','suggest@example.invalid','unused','admin',true)
            RETURNING user_id""").fetchone()["user_id"]
        db_conn.commit()
        with client.session_transaction() as session:
            session["user_id"] = uid
        monkeypatch.setattr(ai_service, "load_settings", lambda: {"api_key": "mock"})
        response = Mock(status_code=200)
        choice = {"message": {"content": "Iowa"}, "finish_reason": "stop"}
        response.json.return_value = {"choices": [choice]}
        post = Mock(return_value=response)
        monkeypatch.setattr(ai_service.requests, "post", post)
        data = dict(provider="openrouter", model="mock", country="États-Unis")
        try:
            for kind in ("region", "city", "country", "event", "person", "monument", "legend"):
                post.reset_mock()
                result = client.post("/ai-lab/suggest-" + kind, data=data).get_json()
                assert result["success"] and result["reply"] == "Iowa", (kind, result)
                post.assert_called_once()
                payload = post.call_args.kwargs["json"]
                assert payload["max_tokens"] == 1024 and payload["reasoning"]["effort"] == "low"
                if kind == "region":
                    assert "États-Unis" in payload["messages"][0]["content"]
            choice["finish_reason"] = "length"
            post.reset_mock()
            result = client.post("/ai-lab/suggest-region", data=data).get_json()
            assert not result["success"] and "1024" in result["error"]
            post.assert_called_once()
            client.post("/ai-lab/suggest-region", data=dict(data, provider="mammouth"))
            payload = post.call_args.kwargs["json"]
            assert payload["max_tokens"] == 50 and "reasoning" not in payload
        finally:
            db_conn.execute("DELETE FROM app_user WHERE user_id=%s", (uid,))
            db_conn.commit()

    def test_openrouter_steps_in_lab_and_regeneration(self, client, db_conn, monkeypatch):
        from unittest.mock import Mock
        from app.services import ai_service

        uid = db_conn.execute("""INSERT INTO app_user(username,email,password_hash,role,is_approved)
            VALUES('history-test','history@example.invalid','unused','admin',true)
            RETURNING user_id""").fetchone()["user_id"]
        db_conn.execute("INSERT INTO dim_country(country_name,country_slug) VALUES('Testland','testland')")
        db_conn.execute("""INSERT INTO dim_region(region_name,region_slug,country_name)
                           VALUES('Testregion','testregion','Testland')""")
        db_conn.commit()
        with client.session_transaction() as session:
            session["user_id"] = uid
        response = Mock(status_code=200)
        response.json.return_value = {"choices": [{"message": {"content": "incomplet"},
                                                   "finish_reason": "length"}]}
        post = Mock(return_value=response)
        monkeypatch.setattr(ai_service.requests, "post", post)
        monkeypatch.setattr(ai_service, "load_settings", lambda: {"api_key": "mock", "provider": "openrouter"})
        try:
            for path, fields in (
                ("/options/generate", dict(city_input="Testregion",
                                           prompt_text="Histoire de {CITY_INPUT}", max_tokens=2000)),
                ("/ai-lab/regen-step", dict(entity_type="city", slug="montreal")),
                ("/ai-lab/regen-step", dict(entity_type="region", slug="testregion")),
                ("/ai-lab/regen-step", dict(entity_type="country", slug="testland")),
                ("/countries/testland/regions-list/generate", {}),
                ("/countries/testland/regions-list/create-region", dict(region_name="Autre")),
            ):
                steps = (1, 2, 3) if "entity_type" in fields else (None,)
                for step in steps:
                    post.reset_mock()
                    data = dict(fields, provider="openrouter", model="mock")
                    if step is not None:
                        data["step"] = step
                    result = client.post(path, data=data)
                    assert result.json["success"] is False and "8000" in result.json["error"]
                    post.assert_called_once()
                    payload = post.call_args.kwargs["json"]
                    assert payload["max_tokens"] == 8000 and payload["reasoning"]["effort"] == "low"
            post.reset_mock()
            ai_service.generate_city("mock", "mock", "", "test", provider="mammouth",
                                     max_tokens=2000, lab_step=True)
            assert post.call_args.kwargs["json"]["max_tokens"] == 2000
        finally:
            db_conn.execute("DELETE FROM dim_region WHERE region_slug='testregion'")
            db_conn.execute("DELETE FROM dim_country WHERE country_slug='testland'")
            db_conn.execute("DELETE FROM app_user WHERE user_id=%s", (uid,))
            db_conn.commit()

    def test_city_population_requires_one_value_per_documented_year(self):
        import pytest
        from app.services.city_import import parse_stats_text

        text = 'CITY_NAME = "Cedar Rapids, Iowa, États-Unis"\nyears = [1860, 1990, 2020]\n'
        stats = parse_stats_text(text + 'population = [1830, 108854, 137710]')
        assert stats["years"] == [1860, 1990, 2020]
        assert stats["population"] == [1830, 108854, 137710]
        for values in ([1830, 108854], [1830, 108854, 137710, 137710]):
            with pytest.raises(ValueError, match="une population par année"):
                parse_stats_text(text + f"population = {values}")

    def test_lab_openrouter_output_and_usage(self, app, monkeypatch):
        from unittest.mock import Mock
        from app.services import ai_service

        usage = Mock()
        response = Mock(status_code=200)
        post = Mock(return_value=response)
        monkeypatch.setattr(ai_service.requests, "post", post)
        monkeypatch.setattr(ai_service, "add_tokens", usage)
        with app.app_context():
            for content, finish in [("", "length"), ("partiel", "length"), ("  ", "stop"),
                                    ("```python\n```", "stop"), (None, "content_filter")]:
                response.json.return_value = {
                    "choices": [{"message": {"content": content}, "finish_reason": finish}],
                    "usage": {"total_tokens": 2100},
                }
                result = ai_service.generate_city("mock", "model", "Laval", "{CITY_INPUT}",
                                                  provider="openrouter", lab_step=True)
                assert not result["success"] and "2100" in result["error"]
                usage.assert_called_with(2100, "openrouter")
            assert post.call_count == usage.call_count == 5
            assert post.call_args.kwargs["json"]["reasoning"]["effort"] == "low"
            response.json.return_value = {"choices": [{"message": {"content": [
                {"type": "reasoning", "text": "ignored"}, {"type": "text", "text": "Laval"}
            ]}}]}
            result = ai_service.chat_completion("mock", "model", "test", provider="openrouter", lab_step=True)
            assert result["success"] and result["reply"] == "Laval"
            ai_service.chat_completion("mock", "model", "test", provider="mammouth", lab_step=True)
            assert "reasoning" not in post.call_args.kwargs["json"]

    def test_healthz(self, client):
        resp = client.get("/healthz")
        assert resp.status_code == 200
        assert resp.data == b"ok"

    def test_model_lists_exclude_non_chat_models(self):
        from app.services.ai_service import _normalize_mammouth_models, _normalize_openrouter_models

        mammouth = _normalize_mammouth_models([
            {"id": "gpt-4.1-mini"}, {"id": "gpt-image-2"}, {"id": "text-embedding-3-small"},
            {"id": "gemini-nano-banana-3"},
        ])
        assert [m["id"] for m in mammouth] == ["gpt-4.1-mini"]

        openrouter = _normalize_openrouter_models([
            {"id": "openai/gpt-4.1-mini", "name": "GPT-4.1 Mini",
             "architecture": {"output_modalities": ["text"]},
             "pricing": {"prompt": "0.0000004", "completion": "0.0000016"}},
            {"id": "meta/llama:free", "name": "Llama", "architecture": {"output_modalities": ["text"]},
             "pricing": {"prompt": "0", "completion": "0"}},
            {"id": "google/image-gen", "name": "Img", "architecture": {"output_modalities": ["image"]}},
        ])
        assert [m["id"] for m in openrouter] == ["meta/llama:free", "openai/gpt-4.1-mini"]
        assert openrouter[0]["free"] is True
        assert "$0.4/$1.6" in openrouter[1]["label"]

    def test_chat_completion_404_is_readable(self, app, monkeypatch):
        from app.services import ai_service

        class FakeResponse:
            status_code = 404
            text = ""

            def json(self):
                return {"error": {"message": "model not found"}}

        monkeypatch.setattr(ai_service.requests, "post", lambda *a, **k: FakeResponse())
        with app.app_context():
            result = ai_service.chat_completion("key", "bad-model", "hi", provider="mammouth")
        assert result["success"] is False
        assert "bad-model" in result["error"]
        assert "Mammouth AI" in result["error"]
        assert "404 Client Error" not in result["error"]

    def test_provider_switch_per_request(self, client, db_conn, monkeypatch):
        from werkzeug.security import generate_password_hash
        from app.services import ai_service

        calls = []

        class FakeResponse:
            status_code = 200

            def json(self):
                return {"choices": [{"message": {"content": "Laval"}}], "usage": {"total_tokens": 7}}

        def fake_post(url, headers=None, json=None, timeout=None):
            calls.append({"url": url, "auth": headers["Authorization"], "model": json["model"]})
            return FakeResponse()

        monkeypatch.setattr(ai_service.requests, "post", fake_post)
        try:
            user_id = db_conn.execute(
                """
                INSERT INTO app_user (username, email, password_hash, role, is_approved)
                VALUES ('ai-providers', 'ai-providers@example.com', %s, 'collaborateur', TRUE)
                RETURNING user_id
                """,
                (generate_password_hash("test"),),
            ).fetchone()["user_id"]
            db_conn.commit()
            with client.session_transaction() as session:
                session["user_id"] = user_id

            resp = client.post("/options/save", data={
                "mammouth_api_key": "mm-key", "mammouth_model": "gpt-4.1-mini",
                "openrouter_api_key": "or-key", "openrouter_model": "openai/gpt-4.1-mini",
                "default_provider": "openrouter",
            })
            assert resp.status_code == 302

            # Default provider (OpenRouter) when the page does not specify one.
            resp = client.post("/ai-lab/suggest-city", data={})
            assert resp.get_json()["success"] is True
            # Explicit per-page override to Mammouth.
            resp = client.post("/ai-lab/suggest-city", data={"provider": "mammouth", "model": "claude-sonnet-4-6"})
            assert resp.get_json()["success"] is True

            assert calls[0]["url"].startswith("https://openrouter.ai/api/v1/")
            assert calls[0]["auth"] == "Bearer or-key"
            assert calls[0]["model"] == "openai/gpt-4.1-mini"
            assert calls[1]["url"].startswith("https://api.mammouth.ai/v1/")
            assert calls[1]["auth"] == "Bearer mm-key"
            assert calls[1]["model"] == "claude-sonnet-4-6"

            tokens = {
                row["setting_key"]: row["setting_value"]["tokens_used"]
                for row in db_conn.execute(
                    "SELECT setting_key, setting_value FROM app_setting "
                    "WHERE setting_key IN ('mammouth_settings', 'openrouter_settings')"
                ).fetchall()
            }
            assert tokens == {"mammouth_settings": 7, "openrouter_settings": 7}
        finally:
            db_conn.execute(
                "DELETE FROM app_setting WHERE setting_key IN "
                "('mammouth_settings', 'openrouter_settings', 'ai_settings', 'dashboard_settings')"
            )
            db_conn.execute("DELETE FROM app_user WHERE username = 'ai-providers'")
            db_conn.commit()
    def test_carto_key_from_options_reaches_map(self, client, db_conn):
        from werkzeug.security import generate_password_hash

        try:
            user_id = db_conn.execute(
                """
                INSERT INTO app_user (username, email, password_hash, role, is_approved)
                VALUES ('carto-key', 'carto-key@example.com', %s, 'collaborateur', TRUE)
                RETURNING user_id
                """,
                (generate_password_hash("test"),),
            ).fetchone()["user_id"]
            db_conn.commit()
            with client.session_transaction() as session:
                session["user_id"] = user_id

            assert 'data-carto-key=""' in client.get("/map").get_data(as_text=True)
            resp = client.post("/options/save", data={"carto_api_key": " carto-test-key "})
            assert resp.status_code == 302
            assert 'data-carto-key="carto-test-key"' in client.get("/map").get_data(as_text=True)
        finally:
            db_conn.execute("DELETE FROM app_setting WHERE setting_key IN ('map_settings', 'dashboard_settings')")
            db_conn.execute("DELETE FROM app_user WHERE username = 'carto-key'")
            db_conn.commit()