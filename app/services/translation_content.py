"""French editorial units and their read-only projections onto web contexts."""

from __future__ import annotations

import re
from collections import defaultdict
from copy import deepcopy
from pathlib import Path

from flask import current_app, g

from ..db import get_db
from .app_state import load_raw_document
from .city_import import get_city_fiche, parse_fiche_text
from .translations import prefetch, published, tr


_GEO = ("city", "region", "country")
_FIELDS = {
    "city": ("city_name",),
    "region": ("region_name",),
    "country": ("country_name",),
    "event": ("event_name", "description", "impact_population", "impact_migration"),
    "person": ("person_name", "summary", "biography", "achievements", "impact_population"),
    "monument": ("monument_name", "summary", "description", "history", "significance",
                 "architectural_style"),
    "legend": ("legend_name", "summary", "description", "history", "evidence"),
    "invention": ("invention_name", "summary", "description", "how_it_works", "impact_society"),
    "creation": ("creation_name", "summary", "description", "history", "significance",
                 "movement_style", "medium_or_format"),
}


def candidates(kind: str, country: str = "", region: str = "") -> list[tuple[int, str]]:
    """Match both constraints on the same attachment, including city-only links."""
    if kind not in _FIELDS:
        return []
    country, region = country.strip(), region.strip()
    conditions, params = [], []

    def match(country_col, region_col):
        parts = []
        for column, value in ((country_col, country), (region_col, region)):
            if value:
                parts.append(f"LOWER(TRIM({column})) = LOWER(?)")
                params.append(value)
        return " AND ".join(parts)

    if country or region:
        if kind == "city":
            conditions.append(match("e.country", "e.region"))
        elif kind == "region":
            conditions.append(match("e.country_name", "e.region_name"))
        elif kind == "country":
            if country:
                conditions.append("LOWER(TRIM(e.country_name)) = LOWER(?)")
                params.append(country)
            if region:
                conditions.append("""EXISTS (SELECT 1 FROM dim_region r
                    WHERE r.country_name = e.country_name AND LOWER(TRIM(r.region_name)) = LOWER(?))""")
                params.append(region)
        else:
            location = match("COALESCE(NULLIF(TRIM(l.country), ''), c.country)",
                             "COALESCE(NULLIF(TRIM(l.region), ''), c.region)")
            linked = f"""EXISTS (SELECT 1 FROM dim_{kind}_location l
                LEFT JOIN dim_city c ON c.city_id = l.city_id
                WHERE l.{kind}_id = e.{kind}_id AND {location})"""
            if kind == "legend":
                linked = f"({linked} OR ({match('e.country', 'e.region')}))"
            if kind == "person" and not region:
                linked = f"({linked} OR LOWER(?) IN (LOWER(e.birth_country), LOWER(e.death_country)))"
                params.append(country)
            conditions.append(linked)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    rows = get_db().execute(
        f"SELECT e.{kind}_id AS ident, e.{kind}_name AS label FROM dim_{kind} e"
        f"{where} ORDER BY e.{kind}_name, e.{kind}_id", params,
    ).fetchall()
    return [(r["ident"], r["label"]) for r in rows]


def _geography(kind, ident, slug):
    from ..routes import _build_region_periods_from_db, _parse_country_periods
    from .analytics import AnalyticsService

    db = get_db()
    if kind == "city":
        fiche = get_city_fiche(db, ident)
        periods = AnalyticsService().get_city_periods(slug, {})
    else:
        data = Path(current_app.root_path).parent / "data"
        raw = load_raw_document(kind, slug, "fiche",
                                fallback_path=data / f"{kind}_fiches" / f"{slug}.txt")
        fiche = {"sections": parse_fiche_text(raw)[1]} if raw else None
        if kind == "region":
            periods = _build_region_periods_from_db(db, ident, [])
        else:
            details = load_raw_document(kind, slug, "period_detail",
                                        fallback_path=data / "country_details" / f"{slug}.txt")
            periods = _parse_country_periods(details, []) if details else []
    annotations = db.execute(f"""
        SELECT a.annotation_id, a.annotation_label, p.year FROM fact_{kind}_population p
        JOIN dim_annotation a ON a.annotation_id = p.annotation_id
        WHERE p.{kind}_id = ? ORDER BY p.year""", (ident,)).fetchall()
    return {"fiche": fiche, "periods": periods, "annotations": [dict(a) for a in annotations]}


def _text(value):
    return (isinstance(value, str) and any(c.isalpha() for c in value)
            and not re.search(r"https?://|www\.|[\w.-]+@[\w.-]+", value, re.I))


def _fiche_fields(fiche):
    """Anonymous paragraphs/cells belong to the enclosing section, not numbered keys."""
    ids = {}
    if fiche.get("fiche_id"):
        rows = get_db().execute("""SELECT section_id, section_title
            FROM dim_city_fiche_section WHERE fiche_id = ?""", (fiche["fiche_id"],)).fetchall()
        for row in rows:
            title = row["section_title"]
            ids[title] = row["section_id"] if title not in ids else None
    for section in fiche.get("sections", []):
        title = section.get("title") or ""
        if re.search(r"\b(sources?|références?|bibliographie|crédits?|liens)\b", title, re.I):
            continue
        # Raw country/region documents have no section IDs; use their pictogram.
        token = section.get("section_id") or ids.get(title)
        if not token:
            token = "-".join(f"{ord(c):x}" for c in (section.get("emoji") or "")) or "general"
        prefix = f"fiche.{token}"
        yield f"{prefix}.title", section, "title"
        for block in section.get("blocks", []):
            if block.get("type") == "text":
                yield f"{prefix}.text", block, "value"
            elif block.get("type") == "bullets":
                items = block.get("items", [])
                for i in range(len(items)):
                    yield f"{prefix}.bullets", items, i
            elif block.get("type") == "table":
                headers = block.get("headers", [])
                for i in range(len(headers)):
                    yield f"{prefix}.headers", headers, i
                for row in block.get("rows", []):
                    for i, cell in enumerate(row):
                        if isinstance(cell, str) and not re.search(r"\d", cell):
                            yield f"{prefix}.cells", row, i


def _fields(kind, entity, detail):
    for key in _FIELDS[kind]:
        if key in entity:
            yield key, entity, key
    for photo in entity.get("photos", []) or detail.get(f"{kind}_photos", []):
        pid = photo.get(f"{kind}_photo_id") or photo.get("photo_id")
        if pid and photo.get("caption"):
            yield f"photo.{pid}.caption", photo, "caption"
    if not detail or kind not in _GEO:
        return
    yield from _fiche_fields(detail.get("fiche") or {})
    for period in detail.get("periods", []):
        # The country parser's period_detail_id is a list index, not a DB ID.
        pid = period.get("period_detail_id") if kind == "city" else None
        if not pid:
            pid = f"{period.get('start_year')}-{period.get('end_year')}"
        prefix = f"period.{pid}"
        for field in ("period_title", "summary_text"):
            if field in period:
                yield f"{prefix}.{field}", period, field
        for bullet in period.get("display_bullets", []):
            if bullet.get("text") == period.get("summary_text"):
                yield f"{prefix}.summary_text", bullet, "text"
            elif "text" in bullet:
                yield f"{prefix}.bullets", bullet, "text"
    for ann in detail.get("annotations", []):
        if ann.get("annotation_id") and ann.get("annotation_label"):
            yield f"annotation.{ann['annotation_id']}", ann, "annotation_label"


def _units(kind, entity, detail):
    groups = defaultdict(lambda: defaultdict(list))
    for key, owner, field in _fields(kind, entity, detail):
        if isinstance(owner, dict) and field not in owner:
            continue
        value = owner[field]
        if _text(value):
            groups[key][value.strip()].append((owner, field))
    for key, parts in groups.items():
        yield key, "\n".join(parts), parts


def sources(kind: str, ident: int) -> dict[str, str]:
    if kind not in _FIELDS:
        return {}
    db = get_db()
    row = db.execute(f"SELECT {kind}_slug, {', '.join(_FIELDS[kind])} "
                     f"FROM dim_{kind} WHERE {kind}_id = ?", (ident,)).fetchone()
    if not row:
        return {}
    entity = dict(row)
    photo_id = "photo_id" if kind in _GEO else f"{kind}_photo_id"
    entity["photos"] = [dict(p) for p in db.execute(
        f"SELECT {photo_id}, caption FROM dim_{kind}_photo WHERE {kind}_id = ? "
        f"AND caption IS NOT NULL ORDER BY {photo_id}", (ident,),
    ).fetchall()]
    detail = _geography(kind, ident, row[f"{kind}_slug"]) if kind in _GEO else {}
    return {key: text for key, text, _ in _units(kind, entity, detail)}


_FALLBACK = "Certaines sections ne sont pas encore traduites et sont affichées en français."
_STALE = "Certaines traductions sont antérieures aux dernières modifications du texte français."
WARNINGS = {"notice.fallback": _FALLBACK, "notice.stale": _STALE}


def _warn(message):
    message = tr("notice.stale" if message == _STALE else "notice.fallback", message)
    if message not in g.translation_warnings:
        g.translation_warnings.append(message)


def _apply(kind, ident, entity, detail=None):
    versions = published(kind, ident)
    for key, source, parts in _units(kind, entity, detail or {}):
        snapshot, target = versions.get(key, ("", ""))
        if not target.strip():
            _warn(_FALLBACK)
            continue
        if snapshot != source:
            _warn(_STALE)
        # Anonymous groups have no row IDs. Only reuse lines with a surviving
        # source match after a removal/reorder; never shift captions or cells.
        if len(parts) == 1 and not (key.startswith(("fiche.", "period.")) and "\n" in snapshot):
            replacements = {source: target}
        else:
            original, translated = snapshot.splitlines(), target.splitlines()
            replacements = dict(zip(original, translated)) if len(original) == len(translated) else {}
        for text, slots in parts.items():
            value = replacements.get(text)
            if not value or not value.strip():
                _warn(_FALLBACK)
                continue
            for owner, field in slots:
                owner[field] = str(value)


def _chart(context, old_name, new_name):
    by_year = {a["year"]: a["annotation_label"] for a in context.get("annotations", [])
               if a.get("annotation_label") and "year" in a}
    chart = context.get("chart_payload") or {}
    chart = chart.get("timeline", chart)
    for dataset in chart.get("datasets", []):
        if dataset.get("label") == old_name:
            dataset["label"] = new_name
    for group in [chart.get("annotations", [])] + [
        period.get("linked_annotations", []) for period in context.get("periods", [])
    ]:
        for item in group:
            if item.get("year") in by_year and item.get("label"):
                item["label"] = by_year[item["year"]]


def _linked_places(records):
    """Resolve display-only geographic names in bulk, never by ambiguous region alone."""
    countries, regions = defaultdict(list), defaultdict(list)
    prefetch("city", sorted({o["city_id"] for o in records if o.get("city_id") and o.get("matched_city_name")}))
    for obj in records:
        if obj.get("city_id") and obj.get("matched_city_name"):
            city = {"city_name": obj["matched_city_name"]}
            _apply("city", obj["city_id"], city)
            obj["matched_city_name"] = city["city_name"]
        for field in ("country", "country_name", "birth_country", "death_country"):
            if obj.get(field):
                countries[obj[field]].append((obj, field))
        if obj.get("country") and obj.get("region"):
            regions[obj["country"], obj["region"]].append((obj, "region"))
    for kind, slots in (("country", countries), ("region", regions)):
        if not slots:
            continue
        names = list(slots) if kind == "country" else sorted({r for _, r in slots})
        extra = ", country_name" if kind == "region" else ""
        rows = get_db().execute(
            f"SELECT {kind}_id, {kind}_name{extra} FROM dim_{kind} "
            f"WHERE {kind}_name IN ({','.join('?' for _ in names)})", names,
        ).fetchall()
        prefetch(kind, [row[f"{kind}_id"] for row in rows])
        for row in rows:
            key = row["country_name"] if kind == "country" else (row["country_name"], row["region_name"])
            if key not in slots:
                continue
            place = dict(row)
            _apply(kind, place[f"{kind}_id"], place)
            for owner, field in slots[key]:
                owner[field] = place[f"{kind}_name"]


def _by_slug(kind, rows, gallery=False):
    """Recent items, gallery and map points omit database IDs."""
    groups = defaultdict(list)
    for row in rows:
        slug = row.get("entity_slug") or row.get(f"{kind}_slug")
        if slug:
            groups[slug].append(row)
    if not groups:
        return
    extra, join = "", ""
    if gallery:
        photo_id = "photo_id" if kind in _GEO else f"{kind}_photo_id"
        extra = f", p.filename, p.{photo_id} AS pid"
        join = f"JOIN dim_{kind}_photo p ON p.{kind}_id = e.{kind}_id"
    matches = get_db().execute(
        f"SELECT e.{kind}_id AS ident, e.{kind}_slug AS slug{extra} FROM dim_{kind} e "
        f"{join} WHERE e.{kind}_slug IN ({','.join('?' for _ in groups)})", list(groups),
    ).fetchall()
    prefetch(kind, sorted({row["ident"] for row in matches}))
    name = f"{kind}_name"
    for match in matches:
        for row in groups[match["slug"]]:
            if gallery and row.get("filename") != match["filename"]:
                continue
            if name in row:
                _apply(kind, match["ident"], row)
                continue
            field = "description" if kind == "event" else "summary"
            projection = {name: row.get("entity_name"), field: row.get("description")}
            if gallery:
                projection["photos"] = [{"photo_id": match["pid"], "caption": row.get("caption")}]
            _apply(kind, match["ident"], projection)
            row["entity_name"] = projection[name]
            if gallery:
                row["caption"] = projection["photos"][0]["caption"]
            elif row.get("description"):
                row["description"] = projection[field]


def localize(context: dict) -> None:
    """Project only current, visible editorial fields onto request-local copies."""
    if not hasattr(g, "translation_warnings"):
        g.translation_warnings = []
    detail = None
    for kind in _FIELDS:
        entity = context.get(kind)
        if isinstance(entity, dict) and entity.get(f"{kind}_id"):
            detail = kind, entity[f"{kind}_id"]
            context["translation_target"] = detail
            break

    if g.get("locale", "fr") == "fr":
        return

    links = []
    if detail:
        kind, ident = detail
        name = f"{kind}_name"
        entity = context[kind] = dict(context[kind])
        old_name = entity.get(name)
        for field in ("photos", "locations"):
            if field in entity:
                entity[field] = deepcopy(entity[field])
        if kind in _GEO:
            for key in ("fiche", "periods", "annotations", "chart_payload", f"{kind}_photos"):
                if key in context:
                    context[key] = deepcopy(context[key])
        _apply(kind, ident, entity, context)
        if old_name:
            context["page_title"] = entity[name]
            if kind in _GEO:
                _chart(context, old_name, entity[name])
        if kind != "country":
            links.append(entity)
        links.extend(entity.get("locations", []))

    for kind in _FIELDS:
        plural = {"city": "cities", "country": "countries"}.get(kind, kind + "s")
        keys = [plural, f"city_{plural}"]
        if kind == "city":
            keys.extend(("growth_leaders", "decline_leaders", "peak_cities", "decline_cities"))
        for key in keys:
            rows = context.get(key)
            if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
                continue
            if f"{kind}_name" not in rows[0] or not (rows[0].get(f"{kind}_slug") or rows[0].get(f"{kind}_id")):
                continue
            context[key] = copies = [dict(row) for row in rows]
            prefetch(kind, sorted({r[f"{kind}_id"] for r in copies if r.get(f"{kind}_id")}))
            missing = []
            for row in copies:
                ident = row.get(f"{kind}_id")
                if ident:
                    _apply(kind, ident, row)
                else:
                    missing.append(row)
            _by_slug(kind, missing)
            if kind != "country":
                links.extend(copies)
    _linked_places(links)

    for key, category in (("items", "entity_type"), ("photos", "category")):
        rows = context.get(key)
        if isinstance(rows, list) and rows and isinstance(rows[0], dict) and "entity_slug" in rows[0]:
            context[key] = [dict(row) for row in rows]
            for kind in _FIELDS:
                _by_slug(kind, [r for r in context[key] if r.get(category) == kind], key == "photos")
    if context.get("map_payload"):
        payload = context["map_payload"] = deepcopy(context["map_payload"])
        _by_slug("city", payload.get("points", []))


if __name__ == "__main__":
    # python -m app.services.translation_content — isolated, no application DB.
    import sqlite3
    import unittest
    from unittest.mock import patch

    from flask import Flask

    class ContentTests(unittest.TestCase):
        def setUp(self):
            self.enterContext(Flask(__name__).test_request_context())
            g.locale = "en"
            g.translation_cache = {("en", "ui", 0): {}}
            self.db = sqlite3.connect(":memory:")
            self.db.row_factory = sqlite3.Row
            self.addCleanup(self.db.close)
            self.enterContext(patch(__name__ + ".get_db", return_value=self.db))

        def test_attached_cities_and_extraction(self):
            self.db.executescript("""
                CREATE TABLE dim_city(city_id, country, region);
                INSERT INTO dim_city VALUES (1,'Canada','Québec'),(2,'France','Centre');
                CREATE TABLE dim_event_location(event_id,city_id,country,region);
                INSERT INTO dim_event_location VALUES (3,1,NULL,NULL),(3,1,NULL,NULL),(3,2,NULL,NULL);
                CREATE TABLE dim_event(event_id,event_slug,event_name,description,
                    impact_population,impact_migration,source_text);
                INSERT INTO dim_event VALUES (3,'feu','Feu','Incendie',' ',NULL,'Crédit');
                CREATE TABLE dim_event_photo(event_photo_id,event_id,caption);
                INSERT INTO dim_event_photo VALUES (77,3,'Vue du port');
            """)
            self.assertEqual(candidates("event", "Canada", "Québec"), [(3, "Feu")])
            self.assertFalse(candidates("event", "Canada", "Centre"))
            self.assertEqual(sources("event", 3), {
                "event_name": "Feu", "description": "Incendie", "photo.77.caption": "Vue du port"})

        def test_detail_and_list(self):
            row = {"event_id": 4, "event_name": "Feu", "description": "Nouveau",
                   "impact_migration": "Départs", "photos": []}
            g.translation_cache["en", "event", 4] = {
                "event_name": ("Feu", "Fire"), "description": ("Ancien", "Old"),
                "photo.77.caption": ("Vue", "View")}
            context = {"event": row, "events": [row]}
            localize(context)
            self.assertEqual(context["page_title"], "Fire")
            self.assertEqual(context["events"][0]["description"], "Old")
            self.assertEqual(context["event"]["impact_migration"], "Départs")
            self.assertFalse(context["event"]["photos"])
            self.assertEqual(row["event_name"], "Feu")
            self.assertCountEqual(g.translation_warnings, [_STALE, _FALLBACK])
            g.locale = "fr"
            french = {"event": row}
            localize(french)
            self.assertEqual(french["translation_target"], ("event", 4))
            self.assertIs(french["event"], row)

        def test_edited_fiche_and_chart(self):
            g.translation_cache["en", "city", 1] = {
                "city_name": ("Rome", "Rome"), "annotation.5": ("Guerre", "War"),
                "fiche.9.bullets": ("Port\nVille", "Harbour\nTown")}
            block = {"type": "bullets", "items": ["Ville", "Parc"]}
            context = {"city": {"city_id": 1, "city_name": "Rome"},
                       "fiche": {"sections": [{"section_id": 9, "blocks": [block]}]},
                       "annotations": [{"year": 1914, "annotation_id": 5, "annotation_label": "Guerre"}],
                       "chart_payload": {"timeline": {"annotations": [{"year": 1914, "label": "Guerre"}]}}}
            localize(context)
            self.assertEqual(context["fiche"]["sections"][0]["blocks"][0]["items"], ["Town", "Parc"])
            self.assertEqual(block["items"], ["Ville", "Parc"])
            self.assertEqual(context["chart_payload"]["timeline"]["annotations"][0]["label"], "War")

    unittest.main()
