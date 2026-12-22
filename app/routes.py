from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from flask import Blueprint, Response, current_app, flash, g, jsonify, redirect, render_template, request, session, url_for

from .services.analytics import AnalyticsService, SqlExecutionError
from .services.app_state import delete_raw_document, load_raw_document
from .services.city_import import (
    _resolve_duplicate_slug,
    _resolve_import_location,
    delete_city_fiche,
    fetch_and_save_city_photo,
    get_city_fiche,
    import_city_fiche,
    import_city_periods,
    import_city_stats,
    import_country_stats,
    parse_country_stats_text,
    parse_fiche_text,
    save_country_details_file,
    save_country_fiche_file,
    import_region_stats,
    parse_region_stats_text,
    import_region_periods,
    save_region_details_file,
    save_region_fiche_file,
    parse_period_details_text,
    parse_region_period_details_text,
    fetch_and_save_region_photo,
    fetch_and_save_region_flag,
    parse_stats_text,
    save_period_details_file,
    save_uploaded_photo,
    upsert_time_dimension,
)
from .services.pdf_reports import build_city_pdf, build_dashboard_pdf
from .services.auth import admin_required, collaborator_required, editor_required, login_required
from .services.audit import contribution_stats, log_action
from .services.photo_search import geographic_images

web = Blueprint("web", __name__)


_UNKNOWN_COUNTRY_NAMES = {"", "-", "unknown", "inconnu", "n/a", "na", "none", "null"}


def _is_dashboard_country_name(value: object) -> bool:
    return isinstance(value, str) and value.strip().casefold() not in _UNKNOWN_COUNTRY_NAMES


def _dashboard_country_options() -> list[dict[str, str]]:
    from .db import get_db
    from .services.city_import import _COUNTRY_ISO2

    connection = get_db()
    dimension_names = [row["country_name"].strip() for row in connection.execute(
        "SELECT country_name FROM dim_country ORDER BY LOWER(country_name), country_name"
    ).fetchall() if _is_dashboard_country_name(row["country_name"])]
    city_names = [row["country"].strip() for row in connection.execute(
        "SELECT DISTINCT country FROM dim_city WHERE country IS NOT NULL ORDER BY country"
    ).fetchall() if _is_dashboard_country_name(row["country"])]
    city_name_by_iso = {
        _COUNTRY_ISO2[name]: name for name in city_names if name in _COUNTRY_ISO2
    }

    options: list[dict[str, str]] = []
    used_values: set[str] = set()
    for label in dimension_names:
        value = city_name_by_iso.get(_COUNTRY_ISO2.get(label), label)
        if value not in used_values:
            options.append({"value": value, "label": label})
            used_values.add(value)
    for name in city_names:
        if name not in used_values:
            options.append({"value": name, "label": name})
    return options


def _apply_dashboard_country_selection(filters: dict) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    from .services.app_state import load_json_setting

    options = _dashboard_country_options()
    settings = load_json_setting("dashboard_settings", {"countries": None})
    selected_values = settings.get("countries")
    if selected_values is None:
        selected_values = [option["value"] for option in options]
    else:
        selected_values = [str(country) for country in selected_values]

    selected_options = [option for option in options if option["value"] in selected_values]
    if filters.get("country_selection_applied"):
        requested = set(filters.get("requested_countries", []))
        active_options = [option for option in selected_options if option["value"] in requested]
    elif filters.get("country"):
        active_options = [option for option in selected_options if option["value"] == filters["country"]]
    else:
        active_options = selected_options

    filters["country"] = None
    filters["countries"] = [option["value"] for option in active_options]
    filters["country_names"] = list(dict.fromkeys(
        name for option in active_options for name in (option["value"], option["label"])
    ))
    filters["country_labels"] = {
        name: option["label"] for option in active_options for name in (option["value"], option["label"])
    }
    filters["selected_country_count"] = len(active_options)
    return selected_options, active_options


def _dashboard_region_groups(country_options: list[dict[str, str]]) -> list[dict[str, object]]:
    from .db import get_db
    from .services.city_import import REGION_ALIASES

    if not country_options:
        return []

    labels = [option["label"] for option in country_options]
    rows = get_db().execute(
        """
        SELECT country_name, region_name
        FROM dim_region
        WHERE country_name = ANY(?)
        ORDER BY LOWER(country_name), LOWER(region_name), region_name
        """,
        (labels,),
    ).fetchall()
    regions_by_country: dict[str, list[dict[str, str]]] = {
        label: [] for label in labels
    }
    for row in rows:
        label = row["region_name"]
        regions_by_country[row["country_name"]].append({
            "label": label,
            "value": REGION_ALIASES.get(label, label),
        })

    return [
        {"country": option, "regions": regions_by_country[option["label"]]}
        for option in country_options
        if regions_by_country[option["label"]]
    ]


def _dashboard_photo_backgrounds(country_names: list[str]) -> dict[str, str]:
    from .db import get_db

    connection = get_db()
    static_root = Path(current_app.static_folder or "")
    queries = {
        "countries": ("SELECT c.country_slug AS slug, p.filename FROM dim_country_photo p JOIN dim_country c ON c.country_id = p.country_id WHERE c.country_name = ANY(?) ORDER BY RANDOM() LIMIT 20", "countries"),
        "regions": ("SELECT r.region_slug AS slug, p.filename FROM dim_region_photo p JOIN dim_region r ON r.region_id = p.region_id WHERE r.country_name = ANY(?) ORDER BY RANDOM() LIMIT 20", "regions"),
        "cities": ("SELECT c.city_slug AS slug, p.filename FROM dim_city_photo p JOIN dim_city c ON c.city_id = p.city_id WHERE c.country = ANY(?) ORDER BY RANDOM() LIMIT 20", "cities"),
        "events": ("SELECT e.event_slug AS slug, p.filename FROM dim_event_photo p JOIN dim_event e ON e.event_id = p.event_id JOIN dim_event_location l ON l.event_id = e.event_id WHERE l.country = ANY(?) ORDER BY RANDOM() LIMIT 20", "events"),
        "persons": ("SELECT e.person_slug AS slug, p.filename FROM dim_person_photo p JOIN dim_person e ON e.person_id = p.person_id JOIN dim_person_location l ON l.person_id = e.person_id WHERE l.country = ANY(?) ORDER BY RANDOM() LIMIT 20", "persons"),
        "monuments": ("SELECT e.monument_slug AS slug, p.filename FROM dim_monument_photo p JOIN dim_monument e ON e.monument_id = p.monument_id JOIN dim_monument_location l ON l.monument_id = e.monument_id WHERE l.country = ANY(?) ORDER BY RANDOM() LIMIT 20", "monuments"),
        "legends": ("SELECT e.legend_slug AS slug, p.filename FROM dim_legend_photo p JOIN dim_legend e ON e.legend_id = p.legend_id LEFT JOIN dim_legend_location l ON l.legend_id = e.legend_id WHERE e.legend_type = 'legende' AND COALESCE(l.country, e.country) = ANY(?) ORDER BY RANDOM() LIMIT 20", "legends"),
        "mysteries": ("SELECT e.legend_slug AS slug, p.filename FROM dim_legend_photo p JOIN dim_legend e ON e.legend_id = p.legend_id LEFT JOIN dim_legend_location l ON l.legend_id = e.legend_id WHERE e.legend_type = 'inexplique' AND COALESCE(l.country, e.country) = ANY(?) ORDER BY RANDOM() LIMIT 20", "legends"),
    }
    backgrounds: dict[str, str | None] = {}
    for key, (query, directory) in queries.items():
        rows = connection.execute(query, (country_names,)).fetchall() if country_names else []
        backgrounds[key] = next((
            f"images/{directory}/{row['slug']}/{row['filename']}"
            for row in rows
            if "flag" not in row["filename"].lower()
            and (static_root / "images" / directory / row["slug"] / row["filename"]).is_file()
        ), None)

    for key, (query, directory) in {
        "inventions": ("SELECT e.invention_slug AS slug, p.filename FROM dim_invention_photo p JOIN dim_invention e ON e.invention_id = p.invention_id ORDER BY RANDOM() LIMIT 20", "inventions"),
        "creations": ("SELECT e.creation_slug AS slug, p.filename FROM dim_creation_photo p JOIN dim_creation e ON e.creation_id = p.creation_id ORDER BY RANDOM() LIMIT 20", "creations"),
    }.items():
        rows = connection.execute(query).fetchall()
        backgrounds[key] = next((
            f"images/{directory}/{row['slug']}/{row['filename']}"
            for row in rows
            if (static_root / "images" / directory / row["slug"] / row["filename"]).is_file()
        ), None)

    annotation_rows = connection.execute(
        "SELECT photo_filename AS filename FROM dim_annotation WHERE photo_filename IS NOT NULL ORDER BY RANDOM() LIMIT 20"
    ).fetchall()
    backgrounds["annotations"] = next((
        f"images/annotations/{row['filename']}"
        for row in annotation_rows
        if (static_root / "images" / "annotations" / row["filename"]).is_file()
    ), None)
    fallback = backgrounds.get("cities") or "images/dashboard-cityscape.jpg"
    return {key: value or fallback for key, value in backgrounds.items()}


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------

@web.route("/login", methods=["GET", "POST"])
def login():
    if g.get("user"):
        return redirect(url_for("web.dashboard"))
    if request.method == "POST":
        from .services.auth import authenticate
        login_val = request.form.get("login", "").strip()
        password = request.form.get("password", "")
        user = authenticate(login_val, password)
        if user is None:
            flash("Identifiants invalides.", "error")
            return render_template("web/login.html", page_title="Connexion", login=login_val)
        if not user.get("is_approved"):
            flash("Votre compte est en attente d'approbation par un administrateur.", "warning")
            return render_template("web/login.html", page_title="Connexion", login=login_val)
        session.clear()
        session["user_id"] = user["user_id"]
        session.permanent = True
        g.user = user
        log_action("login", "user", user["user_id"], user["username"])
        flash(f"Bienvenue, {user['display_name'] or user['username']} !", "success")
        next_url = request.form.get("next") or url_for("web.dashboard")
        return redirect(next_url)
    return render_template("web/login.html", page_title="Connexion", login="")


@web.route("/logout")
def logout():
    log_action("logout", "user", g.user["user_id"] if g.get("user") else None, g.user["username"] if g.get("user") else None)
    session.clear()
    flash("Déconnecté.", "info")
    return redirect(url_for("web.dashboard"))


@web.route("/register", methods=["GET", "POST"])
def register():
    if g.get("user"):
        return redirect(url_for("web.dashboard"))
    if request.method == "POST":
        from .services.auth import create_user, get_db
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")
        password2 = request.form.get("password2", "")
        display_name = request.form.get("display_name", "").strip() or username
        errors = []
        if not username or len(username) < 3:
            errors.append("Le nom d'utilisateur doit contenir au moins 3 caractères.")
        if not email or "@" not in email:
            errors.append("Adresse email invalide.")
        if len(password) < 6:
            errors.append("Le mot de passe doit contenir au moins 6 caractères.")
        if password != password2:
            errors.append("Les mots de passe ne correspondent pas.")
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("web/register.html", page_title="Inscription",
                                   username=username, email=email, display_name=display_name)
        try:
            create_user(username=username, email=email, password=password,
                        role="lecteur", display_name=display_name, is_approved=False)
        except Exception:
            flash("Ce nom d'utilisateur ou email est déjà utilisé.", "error")
            return render_template("web/register.html", page_title="Inscription",
                                   username=username, email=email, display_name=display_name)
        log_action("register", "user", None, f"Nouvel utilisateur inscrit: {username}")
        flash("Compte créé ! Un administrateur doit approuver votre compte avant la connexion.", "success")
        return redirect(url_for("web.login"))
    return render_template("web/register.html", page_title="Inscription",
                           username="", email="", display_name="")


# ---------------------------------------------------------------------------
# Generic write-operation audit hook — REMOVED
# Explicit log_action() calls are placed directly in each write route
# for precise entity tracking.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Country period parsing helper
# ---------------------------------------------------------------------------

def _parse_country_periods(details_text: str, pop_data: list[dict]) -> list[dict]:
    """Parse a country details file into period dicts matching the city timeline format."""
    import re as _re

    pop_by_year: dict[int, int] = {r["year"]: r["population"] for r in pop_data}
    annotations_by_year: dict[int, dict] = {}
    for r in pop_data:
        if r.get("annotation_id"):
            annotations_by_year[r["year"]] = r

    # Period header: "YYYY[–-–]YYYY — TITLE" (em-dash separates range from title)
    HEADER_RE = _re.compile(
        r"^(\d{4}[\u2013\u2014\-]\d{4})\s*[\u2014\u2013]\s*(.+)$"
    )

    def _extract_emoji(value: str):
        """Return (icon, text) for a line."""
        stripped = value.strip()
        m = _re.match(r"^([^\w\s]+)\s*(.*)", stripped, flags=_re.UNICODE)
        if m:
            return m.group(1).strip(), m.group(2).strip()
        return "•", stripped

    def _flush(period, raw_items, summary_lines):
        if period is None:
            return
        summary = " ".join(summary_lines).strip()
        bullets = []
        seen: set[str] = set()
        for item in raw_items:
            item = item.strip().lstrip("- ").strip()
            if not item or item.lower().startswith("résumé"):
                continue
            icon, text = _extract_emoji(item)
            if not text or text in seen:
                continue
            seen.add(text)
            bullets.append({"icon": icon, "text": text})
        period["display_bullets"] = bullets
        period["summary_text"] = summary
        # Population range
        sy, ey = period["start_year"], period["end_year"]
        start_pop = None
        end_pop = None
        if sy is not None and ey is not None:
            # Closest year >= start_year in range
            candidates = [y for y in pop_by_year if sy <= y <= ey]
            if candidates:
                start_pop = pop_by_year[min(candidates)]
                end_pop = pop_by_year[max(candidates)]
        period["start_population"] = f"{start_pop:,}".replace(",", "\u202f") if start_pop else "n/a"
        period["end_population"] = f"{end_pop:,}".replace(",", "\u202f") if end_pop else "n/a"
        if start_pop and end_pop and start_pop > 0:
            pct = round((end_pop - start_pop) / start_pop * 100, 1)
            period["population_change_pct"] = pct
        else:
            period["population_change_pct"] = None
        # Linked annotations in range
        linked = []
        if sy is not None and ey is not None:
            for y, ann in sorted(annotations_by_year.items()):
                if sy <= y <= ey:
                    linked.append({"year": y, "label": ann.get("label", ""), "color": ann.get("color", "#ef6c3d"), "photoUrl": ""})
        period["linked_annotations"] = linked

    periods: list[dict] = []
    current: dict | None = None
    raw_items: list[str] = []
    summary_lines: list[str] = []
    in_summary = False

    for line in details_text.splitlines():
        stripped = line.strip()
        m = HEADER_RE.match(stripped)
        if m:
            _flush(current, raw_items, summary_lines)
            if current is not None:
                periods.append(current)
            range_label = m.group(1).replace("\u2013", "-").replace("\u2014", "-")
            year_parts = [int(y) for y in _re.findall(r"\d{4}", range_label)]
            current = {
                "period_range_label": range_label,
                "period_title": m.group(2).strip(),
                "start_year": year_parts[0] if year_parts else None,
                "end_year": year_parts[-1] if len(year_parts) >= 2 else (year_parts[0] if year_parts else None),
                "period_detail_id": len(periods),
            }
            raw_items = []
            summary_lines = []
            in_summary = False
            continue

        if current is None:
            continue  # Skip header stats block before first period

        if stripped.startswith("= "):
            in_summary = True
            rest = stripped[2:].strip()
            # Skip the "Résumé :" label itself
            if rest and not rest.lower().startswith("r\u00e9sum\u00e9"):
                summary_lines.append(rest)
            continue
        if stripped == "=":
            in_summary = True
            continue

        if in_summary:
            if stripped:
                summary_lines.append(stripped)
        else:
            if stripped:
                raw_items.append(stripped)

    _flush(current, raw_items, summary_lines)
    if current is not None:
        periods.append(current)

    # Add step index
    for i, p in enumerate(periods):
        p["step_index"] = i + 1
        p["step_total"] = len(periods)

    return periods


@web.route("/healthz")
def healthz() -> Response:
    """Lightweight liveness probe for Railway (no DB / template work)."""
    return Response("ok", mimetype="text/plain")


@web.route("/")
def dashboard() -> str:
    service = AnalyticsService()
    filters = service.normalize_filters(request.args)
    selected_options, active_options = _apply_dashboard_country_selection(filters)
    filter_options = service.get_filter_options()
    return render_template(
        "web/dashboard.html",
        page_title="Dashboard",
        contributions=contribution_stats(g.user["user_id"]) if g.get("user") else None,
        filters=filters,
        filter_options=filter_options,
        country_options=selected_options,
        active_country_options=active_options,
        region_groups=_dashboard_region_groups(active_options),
        dashboard_countries=active_options,
        dashboard_photos=_dashboard_photo_backgrounds(filters["country_names"]),
        metrics=service.get_dashboard_metrics(filters),
    )


@web.route("/charts")
def charts_page() -> str:
    service = AnalyticsService()
    filters = service.normalize_filters(request.args)
    selected_options, active_options = _apply_dashboard_country_selection(filters)
    filter_options = service.get_filter_options()
    return render_template(
        "web/charts.html",
        page_title="Graphiques",
        filters=filters,
        filter_options=filter_options,
        country_options=selected_options,
        active_country_options=active_options,
        region_groups=_dashboard_region_groups(active_options),
        metrics=service.get_dashboard_metrics(filters),
        growth_leaders=service.get_growth_leaders(filters),
        decline_leaders=service.get_decline_leader_cities(filters),
        peak_cities=service.get_peak_cities(filters),
        decline_cities=service.get_decline_cities(filters),
        chart_payload=service.get_dashboard_chart_payload(filters),
    )


@web.route("/export/dashboard.pdf")
@editor_required
def dashboard_pdf() -> Response:
    service = AnalyticsService()
    filters = service.normalize_filters(request.args)
    _apply_dashboard_country_selection(filters)
    pdf_bytes = build_dashboard_pdf(
        filters,
        service.get_dashboard_metrics(filters),
        service.get_growth_leaders(filters),
        service.get_peak_cities(filters),
        service.get_decline_cities(filters),
    )
    response = Response(pdf_bytes, mimetype="application/pdf")
    response.headers["Content-Disposition"] = "attachment; filename=ccs-dashboard.pdf"
    return response


# ---------------------------------------------------------------------------
#  Recent additions / Derniers ajouts
# ---------------------------------------------------------------------------

_RECENT_ENTITY_TYPES = {
    "city": {"emoji": "🏙️", "label": "Ville", "color": "#2563eb"},
    "event": {"emoji": "📅", "label": "Événement", "color": "#e67e22"},
    "person": {"emoji": "🧑", "label": "Personnage", "color": "#8e44ad"},
    "monument": {"emoji": "🏛️", "label": "Monument", "color": "#27ae60"},
    "invention": {"emoji": "💡", "label": "Invention", "color": "#d97706"},
    "creation": {"emoji": "🎨", "label": "Création", "color": "#9333ea"},
    "legend": {"emoji": "📜", "label": "Légende", "color": "#c0392b"},
    "country": {"emoji": "🌍", "label": "Pays", "color": "#16a085"},
    "region": {"emoji": "🗺️", "label": "Région", "color": "#2980b9"},
}


@web.route("/recent")
def recent_additions() -> str:
    from .db import get_db

    conn = get_db()
    category = request.args.get("category", "").strip()

    # Build UNION query across all entity types
    parts: list[str] = []
    params: list[object] = []

    entity_queries = [
        ("city", """
            SELECT 'city' AS entity_type, c.city_slug AS entity_slug,
                   c.city_name AS entity_name, c.country AS location_label,
                   NULL AS description,
                   c.created_at, c.updated_at,
                   COALESCE(au.display_name, au.username) AS created_by_name,
                   (SELECT p.filename FROM dim_city_photo p WHERE p.city_id = c.city_id AND p.is_primary = TRUE LIMIT 1) AS photo_filename
            FROM dim_city c
            LEFT JOIN app_user au ON au.user_id = c.created_by_user_id
        """),
        ("event", """
            SELECT 'event' AS entity_type, e.event_slug AS entity_slug,
                   e.event_name AS entity_name,
                   CAST(e.event_year AS TEXT) AS location_label,
                   e.description,
                   e.created_at, e.updated_at,
                   COALESCE(au.display_name, au.username) AS created_by_name,
                   (SELECT p.filename FROM dim_event_photo p WHERE p.event_id = e.event_id AND p.is_primary = TRUE LIMIT 1) AS photo_filename
            FROM dim_event e
            LEFT JOIN app_user au ON au.user_id = e.created_by_user_id
        """),
        ("person", """
            SELECT 'person' AS entity_type, p.person_slug AS entity_slug,
                   p.person_name AS entity_name,
                   p.person_category AS location_label,
                   p.summary AS description,
                   p.created_at, p.updated_at,
                   COALESCE(au.display_name, au.username) AS created_by_name,
                   (SELECT ph.filename FROM dim_person_photo ph WHERE ph.person_id = p.person_id AND ph.is_primary = TRUE LIMIT 1) AS photo_filename
            FROM dim_person p
            LEFT JOIN app_user au ON au.user_id = p.created_by_user_id
        """),
        ("monument", """
            SELECT 'monument' AS entity_type, m.monument_slug AS entity_slug,
                   m.monument_name AS entity_name,
                   m.monument_category AS location_label,
                   m.summary AS description,
                   m.created_at, m.updated_at,
                   COALESCE(au.display_name, au.username) AS created_by_name,
                   (SELECT ph.filename FROM dim_monument_photo ph WHERE ph.monument_id = m.monument_id AND ph.is_primary = TRUE LIMIT 1) AS photo_filename
            FROM dim_monument m
            LEFT JOIN app_user au ON au.user_id = m.created_by_user_id
        """),
        ("invention", """
            SELECT 'invention' AS entity_type, i.invention_slug AS entity_slug,
                   i.invention_name AS entity_name,
                   COALESCE(CAST(i.invention_year AS TEXT), i.invention_category) AS location_label,
                   i.summary AS description,
                   i.created_at, i.updated_at,
                   COALESCE(au.display_name, au.username) AS created_by_name,
                   (SELECT ph.filename FROM dim_invention_photo ph WHERE ph.invention_id = i.invention_id AND ph.is_primary = TRUE LIMIT 1) AS photo_filename
            FROM dim_invention i
            LEFT JOIN app_user au ON au.user_id = i.created_by_user_id
        """),
        ("creation", """
            SELECT 'creation' AS entity_type, cr.creation_slug AS entity_slug,
                   cr.creation_name AS entity_name,
                   COALESCE(CAST(cr.creation_year AS TEXT), cr.creation_category) AS location_label,
                   cr.summary AS description,
                   cr.created_at, cr.updated_at,
                   COALESCE(au.display_name, au.username) AS created_by_name,
                   (SELECT ph.filename FROM dim_creation_photo ph WHERE ph.creation_id = cr.creation_id AND ph.is_primary = TRUE LIMIT 1) AS photo_filename
            FROM dim_creation cr
            LEFT JOIN app_user au ON au.user_id = cr.created_by_user_id
        """),
        ("legend", """
            SELECT 'legend' AS entity_type, l.legend_slug AS entity_slug,
                   l.legend_name AS entity_name,
                   l.legend_category AS location_label,
                   l.summary AS description,
                   l.created_at, l.updated_at,
                   COALESCE(au.display_name, au.username) AS created_by_name,
                   (SELECT ph.filename FROM dim_legend_photo ph WHERE ph.legend_id = l.legend_id AND ph.is_primary = TRUE LIMIT 1) AS photo_filename
            FROM dim_legend l
            LEFT JOIN app_user au ON au.user_id = l.created_by_user_id
        """),
        ("country", """
            SELECT 'country' AS entity_type, co.country_slug AS entity_slug,
                   co.country_name AS entity_name,
                   NULL AS location_label,
                   NULL AS description,
                   co.created_at, co.updated_at,
                   COALESCE(au.display_name, au.username) AS created_by_name,
                   (SELECT ph.filename FROM dim_country_photo ph WHERE ph.country_id = co.country_id AND ph.is_primary = TRUE LIMIT 1) AS photo_filename
            FROM dim_country co
            LEFT JOIN app_user au ON au.user_id = co.created_by_user_id
        """),
        ("region", """
            SELECT 'region' AS entity_type, r.region_slug AS entity_slug,
                   r.region_name AS entity_name,
                   r.country_name AS location_label,
                   NULL AS description,
                   r.created_at, r.updated_at,
                   COALESCE(au.display_name, au.username) AS created_by_name,
                   (SELECT ph.filename FROM dim_region_photo ph WHERE ph.region_id = r.region_id AND ph.is_primary = TRUE LIMIT 1) AS photo_filename
            FROM dim_region r
            LEFT JOIN app_user au ON au.user_id = r.created_by_user_id
        """),
    ]

    for etype, sql in entity_queries:
        if category and category != etype:
            continue
        parts.append(f"({sql})")

    if not parts:
        parts = [f"({sql})" for _, sql in entity_queries]

    union_sql = " UNION ALL ".join(parts) + " ORDER BY created_at DESC NULLS LAST LIMIT 500"

    rows = conn.execute(union_sql, params).fetchall()

    # Photo subdirectory mapping
    _PHOTO_SUBDIRS = {
        "city": "cities", "event": "events", "person": "persons",
        "monument": "monuments", "invention": "inventions", "creation": "creations",
        "legend": "legends", "country": "countries", "region": "regions",
    }
    _DETAIL_ROUTES = {
        "city": "web.city_detail", "event": "web.event_detail",
        "person": "web.person_detail", "monument": "web.monument_detail",
        "invention": "web.invention_detail", "creation": "web.creation_detail",
        "legend": "web.legend_detail", "country": "web.country_detail",
        "region": "web.region_detail",
    }
    _SLUG_PARAMS = {
        "city": "city_slug", "event": "event_slug",
        "person": "person_slug", "monument": "monument_slug",
        "invention": "invention_slug", "creation": "creation_slug",
        "legend": "legend_slug", "country": "country_slug",
        "region": "region_slug",
    }

    items = []
    for r in rows:
        d = dict(r)
        et = d["entity_type"]
        slug = d["entity_slug"]
        fname = d.get("photo_filename")
        d["photo_path"] = f"images/{_PHOTO_SUBDIRS[et]}/{slug}/{fname}" if fname else None
        d["detail_url"] = url_for(_DETAIL_ROUTES[et], **{_SLUG_PARAMS[et]: slug})
        d["type_info"] = _RECENT_ENTITY_TYPES.get(et, {})
        items.append(d)

    # Count per category for filter badges
    count_row = conn.execute(
        "SELECT "
        "(SELECT COUNT(*) FROM dim_city) AS city_count, "
        "(SELECT COUNT(*) FROM dim_event) AS event_count, "
        "(SELECT COUNT(*) FROM dim_person) AS person_count, "
        "(SELECT COUNT(*) FROM dim_monument) AS monument_count, "
        "(SELECT COUNT(*) FROM dim_invention) AS invention_count, "
        "(SELECT COUNT(*) FROM dim_creation) AS creation_count, "
        "(SELECT COUNT(*) FROM dim_legend) AS legend_count, "
        "(SELECT COUNT(*) FROM dim_country) AS country_count, "
        "(SELECT COUNT(*) FROM dim_region) AS region_count"
    ).fetchone()
    counts = dict(count_row) if count_row else {}

    view_mode = request.args.get("view", "compact").strip().lower()
    if view_mode not in {"large", "medium", "small", "compact"}:
        view_mode = "compact"

    return render_template(
        "web/recent.html",
        page_title="Derniers ajouts",
        items=items,
        category=category,
        view_mode=view_mode,
        entity_types=_RECENT_ENTITY_TYPES,
        counts=counts,
    )


@web.route("/random/<entity>")
def random_entity(entity: str) -> Response:
    """Pick a random entity of the given type and redirect to its detail page."""
    import random as _random
    from .db import get_db

    entity = (entity or "").strip().lower()
    conf = {
        "city":     ("dim_city",     "city_slug",     "web.city_detail",     "city_slug"),
        "region":   ("dim_region",   "region_slug",   "web.region_detail",   "region_slug"),
        "country":  ("dim_country",  "country_slug",  "web.country_detail",  "country_slug"),
        "event":    ("dim_event",    "event_slug",    "web.event_detail",    "event_slug"),
        "person":   ("dim_person",   "person_slug",   "web.person_detail",   "person_slug"),
        "monument": ("dim_monument", "monument_slug", "web.monument_detail", "monument_slug"),
        "legend":   ("dim_legend",   "legend_slug",   "web.legend_detail",   "legend_slug"),
        "invention": ("dim_invention", "invention_slug", "web.invention_detail", "invention_slug"),
        "creation":  ("dim_creation",  "creation_slug",  "web.creation_detail",  "creation_slug"),
    }
    fallback = {
        "city": "web.city_directory", "region": "web.region_directory", "country": "web.country_directory",
        "event": "web.events_list", "person": "web.persons_list",
        "monument": "web.monuments_list", "legend": "web.legends_list",
        "invention": "web.inventions_list", "creation": "web.creations_list",
    }
    if entity not in conf:
        flash("Type d'entité inconnu pour l'aléatoire.", "error")
        return redirect(url_for("web.dashboard"))

    table, slug_col, route_name, arg_name = conf[entity]
    conn = get_db()
    try:
        rows = conn.execute(f"SELECT {slug_col} FROM {table} WHERE {slug_col} IS NOT NULL").fetchall()
    except Exception:
        conn.rollback()
        rows = []
    slugs = [r[slug_col] for r in rows if r[slug_col]]
    if not slugs:
        flash("Aucun élément disponible pour un tirage aléatoire.", "error")
        return redirect(url_for(fallback[entity]))
    return redirect(url_for(route_name, **{arg_name: _random.choice(slugs)}))


@web.route("/cities")
def city_directory() -> str:
    service = AnalyticsService()
    filters = service.normalize_filters(request.args)
    view_mode = request.args.get("view", "small").strip().lower()
    if view_mode not in {"large", "medium", "small", "compact"}:
        view_mode = "small"
    filter_options = service.get_filter_options()
    return render_template(
        "web/cities.html",
        page_title="City Directory",
        filters=filters,
        view_mode=view_mode,
        cities=service.get_city_directory(filters),
        countries=filter_options["countries"],
        regions=filter_options["regions"],
    )


@web.route("/cities/<city_slug>")
def city_detail(city_slug: str) -> str:
    service = AnalyticsService()
    filters = service.normalize_filters(request.args)
    city = service.get_city_detail(city_slug, filters)
    if city is None:
        flash("Ville introuvable dans la base analytique.", "error")
        return redirect(url_for("web.city_directory"))

    from .db import get_db
    fiche = get_city_fiche(get_db(), city["city_id"])
    # Population validation status
    try:
        _val_row = get_db().execute(
            "SELECT population_validated FROM dim_city WHERE city_id = ?", (city["city_id"],)
        ).fetchone()
        city["population_validated"] = _val_row["population_validated"] if _val_row else False
    except Exception:
        get_db().rollback()
        city["population_validated"] = False
    try:
        pop_sources = [dict(r) for r in get_db().execute(
            "SELECT year, population, source_label, source_url FROM fact_city_population "
            "WHERE city_id = ? ORDER BY year", (city["city_id"],)
        ).fetchall()]
    except Exception:
        get_db().rollback()
        pop_sources = []

    from .services.city_photos import get_city_photos, count_missing_photos
    conn = get_db()
    city_photos = get_city_photos(conn, city_slug)
    missing_photos_count = count_missing_photos(conn, "city", city_slug)

    from .services.event_service import get_events_for_city, CATEGORY_LABELS, CATEGORY_EMOJIS
    city_events = get_events_for_city(conn, city["city_id"])

    from .services.person_service import get_persons_for_city
    from .services.person_service import CATEGORY_LABELS as PERSON_CATEGORY_LABELS
    from .services.person_service import CATEGORY_EMOJIS as PERSON_CATEGORY_EMOJIS
    from .services.relation_service import (
        get_city_monuments,
        get_city_persons,
        get_entity_person_suggestions,
        get_entity_suggestions,
    )
    city_persons = get_city_persons(conn, city["city_id"])
    all_persons_for_link = [
        dict(r) for r in conn.execute(
            "SELECT person_id, person_name, person_slug, birth_year, death_year FROM dim_person ORDER BY person_name ASC"
        ).fetchall()
    ]
    city_discovered_persons = get_entity_person_suggestions(
        conn, "city", city["city_id"], city_persons, all_persons_for_link
    )

    from .services.monument_service import CATEGORY_LABELS as MONUMENT_CATEGORY_LABELS
    from .services.monument_service import CATEGORY_EMOJIS as MONUMENT_CATEGORY_EMOJIS
    city_monuments = get_city_monuments(conn, city["city_id"])
    all_monuments_for_link = [
        dict(r) for r in conn.execute(
            "SELECT monument_id, monument_name, monument_slug, construction_year FROM dim_monument ORDER BY monument_name ASC"
        ).fetchall()
    ]
    city_discovered_monuments = get_entity_suggestions(
        conn, "city", city["city_id"], "monument", city_monuments, all_monuments_for_link
    )

    return render_template(
        "web/city_detail.html",
        page_title=city["city_name"],
        filters=filters,
        city=city,
        fiche=fiche,
        city_photos=city_photos,
        missing_photos_count=missing_photos_count,
        city_events=city_events,
        event_category_labels=CATEGORY_LABELS,
        event_category_emojis=CATEGORY_EMOJIS,
        city_persons=city_persons,
        person_category_labels=PERSON_CATEGORY_LABELS,
        person_category_emojis=PERSON_CATEGORY_EMOJIS,
        all_persons_for_link=all_persons_for_link,
        city_discovered_persons=city_discovered_persons,
        city_monuments=city_monuments,
        monument_category_labels=MONUMENT_CATEGORY_LABELS,
        monument_category_emojis=MONUMENT_CATEGORY_EMOJIS,
        all_monuments_for_link=all_monuments_for_link,
        city_discovered_monuments=city_discovered_monuments,
        periods=service.get_city_periods(city_slug, filters),
        annotations=service.get_city_annotations(city_slug, filters),
        chart_payload=service.get_city_chart_payload(city_slug, filters),
        pop_sources=pop_sources,
    )


@web.route("/cities/<city_slug>/delete", methods=["POST"])
@admin_required
def city_delete(city_slug: str) -> Response:
    """Delete a city and its related records and local files."""
    import shutil

    from .db import get_db

    conn = get_db()
    city = conn.execute(
        "SELECT city_id, city_name FROM dim_city WHERE city_slug = ?",
        (city_slug,),
    ).fetchone()
    if not city:
        flash("Ville introuvable.", "error")
        return redirect(url_for("web.city_directory"))

    try:
        conn.execute("DELETE FROM dim_city WHERE city_id = ?", (city["city_id"],))
        conn.commit()
    except Exception as exc:
        conn.rollback()
        flash(f"Erreur lors de la suppression de la ville : {exc}", "error")
        return redirect(url_for("web.city_detail", city_slug=city_slug))

    static_root = Path(current_app.static_folder or "")
    photo_dir = static_root / "images" / "cities" / city_slug
    if photo_dir.exists():
        shutil.rmtree(photo_dir)
    data_root = Path(current_app.root_path).parent / "data"
    delete_raw_document(
        "city", city_slug, "period_detail",
        fallback_path=data_root / "city_details" / f"{city_slug}.txt",
    )
    delete_raw_document(
        "city", city_slug, "fiche",
        fallback_path=data_root / "city_fiches" / f"{city_slug}.txt",
    )
    log_action("delete", "city", city_slug, f"Ville supprimée : {city['city_name']}")
    flash(f"Ville supprimée : {city['city_name']}.", "success")
    return redirect(url_for("web.city_directory"))


@web.route("/cities/<city_slug>/auto-assign", methods=["POST"])
@editor_required
def city_auto_assign(city_slug: str) -> Response:
    """Ask the AI to resolve the country + region (in French) of a city and
    update dim_city so it links properly to dim_country / dim_region."""
    from .db import get_db
    from .services.ai_service import load_settings, generate_city
    from .services.city_import import normalize_country_name_fr, normalize_region_name_fr, REGION_ALIASES
    import json as _json

    conn = get_db()
    row = conn.execute(
        "SELECT city_id, city_name, region, country FROM dim_city WHERE city_slug = ?",
        (city_slug,),
    ).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Ville introuvable."})

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})
    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")

    known_country = row["country"] if _is_dashboard_country_name(row["country"]) else ""
    known_region = row["region"] or ""
    hints = []
    if known_country:
        hints.append(f"pays supposé : « {known_country} »")
    if known_region:
        hints.append(f"région supposée : « {known_region} »")
    hint_txt = f" ({', '.join(hints)})" if hints else ""

    prompt = (
        f"Pour la ville « {row['city_name']} »{hint_txt}, détermine son pays et sa "
        f"région/état/province administrative principale.\n"
        f"Réponds UNIQUEMENT avec un JSON valide de la forme :\n"
        f'{{"country": "Nom du pays en français", "region": "Nom de la région en français"}}\n'
        f"Le pays et la région DOIVENT être écrits EN FRANÇAIS "
        f"(ex: \"Allemagne\" et non \"Germany\", \"Bavière\" et non \"Bavaria\", "
        f"\"États-Unis\" et non \"United States\"). "
        f"Si aucun nom français usuel n'existe (ex: régions du Japon), utilise la "
        f"translittération latine standard.\n"
        f"Aucune explication, aucun texte hors du JSON."
    )
    result = generate_city(api_key, model, "", prompt, max_tokens=200, temperature=0.1)
    if not result.get("success"):
        return jsonify({"success": False, "error": f"IA: {result.get('error', 'inconnu')}"})

    reply = (result.get("reply") or "").strip()
    # Strip markdown fences if any
    if reply.startswith("```"):
        reply = reply.split("\n", 1)[1] if "\n" in reply else reply
        reply = reply.rsplit("```", 1)[0].strip()
        if reply.lower().startswith("json"):
            reply = reply[4:].strip()
    try:
        parsed = _json.loads(reply)
    except Exception:
        return jsonify({
            "success": False,
            "error": f"Réponse IA non JSON : {reply[:120]}",
        })
    new_country_raw = str(parsed.get("country") or "").strip()
    new_region_raw = str(parsed.get("region") or "").strip()
    if not new_country_raw and not new_region_raw:
        return jsonify({"success": False, "error": "L'IA n'a proposé ni pays ni région."})

    new_country = normalize_country_name_fr(new_country_raw) or new_country_raw
    new_region = normalize_region_name_fr(new_region_raw) or new_region_raw
    # If the normalized name has a canonical French alias (e.g.
    # "British Columbia" → "Colombie-Britannique"), prefer that.
    for alias, canonical in REGION_ALIASES.items():
        if canonical == new_region:
            new_region = alias
            break

    updates: dict[str, str] = {}
    if new_country and new_country != row["country"]:
        updates["country"] = new_country
    if new_region and new_region != row["region"]:
        updates["region"] = new_region

    if not updates:
        return jsonify({
            "success": True,
            "unchanged": True,
            "country": row["country"],
            "region": row["region"],
            "messages": ["Aucun changement — les valeurs actuelles sont déjà correctes."],
        })

    try:
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [row["city_id"]]
        conn.execute(f"UPDATE dim_city SET {set_clause} WHERE city_id = ?", params)
        conn.commit()
    except Exception as exc:
        conn.rollback()
        return jsonify({"success": False, "error": f"Erreur DB : {exc}"})

    log_action(
        "update", "city", city_slug,
        f"Auto-assignation IA — {row['city_name']}",
        {"before": {"country": row["country"], "region": row["region"]}, "after": updates},
    )
    messages = []
    if "country" in updates:
        messages.append(f"Pays : « {row['country']} » → « {updates['country']} »")
    if "region" in updates:
        messages.append(f"Région : « {row['region']} » → « {updates['region']} »")
    return jsonify({
        "success": True,
        "country": updates.get("country", row["country"]),
        "region": updates.get("region", row["region"]),
        "messages": messages,
    })


@web.route("/cities/<city_slug>/export/pdf")
@editor_required
def city_detail_pdf(city_slug: str) -> Response:
    service = AnalyticsService()
    filters = service.normalize_filters(request.args)
    city = service.get_city_detail(city_slug, filters)
    if city is None:
        flash("Ville introuvable dans la base analytique.", "error")
        return redirect(url_for("web.city_directory"))
    pdf_bytes = build_city_pdf(
        city,
        filters,
        service.get_city_periods(city_slug, filters),
        service.get_city_annotations(city_slug, filters),
    )
    response = Response(pdf_bytes, mimetype="application/pdf")
    response.headers["Content-Disposition"] = f"attachment; filename={city_slug}.pdf"
    return response


@web.route("/countries")
def country_directory() -> str:
    import os
    from .db import get_db
    conn = get_db()
    view_mode = request.args.get("view", "small").strip().lower()
    if view_mode not in {"large", "medium", "small", "compact"}:
        view_mode = "small"
    rows = conn.execute(
        """
        WITH latest AS (
            SELECT country_id, MAX(year) AS year
            FROM fact_country_population
            GROUP BY country_id
        ),
        first_row AS (
            SELECT country_id, MIN(year) AS first_year
            FROM fact_country_population
            GROUP BY country_id
        ),
        peak AS (
            SELECT country_id,
                   population AS peak_population,
                   year AS peak_year
            FROM (
                SELECT country_id, year, population,
                       ROW_NUMBER() OVER (
                           PARTITION BY country_id
                           ORDER BY population DESC, year ASC
                       ) AS rn
                FROM fact_country_population
            ) ranked_peak
            WHERE rn = 1
        )
        SELECT
            dc.country_id,
            dc.country_name,
            dc.country_slug,
            dc.country_color,
            dc.population_validated,
            fcp.population AS latest_population,
            latest.year AS latest_year,
            peak.peak_population,
            peak.peak_year,
            first_row.first_year,
            dc.created_at AS entity_created_at,
            dc.updated_at AS entity_updated_at,
            COALESCE(au_c.display_name, au_c.username) AS created_by_name,
            COALESCE(au_u.display_name, au_u.username) AS updated_by_name
        FROM dim_country dc
        LEFT JOIN latest ON latest.country_id = dc.country_id
        LEFT JOIN fact_country_population fcp
            ON fcp.country_id = dc.country_id AND fcp.year = latest.year
        LEFT JOIN peak ON peak.country_id = dc.country_id
        LEFT JOIN first_row ON first_row.country_id = dc.country_id
        LEFT JOIN app_user au_c ON au_c.user_id = dc.created_by_user_id
        LEFT JOIN app_user au_u ON au_u.user_id = dc.updated_by_user_id
        ORDER BY dc.country_name
        """
    ).fetchall()
    countries = []
    for row in rows:
        r = dict(row)
        slug = r.get("country_slug") or ""
        flag_path = f"images/flags/countries/{slug}.png"
        flag_full = os.path.join(current_app.static_folder, flag_path.replace("/", os.sep))
        r["flag_path"] = flag_path if os.path.exists(flag_full) else "images/flags/countries/unknown.png"
        countries.append(r)
    return render_template(
        "web/countries.html",
        page_title="Annuaire des pays",
        view_mode=view_mode,
        countries=countries,
    )


@web.route("/countries/<country_slug>")
def country_detail(country_slug: str) -> str:
    import os, json
    from .db import get_db
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM dim_country WHERE country_slug = ?", (country_slug,)
    ).fetchone()
    if row is None:
        flash("Pays introuvable dans la base analytique.", "error")
        return redirect(url_for("web.country_directory"))
    country = dict(row)
    pop_rows = conn.execute(
        """
        SELECT year, population, is_key_year, annotation_id
        FROM fact_country_population
        WHERE country_id = ?
        ORDER BY year
        """,
        (country["country_id"],),
    ).fetchall()
    pop_data = [dict(r) for r in pop_rows]
    latest = max(pop_data, key=lambda r: r["year"]) if pop_data else {}
    peak = max(pop_data, key=lambda r: r["population"]) if pop_data else {}
    first = min(pop_data, key=lambda r: r["year"]) if pop_data else {}
    country["latest_population"] = latest.get("population")
    country["latest_year"] = latest.get("year")
    country["peak_population"] = peak.get("population")
    country["peak_year"] = peak.get("year")
    country["first_year"] = first.get("year")
    country["first_population"] = first.get("population")
    try:
        pop_sources = [dict(r) for r in conn.execute(
            "SELECT year, population, source_label, source_url FROM fact_country_population "
            "WHERE country_id = ? ORDER BY year", (country["country_id"],)
        ).fetchall()]
    except Exception:
        conn.rollback()
        pop_sources = []
    # Flag
    flag_path = f"images/flags/countries/{country_slug}.png"
    flag_full = os.path.join(current_app.static_folder, flag_path.replace("/", os.sep))
    country["flag_path"] = flag_path if os.path.exists(flag_full) else None
    # Primary photo
    photo_row = conn.execute(
        "SELECT filename FROM dim_country_photo "
        "WHERE country_id = ? AND is_primary = TRUE LIMIT 1",
        (country["country_id"],),
    ).fetchone()
    if not photo_row:
        photo_row = conn.execute(
            "SELECT filename FROM dim_country_photo "
            "WHERE country_id = ? ORDER BY photo_id LIMIT 1",
            (country["country_id"],),
        ).fetchone()
    country["photo_path"] = (
        f"images/countries/{country_slug}/{photo_row['filename']}" if photo_row else None
    )
    # Trend
    if len(pop_data) >= 2:
        delta = pop_data[-1]["population"] - pop_data[-2]["population"]
        country["trend_label"] = "En croissance" if delta > 0 else ("En décroissance" if delta < 0 else "Stable")
    else:
        country["trend_label"] = "Stable"
    # Chart payload
    years = [r["year"] for r in pop_data]
    populations = [r["population"] for r in pop_data]
    # Build indexed annotations for chart (same format as city/region)
    ann_chart_rows = conn.execute(
        """SELECT fcp.year, da.annotation_id, da.annotation_label, da.annotation_color,
                  da.annotation_type, da.photo_filename
           FROM fact_country_population fcp
           JOIN dim_annotation da ON da.annotation_id = fcp.annotation_id
           WHERE fcp.country_id = ?
           ORDER BY fcp.year""",
        (country["country_id"],),
    ).fetchall()
    default_band_width = 2
    if len(years) > 1:
        default_band_width = max(1, round((years[1] - years[0]) / 4))
    indexed_annotations = []
    for idx, row in enumerate(ann_chart_rows):
        photo_url = ""
        if row["photo_filename"]:
            photo_url = f"/static/images/annotations/{row['photo_filename']}"
        indexed_annotations.append({
            "id": f"annotation-{idx}",
            "year": row["year"],
            "label": row["annotation_label"],
            "color": row["annotation_color"] or "#ef6c3d",
            "type": row["annotation_type"],
            "xMin": row["year"] - default_band_width,
            "xMax": row["year"] + default_band_width,
            "photoUrl": photo_url,
        })
    chart_payload = {
        "labels": years,
        "datasets": [{
            "label": country["country_name"],
            "data": populations,
            "borderColor": country.get("country_color") or "#2f6fed",
            "backgroundColor": (country.get("country_color") or "#2f6fed") + "22",
            "fill": True,
            "tension": 0.3,
        }],
        "annotations": indexed_annotations,
    }
    # Fiche
    fiche_path = Path(current_app.root_path).parent / "data" / "country_fiches" / f"{country_slug}.txt"
    fiche = None
    raw_fiche = load_raw_document("country", country_slug, "fiche", fallback_path=fiche_path)
    if raw_fiche:
        _header, fiche_sections = parse_fiche_text(raw_fiche)
        if fiche_sections:
            fiche = {"raw_text": raw_fiche, "sections": [
                {"emoji": s.get("emoji", ""), "title": s.get("title", ""), "blocks": s.get("blocks", [])}
                for s in fiche_sections
            ]}
    # Details → periods
    details_path = Path(current_app.root_path).parent / "data" / "country_details" / f"{country_slug}.txt"
    periods: list[dict] = []
    details = None
    details = load_raw_document("country", country_slug, "period_detail", fallback_path=details_path)
    if details:
        # Enrich pop_data with annotation labels for period linking
        ann_rows = conn.execute(
            """
            SELECT fcp.year, da.annotation_label AS label, da.annotation_color AS color
            FROM fact_country_population fcp
            JOIN dim_annotation da ON da.annotation_id = fcp.annotation_id
            WHERE fcp.country_id = ?
            """,
            (country["country_id"],),
        ).fetchall()
        ann_by_year = {r["year"]: {"label": r["label"], "color": r["color"]} for r in ann_rows}
        # Merge annotation info into pop_data for parser
        pop_with_ann = [
            {**r, **(ann_by_year.get(r["year"], {}))}
            for r in pop_data
        ]
        periods = _parse_country_periods(details, pop_with_ann)
    # Annotations for the template
    ann_rows_tpl = conn.execute(
        """SELECT fcp.year, da.annotation_id, da.annotation_label, da.annotation_color,
                  da.annotation_type, da.photo_filename AS annotation_photo_filename
           FROM fact_country_population fcp
           JOIN dim_annotation da ON da.annotation_id = fcp.annotation_id
           WHERE fcp.country_id = ?
           ORDER BY fcp.year""",
        (country["country_id"],),
    ).fetchall()
    annotations = [dict(r) for r in ann_rows_tpl]
    # Country photos
    from .services.city_photos import get_country_photos, count_missing_photos
    country_photos = get_country_photos(conn, country_slug)
    missing_photos_count = count_missing_photos(conn, "country", country_slug)
    # Possible regions (cached list + DB cross-reference)
    possible_regions = _build_country_possible_regions(conn, country_slug, country["country_name"])
    # Monuments linked to this country
    from .services.monument_service import CATEGORY_EMOJIS as MON_CAT_EMOJIS
    from .services.relation_service import get_country_monuments
    country_monuments = get_country_monuments(conn, country["country_id"])
    all_monuments_for_link = [
        dict(r) for r in conn.execute(
            "SELECT monument_id, monument_name, construction_year FROM dim_monument ORDER BY monument_name ASC"
        ).fetchall()
    ]
    return render_template(
        "web/country_detail.html",
        page_title=country["country_name"],
        country=country,
        pop_data=pop_data,
        periods=periods,
        chart_payload=chart_payload,
        fiche=fiche,
        details=details,
        annotations=annotations,
        country_photos=country_photos,
        missing_photos_count=missing_photos_count,
        pop_sources=pop_sources,
        possible_regions=possible_regions,
        country_monuments=country_monuments,
        monument_category_emojis=MON_CAT_EMOJIS,
        all_monuments_for_link=all_monuments_for_link,
    )


def _build_country_possible_regions(conn, country_slug: str, country_name: str) -> dict:
    """Return {"has_list": bool, "regions": [{name, slug, flag_path, photo_path, image_path, exists}, ...]}."""
    import os
    from .services.country_regions import load_country_regions
    from .services.city_import import normalize_region_name_fr

    names = load_country_regions(country_slug)
    existing_rows = conn.execute(
        """SELECT r.region_name, r.region_slug,
                  (SELECT filename FROM dim_region_photo
                    WHERE region_id = r.region_id AND is_primary = TRUE
                    LIMIT 1) AS primary_photo,
                  (SELECT filename FROM dim_region_photo
                    WHERE region_id = r.region_id
                    ORDER BY photo_id LIMIT 1) AS any_photo
             FROM dim_region r
            WHERE r.country_name = ?""",
        (country_name,),
    ).fetchall()
    static_root = current_app.static_folder or ""

    def _rel_if_exists(rel: str) -> str | None:
        full = os.path.join(static_root, rel.replace("/", os.sep))
        return rel if os.path.exists(full) else None

    def _flag(slug: str) -> str | None:
        return _rel_if_exists(f"images/flags/regions/{slug}.png")

    def _photo(slug: str, filename: str | None) -> str | None:
        if not filename:
            return None
        return _rel_if_exists(f"images/regions/{slug}/{filename}")

    def _norm_key(name: str) -> str:
        return (normalize_region_name_fr(name) or name or "").strip().lower()

    existing_by_norm: dict[str, dict] = {}
    existing_by_slug: dict[str, dict] = {}
    for r in existing_rows:
        slug = r["region_slug"]
        entry = {
            "name": r["region_name"],
            "slug": slug,
            "flag_path": _flag(slug),
            "photo_path": _photo(slug, r["primary_photo"] or r["any_photo"]),
        }
        existing_by_norm[_norm_key(r["region_name"])] = entry
        existing_by_slug[slug] = entry

    result: list[dict] = []
    seen_norm_keys: set[str] = set()

    def _make_entry(name: str, existing: dict | None) -> dict:
        if existing:
            flag_path = existing["flag_path"]
            photo_path = existing["photo_path"]
            return {
                "name": existing["name"] or name,
                "slug": existing["slug"],
                "flag_path": flag_path,
                "photo_path": photo_path,
                "image_path": flag_path or photo_path,
                "exists": True,
            }
        return {
            "name": name,
            "slug": None,
            "flag_path": None,
            "photo_path": None,
            "image_path": None,
            "exists": False,
        }

    # Step 1: walk the JSON list first (desired order / user-curated names)
    if names:
        for name in names:
            nk = _norm_key(name)
            existing = existing_by_norm.get(nk)
            seen_norm_keys.add(nk)
            result.append(_make_entry(name, existing))

    # Step 2: append any dim_region rows NOT yet represented in the list
    # (e.g. regions created via geo-coverage expand-regions or other tools)
    for r in existing_rows:
        nk = _norm_key(r["region_name"])
        if nk in seen_norm_keys:
            continue
        seen_norm_keys.add(nk)
        result.append(_make_entry(r["region_name"], existing_by_slug[r["region_slug"]]))

    existing_count = sum(1 for r in result if r["exists"])
    missing_count = len(result) - existing_count
    return {
        "has_list": names is not None,
        "regions": result,
        "existing_count": existing_count,
        "missing_count": missing_count,
    }


def _sync_country_regions_json(conn, country_slug: str, country_name: str) -> None:
    """Keep the country_regions JSON file in sync with dim_region.

    After any operation that adds regions to dim_region (generate from country detail,
    geo-coverage expand-regions), call this so the JSON file reflects reality and the
    country detail page shows the correct "in base / to generate" counts.
    Any region already in the JSON keeps its position; new dim_region entries are appended.
    """
    from .services.country_regions import load_country_regions, save_country_regions
    from .services.city_import import normalize_region_name_fr

    def _norm_key(name: str) -> str:
        return (normalize_region_name_fr(name) or name or "").strip().lower()

    existing_json = load_country_regions(country_slug) or []
    json_keys: set[str] = {_norm_key(n) for n in existing_json}

    db_rows = conn.execute(
        "SELECT region_name FROM dim_region WHERE country_name = ? ORDER BY region_name",
        (country_name,),
    ).fetchall()

    merged = list(existing_json)
    for row in db_rows:
        nk = _norm_key(row["region_name"])
        if nk not in json_keys:
            merged.append(row["region_name"])
            json_keys.add(nk)

    save_country_regions(country_slug, merged)


# ------------------------------------------------------------------
#  Country -> Possible regions list (AI generated) + on-demand region creation
# ------------------------------------------------------------------

@web.route("/countries/<country_slug>/regions-list")
def country_regions_list(country_slug: str) -> Response:
    """Return the JSON payload for the possible-regions box (used to refresh via AJAX)."""
    from .db import get_db
    conn = get_db()
    row = conn.execute(
        "SELECT country_name FROM dim_country WHERE country_slug = ?", (country_slug,)
    ).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Pays introuvable."})
    payload = _build_country_possible_regions(conn, country_slug, row["country_name"])
    return jsonify({"success": True, **payload})


@web.route("/countries/<country_slug>/regions-list/generate", methods=["POST"])
@editor_required
def country_regions_list_generate(country_slug: str) -> Response:
    """Ask Mammouth to enumerate the main regions/provinces/states of the country."""
    from .db import get_db
    from .services.ai_service import load_settings, generate_city
    from .services.country_regions import parse_regions_reply, save_country_regions
    from .services.city_import import normalize_region_name_fr

    conn = get_db()
    row = conn.execute(
        "SELECT country_name FROM dim_country WHERE country_slug = ?", (country_slug,)
    ).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Pays introuvable."})
    country_name = row["country_name"]

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})
    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")

    prompt = (
        "Tu es un expert en géographie administrative.\n"
        f"Liste TOUTES les régions administratives principales du pays « {country_name} » "
        "(provinces, états, régions ou divisions équivalentes de premier niveau).\n"
        "RÈGLES DE NOMMAGE (à respecter strictement) :\n"
        "- Utilise le nom officiel EN FRANÇAIS quand il existe (ex: « Bavière » et non « Bayern » ou « Bavaria »).\n"
        "- N'inclus PAS le préfixe administratif : jamais « Département de », « Departamento de », "
        "« Province de », « Region of », « État de », « Estado de », « Provincia de », etc. "
        "Écris uniquement le nom propre de la région (ex: « Santa Cruz » et non « Departamento de Santa Cruz »; "
        "« Bavière » et non « État libre de Bavière »).\n"
        "- Si aucun nom français usuel n'existe (ex: régions du Japon, de Chine), utilise la translittération latine "
        "sans préfixe administratif.\n"
        "Réponds UNIQUEMENT avec un JSON valide de la forme :\n"
        '{"regions": ["Nom1", "Nom2", "Nom3"]}\n'
        "Aucune explication, aucun texte hors du JSON."
    )
    result = generate_city(api_key, model, country_name, prompt, max_tokens=1500, temperature=0.2, lab_step=True)
    if not result.get("success"):
        return jsonify({"success": False, "error": f"IA: {result.get('error', 'inconnu')}"})

    raw_regions = parse_regions_reply(result.get("reply") or "")
    if not raw_regions:
        return jsonify({"success": False, "error": "Réponse IA vide ou impossible à parser."})

    # Strip administrative prefixes and dedup after normalization so
    # "Departamento de Santa Cruz" collapses with any pre-existing "Santa Cruz".
    seen: set[str] = set()
    regions: list[str] = []
    for raw in raw_regions:
        norm = normalize_region_name_fr(raw)
        if not norm:
            continue
        key = norm.lower()
        if key in seen:
            continue
        seen.add(key)
        regions.append(norm)

    save_country_regions(country_slug, regions)
    log_action("regen", "country", country_slug,
               f"Liste des régions générée — {len(regions)} régions", {"model": model})
    payload = _build_country_possible_regions(conn, country_slug, country_name)
    return jsonify({"success": True, "count": len(regions), **payload})


@web.route("/countries/<country_slug>/regions-list", methods=["POST"])
@editor_required
def country_regions_list_save(country_slug: str) -> Response:
    """Persist a manually edited list of possible regions."""
    from .db import get_db
    from .services.country_regions import save_country_regions

    conn = get_db()
    row = conn.execute(
        "SELECT country_name FROM dim_country WHERE country_slug = ?", (country_slug,)
    ).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Pays introuvable."})

    data = request.get_json(silent=True) or {}
    regions = data.get("regions")
    if not isinstance(regions, list):
        return jsonify({"success": False, "error": "Champ 'regions' invalide."})
    save_country_regions(country_slug, [str(x) for x in regions])
    log_action("update", "country", country_slug,
               f"Liste des régions mise à jour — {len(regions)} régions")
    payload = _build_country_possible_regions(conn, country_slug, row["country_name"])
    return jsonify({"success": True, **payload})


@web.route("/countries/<country_slug>/regions-list/create-region", methods=["POST"])
@editor_required
def country_regions_list_create_region(country_slug: str) -> Response:
    """Run the full 3-step AI generation for a single region belonging to the country."""
    from .db import get_db
    from .services.ai_service import load_settings, generate_city, load_prompt

    region_name = (request.form.get("region_name") or "").strip()
    if not region_name:
        return jsonify({"success": False, "error": "Nom de région manquant."})

    conn = get_db()
    country_row = conn.execute(
        "SELECT country_name FROM dim_country WHERE country_slug = ?", (country_slug,)
    ).fetchone()
    if not country_row:
        return jsonify({"success": False, "error": "Pays introuvable."})
    country_name = country_row["country_name"]

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})
    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    prompt_input = f"{region_name}, {country_name}"
    messages: list[str] = []

    # --- Step 1: population + annotations ------------------------------------
    step1_prompt = load_prompt("region_data_step1.txt")
    if not step1_prompt:
        return jsonify({"success": False, "error": "Prompt region_data_step1.txt introuvable."})
    r1 = generate_city(api_key, model, prompt_input, step1_prompt, max_tokens=2000, lab_step=True)
    if not r1.get("success"):
        return jsonify({"success": False, "error": f"IA Step 1: {r1.get('error', 'inconnu')}"})
    stats_text = (r1.get("reply") or "").strip()
    stats_text = re.sub(r"^```(?:python)?\s*", "", stats_text, flags=re.IGNORECASE)
    stats_text = re.sub(r"\s*```$", "", stats_text)
    try:
        stats = parse_region_stats_text(stats_text)
    except ValueError as exc:
        return jsonify({"success": False, "error": f"Parsing Step 1: {exc}"})
    # Force country to the current one (AI may translate)
    stats["region_country"] = country_name
    try:
        region_id = import_region_stats(conn, stats)
        conn.commit()
    except Exception as exc:
        conn.rollback()
        return jsonify({"success": False, "error": f"DB Step 1: {exc}"})
    region_slug = stats["region_slug"]
    messages.append(
        f"Step 1 — {len(stats['years'])} années, {len(stats['annotations'])} annotations."
    )
    try:
        from scripts.export_regionstats_raw import export_all as _exp
        (Path(__file__).resolve().parent.parent / "regionstats_RAW.py").write_text(
            _exp(), encoding="utf-8"
        )
    except Exception:
        pass

    # --- Step 2: historical periods -----------------------------------------
    step2_prompt = load_prompt("region_data_step2.txt")
    if step2_prompt:
        r2 = generate_city(api_key, model, prompt_input, step2_prompt, max_tokens=4000, lab_step=True)
        if r2.get("success"):
            periods_text = (r2.get("reply") or "").strip()
            try:
                sections = parse_region_period_details_text(periods_text)
                if sections:
                    count = import_region_periods(conn, region_id, region_slug, sections)
                    save_region_details_file(region_slug, periods_text)
                    conn.commit()
                    messages.append(f"Step 2 — {count} périodes importées.")
                else:
                    messages.append("⚠️ Step 2 — aucune période détectée.")
            except Exception as exc:
                conn.rollback()
                messages.append(f"⚠️ Step 2: {exc}")
        else:
            messages.append(f"⚠️ IA Step 2: {r2.get('error', 'inconnu')}")

    # --- Step 3: fiche complète ---------------------------------------------
    step3_prompt = load_prompt("region_data_step3.txt")
    if step3_prompt:
        r3 = generate_city(api_key, model, prompt_input, step3_prompt, max_tokens=8000, lab_step=True)
        if r3.get("success"):
            fiche_text = (r3.get("reply") or "").strip()
            try:
                save_region_fiche_file(region_slug, fiche_text)
                messages.append("Step 3 — fiche complète sauvegardée.")
            except Exception as exc:
                messages.append(f"⚠️ Step 3: {exc}")
        else:
            messages.append(f"⚠️ IA Step 3: {r3.get('error', 'inconnu')}")

    # --- Flag + photo -------------------------------------------------------
    try:
        flag_path = fetch_and_save_region_flag(stats["region_name"], region_slug)
        if flag_path:
            messages.append(f"Drapeau téléchargé: {flag_path}")
        else:
            messages.append("⚠️ Drapeau introuvable (Wikimedia).")
    except Exception as exc:
        messages.append(f"⚠️ Drapeau: {exc}")
    try:
        photo_path = fetch_and_save_region_photo(
            conn, region_id, stats["region_name"], region_slug, country_name
        )
        conn.commit()
        if photo_path:
            messages.append(f"Photo téléchargée: {photo_path}")
    except Exception as exc:
        messages.append(f"⚠️ Photo: {exc}")

    log_action("regen", "region", region_slug,
               f"Création IA depuis pays {country_slug} — {stats['region_name']}",
               {"messages": messages, "model": model})
    # Keep the JSON list in sync so the country detail page reflects the new region
    try:
        _sync_country_regions_json(conn, country_slug, country_name)
    except Exception:
        pass
    payload = _build_country_possible_regions(conn, country_slug, country_name)
    return jsonify({
        "success": True,
        "region_slug": region_slug,
        "region_name": stats["region_name"],
        "messages": messages,
        **payload,
    })


# ------------------------------------------------------------------
#  Country Photo Library routes
# ------------------------------------------------------------------

@web.route("/countries/<country_slug>/photos/upload", methods=["POST"])
@editor_required
def country_photo_upload(country_slug: str) -> Response:
    from .db import get_db
    from .services.city_photos import save_country_photo_to_library
    conn = get_db()
    row = conn.execute("SELECT country_id FROM dim_country WHERE country_slug = ?", (country_slug,)).fetchone()
    if not row:
        flash("Pays introuvable.", "error")
        return redirect(url_for("web.country_directory"))
    files = request.files.getlist("photo_files")
    if not files or all(not f.filename for f in files):
        flash("Aucun fichier sélectionné.", "error")
        return redirect(url_for("web.country_detail", country_slug=country_slug))
    imported = 0
    for f in files:
        if not f.filename:
            continue
        result = save_country_photo_to_library(
            conn, row["country_id"], country_slug, f.read(), f.filename,
            attribution="Photo uploadée manuellement.",
        )
        if result["success"]:
            imported += 1
    flash(f"{imported} photo(s) ajoutée(s) à la bibliothèque.", "success")
    log_action("upload_photo", "country", country_slug, f"{imported} photo(s) uploadée(s) pour le pays {country_slug}")
    return redirect(url_for("web.country_detail", country_slug=country_slug))


@web.route("/countries/<country_slug>/photos/search")
def country_photo_search(country_slug: str) -> Response:
    from .db import get_db
    conn = get_db()
    row = conn.execute("SELECT country_name FROM dim_country WHERE country_slug = ?", (country_slug,)).fetchone()
    if not row:
        return jsonify({"error": "Pays introuvable.", "images": []})
    return jsonify(geographic_images(row["country_name"], query=request.args.get("q", "")))


@web.route("/countries/<country_slug>/photos/search-commons")
def country_photo_search_commons(country_slug: str) -> Response:
    from .db import get_db
    conn = get_db()
    row = conn.execute("SELECT country_name FROM dim_country WHERE country_slug = ?", (country_slug,)).fetchone()
    if not row:
        return jsonify({"error": "Pays introuvable.", "images": []})
    return jsonify(geographic_images(row["country_name"], source="commons"))


@web.route("/countries/<country_slug>/photos/import-web", methods=["POST"])
@editor_required
def country_photo_import_web(country_slug: str) -> Response:
    from .db import get_db
    from .services.city_photos import download_web_image, save_country_photo_to_library
    conn = get_db()
    row = conn.execute("SELECT country_id FROM dim_country WHERE country_slug = ?", (country_slug,)).fetchone()
    if not row:
        return jsonify({"error": "Pays introuvable.", "imported": 0})
    data = request.get_json(silent=True)
    if not data or not isinstance(data.get("images"), list):
        return jsonify({"error": "Aucune image.", "imported": 0})
    imported = 0
    for img in data["images"]:
        url = img.get("url", "")
        if not url:
            continue
        result = download_web_image(url)
        if not result:
            continue
        file_bytes, ext = result
        save_result = save_country_photo_to_library(
            conn, row["country_id"], country_slug, file_bytes, f"web-import{ext}",
            source_url=img.get("source_page", ""),
            attribution=img.get("attribution") or "Wikipedia/Wikimedia — vérifier les licences.",
            image_url=url,
        )
        if save_result["success"]:
            imported += 1
    if imported:
        log_action("upload_photo", "country", country_slug, f"{imported} photo(s) importée(s) depuis le web pour le pays {country_slug}")
    return jsonify({"imported": imported})


@web.route("/countries/<country_slug>/photos/<int:photo_id>/delete", methods=["POST"])
@editor_required
def country_photo_delete(country_slug: str, photo_id: int) -> Response:
    from .db import get_db
    from .services.city_photos import delete_country_photo_from_library
    conn = get_db()
    deleted = delete_country_photo_from_library(conn, photo_id, country_slug)
    if deleted:
        flash("Photo supprimée.", "success")
        log_action("delete_photo", "country", country_slug, f"Photo #{photo_id} supprimée du pays {country_slug}")
    else:
        flash("Photo introuvable.", "error")
    return redirect(url_for("web.country_detail", country_slug=country_slug))


@web.route("/countries/<country_slug>/photos/<int:photo_id>/primary", methods=["POST"])
@editor_required
def country_photo_set_primary(country_slug: str, photo_id: int) -> Response:
    from .db import get_db
    from .services.city_photos import set_country_photo_primary
    conn = get_db()
    row = conn.execute("SELECT country_id FROM dim_country WHERE country_slug = ?", (country_slug,)).fetchone()
    if not row:
        flash("Pays introuvable.", "error")
        return redirect(url_for("web.country_directory"))
    set_country_photo_primary(conn, photo_id, row["country_id"])
    flash("Photo principale mise à jour.", "success")
    log_action("update_photo", "country", country_slug, f"Photo #{photo_id} définie comme principale pour le pays {country_slug}")
    return redirect(url_for("web.country_detail", country_slug=country_slug))


# ------------------------------------------------------------------
#  Country Annotation routes
# ------------------------------------------------------------------

@web.route("/countries/<country_slug>/annotations/manual-search")
def country_annotation_manual_search(country_slug: str) -> Response:
    return _manual_photo_search()


@web.route("/countries/<country_slug>/annotations/<int:annotation_id>/photo/search")
def country_annotation_photo_search(country_slug: str, annotation_id: int) -> Response:
    from .db import get_db
    conn = get_db()
    country_row = conn.execute("SELECT country_name FROM dim_country WHERE country_slug = ?", (country_slug,)).fetchone()
    ann_row = conn.execute("SELECT annotation_label FROM dim_annotation WHERE annotation_id = ?", (annotation_id,)).fetchone()
    if not country_row or not ann_row:
        return jsonify({"error": "Introuvable.", "images": []})
    return jsonify(geographic_images(country_row["country_name"], label=ann_row["annotation_label"]))


@web.route("/countries/<country_slug>/annotations/<int:annotation_id>/photo/save", methods=["POST"])
@editor_required
def country_annotation_photo_save(country_slug: str, annotation_id: int) -> Response:
    from .db import get_db
    from .services.city_photos import save_annotation_photo_for_country
    conn = get_db()
    data = request.get_json(silent=True)
    if not data or not data.get("url"):
        return jsonify({"success": False, "error": "URL manquante."})
    result = save_annotation_photo_for_country(
        conn, annotation_id, data["url"], data.get("source_page", ""), country_slug=country_slug,
        attribution=data.get("attribution")
    )
    if result.get("success"):
        log_action("upload_photo", "annotation", str(annotation_id),
                   f"Photo d'annotation sauvegardée pour le pays {country_slug}, annotation #{annotation_id}")
    return jsonify(result)


@web.route("/countries/<country_slug>/annotations/<int:annotation_id>/photo/link", methods=["POST"])
@editor_required
def country_annotation_photo_link(country_slug: str, annotation_id: int) -> Response:
    from .db import get_db
    from .services.city_photos import link_existing_country_photo_to_annotation
    conn = get_db()
    data = request.get_json(silent=True)
    if not data or not data.get("photo_id"):
        return jsonify({"success": False, "error": "photo_id manquant."})
    result = link_existing_country_photo_to_annotation(conn, annotation_id, country_slug, int(data["photo_id"]))
    if result.get("success"):
        log_action("link_photo", "annotation", str(annotation_id),
                   f"Photo #{data['photo_id']} liée à l'annotation #{annotation_id} du pays {country_slug}")
    return jsonify(result)


@web.route("/countries/<country_slug>/annotations/years")
def country_annotation_years(country_slug: str) -> Response:
    from .db import get_db
    conn = get_db()
    rows = conn.execute(
        """SELECT fcp.year, fcp.annotation_id
           FROM fact_country_population fcp
           JOIN dim_country c ON c.country_id = fcp.country_id
           WHERE c.country_slug = ?
           ORDER BY fcp.year""",
        (country_slug,),
    ).fetchall()
    years = [{"year": r["year"], "has_annotation": r["annotation_id"] is not None} for r in rows]
    return jsonify({"years": years})


@web.route("/countries/<country_slug>/annotations", methods=["POST"])
@editor_required
def country_annotation_create(country_slug: str) -> Response:
    from .db import get_db
    conn = get_db()
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"success": False, "error": "Données manquantes."})
    label = (data.get("label") or "").strip()
    color = (data.get("color") or "red").strip()
    ann_type = (data.get("type") or "event").strip()
    year = data.get("year")
    if not label or not year:
        return jsonify({"success": False, "error": "Label et année requis."})
    try:
        year = int(year)
    except (ValueError, TypeError):
        return jsonify({"success": False, "error": "Année invalide."})
    pop_row = conn.execute(
        """SELECT fcp.country_pop_id, fcp.annotation_id
           FROM fact_country_population fcp
           JOIN dim_country c ON c.country_id = fcp.country_id
           WHERE c.country_slug = ? AND fcp.year = ?""",
        (country_slug, year),
    ).fetchone()
    if not pop_row:
        return jsonify({"success": False, "error": f"Année {year} introuvable pour ce pays."})
    if pop_row["annotation_id"]:
        return jsonify({"success": False, "error": f"L'année {year} a déjà une annotation."})
    cur = conn.execute(
        "INSERT INTO dim_annotation (annotation_label, annotation_color, annotation_type) VALUES (?, ?, ?)",
        (label, color, ann_type),
    )
    annotation_id = cur.lastrowid
    conn.execute(
        "UPDATE fact_country_population SET annotation_id = ? WHERE country_pop_id = ?",
        (annotation_id, pop_row["country_pop_id"]),
    )
    conn.commit()
    log_action("create", "annotation", str(annotation_id),
               f"Annotation créée pour le pays {country_slug}, année {year}: {label}")
    return jsonify({"success": True, "annotation_id": annotation_id})


@web.route("/countries/<country_slug>/annotations/<int:annotation_id>", methods=["PUT"])
@editor_required
def country_annotation_update(country_slug: str, annotation_id: int) -> Response:
    from .db import get_db
    conn = get_db()
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"success": False, "error": "Données manquantes."})
    label = (data.get("label") or "").strip()
    color = (data.get("color") or "").strip()
    ann_type = (data.get("type") or "").strip()
    new_year = data.get("year")
    if not label:
        return jsonify({"success": False, "error": "Label requis."})
    updates = ["annotation_label = ?"]
    params: list = [label]
    if color:
        updates.append("annotation_color = ?")
        params.append(color)
    if ann_type:
        updates.append("annotation_type = ?")
        params.append(ann_type)
    params.append(annotation_id)
    conn.execute(f"UPDATE dim_annotation SET {', '.join(updates)} WHERE annotation_id = ?", params)
    if new_year is not None:
        try:
            new_year = int(new_year)
        except (ValueError, TypeError):
            return jsonify({"success": False, "error": "Année invalide."})
        old_pop = conn.execute(
            """SELECT fcp.country_pop_id, fcp.year
               FROM fact_country_population fcp
               JOIN dim_country c ON c.country_id = fcp.country_id
               WHERE c.country_slug = ? AND fcp.annotation_id = ?""",
            (country_slug, annotation_id),
        ).fetchone()
        if not old_pop or old_pop["year"] != new_year:
            new_pop = conn.execute(
                """SELECT fcp.country_pop_id, fcp.annotation_id
                   FROM fact_country_population fcp
                   JOIN dim_country c ON c.country_id = fcp.country_id
                   WHERE c.country_slug = ? AND fcp.year = ?""",
                (country_slug, new_year),
            ).fetchone()
            if not new_pop:
                return jsonify({"success": False, "error": f"Année {new_year} introuvable."})
            if new_pop["annotation_id"] and new_pop["annotation_id"] != annotation_id:
                return jsonify({"success": False, "error": f"L'année {new_year} a déjà une annotation."})
            if old_pop:
                conn.execute("UPDATE fact_country_population SET annotation_id = NULL WHERE country_pop_id = ?", (old_pop["country_pop_id"],))
            conn.execute("UPDATE fact_country_population SET annotation_id = ? WHERE country_pop_id = ?", (annotation_id, new_pop["country_pop_id"]))
    conn.commit()
    log_action("update", "annotation", str(annotation_id),
               f"Annotation #{annotation_id} mise à jour pour le pays {country_slug}: {label}")
    return jsonify({"success": True})


@web.route("/countries/<country_slug>/annotations/<int:annotation_id>", methods=["DELETE"])
@editor_required
def country_annotation_delete(country_slug: str, annotation_id: int) -> Response:
    from .db import get_db
    from .services.city_photos import ANNOTATION_PHOTO_DIR
    conn = get_db()
    ann = conn.execute("SELECT photo_filename FROM dim_annotation WHERE annotation_id = ?", (annotation_id,)).fetchone()
    if not ann:
        return jsonify({"success": False, "error": "Annotation introuvable."})
    conn.execute("UPDATE fact_country_population SET annotation_id = NULL WHERE annotation_id = ?", (annotation_id,))
    if ann["photo_filename"]:
        from pathlib import Path as _Path
        photo_path = ANNOTATION_PHOTO_DIR / ann["photo_filename"]
        if photo_path.exists():
            photo_path.unlink()
    conn.execute("DELETE FROM dim_annotation WHERE annotation_id = ?", (annotation_id,))
    conn.commit()
    log_action("delete", "annotation", str(annotation_id),
               f"Annotation #{annotation_id} supprimée du pays {country_slug}")
    return jsonify({"success": True})


@web.route("/countries/<country_slug>/delete", methods=["POST"])
@editor_required
def country_delete(country_slug: str) -> Response:
    """Delete a country and all its related data from the DB and filesystem."""
    import shutil as _shutil
    from .db import get_db
    conn = get_db()
    row = conn.execute(
        "SELECT country_id, country_name FROM dim_country WHERE country_slug = ?",
        (country_slug,),
    ).fetchone()
    if not row:
        if request.is_json:
            return jsonify({"success": False, "error": "Pays introuvable."})
        flash("Pays introuvable.", "error")
        return redirect(url_for("web.country_directory"))
    country_id = row["country_id"]
    conn.execute(
        "UPDATE fact_country_population SET annotation_id = NULL WHERE country_id = ?",
        (country_id,),
    )
    conn.execute("DELETE FROM fact_country_population WHERE country_id = ?", (country_id,))
    conn.execute("DELETE FROM dim_country_photo WHERE country_id = ?", (country_id,))
    conn.execute("DELETE FROM dim_country WHERE country_id = ?", (country_id,))
    conn.commit()
    from pathlib import Path
    static = Path(current_app.static_folder)
    country_photo_dir = static / "images" / "countries" / country_slug
    if country_photo_dir.exists():
        _shutil.rmtree(str(country_photo_dir))
    flag_file = static / "images" / "flags" / "countries" / f"{country_slug}.png"
    if flag_file.exists():
        flag_file.unlink()
    data_root = Path(current_app.root_path).parent / "data"
    delete_raw_document(
        "country",
        country_slug,
        "period_detail",
        fallback_path=data_root / "country_details" / f"{country_slug}.txt",
    )
    delete_raw_document(
        "country",
        country_slug,
        "fiche",
        fallback_path=data_root / "country_fiches" / f"{country_slug}.txt",
    )
    conn.commit()
    log_action("delete", "country", country_slug, f"Pays '{row['country_name']}' supprimé avec toutes ses données")
    if request.is_json:
        return jsonify({"success": True})
    flash(f"Pays '{row['country_name']}' supprimé.", "success")
    return redirect(url_for("web.country_directory"))


@web.route("/countries/flags/download-missing", methods=["POST"])
@editor_required
def download_missing_country_flags() -> Response:
    """Download flags for all countries that don't have one yet."""
    from .db import get_db
    from .services.city_import import download_country_flag

    conn = get_db()
    rows = conn.execute("SELECT country_name, country_slug FROM dim_country").fetchall()

    downloaded = 0
    failed = 0
    for r in rows:
        slug = r["country_slug"]
        flag_file = Path(current_app.static_folder) / "images" / "flags" / "countries" / f"{slug}.png"
        if flag_file.exists():
            continue
        result = download_country_flag(r["country_name"], slug)
        if result:
            downloaded += 1
        else:
            failed += 1

    return jsonify({
        "success": True,
        "downloaded": downloaded,
        "failed": failed,
        "message": f"{downloaded} drapeau(x) téléchargé(s), {failed} échoué(s).",
    })


def _build_region_periods_from_db(conn, region_id: int, pop_data: list[dict]) -> list[dict]:
    """Build timeline period dicts from dim_region_period_detail (same format as _parse_country_periods)."""
    import re as _re

    pop_by_year: dict[int, int] = {r["year"]: r["population"] for r in pop_data}
    annotations_by_year: dict[int, dict] = {}
    for r in pop_data:
        if r.get("annotation_id"):
            annotations_by_year[r["year"]] = r

    def _extract_emoji(value: str):
        stripped = value.strip()
        m = _re.match(r"^([^\w\s]+)\s*(.*)", stripped, flags=_re.UNICODE)
        if m:
            return m.group(1).strip(), m.group(2).strip()
        return "•", stripped

    period_rows = conn.execute(
        """SELECT region_period_id, period_order, period_range_label, period_title,
                  start_year, end_year, summary_text
           FROM dim_region_period_detail
           WHERE region_id = ?
           ORDER BY period_order""",
        (region_id,),
    ).fetchall()

    total = len(period_rows)
    periods: list[dict] = []

    for i, pr in enumerate(period_rows):
        item_rows = conn.execute(
            "SELECT item_text FROM dim_region_period_detail_item "
            "WHERE region_period_id = ? ORDER BY item_order",
            (pr["region_period_id"],),
        ).fetchall()

        bullets: list[dict] = []
        seen: set[str] = set()
        for row in item_rows:
            item = row["item_text"].strip().lstrip("- ").strip()
            if not item or item.lower().startswith("résumé"):
                continue
            icon, text = _extract_emoji(item)
            if not text or text in seen:
                continue
            seen.add(text)
            bullets.append({"icon": icon, "text": text})

        sy, ey = pr["start_year"], pr["end_year"]
        start_pop = end_pop = None
        if sy is not None and ey is not None:
            candidates = [y for y in pop_by_year if sy <= y <= ey]
            if candidates:
                start_pop = pop_by_year[min(candidates)]
                end_pop = pop_by_year[max(candidates)]

        pct = None
        if start_pop and end_pop and start_pop > 0:
            pct = round((end_pop - start_pop) / start_pop * 100, 1)

        linked: list[dict] = []
        if sy is not None and ey is not None:
            for y, ann in sorted(annotations_by_year.items()):
                if sy <= y <= ey:
                    linked.append({
                        "year": y,
                        "label": ann.get("label", ""),
                        "color": ann.get("color", "#ef6c3d"),
                    })

        range_label = (pr["period_range_label"] or "")
        periods.append({
            "period_range_label": range_label,
            "period_title": pr["period_title"],
            "start_year": sy,
            "end_year": ey,
            "start_population": f"{start_pop:,}".replace(",", "\u202f") if start_pop else "n/a",
            "end_population": f"{end_pop:,}".replace(",", "\u202f") if end_pop else "n/a",
            "population_change_pct": pct,
            "display_bullets": bullets,
            "summary_text": pr["summary_text"] or "",
            "linked_annotations": linked,
            "step_index": i + 1,
            "step_total": total,
        })

    return periods


# ---------------------------------------------------------------------------
# Regions directory + detail
# ---------------------------------------------------------------------------

@web.route("/regions")
def region_directory() -> str:
    import os
    from .db import get_db
    conn = get_db()
    view_mode = request.args.get("view", "small").strip().lower()
    if view_mode not in {"large", "medium", "small", "compact"}:
        view_mode = "small"
    rows = conn.execute(
        """
        WITH latest AS (
            SELECT region_id, MAX(year) AS year
            FROM fact_region_population
            GROUP BY region_id
        ),
        first_row AS (
            SELECT region_id, MIN(year) AS first_year
            FROM fact_region_population
            GROUP BY region_id
        ),
        peak AS (
            SELECT region_id,
                   population AS peak_population,
                   year AS peak_year
            FROM (
                SELECT region_id, year, population,
                       ROW_NUMBER() OVER (
                           PARTITION BY region_id
                           ORDER BY population DESC, year ASC
                       ) AS rn
                FROM fact_region_population
            ) ranked_peak
            WHERE rn = 1
        )
        SELECT
            dr.region_id,
            dr.region_name,
            dr.region_slug,
            dr.country_name,
            dr.region_color,
            dr.population_validated,
            frp.population AS latest_population,
            latest.year AS latest_year,
            peak.peak_population,
            peak.peak_year,
            first_row.first_year,
            dr.created_at AS entity_created_at,
            dr.updated_at AS entity_updated_at,
            COALESCE(au_c.display_name, au_c.username) AS created_by_name,
            COALESCE(au_u.display_name, au_u.username) AS updated_by_name
        FROM dim_region dr
        LEFT JOIN latest ON latest.region_id = dr.region_id
        LEFT JOIN fact_region_population frp
            ON frp.region_id = dr.region_id AND frp.year = latest.year
        LEFT JOIN peak ON peak.region_id = dr.region_id
        LEFT JOIN first_row ON first_row.region_id = dr.region_id
        LEFT JOIN app_user au_c ON au_c.user_id = dr.created_by_user_id
        LEFT JOIN app_user au_u ON au_u.user_id = dr.updated_by_user_id
        ORDER BY dr.country_name, dr.region_name
        """
    ).fetchall()
    regions = []
    for row in rows:
        r = dict(row)
        slug = r.get("region_slug") or ""
        # Flag first, then primary photo, else None
        flag_path = f"images/flags/regions/{slug}.png"
        flag_full = os.path.join(current_app.static_folder, flag_path.replace("/", os.sep))
        if os.path.exists(flag_full):
            r["card_image"] = flag_path
            r["card_image_type"] = "flag"
        else:
            # Try primary photo
            photo_row = conn.execute(
                "SELECT filename FROM dim_region_photo WHERE region_id = ? AND is_primary = TRUE LIMIT 1",
                (r["region_id"],),
            ).fetchone()
            if photo_row:
                r["card_image"] = f"images/regions/{slug}/{photo_row['filename']}"
                r["card_image_type"] = "photo"
            else:
                r["card_image"] = None
                r["card_image_type"] = None
        regions.append(r)
    return render_template(
        "web/regions.html",
        page_title="Annuaire des régions",
        view_mode=view_mode,
        regions=regions,
    )


@web.route("/regions/<region_slug>")
def region_detail(region_slug: str) -> str:
    import os
    from .db import get_db
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM dim_region WHERE region_slug = ?", (region_slug,)
    ).fetchone()
    if row is None:
        flash("Région introuvable dans la base analytique.", "error")
        return redirect(url_for("web.region_directory"))
    region = dict(row)
    pop_rows = conn.execute(
        """SELECT year, population, is_key_year, annotation_id
           FROM fact_region_population
           WHERE region_id = ?
           ORDER BY year""",
        (region["region_id"],),
    ).fetchall()
    pop_data = [dict(r) for r in pop_rows]
    latest = max(pop_data, key=lambda r: r["year"]) if pop_data else {}
    peak = max(pop_data, key=lambda r: r["population"]) if pop_data else {}
    first = min(pop_data, key=lambda r: r["year"]) if pop_data else {}
    region["latest_population"] = latest.get("population")
    region["latest_year"] = latest.get("year")
    region["peak_population"] = peak.get("population")
    region["peak_year"] = peak.get("year")
    region["first_year"] = first.get("year")
    region["first_population"] = first.get("population")
    try:
        pop_sources = [dict(r) for r in conn.execute(
            "SELECT year, population, source_label, source_url FROM fact_region_population "
            "WHERE region_id = ? ORDER BY year", (region["region_id"],)
        ).fetchall()]
    except Exception:
        conn.rollback()
        pop_sources = []
    # Trend
    if len(pop_data) >= 2:
        delta = pop_data[-1]["population"] - pop_data[-2]["population"]
        region["trend_label"] = "En croissance" if delta > 0 else ("En décroissance" if delta < 0 else "Stable")
    else:
        region["trend_label"] = "Stable"
    # Flag path
    flag_path = f"images/flags/regions/{region_slug}.png"
    flag_full = os.path.join(current_app.static_folder, flag_path.replace("/", os.sep))
    region["flag_path"] = flag_path if os.path.exists(flag_full) else None
    # Primary photo
    photo_row = conn.execute(
        "SELECT filename, source_url, attribution FROM dim_region_photo "
        "WHERE region_id = ? AND is_primary = TRUE LIMIT 1",
        (region["region_id"],),
    ).fetchone()
    region["photo_path"] = (
        f"images/regions/{region_slug}/{photo_row['filename']}" if photo_row else None
    )
    region["photo_attribution"] = photo_row["attribution"] if photo_row else None
    # Chart payload
    years = [r["year"] for r in pop_data]
    populations = [r["population"] for r in pop_data]
    # Build indexed annotations for chart (same format as city)
    ann_chart_rows = conn.execute(
        """SELECT frp.year, da.annotation_id, da.annotation_label, da.annotation_color,
                  da.annotation_type, da.photo_filename
           FROM fact_region_population frp
           JOIN dim_annotation da ON da.annotation_id = frp.annotation_id
           WHERE frp.region_id = ?
           ORDER BY frp.year""",
        (region["region_id"],),
    ).fetchall()
    default_band_width = 2
    if len(years) > 1:
        default_band_width = max(1, round((years[1] - years[0]) / 4))
    indexed_annotations = []
    for idx, row in enumerate(ann_chart_rows):
        photo_url = ""
        if row["photo_filename"]:
            photo_url = f"/static/images/annotations/{row['photo_filename']}"
        indexed_annotations.append({
            "id": f"annotation-{idx}",
            "year": row["year"],
            "label": row["annotation_label"],
            "color": row["annotation_color"] or "#ef6c3d",
            "type": row["annotation_type"],
            "xMin": row["year"] - default_band_width,
            "xMax": row["year"] + default_band_width,
            "photoUrl": photo_url,
        })
    chart_payload = {
        "labels": years,
        "datasets": [{
            "label": region["region_name"],
            "data": populations,
            "borderColor": region.get("region_color") or "#2f6fed",
            "backgroundColor": (region.get("region_color") or "#2f6fed") + "22",
            "fill": True,
            "tension": 0.3,
        }],
        "annotations": indexed_annotations,
    }
    # Periods from DB
    ann_rows = conn.execute(
        """SELECT frp.year, da.annotation_label AS label, da.annotation_color AS color
           FROM fact_region_population frp
           JOIN dim_annotation da ON da.annotation_id = frp.annotation_id
           WHERE frp.region_id = ?""",
        (region["region_id"],),
    ).fetchall()
    ann_by_year = {r["year"]: {"annotation_id": 1, "label": r["label"], "color": r["color"]} for r in ann_rows}
    pop_with_ann = [{**r, **(ann_by_year.get(r["year"], {}))} for r in pop_data]
    periods = _build_region_periods_from_db(conn, region["region_id"], pop_with_ann)
    # Fiche complète
    fiche_path = Path(current_app.root_path).parent / "data" / "region_fiches" / f"{region_slug}.txt"
    fiche = None
    raw_fiche = load_raw_document("region", region_slug, "fiche", fallback_path=fiche_path)
    if raw_fiche:
        _header, fiche_sections = parse_fiche_text(raw_fiche)
        if fiche_sections:
            fiche = {"raw_text": raw_fiche, "sections": [
                {"emoji": s.get("emoji", ""), "title": s.get("title", ""), "blocks": s.get("blocks", [])}
                for s in fiche_sections
            ]}
    # Annotations
    ann_rows = conn.execute(
        """SELECT frp.year, da.annotation_id, da.annotation_label, da.annotation_color,
                  da.annotation_type, da.photo_filename AS annotation_photo_filename
           FROM fact_region_population frp
           JOIN dim_annotation da ON da.annotation_id = frp.annotation_id
           WHERE frp.region_id = ?
           ORDER BY frp.year""",
        (region["region_id"],),
    ).fetchall()
    annotations = [dict(r) for r in ann_rows]
    # Region photos
    from .services.city_photos import get_region_photos, count_missing_photos
    region_photos = get_region_photos(conn, region_slug)
    missing_photos_count = count_missing_photos(conn, "region", region_slug)
    from .services.monument_service import CATEGORY_EMOJIS as MON_CAT_EMOJIS
    from .services.relation_service import get_region_monuments
    region_monuments = get_region_monuments(conn, region["region_id"])
    all_monuments_for_link = [
        dict(r) for r in conn.execute(
            "SELECT monument_id, monument_name, construction_year FROM dim_monument ORDER BY monument_name ASC"
        ).fetchall()
    ]
    return render_template(
        "web/region_detail.html",
        page_title=region["region_name"],
        region=region,
        pop_data=pop_data,
        periods=periods,
        chart_payload=chart_payload,
        fiche=fiche,
        annotations=annotations,
        region_photos=region_photos,
        missing_photos_count=missing_photos_count,
        pop_sources=pop_sources,
        region_monuments=region_monuments,
        monument_category_emojis=MON_CAT_EMOJIS,
        all_monuments_for_link=all_monuments_for_link,
    )


# ------------------------------------------------------------------
#  Region Photo Library routes
# ------------------------------------------------------------------

@web.route("/regions/<region_slug>/photos/upload", methods=["POST"])
@editor_required
def region_photo_upload(region_slug: str) -> Response:
    from .db import get_db
    from .services.city_photos import save_region_photo_to_library
    conn = get_db()
    row = conn.execute("SELECT region_id FROM dim_region WHERE region_slug = ?", (region_slug,)).fetchone()
    if not row:
        flash("Région introuvable.", "error")
        return redirect(url_for("web.region_directory"))
    files = request.files.getlist("photo_files")
    if not files or all(not f.filename for f in files):
        flash("Aucun fichier sélectionné.", "error")
        return redirect(url_for("web.region_detail", region_slug=region_slug))
    imported = 0
    for f in files:
        if not f.filename:
            continue
        result = save_region_photo_to_library(
            conn, row["region_id"], region_slug, f.read(), f.filename,
            attribution="Photo uploadée manuellement.",
        )
        if result["success"]:
            imported += 1
    log_action("upload_photo", "region", region_slug, f"{imported} photo(s) uploadée(s) pour la région {region_slug}")
    flash(f"{imported} photo(s) ajoutée(s) à la bibliothèque.", "success")
    return redirect(url_for("web.region_detail", region_slug=region_slug))


@web.route("/regions/<region_slug>/photos/search")
def region_photo_search(region_slug: str) -> Response:
    from .db import get_db
    conn = get_db()
    row = conn.execute("SELECT region_name, country_name FROM dim_region WHERE region_slug = ?", (region_slug,)).fetchone()
    if not row:
        return jsonify({"error": "Région introuvable.", "images": []})
    return jsonify(geographic_images(row["region_name"], country=row["country_name"], query=request.args.get("q", "")))


@web.route("/regions/<region_slug>/photos/search-commons")
def region_photo_search_commons(region_slug: str) -> Response:
    from .db import get_db
    conn = get_db()
    row = conn.execute("SELECT region_name, country_name FROM dim_region WHERE region_slug = ?", (region_slug,)).fetchone()
    if not row:
        return jsonify({"error": "Région introuvable.", "images": []})
    return jsonify(geographic_images(row["region_name"], country=row["country_name"], source="commons"))


@web.route("/regions/<region_slug>/photos/import-web", methods=["POST"])
@editor_required
def region_photo_import_web(region_slug: str) -> Response:
    from .db import get_db
    from .services.city_photos import download_web_image, save_region_photo_to_library
    conn = get_db()
    row = conn.execute("SELECT region_id FROM dim_region WHERE region_slug = ?", (region_slug,)).fetchone()
    if not row:
        return jsonify({"error": "Région introuvable.", "imported": 0})
    data = request.get_json(silent=True)
    if not data or not isinstance(data.get("images"), list):
        return jsonify({"error": "Aucune image.", "imported": 0})
    imported = 0
    for img in data["images"]:
        url = img.get("url", "")
        if not url:
            continue
        result = download_web_image(url)
        if not result:
            continue
        file_bytes, ext = result
        save_result = save_region_photo_to_library(
            conn, row["region_id"], region_slug, file_bytes, f"web-import{ext}",
            source_url=img.get("source_page", ""),
            attribution=img.get("attribution") or "Wikipedia/Wikimedia — vérifier les licences.",
            image_url=url,
        )
        if save_result["success"]:
            imported += 1
    if imported:
        log_action("upload_photo", "region", region_slug, f"{imported} photo(s) importée(s) depuis le web pour la région {region_slug}")
    return jsonify({"imported": imported})


@web.route("/regions/<region_slug>/photos/<int:photo_id>/delete", methods=["POST"])
@editor_required
def region_photo_delete(region_slug: str, photo_id: int) -> Response:
    from .db import get_db
    from .services.city_photos import delete_region_photo_from_library
    conn = get_db()
    deleted = delete_region_photo_from_library(conn, photo_id, region_slug)
    if deleted:
        log_action("delete_photo", "region", region_slug, f"Photo #{photo_id} supprimée de la région {region_slug}")
        flash("Photo supprimée.", "success")
    else:
        flash("Photo introuvable.", "error")
    return redirect(url_for("web.region_detail", region_slug=region_slug))


@web.route("/regions/<region_slug>/photos/<int:photo_id>/primary", methods=["POST"])
@editor_required
def region_photo_set_primary(region_slug: str, photo_id: int) -> Response:
    from .db import get_db
    from .services.city_photos import set_region_photo_primary
    conn = get_db()
    row = conn.execute("SELECT region_id FROM dim_region WHERE region_slug = ?", (region_slug,)).fetchone()
    if not row:
        flash("Région introuvable.", "error")
        return redirect(url_for("web.region_directory"))
    set_region_photo_primary(conn, photo_id, row["region_id"])
    log_action("update_photo", "region", region_slug, f"Photo #{photo_id} définie comme principale pour la région {region_slug}")
    flash("Photo principale mise à jour.", "success")
    return redirect(url_for("web.region_detail", region_slug=region_slug))


# ------------------------------------------------------------------
#  Region Annotation routes
# ------------------------------------------------------------------

@web.route("/regions/<region_slug>/annotations/manual-search")
def region_annotation_manual_search(region_slug: str) -> Response:
    return _manual_photo_search()


@web.route("/regions/<region_slug>/annotations/<int:annotation_id>/photo/search")
def region_annotation_photo_search(region_slug: str, annotation_id: int) -> Response:
    from .db import get_db
    conn = get_db()
    region_row = conn.execute("SELECT region_name, country_name FROM dim_region WHERE region_slug = ?", (region_slug,)).fetchone()
    ann_row = conn.execute("SELECT annotation_label FROM dim_annotation WHERE annotation_id = ?", (annotation_id,)).fetchone()
    if not region_row or not ann_row:
        return jsonify({"error": "Introuvable.", "images": []})
    return jsonify(geographic_images(region_row["region_name"], country=region_row["country_name"],
                                     label=ann_row["annotation_label"]))


@web.route("/regions/<region_slug>/annotations/<int:annotation_id>/photo/save", methods=["POST"])
@editor_required
def region_annotation_photo_save(region_slug: str, annotation_id: int) -> Response:
    from .db import get_db
    from .services.city_photos import save_annotation_photo_for_region
    conn = get_db()
    data = request.get_json(silent=True)
    if not data or not data.get("url"):
        return jsonify({"success": False, "error": "URL manquante."})
    result = save_annotation_photo_for_region(
        conn, annotation_id, data["url"], data.get("source_page", ""), region_slug=region_slug,
        attribution=data.get("attribution")
    )
    if result.get("success"):
        log_action("upload_photo", "annotation", str(annotation_id),
                   f"Photo d'annotation sauvegardée pour la région {region_slug}, annotation #{annotation_id}")
    return jsonify(result)


@web.route("/regions/<region_slug>/annotations/<int:annotation_id>/photo/link", methods=["POST"])
@editor_required
def region_annotation_photo_link(region_slug: str, annotation_id: int) -> Response:
    from .db import get_db
    from .services.city_photos import link_existing_region_photo_to_annotation
    conn = get_db()
    data = request.get_json(silent=True)
    if not data or not data.get("photo_id"):
        return jsonify({"success": False, "error": "photo_id manquant."})
    result = link_existing_region_photo_to_annotation(conn, annotation_id, region_slug, int(data["photo_id"]))
    if result.get("success"):
        log_action("link_photo", "annotation", str(annotation_id),
                   f"Photo #{data['photo_id']} liée à l'annotation #{annotation_id} de la région {region_slug}")
    return jsonify(result)


@web.route("/regions/<region_slug>/annotations/years")
def region_annotation_years(region_slug: str) -> Response:
    from .db import get_db
    conn = get_db()
    rows = conn.execute(
        """SELECT frp.year, frp.annotation_id
           FROM fact_region_population frp
           JOIN dim_region r ON r.region_id = frp.region_id
           WHERE r.region_slug = ?
           ORDER BY frp.year""",
        (region_slug,),
    ).fetchall()
    years = [{"year": r["year"], "has_annotation": r["annotation_id"] is not None} for r in rows]
    return jsonify({"years": years})


@web.route("/regions/<region_slug>/annotations", methods=["POST"])
@editor_required
def region_annotation_create(region_slug: str) -> Response:
    from .db import get_db
    conn = get_db()
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"success": False, "error": "Données manquantes."})
    label = (data.get("label") or "").strip()
    color = (data.get("color") or "red").strip()
    ann_type = (data.get("type") or "event").strip()
    year = data.get("year")
    if not label or not year:
        return jsonify({"success": False, "error": "Label et année requis."})
    try:
        year = int(year)
    except (ValueError, TypeError):
        return jsonify({"success": False, "error": "Année invalide."})
    pop_row = conn.execute(
        """SELECT frp.region_pop_id, frp.annotation_id
           FROM fact_region_population frp
           JOIN dim_region r ON r.region_id = frp.region_id
           WHERE r.region_slug = ? AND frp.year = ?""",
        (region_slug, year),
    ).fetchone()
    if not pop_row:
        return jsonify({"success": False, "error": f"Année {year} introuvable pour cette région."})
    if pop_row["annotation_id"]:
        return jsonify({"success": False, "error": f"L'année {year} a déjà une annotation."})
    cur = conn.execute(
        "INSERT INTO dim_annotation (annotation_label, annotation_color, annotation_type) VALUES (?, ?, ?)",
        (label, color, ann_type),
    )
    annotation_id = cur.lastrowid
    conn.execute(
        "UPDATE fact_region_population SET annotation_id = ? WHERE region_pop_id = ?",
        (annotation_id, pop_row["region_pop_id"]),
    )
    conn.commit()
    log_action("create", "annotation", str(annotation_id),
               f"Annotation créée pour la région {region_slug}, année {year}: {label}")
    return jsonify({"success": True, "annotation_id": annotation_id})


@web.route("/regions/<region_slug>/annotations/<int:annotation_id>", methods=["PUT"])
@editor_required
def region_annotation_update(region_slug: str, annotation_id: int) -> Response:
    from .db import get_db
    conn = get_db()
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"success": False, "error": "Données manquantes."})
    label = (data.get("label") or "").strip()
    color = (data.get("color") or "").strip()
    ann_type = (data.get("type") or "").strip()
    new_year = data.get("year")
    if not label:
        return jsonify({"success": False, "error": "Label requis."})
    updates = ["annotation_label = ?"]
    params: list = [label]
    if color:
        updates.append("annotation_color = ?")
        params.append(color)
    if ann_type:
        updates.append("annotation_type = ?")
        params.append(ann_type)
    params.append(annotation_id)
    conn.execute(f"UPDATE dim_annotation SET {', '.join(updates)} WHERE annotation_id = ?", params)
    if new_year is not None:
        try:
            new_year = int(new_year)
        except (ValueError, TypeError):
            return jsonify({"success": False, "error": "Année invalide."})
        old_pop = conn.execute(
            """SELECT frp.region_pop_id, frp.year
               FROM fact_region_population frp
               JOIN dim_region r ON r.region_id = frp.region_id
               WHERE r.region_slug = ? AND frp.annotation_id = ?""",
            (region_slug, annotation_id),
        ).fetchone()
        if not old_pop or old_pop["year"] != new_year:
            new_pop = conn.execute(
                """SELECT frp.region_pop_id, frp.annotation_id
                   FROM fact_region_population frp
                   JOIN dim_region r ON r.region_id = frp.region_id
                   WHERE r.region_slug = ? AND frp.year = ?""",
                (region_slug, new_year),
            ).fetchone()
            if not new_pop:
                return jsonify({"success": False, "error": f"Année {new_year} introuvable."})
            if new_pop["annotation_id"] and new_pop["annotation_id"] != annotation_id:
                return jsonify({"success": False, "error": f"L'année {new_year} a déjà une annotation."})
            if old_pop:
                conn.execute("UPDATE fact_region_population SET annotation_id = NULL WHERE region_pop_id = ?", (old_pop["region_pop_id"],))
            conn.execute("UPDATE fact_region_population SET annotation_id = ? WHERE region_pop_id = ?", (annotation_id, new_pop["region_pop_id"]))
    conn.commit()
    log_action("update", "annotation", str(annotation_id),
               f"Annotation #{annotation_id} mise à jour pour la région {region_slug}: {label}")
    return jsonify({"success": True})


@web.route("/regions/<region_slug>/annotations/<int:annotation_id>", methods=["DELETE"])
@editor_required
def region_annotation_delete(region_slug: str, annotation_id: int) -> Response:
    from .db import get_db
    from .services.city_photos import ANNOTATION_PHOTO_DIR
    conn = get_db()
    ann = conn.execute("SELECT photo_filename FROM dim_annotation WHERE annotation_id = ?", (annotation_id,)).fetchone()
    if not ann:
        return jsonify({"success": False, "error": "Annotation introuvable."})
    conn.execute("UPDATE fact_region_population SET annotation_id = NULL WHERE annotation_id = ?", (annotation_id,))
    if ann["photo_filename"]:
        photo_path = ANNOTATION_PHOTO_DIR / ann["photo_filename"]
        if photo_path.exists():
            photo_path.unlink()
    conn.execute("DELETE FROM dim_annotation WHERE annotation_id = ?", (annotation_id,))
    conn.commit()
    log_action("delete", "annotation", str(annotation_id),
               f"Annotation #{annotation_id} supprimée de la région {region_slug}")
    return jsonify({"success": True})


@web.route("/regions/<region_slug>/delete", methods=["POST"])
@editor_required
def region_delete(region_slug: str) -> Response:
    """Delete a region and all its related data from the DB and filesystem."""
    import shutil as _shutil
    from .db import get_db
    conn = get_db()
    row = conn.execute("SELECT region_id, region_name FROM dim_region WHERE region_slug = ?", (region_slug,)).fetchone()
    if not row:
        if request.is_json:
            return jsonify({"success": False, "error": "Région introuvable."})
        flash("Région introuvable.", "error")
        return redirect(url_for("web.region_directory"))
    region_id = row["region_id"]
    # Delete DB rows (cascade order)
    period_ids = [r[0] for r in conn.execute("SELECT region_period_id FROM dim_region_period_detail WHERE region_id = ?", (region_id,))]
    if period_ids:
        placeholders = ",".join("?" * len(period_ids))
        conn.execute(f"DELETE FROM dim_region_period_detail_item WHERE region_period_id IN ({placeholders})", period_ids)
    conn.execute("DELETE FROM dim_region_period_detail WHERE region_id = ?", (region_id,))
    conn.execute("UPDATE fact_region_population SET annotation_id = NULL WHERE region_id = ?", (region_id,))
    conn.execute("DELETE FROM fact_region_population WHERE region_id = ?", (region_id,))
    conn.execute("DELETE FROM dim_region_photo WHERE region_id = ?", (region_id,))
    conn.execute("DELETE FROM dim_region WHERE region_id = ?", (region_id,))
    conn.commit()
    # Delete filesystem files
    from pathlib import Path
    static = Path(current_app.static_folder)
    region_photo_dir = static / "images" / "regions" / region_slug
    if region_photo_dir.exists():
        _shutil.rmtree(str(region_photo_dir))
    flag_file = static / "images" / "flags" / "regions" / f"{region_slug}.png"
    if flag_file.exists():
        flag_file.unlink()
    data_root = Path(current_app.root_path).parent / "data"
    delete_raw_document(
        "region",
        region_slug,
        "period_detail",
        fallback_path=data_root / "region_details" / f"{region_slug}.txt",
    )
    delete_raw_document(
        "region",
        region_slug,
        "fiche",
        fallback_path=data_root / "region_fiches" / f"{region_slug}.txt",
    )
    conn.commit()
    log_action("delete", "region", region_slug, f"Région '{row['region_name']}' supprimée avec toutes ses données")
    if request.is_json:
        return jsonify({"success": True})
    flash(f"Région '{row['region_name']}' supprimée.", "success")
    return redirect(url_for("web.region_directory"))


@web.route("/map")
def city_map() -> str:
    service = AnalyticsService()
    filters = service.normalize_filters(request.args)
    filter_options = service.get_filter_options()
    return render_template(
        "web/map.html",
        page_title="Carte",
        filters=filters,
        map_payload=service.get_map_payload(filters),
        countries=filter_options["countries"],
        regions=filter_options["regions"],
        carto_api_key=_carto_api_key(),
    )


def _carto_api_key() -> str:
    """CARTO Basemaps key: value saved in Options, else PROJETCITY_CARTO_API_KEY."""
    from .services.app_state import load_json_setting

    saved = str(load_json_setting("map_settings", {"carto_api_key": ""}).get("carto_api_key") or "").strip()
    return saved or current_app.config.get("CARTO_API_KEY", "")


_OHM_STYLE_URLS = {
    "ohm-main": "https://www.openhistoricalmap.org/map-styles/main/main.json",
    "ohm-woodblock": "https://www.openhistoricalmap.org/map-styles/woodblock/woodblock.json",
    "ohm-japanese": "https://www.openhistoricalmap.org/map-styles/japanese_scroll/japanese_scroll.json",
    "ohm-railway": "https://www.openhistoricalmap.org/map-styles/railway/railway.json",
}
_OHM_STYLE_CACHE: dict[str, tuple[float, bytes]] = {}


@web.route("/map/ohm-style/<style_key>")
def map_ohm_style_proxy(style_key: str):
    """Cached server-side proxy for OpenHistoricalMap style JSONs (avoids browser HTTP/2 stalls)."""
    import time
    import urllib.request
    from flask import Response

    url = _OHM_STYLE_URLS.get(style_key)
    if not url:
        return jsonify({"error": "Unknown OHM style"}), 404

    now = time.monotonic()
    cached = _OHM_STYLE_CACHE.get(style_key)
    if cached and (now - cached[0]) < 3600:
        return Response(cached[1], mimetype="application/json", headers={"Cache-Control": "public, max-age=3600"})

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "CentralCityScrutinizer/1.0"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            raw = resp.read()
        _OHM_STYLE_CACHE[style_key] = (now, raw)
        return Response(raw, mimetype="application/json", headers={"Cache-Control": "public, max-age=3600"})
    except Exception as exc:
        if cached:
            return Response(cached[1], mimetype="application/json")
        return jsonify({"error": str(exc)}), 502


@web.route("/map/data")
def city_map_data():
    service = AnalyticsService()
    filters = service.normalize_filters(request.args)
    payload = service.get_map_payload(filters)
    return jsonify(payload["points"])


@web.route("/map/time-travel")
def map_time_travel_data():
    """Return all population data by year for time-travel slider.

    Response: {years: [...], cities: {slug: {name, country, region, color, lat, lng, area, density, data: {year: pop, ...}, periods: [...]}}}
    """
    from .db import get_db

    connection = get_db()
    rows = connection.execute(
        """
        SELECT
            f.year,
            f.population,
            c.city_name,
            c.city_slug,
            c.country,
            c.region,
            c.city_color,
            c.latitude,
            c.longitude,
            c.area_km2,
            c.density
        FROM fact_city_population f
        JOIN dim_city c ON c.city_id = f.city_id
        WHERE c.latitude IS NOT NULL
          AND c.longitude IS NOT NULL
          AND f.population IS NOT NULL
        ORDER BY c.city_slug, f.year
        """
    ).fetchall()

    cities: dict[str, dict] = {}
    year_set: set[int] = set()

    for r in rows:
        slug = r["city_slug"]
        yr = int(r["year"])
        year_set.add(yr)
        if slug not in cities:
            cities[slug] = {
                "name": r["city_name"],
                "country": r["country"],
                "region": r["region"],
                "color": r["city_color"] or "#2f6fed",
                "lat": r["latitude"],
                "lng": r["longitude"],
                "area": r["area_km2"],
                "density": r["density"],
                "data": {},
                "periods": [],
            }
        cities[slug]["data"][str(yr)] = r["population"]

    # Fetch period details for all cities that have them
    period_rows = connection.execute(
        """
        SELECT
            c.city_slug,
            cpd.period_order,
            cpd.period_range_label,
            cpd.period_title,
            cpd.start_year,
            cpd.end_year,
            cpd.summary_text
        FROM dim_city_period_detail cpd
        JOIN dim_city c ON c.city_id = cpd.city_id
        WHERE c.city_slug IN ({})
        ORDER BY c.city_slug, cpd.period_order
        """.format(",".join("?" for _ in cities)),
        list(cities.keys()),
    ).fetchall()

    for pr in period_rows:
        slug = pr["city_slug"]
        if slug in cities:
            cities[slug]["periods"].append({
                "order": pr["period_order"],
                "range": pr["period_range_label"],
                "title": pr["period_title"],
                "start": pr["start_year"],
                "end": pr["end_year"],
                "summary": pr["summary_text"],
            })

    return jsonify({"years": sorted(year_set), "cities": cities})


@web.route("/map/event-time-travel")
def map_event_time_travel_data():
    """Return events with locations + city annotations for event time-travel mode.

    Response: {
        years: [sorted unique event_years],
        events: {event_slug: {name, slug, year, level, category, description,
                              locations: [{lat, lng, region, country, role, city_name, city_slug}],
                              primary_photo}},
        city_annotations: {city_slug: {name, region, country, color, lat, lng,
                                       annotations: [{year, label, color, type}],
                                       periods: [{range, title, start, end, summary}]}}
    }
    """
    from .db import get_db
    from .services.event_service import CATEGORY_LABELS, CATEGORY_EMOJIS, get_event_primary_photo

    conn = get_db()

    # ── 1. Load all events with their locations ──
    evt_rows = conn.execute(
        """
        SELECT e.event_id, e.event_name, e.event_slug, e.event_year,
               e.event_level, e.event_category, e.description,
               e.impact_population
        FROM dim_event e
        WHERE e.event_year IS NOT NULL
        ORDER BY e.event_year
        """
    ).fetchall()

    events: dict[str, dict] = {}
    year_set: set[int] = set()
    event_ids: list[int] = []
    affected_regions: set[tuple[str, str]] = set()

    for r in evt_rows:
        slug = r["event_slug"]
        yr = int(r["event_year"])
        year_set.add(yr)
        event_ids.append(r["event_id"])
        cat = r["event_category"] or "autre"
        events[slug] = {
            "name": r["event_name"],
            "slug": slug,
            "year": yr,
            "level": r["event_level"],
            "category": cat,
            "category_label": CATEGORY_LABELS.get(cat, cat),
            "category_emoji": CATEGORY_EMOJIS.get(cat, "📌"),
            "description": (r["description"] or "")[:300],
            "impact": (r["impact_population"] or "")[:200],
            "locations": [],
            "primary_photo": None,
        }

    # ── 2. Load locations for all events ──
    if event_ids:
        loc_rows = conn.execute(
            """
            SELECT el.event_id, el.region, el.country, el.role,
                   dc.city_name, dc.city_slug, dc.latitude, dc.longitude, dc.city_color
            FROM dim_event_location el
            LEFT JOIN dim_city dc ON dc.city_id = el.city_id
            LEFT JOIN dim_event de ON de.event_id = el.event_id
            WHERE el.event_id IN ({})
            ORDER BY el.event_id, el.role
            """.format(",".join("?" for _ in event_ids)),
            event_ids,
        ).fetchall()

        # Map event_id → slug
        eid_to_slug: dict[int, str] = {}
        for r in evt_rows:
            eid_to_slug[r["event_id"]] = r["event_slug"]

        for lr in loc_rows:
            slug = eid_to_slug.get(lr["event_id"])
            if not slug or slug not in events:
                continue
            loc = {
                "region": lr["region"],
                "country": lr["country"],
                "role": lr["role"],
                "city_name": lr["city_name"],
                "city_slug": lr["city_slug"],
                "lat": lr["latitude"],
                "lng": lr["longitude"],
                "color": lr["city_color"] or "#e74c3c",
            }
            events[slug]["locations"].append(loc)
            if lr["region"] and lr["country"]:
                affected_regions.add((lr["region"], lr["country"]))

    # ── 3. Get primary photo for each event ──
    for slug in events:
        photo = get_event_primary_photo(conn, slug)
        if photo:
            events[slug]["primary_photo"] = photo

    # ── 4. City annotations for affected regions ──
    city_annotations: dict[str, dict] = {}
    if affected_regions:
        # Get cities in affected regions
        region_clauses = " OR ".join(
            "(c.region = ? AND c.country = ?)" for _ in affected_regions
        )
        region_params: list[str] = []
        for reg, cty in affected_regions:
            region_params.extend([reg, cty])

        city_rows = conn.execute(
            f"""
            SELECT c.city_id, c.city_name, c.city_slug, c.region, c.country,
                   c.city_color, c.latitude, c.longitude
            FROM dim_city c
            WHERE ({region_clauses})
              AND c.latitude IS NOT NULL
              AND c.longitude IS NOT NULL
            ORDER BY c.city_slug
            """,
            region_params,
        ).fetchall()

        city_id_map: dict[int, str] = {}
        for cr in city_rows:
            cslug = cr["city_slug"]
            city_id_map[cr["city_id"]] = cslug
            city_annotations[cslug] = {
                "name": cr["city_name"],
                "region": cr["region"],
                "country": cr["country"],
                "color": cr["city_color"] or "#2f6fed",
                "lat": cr["latitude"],
                "lng": cr["longitude"],
                "annotations": [],
                "periods": [],
            }

        # Fetch annotations for these cities
        if city_id_map:
            cids = list(city_id_map.keys())
            ann_rows = conn.execute(
                """
                SELECT f.city_id, f.year,
                       a.annotation_label, a.annotation_color, a.annotation_type
                FROM fact_city_population f
                JOIN dim_annotation a ON a.annotation_id = f.annotation_id
                WHERE f.city_id IN ({})
                  AND a.annotation_label IS NOT NULL
                ORDER BY f.city_id, f.year
                """.format(",".join("?" for _ in cids)),
                cids,
            ).fetchall()
            for ar in ann_rows:
                cslug = city_id_map.get(ar["city_id"])
                if cslug and cslug in city_annotations:
                    city_annotations[cslug]["annotations"].append({
                        "year": ar["year"],
                        "label": ar["annotation_label"],
                        "color": ar["annotation_color"],
                        "type": ar["annotation_type"],
                    })

            # Fetch periods for these cities
            period_rows = conn.execute(
                """
                SELECT c.city_slug,
                       cpd.period_range_label, cpd.period_title,
                       cpd.start_year, cpd.end_year, cpd.summary_text
                FROM dim_city_period_detail cpd
                JOIN dim_city c ON c.city_id = cpd.city_id
                WHERE c.city_id IN ({})
                ORDER BY c.city_slug, cpd.period_order
                """.format(",".join("?" for _ in cids)),
                cids,
            ).fetchall()
            for pr in period_rows:
                cslug = pr["city_slug"]
                if cslug in city_annotations:
                    city_annotations[cslug]["periods"].append({
                        "range": pr["period_range_label"],
                        "title": pr["period_title"],
                        "start": pr["start_year"],
                        "end": pr["end_year"],
                        "summary": pr["summary_text"],
                    })

    return jsonify({
        "years": sorted(year_set),
        "events": events,
        "city_annotations": city_annotations,
    })


@web.route("/map/monument-time-travel")
def map_monument_time_travel_data():
    """Return monuments with temporal data for monument time-travel mode.

    Response: {
        years: [sorted unique years spanning all construction/demolition],
        monuments: {monument_slug: {name, slug, construction_year, demolition_year,
                                     lat, lng, category, category_label, category_emoji,
                                     level, summary, architect, architectural_style,
                                     height_meters, floors,
                                     locations: [{region, country, role, city_name, city_slug}],
                                     primary_photo}}
    }
    """
    from .db import get_db
    from .services.monument_service import CATEGORY_LABELS, CATEGORY_EMOJIS, get_monument_primary_photo

    conn = get_db()

    # ── 1. Load all monuments with construction_year ──
    mon_rows = conn.execute(
        """
        SELECT m.monument_id, m.monument_name, m.monument_slug,
               m.construction_year, m.demolition_year,
               m.latitude, m.longitude,
               m.monument_category, m.monument_level,
               m.summary, m.architect, m.architectural_style,
               m.height_meters, m.floors
        FROM dim_monument m
        WHERE m.construction_year IS NOT NULL
        ORDER BY m.construction_year
        """
    ).fetchall()

    monuments: dict[str, dict] = {}
    year_set: set[int] = set()
    monument_ids: list[int] = []

    for r in mon_rows:
        slug = r["monument_slug"]
        cy = int(r["construction_year"])
        dy = int(r["demolition_year"]) if r["demolition_year"] else None
        year_set.add(cy)
        if dy:
            year_set.add(dy)
        monument_ids.append(r["monument_id"])
        cat = r["monument_category"] or "autre"
        monuments[slug] = {
            "name": r["monument_name"],
            "slug": slug,
            "construction_year": cy,
            "demolition_year": dy,
            "lat": float(r["latitude"]) if r["latitude"] else None,
            "lng": float(r["longitude"]) if r["longitude"] else None,
            "category": cat,
            "category_label": CATEGORY_LABELS.get(cat, cat),
            "category_emoji": CATEGORY_EMOJIS.get(cat, "📌"),
            "level": r["monument_level"],
            "summary": (r["summary"] or "")[:300],
            "architect": r["architect"] or "",
            "architectural_style": r["architectural_style"] or "",
            "height_meters": float(r["height_meters"]) if r["height_meters"] else None,
            "floors": r["floors"],
            "locations": [],
            "primary_photo": None,
        }

    # ── 2. Load locations for all monuments ──
    if monument_ids:
        loc_rows = conn.execute(
            """
            SELECT ml.monument_id, ml.region, ml.country, ml.role,
                   dc.city_name, dc.city_slug
            FROM dim_monument_location ml
            LEFT JOIN dim_city dc ON dc.city_id = ml.city_id
            WHERE ml.monument_id IN ({})
            ORDER BY ml.monument_id, ml.role
            """.format(",".join("?" for _ in monument_ids)),
            monument_ids,
        ).fetchall()

        mid_to_slug: dict[int, str] = {}
        for r in mon_rows:
            mid_to_slug[r["monument_id"]] = r["monument_slug"]

        for lr in loc_rows:
            slug = mid_to_slug.get(lr["monument_id"])
            if not slug or slug not in monuments:
                continue
            monuments[slug]["locations"].append({
                "region": lr["region"],
                "country": lr["country"],
                "role": lr["role"],
                "city_name": lr["city_name"],
                "city_slug": lr["city_slug"],
            })

    # ── 3. Get primary photo for each monument ──
    for slug in monuments:
        photo = get_monument_primary_photo(conn, slug)
        if photo:
            monuments[slug]["primary_photo"] = photo

    # ── 3b. Load persons with birth_year & city coordinates ──
    from .services.person_service import CATEGORY_EMOJIS as PER_EMOJIS, CATEGORY_LABELS as PER_LABELS, get_person_primary_photo
    from .services.invention_service import CATEGORY_EMOJIS as INV_EMOJIS, CATEGORY_LABELS as INV_LABELS, get_invention_primary_photo
    from .services.creation_service import CATEGORY_EMOJIS as CR_EMOJIS, CATEGORY_LABELS as CR_LABELS, get_creation_primary_photo

    persons: dict[str, dict] = {}
    per_rows = conn.execute(
        """SELECT DISTINCT ON (p.person_id)
                  p.person_id, p.person_name, p.person_slug,
                  p.birth_year, p.death_year, p.person_category, p.person_level, p.summary,
                  dc.city_name, dc.latitude, dc.longitude
           FROM dim_person p
           LEFT JOIN dim_person_location pl ON pl.person_id = p.person_id
           LEFT JOIN dim_city dc ON dc.city_id = pl.city_id
           WHERE p.birth_year IS NOT NULL
           ORDER BY p.person_id, (dc.latitude IS NULL), pl.person_location_id"""
    ).fetchall()
    for r in per_rows:
        by = int(r["birth_year"])
        dy = int(r["death_year"]) if r["death_year"] else None
        year_set.add(by)
        if dy:
            year_set.add(dy)
        slug = r["person_slug"]
        cat = r["person_category"] or "autre"
        persons[slug] = {
            "kind": "person",
            "name": r["person_name"],
            "slug": slug,
            "year": by,
            "end_year": dy,
            "lat": float(r["latitude"]) if r["latitude"] is not None else None,
            "lng": float(r["longitude"]) if r["longitude"] is not None else None,
            "category": cat,
            "category_label": PER_LABELS.get(cat, cat),
            "category_emoji": PER_EMOJIS.get(cat, "🧑"),
            "level": r["person_level"] or 2,
            "summary": (r["summary"] or "")[:300],
            "subtitle": f"{by}–{dy}" if dy else f"né en {by}",
            "city_name": r["city_name"] or "",
            "primary_photo": get_person_primary_photo(conn, slug),
            "detail_url": f"/persons/{slug}",
        }

    # ── 3c. Load inventions with invention_year & city coordinates ──
    inventions: dict[str, dict] = {}
    inv_rows = conn.execute(
        """SELECT DISTINCT ON (i.invention_id)
                  i.invention_id, i.invention_name, i.invention_slug,
                  i.invention_year, i.invention_category, i.invention_level,
                  i.inventor_text, i.summary,
                  dc.city_name, dc.latitude, dc.longitude
           FROM dim_invention i
           LEFT JOIN dim_invention_location il ON il.invention_id = i.invention_id
           LEFT JOIN dim_city dc ON dc.city_id = il.city_id
           WHERE i.invention_year IS NOT NULL
           ORDER BY i.invention_id, (dc.latitude IS NULL), il.invention_location_id"""
    ).fetchall()
    for r in inv_rows:
        iy = int(r["invention_year"])
        year_set.add(iy)
        slug = r["invention_slug"]
        cat = r["invention_category"] or "autre"
        inventions[slug] = {
            "kind": "invention",
            "name": r["invention_name"],
            "slug": slug,
            "year": iy,
            "end_year": None,
            "lat": float(r["latitude"]) if r["latitude"] is not None else None,
            "lng": float(r["longitude"]) if r["longitude"] is not None else None,
            "category": cat,
            "category_label": INV_LABELS.get(cat, cat),
            "category_emoji": INV_EMOJIS.get(cat, "💡"),
            "level": r["invention_level"] or 2,
            "summary": (r["summary"] or "")[:300],
            "subtitle": r["inventor_text"] or "",
            "city_name": r["city_name"] or "",
            "primary_photo": get_invention_primary_photo(conn, slug),
            "detail_url": f"/inventions/{slug}",
        }

    # ── 3d. Load creations with creation_year & city coordinates ──
    creations: dict[str, dict] = {}
    cr_rows = conn.execute(
        """SELECT DISTINCT ON (c.creation_id)
                  c.creation_id, c.creation_name, c.creation_slug,
                  c.creation_year, c.creation_end_year, c.creation_category, c.creation_level,
                  c.creator_text, c.summary,
                  dc.city_name, dc.latitude, dc.longitude
           FROM dim_creation c
           LEFT JOIN dim_creation_location cl ON cl.creation_id = c.creation_id
           LEFT JOIN dim_city dc ON dc.city_id = cl.city_id
           WHERE c.creation_year IS NOT NULL
           ORDER BY c.creation_id, (dc.latitude IS NULL), cl.creation_location_id"""
    ).fetchall()
    for r in cr_rows:
        cy = int(r["creation_year"])
        year_set.add(cy)
        slug = r["creation_slug"]
        cat = r["creation_category"] or "autre"
        creations[slug] = {
            "kind": "creation",
            "name": r["creation_name"],
            "slug": slug,
            "year": cy,
            "end_year": None,
            "lat": float(r["latitude"]) if r["latitude"] is not None else None,
            "lng": float(r["longitude"]) if r["longitude"] is not None else None,
            "category": cat,
            "category_label": CR_LABELS.get(cat, cat),
            "category_emoji": CR_EMOJIS.get(cat, "🎨"),
            "level": r["creation_level"] or 2,
            "summary": (r["summary"] or "")[:300],
            "subtitle": r["creator_text"] or "",
            "city_name": r["city_name"] or "",
            "primary_photo": get_creation_primary_photo(conn, slug),
            "detail_url": f"/creations/{slug}",
        }

    # ── 4. Build smart adaptive year timeline based on date density ──
    if year_set:
        sorted_years = sorted(year_set)
        smart_set: set[int] = set(sorted_years)
        for idx_y in range(len(sorted_years) - 1):
            a = sorted_years[idx_y]
            b = sorted_years[idx_y + 1]
            gap = b - a
            if gap <= 1:
                continue
            if gap <= 15:
                step = 1
            elif gap <= 120:
                step = 10
            elif gap <= 600:
                step = 50
            elif gap <= 1500:
                step = 100
            else:
                step = 250
            first = ((a // step) + 1) * step
            cur = first
            while cur < b:
                smart_set.add(cur)
                cur += step
        all_years = sorted(smart_set)
    else:
        all_years = []

    return jsonify({
        "years": all_years,
        "monuments": monuments,
        "persons": persons,
        "inventions": inventions,
        "creations": creations,
    })


@web.route("/map/city-spotlight/<city_slug>")
def map_city_spotlight(city_slug: str):
    """Return rich city data for the annotation spotlight panel."""
    from .db import get_db
    from .services.city_photos import get_city_photos

    service = AnalyticsService()
    filters = service.normalize_filters(request.args)
    city = service.get_city_detail(city_slug, filters)
    if city is None:
        return jsonify({"error": "Ville introuvable."}), 404

    conn = get_db()
    annotations = service.get_city_annotations(city_slug, filters)
    periods = service.get_city_periods(city_slug, filters)
    photos = get_city_photos(conn, city_slug)
    fiche = get_city_fiche(conn, city["city_id"])

    # Build simplified fiche sections
    fiche_sections = []
    if fiche:
        for s in fiche.get("sections", []):
            blocks_html = []
            for b in s.get("blocks", []):
                if b["type"] == "paragraph":
                    blocks_html.append(b["text"])
                elif b["type"] == "list":
                    blocks_html.append("<ul>" + "".join("<li>" + li + "</li>" for li in b["items"]) + "</ul>")
                elif b["type"] == "table":
                    rows_html = "".join(
                        "<tr>" + "".join("<td>" + cell + "</td>" for cell in row) + "</tr>"
                        for row in b.get("rows", [])
                    )
                    blocks_html.append("<table class='spotlight-table'>" + rows_html + "</table>")
            fiche_sections.append({
                "emoji": s["emoji"],
                "title": s["title"],
                "html": "".join(blocks_html),
            })

    # Build annotation list with photo URLs
    ann_list = []
    for a in annotations:
        photo_url = ""
        if a.get("annotation_photo_filename"):
            photo_url = f"/static/images/annotations/{a['annotation_photo_filename']}"
        ann_list.append({
            "year": a["year"],
            "label": a["annotation_label"],
            "color": a["annotation_color"] or "#ef6c3d",
            "type": a["annotation_type"],
            "photoUrl": photo_url,
        })

    # Build period summaries
    period_list = []
    for p in periods:
        linked = []
        for la in p.get("linked_annotations", []):
            linked.append({
                "year": la["year"],
                "label": la["label"],
                "color": la["color"],
                "photoUrl": la.get("photoUrl", ""),
            })
        period_list.append({
            "range": p["period_range_label"],
            "title": p["period_title"],
            "summary": p.get("summary_text", ""),
            "start_pop": p.get("start_population"),
            "end_pop": p.get("end_population"),
            "change_pct": p.get("population_change_pct"),
            "annotations": linked,
            "bullets": [b["text"] if isinstance(b, dict) else b for b in p.get("display_bullets", [])],
        })

    # Photo list
    photo_list = []
    for ph in photos[:8]:
        photo_list.append({
            "url": "/static/" + ph["photo_path"],
            "caption": ph.get("caption", ""),
            "isPrimary": bool(ph.get("is_primary")),
        })

    return jsonify({
        "city_name": city["city_name"],
        "city_slug": city["city_slug"],
        "country": city["country"],
        "region": city["region"],
        "city_color": city.get("city_color", "#2f6fed"),
        "population": city["latest_population"],
        "year": city["latest_year"],
        "peak_population": city.get("peak_population"),
        "peak_year": city.get("peak_year"),
        "first_population": city.get("first_population"),
        "first_population_year": city.get("first_population_year"),
        "trend_label": city.get("trend_label", ""),
        "trend_symbol": city.get("trend_symbol", ""),
        "photo_path": city.get("photo_path", ""),
        "has_photo": city.get("has_photo", False),
        "annotations": ann_list,
        "periods": period_list,
        "photos": photo_list,
        "fiche_sections": fiche_sections,
        "detail_url": f"/cities/{city_slug}",
    })


@web.route("/map/geocode-missing", methods=["POST"])
@editor_required
def map_geocode_missing():
    """Geocode all cities that have no latitude/longitude."""
    import time
    from .db import get_db
    from .services.city_coordinates import geocode_city

    connection = get_db()
    rows = connection.execute(
        "SELECT city_id, city_name, region, country FROM dim_city "
        "WHERE latitude IS NULL OR longitude IS NULL"
    ).fetchall()

    results = []
    for row in rows:
        coords = geocode_city(row["city_name"], row["region"], row["country"])
        if coords:
            connection.execute(
                "UPDATE dim_city SET latitude = ?, longitude = ? WHERE city_id = ?",
                (coords["lat"], coords["lng"], row["city_id"]),
            )
            connection.commit()
            results.append({"city": row["city_name"], "lat": coords["lat"], "lng": coords["lng"], "ok": True})
        else:
            results.append({"city": row["city_name"], "ok": False})
        time.sleep(1)  # respect Nominatim rate limit

    geocoded = sum(1 for r in results if r["ok"])
    if geocoded:
        log_action("geocode", "city", None, f"Géocodage: {geocoded}/{len(rows)} villes géocodées")
    return jsonify({"total": len(rows), "geocoded": geocoded, "results": results})


@web.route("/sql-lab", methods=["GET", "POST"])
@editor_required
def sql_lab() -> str:
    service = AnalyticsService()
    sql = request.form.get("sql", "").strip()
    confirm_write = request.form.get("confirm_write") == "on"
    result: dict[str, object] | None = None

    if request.method == "POST" and sql:
        try:
            result = service.execute_sql(sql, confirm_write=confirm_write)
            if result["kind"] == "write":
                log_action("sql_write", "sql_lab", None, f"Requête SQL écriture exécutée", {"sql": sql[:500]})
                flash("Requête exécutée avec succès.", "success")
        except SqlExecutionError as exc:
            flash(str(exc), "error")

    return render_template(
        "web/sql_lab.html",
        page_title="SQL Lab",
        sql=sql,
        result=result,
        examples=service.get_sql_examples(),
        history_entries=service.get_sql_history(),
        saved_views=service.get_saved_views(),
        sql_write_enabled=current_app.config["SQL_ENABLE_WRITE"],
    )


@web.route("/sql-lab/export", methods=["POST"])
@editor_required
def sql_lab_export() -> Response:
    service = AnalyticsService()
    sql = request.form.get("sql", "").strip()
    try:
        csv_content, _statement = service.export_sql_csv(sql)
    except SqlExecutionError as exc:
        flash(str(exc), "error")
        return redirect(url_for("web.sql_lab"))

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    response = Response(csv_content, mimetype="text/csv; charset=utf-8")
    response.headers["Content-Disposition"] = f"attachment; filename=sql-lab-{timestamp}.csv"
    return response


@web.route("/sql-lab/history/clear", methods=["POST"])
@editor_required
def sql_lab_history_clear() -> Response:
    service = AnalyticsService()
    service.clear_sql_history()
    log_action("clear", "sql_lab", None, "Historique SQL effacé")
    flash("Historique SQL effacé.", "success")
    return redirect(url_for("web.sql_lab"))


@web.route("/sql-lab/views/save", methods=["POST"])
@editor_required
def sql_lab_view_save() -> Response:
    service = AnalyticsService()
    try:
        service.save_sql_view(
            request.form.get("view_name", ""),
            request.form.get("view_description", ""),
            request.form.get("sql", ""),
        )
    except SqlExecutionError as exc:
        flash(str(exc), "error")
        return redirect(url_for("web.sql_lab"))
    log_action("create", "sql_view", None, f"Vue analytique sauvegardée: {request.form.get('view_name', '')}")
    flash("Vue analytique sauvegardée.", "success")
    return redirect(url_for("web.sql_lab"))


@web.route("/sql-lab/views/<view_id>/delete", methods=["POST"])
@editor_required
def sql_lab_view_delete(view_id: str) -> Response:
    service = AnalyticsService()
    service.delete_sql_view(view_id)
    log_action("delete", "sql_view", view_id, f"Vue analytique supprimée: {view_id}")
    flash("Vue analytique supprimée.", "success")
    return redirect(url_for("web.sql_lab"))


# ---------------------------------------------------------------------------
# Database Backup / Restore
# ---------------------------------------------------------------------------

# Tables in dependency order (parents before children).
_BACKUP_TABLES: list[dict] = [
    {"name": "dim_annotation", "pk": "annotation_id",
     "conflict": "(annotation_id)", "group": "shared"},
    {"name": "ref_population", "pk": "ref_pop_id",
     "conflict": "(country, region, year)", "group": "vrp"},
    {"name": "ref_city", "pk": "ref_city_id",
     "conflict": "(city_name, region, country)", "group": "vrp"},
    {"name": "dim_city", "pk": "city_id",
     "conflict": "(city_slug)", "group": "vrp"},
    {"name": "dim_time", "pk": "time_id",
     "conflict": "(year)", "group": "shared"},
    {"name": "dim_city_period_detail", "pk": "period_detail_id",
     "conflict": "(city_id, period_order, source_file)", "group": "vrp"},
    {"name": "dim_city_period_detail_item", "pk": "period_detail_item_id",
     "conflict": "(period_detail_id, item_order)", "group": "vrp"},
    {"name": "fact_city_population", "pk": "population_id",
     "conflict": "(city_id, year)", "group": "vrp"},
    {"name": "dim_city_fiche", "pk": "fiche_id",
     "conflict": "(city_id)", "group": "vrp"},
    {"name": "dim_city_fiche_section", "pk": "section_id",
     "conflict": "(fiche_id, section_order)", "group": "vrp"},
    {"name": "dim_city_photo", "pk": "photo_id", "conflict": None, "group": "vrp"},
    {"name": "dim_event", "pk": "event_id",
     "conflict": "(event_slug)", "group": "event"},
    {"name": "dim_event_location", "pk": "event_location_id", "conflict": None, "group": "event"},
    {"name": "dim_event_photo", "pk": "event_photo_id", "conflict": None, "group": "event"},
    {"name": "dim_person", "pk": "person_id",
     "conflict": "(person_slug)", "group": "person"},
    {"name": "dim_person_location", "pk": "person_location_id", "conflict": None, "group": "person"},
    {"name": "dim_person_photo", "pk": "person_photo_id", "conflict": None, "group": "person"},
    {"name": "dim_monument", "pk": "monument_id",
     "conflict": "(monument_slug)", "group": "monument"},
    {"name": "dim_monument_location", "pk": "monument_location_id", "conflict": None, "group": "monument"},
    {"name": "dim_monument_photo", "pk": "monument_photo_id", "conflict": None, "group": "monument"},
    {"name": "dim_legend", "pk": "legend_id",
     "conflict": "(legend_slug)", "group": "legend"},
    {"name": "dim_legend_location", "pk": "legend_location_id", "conflict": None, "group": "legend"},
    {"name": "dim_legend_photo", "pk": "legend_photo_id", "conflict": None, "group": "legend"},
    {"name": "dim_country", "pk": "country_id",
     "conflict": "(country_slug)", "group": "vrp"},
    {"name": "fact_country_population", "pk": "country_pop_id",
     "conflict": "(country_id, year)", "group": "vrp"},
    {"name": "dim_country_photo", "pk": "photo_id", "conflict": None, "group": "vrp"},
    {"name": "dim_region", "pk": "region_id",
     "conflict": "(region_slug)", "group": "vrp"},
    {"name": "fact_region_population", "pk": "region_pop_id",
     "conflict": "(region_id, year)", "group": "vrp"},
    {"name": "dim_region_period_detail", "pk": "region_period_id",
     "conflict": "(region_id, period_order)", "group": "vrp"},
    {"name": "dim_region_period_detail_item", "pk": "item_id",
     "conflict": "(region_period_id, item_order)", "group": "vrp"},
    {"name": "dim_region_photo", "pk": "photo_id", "conflict": None, "group": "vrp"},
    {"name": "raw_document", "pk": "document_id",
     "conflict": "(entity_type, entity_slug, document_kind)", "group": "shared"},
    {"name": "app_setting", "pk": "setting_key",
     "conflict": "(setting_key)", "group": "shared"},
]

# Export scope definitions (delta only — includes BD + photos)
_EXPORT_SCOPES = {
    "delta_all": {"label": "Derniers ajouts — Tout", "groups": {"shared", "vrp", "event", "person", "monument", "legend"}, "delta": True},
    "delta_vrp": {"label": "Derniers ajouts — V/R/P", "groups": {"shared", "vrp"}, "delta": True},
    "delta_event": {"label": "Derniers ajouts — Événements", "groups": {"shared", "event"}, "delta": True},
    "delta_person": {"label": "Derniers ajouts — Personnages", "groups": {"shared", "person"}, "delta": True},
    "delta_monument": {"label": "Derniers ajouts — Monuments", "groups": {"shared", "monument"}, "delta": True},
    "delta_legend": {"label": "Derniers ajouts — Légendes", "groups": {"shared", "legend"}, "delta": True},
}

_EXPORT_STATE_KEY = "backup_export_state"
_EXPORT_STATE_FILE = Path(__file__).resolve().parents[1] / "data" / "export_state.json"


def _reset_all_sequences(conn) -> None:
    """Reset all SERIAL/BIGSERIAL sequences to max(pk)+1 after a backup import."""
    _SEQ_RESETS = [
        ("dim_annotation",              "annotation_id"),
        ("dim_time",                     "time_id"),
        ("ref_population",               "ref_pop_id"),
        ("ref_city",                     "ref_city_id"),
        ("dim_city",                     "city_id"),
        ("dim_city_period_detail",       "period_detail_id"),
        ("dim_city_period_detail_item",  "period_detail_item_id"),
        ("fact_city_population",         "population_id"),
        ("dim_city_fiche",               "fiche_id"),
        ("dim_city_fiche_section",       "section_id"),
        ("dim_city_photo",               "photo_id"),
        ("dim_event",                    "event_id"),
        ("dim_event_location",           "event_location_id"),
        ("dim_event_photo",              "event_photo_id"),
        ("dim_person",                   "person_id"),
        ("dim_person_location",          "person_location_id"),
        ("dim_person_photo",             "person_photo_id"),
        ("dim_monument",                 "monument_id"),
        ("dim_monument_location",        "monument_location_id"),
        ("dim_monument_photo",           "monument_photo_id"),
        ("dim_legend",                   "legend_id"),
        ("dim_legend_location",          "legend_location_id"),
        ("dim_legend_photo",             "legend_photo_id"),
        ("dim_country",                  "country_id"),
        ("fact_country_population",      "country_pop_id"),
        ("dim_country_photo",            "photo_id"),
        ("dim_region",                   "region_id"),
        ("fact_region_population",       "region_pop_id"),
        ("dim_region_period_detail",     "region_period_id"),
        ("dim_region_period_detail_item","item_id"),
        ("dim_region_photo",             "photo_id"),
        ("raw_document",                 "document_id"),
    ]
    for table, pk in _SEQ_RESETS:
        try:
            conn.execute(
                f"SELECT setval(pg_get_serial_sequence('{table}', '{pk}'), "
                f"COALESCE((SELECT MAX({pk}) FROM {table}), 0) + 1, false)"
            )
        except Exception:
            try:
                conn.execute("ROLLBACK TO SAVEPOINT seq_reset")
            except Exception:
                pass
    conn.commit()


def _serialize_value(value: object) -> object:
    """Make a value JSON-serialisable."""
    if value is None or isinstance(value, (int, float, str, bool)):
        return value
    if isinstance(value, (datetime,)):
        return value.isoformat()
    if isinstance(value, bytes):
        import base64
        return {"__bytes__": base64.b64encode(value).decode()}
    return str(value)


@web.route("/sql-lab/backup/delta-counts")
@editor_required
def sql_lab_backup_delta_counts() -> Response:
    """Return counts of new rows per entity group since last export."""
    from .db import get_db
    from .services.app_state import load_json_setting

    conn = get_db()
    export_state: dict = load_json_setting(
        _EXPORT_STATE_KEY, {}, fallback_path=_EXPORT_STATE_FILE,
    )

    # Count new rows per group
    group_counts: dict[str, int] = {}
    for tdef in _BACKUP_TABLES:
        table = tdef["name"]
        pk = tdef["pk"]
        group = tdef.get("group", "shared")
        prev_max = export_state.get(table, {}).get("max_pk", 0)
        if not isinstance(prev_max, (int, float)):
            prev_max = 0
        try:
            if prev_max > 0:
                row = conn.execute(
                    f"SELECT COUNT(*) AS cnt FROM {table} WHERE {pk} > ?",
                    (prev_max,),
                ).fetchone()
            else:
                row = conn.execute(f"SELECT COUNT(*) AS cnt FROM {table}").fetchone()
            cnt = row["cnt"] if row else 0
        except Exception:
            cnt = 0
        group_counts[group] = group_counts.get(group, 0) + cnt

    # Build per-scope totals
    scope_counts: dict[str, int] = {}
    for scope_key, scope_def in _EXPORT_SCOPES.items():
        if not scope_def.get("delta"):
            continue
        total = sum(group_counts.get(g, 0) for g in scope_def["groups"])
        scope_counts[scope_key] = total

    return jsonify(scope_counts)


@web.route("/sql-lab/backup/reset-delta", methods=["POST"])
@editor_required
def sql_lab_backup_reset_delta() -> Response:
    """Reset the delta export state so all counters go to 0."""
    from .db import get_db

    conn = get_db()
    # Set max_pk to current max for each table → delta = 0
    new_state: dict = {}
    for tdef in _BACKUP_TABLES:
        table = tdef["name"]
        pk = tdef["pk"]
        try:
            row = conn.execute(f"SELECT MAX({pk}) AS mx FROM {table}").fetchone()
            mx = row["mx"] if row and row["mx"] is not None else 0
            new_state[table] = {"max_pk": mx if isinstance(mx, (int, float)) else 0, "count": 0}
        except Exception:
            pass

    from .services.app_state import save_json_setting
    save_json_setting(_EXPORT_STATE_KEY, new_state, fallback_path=_EXPORT_STATE_FILE)
    return jsonify({"success": True})


@web.route("/sql-lab/backup/export")
@editor_required
def sql_lab_backup_export() -> Response:
    """Export the database (or a subset / delta) as a JSON file for backup."""
    import json as _json
    from .db import get_db
    from .services.app_state import load_json_setting, save_json_setting

    scope_key = request.args.get("scope", "all")
    scope = _EXPORT_SCOPES.get(scope_key, _EXPORT_SCOPES["all"])
    allowed_groups = scope["groups"]
    is_delta = scope.get("delta", False)

    conn = get_db()

    # Load previous export state for delta calculation
    export_state: dict = load_json_setting(
        _EXPORT_STATE_KEY, {}, fallback_path=_EXPORT_STATE_FILE,
    )
    # export_state = {"<table_name>": {"max_pk": <int>, "count": <int>}, ...}

    backup: dict = {"_meta": {
        "exported_at": datetime.now().isoformat(),
        "backend": "postgresql",
        "scope": scope_key,
        "scope_label": scope["label"],
        "is_delta": is_delta,
        "version": 2,
    }, "tables": {}}

    new_state: dict = dict(export_state)  # carry forward previous state
    total_rows = 0

    for tdef in _BACKUP_TABLES:
        table = tdef["name"]
        group = tdef.get("group", "shared")
        pk = tdef["pk"]

        if group not in allowed_groups:
            continue

        try:
            prev_max = export_state.get(table, {}).get("max_pk", 0)
            can_delta = is_delta and table in export_state and isinstance(prev_max, (int, float)) and prev_max > 0
            if can_delta:
                rows = conn.execute(
                    f"SELECT * FROM {table} WHERE {pk} > ? ORDER BY {pk}",
                    (prev_max,),
                ).fetchall()
            else:
                rows = conn.execute(f"SELECT * FROM {table} ORDER BY {pk}").fetchall()

            serialized = [
                {k: _serialize_value(v) for k, v in dict(r).items()}
                for r in rows
            ]
            backup["tables"][table] = serialized
            total_rows += len(serialized)

            # Update state with max pk seen
            # Always recompute from DB to get the true max (handles both delta and full)
            try:
                full_row = conn.execute(f"SELECT MAX({pk}) AS mx FROM {table}").fetchone()
                full_max = full_row["mx"] if full_row and full_row["mx"] is not None else 0
                current_max = full_max if isinstance(full_max, (int, float)) else 0
            except Exception:
                current_max = 0

            new_state[table] = {"max_pk": current_max, "count": len(serialized)}

        except Exception:
            backup["tables"][table] = []

    backup["_meta"]["total_rows"] = total_rows

    # Persist the export state so future delta exports know where we left off
    save_json_setting(_EXPORT_STATE_KEY, new_state, fallback_path=_EXPORT_STATE_FILE)

    scope_suffix = scope_key.replace("_", "-")
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    payload = _json.dumps(backup, ensure_ascii=False, indent=1, default=str)
    resp = Response(payload, mimetype="application/json; charset=utf-8")
    resp.headers["Content-Disposition"] = (
        f"attachment; filename=projetcity-{scope_suffix}-{timestamp}.json"
    )
    return resp


@web.route("/sql-lab/backup/import", methods=["POST"])
@editor_required
def sql_lab_backup_import() -> Response:
    """Import a JSON backup, inserting only missing rows (ON CONFLICT DO NOTHING).
    Then validate FK relationships and report issues."""
    import json as _json
    from .db import get_db

    uploaded = request.files.get("backup_file")
    if not uploaded or not uploaded.filename:
        flash("Aucun fichier sélectionné.", "error")
        return redirect(url_for("web.sql_lab"))

    try:
        raw = uploaded.read().decode("utf-8")
        backup = _json.loads(raw)
    except Exception as exc:
        flash(f"Fichier JSON invalide: {exc}", "error")
        return redirect(url_for("web.sql_lab"))

    if "tables" not in backup:
        flash("Format de backup invalide — clé 'tables' manquante.", "error")
        return redirect(url_for("web.sql_lab"))

    conn = get_db()
    report: list[str] = []
    total_inserted = 0

    for tdef in _BACKUP_TABLES:
        table = tdef["name"]
        rows = backup["tables"].get(table, [])
        if not rows:
            continue

        conflict_clause = tdef.get("conflict")
        inserted = 0

        for idx, row in enumerate(rows):
            # Restore bytes values
            for k, v in row.items():
                if isinstance(v, dict) and "__bytes__" in v:
                    import base64
                    row[k] = base64.b64decode(v["__bytes__"])

            columns = list(row.keys())
            placeholders = ", ".join("?" for _ in columns)
            col_list = ", ".join(columns)

            if conflict_clause:
                sql = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) ON CONFLICT {conflict_clause} DO NOTHING"
            else:
                sql = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) ON CONFLICT DO NOTHING"

            sp_name = f"sp_{table}_{idx}"
            try:
                conn.execute(f"SAVEPOINT {sp_name}")
                cur = conn.execute(sql, list(row.values()))
                if hasattr(cur, "rowcount") and cur.rowcount > 0:
                    inserted += 1
                conn.execute(f"RELEASE SAVEPOINT {sp_name}")
            except Exception:
                conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")

        if inserted:
            report.append(f"{table}: +{inserted}/{len(rows)}")
            total_inserted += inserted
        elif rows:
            report.append(f"{table}: 0/{len(rows)} (déjà présent)")

    conn.commit()

    # --- Reset all SERIAL/BIGSERIAL sequences after import ---
    _reset_all_sequences(conn)

    # --- Validate FK relationships ---
    fk_checks = [
        ("fact_city_population", "city_id", "dim_city", "city_id"),
        ("fact_city_population", "time_id", "dim_time", "time_id"),
        ("fact_city_population", "annotation_id", "dim_annotation", "annotation_id"),
        ("dim_city_period_detail", "city_id", "dim_city", "city_id"),
        ("dim_city_period_detail_item", "period_detail_id", "dim_city_period_detail", "period_detail_id"),
        ("dim_city_fiche", "city_id", "dim_city", "city_id"),
        ("dim_city_fiche_section", "fiche_id", "dim_city_fiche", "fiche_id"),
        ("dim_city_photo", "city_id", "dim_city", "city_id"),
        ("fact_country_population", "country_id", "dim_country", "country_id"),
        ("fact_country_population", "time_id", "dim_time", "time_id"),
        ("dim_country_photo", "country_id", "dim_country", "country_id"),
        ("fact_region_population", "region_id", "dim_region", "region_id"),
        ("fact_region_population", "time_id", "dim_time", "time_id"),
        ("dim_region_period_detail", "region_id", "dim_region", "region_id"),
        ("dim_region_period_detail_item", "region_period_id", "dim_region_period_detail", "region_period_id"),
        ("dim_region_photo", "region_id", "dim_region", "region_id"),
        ("dim_event_location", "event_id", "dim_event", "event_id"),
        ("dim_event_photo", "event_id", "dim_event", "event_id"),
    ]

    fk_issues: list[str] = []
    for child_table, child_col, parent_table, parent_col in fk_checks:
        try:
            orphans = conn.execute(
                f"""SELECT COUNT(*) FROM {child_table} c
                    WHERE c.{child_col} IS NOT NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM {parent_table} p
                          WHERE p.{parent_col} = c.{child_col}
                      )""",
            ).fetchone()[0]
            if orphans > 0:
                fk_issues.append(f"{child_table}.{child_col} → {parent_table}: {orphans} orphelin(s)")
        except Exception:
            pass

    summary_parts = []
    if total_inserted == 0:
        summary_parts.append("Aucune nouvelle donnée — la BD est déjà à jour")
    else:
        summary_parts.append(f"{total_inserted} ligne(s) insérée(s)")
    if report:
        summary_parts.append("Détail: " + " | ".join(report))
    if fk_issues:
        summary_parts.append("⚠️ FK: " + " | ".join(fk_issues))
    else:
        summary_parts.append("✓ Toutes les relations FK sont valides")

    level = "success"
    if fk_issues:
        level = "warning"
    elif total_inserted == 0:
        level = "success"

    flash(" — ".join(summary_parts), level)
    return redirect(url_for("web.sql_lab"))


@web.route("/sql-lab/backup/import-stream", methods=["POST"])
@editor_required
def sql_lab_backup_import_stream() -> Response:
    """Streaming import: sends SSE events so the frontend shows live progress.

    Accepts both JSON (BD-only) and ZIP (BD + photos, from delta exports).
    """
    import json as _json

    uploaded = request.files.get("backup_file")
    if not uploaded or not uploaded.filename:
        def _err():
            yield 'data: ' + _json.dumps({"type": "error", "message": "Aucun fichier sélectionné."}) + '\n\n'
        return Response(_err(), mimetype="text/event-stream")

    raw_bytes = uploaded.read()
    filename = uploaded.filename or ""
    is_zip = filename.lower().endswith(".zip") or raw_bytes[:4] == b"PK\x03\x04"

    if is_zip:
        # --- ZIP import (BD + photos) — delegate to full_backup.import_full_backup ---
        db_url = current_app.config.get("DATABASE_URL", "")

        def generate_zip():
            from .db import _connect_postgres
            from .services.full_backup import import_full_backup

            conn = _connect_postgres(db_url)
            try:
                for evt in import_full_backup(conn, raw_bytes, _BACKUP_TABLES, _reset_all_sequences):
                    yield 'data: ' + _json.dumps(evt, default=str) + '\n\n'
                # Reload delta counts after import
                try:
                    log_action("import", "backup", None,
                               f"Backup ZIP importé: {filename}")
                except Exception:
                    pass
            except Exception as exc:
                yield 'data: ' + _json.dumps({"type": "error", "message": str(exc)}) + '\n\n'
            finally:
                conn.close()

        return Response(generate_zip(), mimetype="text/event-stream")

    # --- JSON import (BD-only, legacy format) ---
    try:
        backup = _json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        def _err2():
            yield 'data: ' + _json.dumps({"type": "error", "message": f"Fichier JSON invalide: {exc}"}) + '\n\n'
        return Response(_err2(), mimetype="text/event-stream")

    if "tables" not in backup:
        def _err3():
            yield 'data: ' + _json.dumps({"type": "error", "message": "Format invalide — clé 'tables' manquante."}) + '\n\n'
        return Response(_err3(), mimetype="text/event-stream")

    # Capture what we need before the request context disappears
    db_url = current_app.config.get("DATABASE_URL", "")

    fk_checks = [
        ("fact_city_population", "city_id", "dim_city", "city_id"),
        ("fact_city_population", "time_id", "dim_time", "time_id"),
        ("fact_city_population", "annotation_id", "dim_annotation", "annotation_id"),
        ("dim_city_period_detail", "city_id", "dim_city", "city_id"),
        ("dim_city_period_detail_item", "period_detail_id", "dim_city_period_detail", "period_detail_id"),
        ("dim_city_fiche", "city_id", "dim_city", "city_id"),
        ("dim_city_fiche_section", "fiche_id", "dim_city_fiche", "fiche_id"),
        ("dim_city_photo", "city_id", "dim_city", "city_id"),
        ("fact_country_population", "country_id", "dim_country", "country_id"),
        ("fact_country_population", "time_id", "dim_time", "time_id"),
        ("dim_country_photo", "country_id", "dim_country", "country_id"),
        ("fact_region_population", "region_id", "dim_region", "region_id"),
        ("fact_region_population", "time_id", "dim_time", "time_id"),
        ("dim_region_period_detail", "region_id", "dim_region", "region_id"),
        ("dim_region_period_detail_item", "region_period_id", "dim_region_period_detail", "region_period_id"),
        ("dim_region_photo", "region_id", "dim_region", "region_id"),
        ("dim_event_location", "event_id", "dim_event", "event_id"),
        ("dim_event_photo", "event_id", "dim_event", "event_id"),
    ]

    def generate():
        import base64 as _b64
        from .db import _connect_postgres

        conn = _connect_postgres(db_url)

        total_inserted = 0

        try:
            for tdef in _BACKUP_TABLES:
                table = tdef["name"]
                rows = backup["tables"].get(table, [])
                if not rows:
                    yield 'data: ' + _json.dumps({"type": "table_skip", "table": table}) + '\n\n'
                    continue

                yield 'data: ' + _json.dumps({"type": "table_start", "table": table, "row_count": len(rows)}) + '\n\n'

                conflict_clause = tdef.get("conflict")
                inserted = 0

                for idx, row in enumerate(rows):
                    for k, v in row.items():
                        if isinstance(v, dict) and "__bytes__" in v:
                            row[k] = _b64.b64decode(v["__bytes__"])

                    columns = list(row.keys())
                    placeholders = ", ".join("?" for _ in columns)
                    col_list = ", ".join(columns)

                    if conflict_clause:
                        sql = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) ON CONFLICT {conflict_clause} DO NOTHING"
                    else:
                        sql = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) ON CONFLICT DO NOTHING"

                    sp_name = f"sp_{table}_{idx}"
                    try:
                        conn.execute(f"SAVEPOINT {sp_name}")
                        cur = conn.execute(sql, list(row.values()))
                        rc = cur.rowcount if hasattr(cur, "rowcount") else 0
                        if rc > 0:
                            inserted += 1
                        conn.execute(f"RELEASE SAVEPOINT {sp_name}")
                    except Exception:
                        conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")

                yield 'data: ' + _json.dumps({"type": "table_done", "table": table, "inserted": inserted, "row_count": len(rows)}) + '\n\n'
                total_inserted += inserted

            conn.commit()

            # Reset sequences after import
            _reset_all_sequences(conn)

            # FK validation
            yield 'data: ' + _json.dumps({"type": "fk_start"}) + '\n\n'
            fk_issues = []
            for child_table, child_col, parent_table, parent_col in fk_checks:
                try:
                    orphans = conn.execute(
                        f"SELECT COUNT(*) FROM {child_table} c"
                        f" WHERE c.{child_col} IS NOT NULL"
                        f" AND NOT EXISTS ("
                        f"   SELECT 1 FROM {parent_table} p"
                        f"   WHERE p.{parent_col} = c.{child_col}"
                        f")",
                    ).fetchone()[0]
                    if orphans > 0:
                        detail = f"{child_table}.{child_col} → {parent_table}: {orphans} orphelin(s)"
                        fk_issues.append(detail)
                        yield 'data: ' + _json.dumps({"type": "fk_issue", "detail": detail}) + '\n\n'
                    else:
                        yield 'data: ' + _json.dumps({"type": "fk_ok", "relation": f"{child_table}.{child_col} → {parent_table}"}) + '\n\n'
                except Exception:
                    pass

            if total_inserted == 0:
                msg = "Aucune nouvelle donnée — la BD est déjà à jour."
            else:
                msg = f"{total_inserted} ligne(s) insérée(s)."
            if fk_issues:
                msg += f" ⚠️ {len(fk_issues)} problème(s) FK."
            else:
                msg += " ✓ Toutes les relations FK sont valides."

            yield 'data: ' + _json.dumps({"type": "summary", "message": msg, "inserted": total_inserted}) + '\n\n'

            try:
                log_action("import", "backup", None,
                           f"Backup streaming importé: {total_inserted} ligne(s) insérée(s)")
            except Exception:
                pass  # logging failure should not break the import

        except Exception as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            yield 'data: ' + _json.dumps({"type": "error", "message": str(exc)}) + '\n\n'
        finally:
            conn.close()

    return Response(generate(), mimetype="text/event-stream")


# ---------------------------------------------------------------------------
# Full Backup (BD + Photos)
# ---------------------------------------------------------------------------

@web.route("/backup/export-full")
@editor_required
def backup_export_full() -> Response:
    """Download a single ZIP containing the full DB backup + all photos."""
    from .db import _connect_postgres
    from .services.full_backup import export_full_backup_streaming

    db_url = current_app.config.get("DATABASE_URL", "")
    scope_groups = {"shared", "vrp", "event", "person", "monument", "legend"}
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    filename = f"projetcity-full-backup-{timestamp}.zip"

    def generate():
        conn = _connect_postgres(db_url)
        try:
            yield from export_full_backup_streaming(conn, _BACKUP_TABLES, scope_groups)
        finally:
            conn.close()

    return Response(
        generate(),
        mimetype="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@web.route("/backup/export-delta")
@editor_required
def backup_export_delta() -> Response:
    """Export delta (BD + photos) as a ZIP since the last export."""
    from .db import _connect_postgres
    from .services.app_state import load_json_setting, save_json_setting
    from .services.full_backup import export_delta_backup_streaming

    scope_key = request.args.get("scope", "delta_all")
    scope = _EXPORT_SCOPES.get(scope_key)
    if scope is None or not scope.get("delta"):
        scope_key = "delta_all"
        scope = _EXPORT_SCOPES["delta_all"]

    db_url = current_app.config.get("DATABASE_URL", "")
    export_state: dict = load_json_setting(
        _EXPORT_STATE_KEY, {}, fallback_path=_EXPORT_STATE_FILE,
    )

    scope_suffix = scope_key.replace("_", "-")
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    filename = f"projetcity-{scope_suffix}-{timestamp}.zip"

    def generate():
        conn = _connect_postgres(db_url)
        try:
            yield from export_delta_backup_streaming(
                conn, _BACKUP_TABLES, scope["groups"], export_state,
                scope_key=scope_key, scope_label=scope["label"],
                export_state_key=_EXPORT_STATE_KEY,
            )
        finally:
            conn.close()

    return Response(
        generate(),
        mimetype="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@web.route("/backup/export-photos/<entity_type>")
@editor_required
def backup_export_entity_photos(entity_type: str) -> Response:
    """Download a ZIP with all photos for a given entity type."""
    from .db import get_db
    from .services.full_backup import export_entity_photos_zip

    valid_types = ("city", "event", "person", "monument", "country", "region", "legend")
    if entity_type not in valid_types:
        return jsonify({"success": False, "error": f"Type inconnu: {entity_type}"}), 400

    conn = get_db()
    buf = export_entity_photos_zip(conn, entity_type)
    if buf is None:
        flash("Aucune photo à exporter.", "info")
        return redirect(url_for("web.sql_lab"))

    labels = {"city": "villes", "event": "evenements", "person": "personnages",
              "monument": "monuments", "country": "pays", "region": "regions",
              "legend": "legendes"}
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    filename = f"photos-{labels.get(entity_type, entity_type)}-{timestamp}.zip"

    return Response(
        buf.read(),
        mimetype="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@web.route("/backup/import-full", methods=["POST"])
@editor_required
def backup_import_full() -> Response:
    """Phase 1: Upload the ZIP to a temp file on the volume, return JSON."""
    uploaded = request.files.get("backup_file")
    if not uploaded:
        return jsonify({"success": False, "error": "Aucun fichier envoyé."})

    # Save to a temp path (on the persistent volume if available)
    import tempfile, os
    volume = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
    tmp_dir = volume if volume else tempfile.gettempdir()
    tmp_path = os.path.join(tmp_dir, "_pending_backup.zip")
    uploaded.save(tmp_path)
    size_mb = os.path.getsize(tmp_path) / (1024 * 1024)

    return jsonify({"success": True, "path": tmp_path, "size_mb": round(size_mb, 1)})


@web.route("/backup/process-full", methods=["POST"])
@editor_required
def backup_process_full() -> Response:
    """Phase 2: Read the uploaded ZIP from disk and process with SSE streaming."""
    import json as _json
    from .services.full_backup import import_full_backup

    tmp_path = request.json.get("path", "") if request.is_json else ""
    db_url = current_app.config.get("DATABASE_URL", "")

    def generate():
        from .db import _connect_postgres
        import os

        if not tmp_path or not os.path.isfile(tmp_path):
            yield f'data: {_json.dumps({"type":"error","message":"Fichier temporaire introuvable."})}\n\n'
            return

        with open(tmp_path, "rb") as f:
            zip_bytes = f.read()

        conn = _connect_postgres(db_url)
        try:
            for evt in import_full_backup(conn, zip_bytes, _BACKUP_TABLES, _reset_all_sequences):
                yield f"data: {_json.dumps(evt, ensure_ascii=False)}\n\n"
        except Exception as exc:
            yield f'data: {_json.dumps({"type":"error","message":str(exc)})}\n\n'
        finally:
            conn.close()
            # Clean up temp file
            try:
                os.unlink(tmp_path)
            except Exception:
                pass

    return Response(generate(), mimetype="text/event-stream")


# ---------------------------------------------------------------------------
# Add City
# ---------------------------------------------------------------------------

# NOTE: The old /add-city landing page + compare/merge/import flow was removed
# in favor of the AI Lab. Only the slug-check helper is kept because AI Lab
# calls it to detect existing cities before generation.


@web.route("/add-city/check-slug")
@editor_required
def add_city_check_slug() -> Response:
    """AJAX: return existing city info for a given slug."""
    from .db import get_db
    slug = request.args.get("slug", "").strip()
    if not slug:
        return jsonify({"exists": False})
    conn = get_db()
    row = conn.execute(
        "SELECT city_id, city_name, city_slug, country, region FROM dim_city WHERE city_slug = ?",
        (slug,),
    ).fetchone()
    if not row:
        return jsonify({"exists": False})
    city_id = row["city_id"]
    pop_count = conn.execute(
        "SELECT COUNT(*) FROM fact_city_population WHERE city_id = ?", (city_id,)
    ).fetchone()[0]
    pop_range = conn.execute(
        "SELECT MIN(year), MAX(year) FROM fact_city_population WHERE city_id = ?", (city_id,)
    ).fetchone()
    period_count = conn.execute(
        "SELECT COUNT(*) FROM dim_city_period_detail WHERE city_id = ?", (city_id,)
    ).fetchone()[0]
    fiche = conn.execute(
        "SELECT fiche_id FROM dim_city_fiche WHERE city_id = ?", (city_id,)
    ).fetchone()
    fiche_sections = 0
    if fiche:
        fiche_sections = conn.execute(
            "SELECT COUNT(*) FROM dim_city_fiche_section WHERE fiche_id = ?", (fiche[0],)
        ).fetchone()[0]
    from app.services.city_photos import get_city_photo
    has_photo = get_city_photo(row["city_slug"], conn).get("has_photo", False)
    return jsonify({
        "exists": True,
        "city_name": row["city_name"],
        "city_slug": row["city_slug"],
        "country": row["country"],
        "region": row["region"],
        "pop_count": pop_count,
        "min_year": pop_range[0],
        "max_year": pop_range[1],
        "period_count": period_count,
        "fiche_sections": fiche_sections,
        "has_photo": has_photo,
    })


@web.route("/cities/<city_slug>/photo", methods=["POST"])
@editor_required
def city_photo_import(city_slug: str) -> Response:
    """Fetch or upload a photo for an existing city."""
    from .db import get_db
    conn = get_db()
    row = conn.execute(
        "SELECT city_name, region, country FROM dim_city WHERE city_slug = ?", (city_slug,)
    ).fetchone()
    if not row:
        flash("Ville introuvable.", "error")
        return redirect(url_for("web.city_directory"))

    city_name, region, country = row

    # Check for uploaded file first
    uploaded = request.files.get("photo_file")
    if uploaded and uploaded.filename:
        from .services.city_import import save_uploaded_photo
        result = save_uploaded_photo(city_slug, uploaded)
    else:
        result = fetch_and_save_city_photo(city_slug, city_name, region, country)

    if result["success"]:
        flash(f"Photo importée: {result['filename']}", "success")
        log_action("upload_photo", "city", city_slug, f"Photo importée pour {city_name}: {result['filename']}")
    else:
        flash(result["error"], "error")
    return redirect(url_for("web.city_detail", city_slug=city_slug))


# ------------------------------------------------------------------
#  Photo Library
# ------------------------------------------------------------------

@web.route("/cities/<city_slug>/photos/upload", methods=["POST"])
@editor_required
def city_photo_upload(city_slug: str) -> Response:
    """Upload one or more photos to the city library."""
    from .db import get_db
    from .services.city_photos import save_photo_to_library

    conn = get_db()
    row = conn.execute(
        "SELECT city_id FROM dim_city WHERE city_slug = ?", (city_slug,)
    ).fetchone()
    if not row:
        flash("Ville introuvable.", "error")
        return redirect(url_for("web.city_directory"))

    files = request.files.getlist("photo_files")
    if not files or all(not f.filename for f in files):
        flash("Aucun fichier sélectionné.", "error")
        return redirect(url_for("web.city_detail", city_slug=city_slug))

    imported = 0
    for f in files:
        if not f.filename:
            continue
        result = save_photo_to_library(
            conn, row["city_id"], city_slug,
            f.read(), f.filename,
            attribution="Photo uploadée manuellement.",
        )
        if result["success"]:
            imported += 1

    flash(f"{imported} photo(s) ajoutée(s) à la bibliothèque.", "success")
    log_action("upload_photo", "city", city_slug, f"{imported} photo(s) uploadée(s) pour la ville {city_slug}")
    return redirect(url_for("web.city_detail", city_slug=city_slug))


@web.route("/cities/<city_slug>/photos/search")
def city_photo_search(city_slug: str) -> Response:
    """AJAX: search Wikipedia for city images and return candidates."""
    from .db import get_db

    conn = get_db()
    row = conn.execute(
        "SELECT city_name, region, country FROM dim_city WHERE city_slug = ?", (city_slug,)
    ).fetchone()
    if not row:
        return jsonify({"error": "Ville introuvable.", "images": []})

    return jsonify(geographic_images(row["city_name"], row["region"], row["country"], query=request.args.get("q", "")))


@web.route("/cities/<city_slug>/photos/search-commons")
def city_photo_search_commons(city_slug: str) -> Response:
    """AJAX: search Wikimedia Commons for city images and return candidates."""
    from .db import get_db

    conn = get_db()
    row = conn.execute(
        "SELECT city_name, region, country FROM dim_city WHERE city_slug = ?", (city_slug,)
    ).fetchone()
    if not row:
        return jsonify({"error": "Ville introuvable.", "images": []})

    return jsonify(geographic_images(row["city_name"], row["region"], row["country"], source="commons"))


@web.route("/cities/<city_slug>/photos/import-web", methods=["POST"])
@editor_required
def city_photo_import_web(city_slug: str) -> Response:
    """Import selected web images into the city library."""
    from .db import get_db
    from .services.city_photos import download_web_image, save_photo_to_library

    conn = get_db()
    row = conn.execute(
        "SELECT city_id FROM dim_city WHERE city_slug = ?", (city_slug,)
    ).fetchone()
    if not row:
        return jsonify({"error": "Ville introuvable.", "imported": 0})

    data = request.get_json(silent=True)
    if not data or not isinstance(data.get("images"), list):
        return jsonify({"error": "Aucune image sélectionnée.", "imported": 0})

    imported = 0
    for img in data["images"]:
        url = img.get("url", "")
        if not url:
            continue
        result = download_web_image(url)
        if not result:
            continue
        file_bytes, ext = result
        save_result = save_photo_to_library(
            conn, row["city_id"], city_slug,
            file_bytes, f"web-import{ext}",
            source_url=img.get("source_page", ""),
            attribution=img.get("attribution") or "Wikipedia/Wikimedia — vérifier les licences.",
            image_url=url,
        )
        if save_result["success"]:
            imported += 1

    if imported:
        log_action("upload_photo", "city", city_slug, f"{imported} photo(s) importée(s) depuis le web pour la ville {city_slug}")
    return jsonify({"imported": imported})


@web.route("/cities/<city_slug>/photos/<int:photo_id>/delete", methods=["POST"])
@editor_required
def city_photo_delete(city_slug: str, photo_id: int) -> Response:
    """Delete a photo from the library."""
    from .db import get_db
    from .services.city_photos import delete_photo_from_library

    conn = get_db()
    deleted = delete_photo_from_library(conn, photo_id, city_slug)
    if deleted:
        flash("Photo supprimée.", "success")
        log_action("delete_photo", "city", city_slug, f"Photo #{photo_id} supprimée de la ville {city_slug}")
    else:
        flash("Photo introuvable.", "error")
    return redirect(url_for("web.city_detail", city_slug=city_slug))


@web.route("/cities/<city_slug>/photos/<int:photo_id>/primary", methods=["POST"])
@editor_required
def city_photo_set_primary(city_slug: str, photo_id: int) -> Response:
    """Set a photo as the primary for the city."""
    from .db import get_db
    from .services.city_photos import set_photo_primary

    conn = get_db()
    row = conn.execute(
        "SELECT city_id FROM dim_city WHERE city_slug = ?", (city_slug,)
    ).fetchone()
    if not row:
        flash("Ville introuvable.", "error")
        return redirect(url_for("web.city_directory"))

    set_photo_primary(conn, photo_id, row["city_id"])
    flash("Photo principale mise à jour.", "success")
    log_action("update_photo", "city", city_slug, f"Photo #{photo_id} définie comme principale pour la ville {city_slug}")
    return redirect(url_for("web.city_detail", city_slug=city_slug))


# ---- Annotation photo routes ----

@web.route("/cities/<city_slug>/annotations/manual-search")
def annotation_manual_search(city_slug: str) -> Response:
    return _manual_photo_search()


def _manual_photo_search() -> Response:
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"images": []})
    return jsonify(geographic_images("", query=query))


@web.route("/cities/<city_slug>/annotations/<int:annotation_id>/photo/search")
def annotation_photo_search(city_slug: str, annotation_id: int) -> Response:
    """AJAX: search web images for an annotation."""
    from .db import get_db

    conn = get_db()
    city_row = conn.execute(
        "SELECT city_name, region, country FROM dim_city WHERE city_slug = ?", (city_slug,)
    ).fetchone()
    ann_row = conn.execute(
        "SELECT annotation_label FROM dim_annotation WHERE annotation_id = ?", (annotation_id,)
    ).fetchone()
    if not city_row or not ann_row:
        return jsonify({"error": "Introuvable.", "images": []})

    return jsonify(geographic_images(city_row["city_name"], city_row["region"], city_row["country"],
                                     label=ann_row["annotation_label"]))


@web.route("/cities/<city_slug>/annotations/<int:annotation_id>/photo/save", methods=["POST"])
@editor_required
def annotation_photo_save(city_slug: str, annotation_id: int) -> Response:
    """Save a web image as the annotation photo."""
    from .db import get_db
    from .services.city_photos import save_annotation_photo

    conn = get_db()
    data = request.get_json(silent=True)
    if not data or not data.get("url"):
        return jsonify({"success": False, "error": "URL manquante."})

    result = save_annotation_photo(
        conn, annotation_id, data["url"], data.get("source_page", ""),
        city_slug=city_slug, attribution=data.get("attribution"),
    )
    if result.get("success"):
        log_action("upload_photo", "annotation", str(annotation_id),
                   f"Photo web ajoutée à l'annotation #{annotation_id} de la ville {city_slug}")
    return jsonify(result)


@web.route("/cities/<city_slug>/annotations/<int:annotation_id>/photo/link", methods=["POST"])
@editor_required
def annotation_photo_link(city_slug: str, annotation_id: int) -> Response:
    """Link an existing city photo to an annotation."""
    from .db import get_db
    from .services.city_photos import link_existing_photo_to_annotation

    conn = get_db()
    data = request.get_json(silent=True)
    if not data or not data.get("photo_id"):
        return jsonify({"success": False, "error": "photo_id manquant."})

    result = link_existing_photo_to_annotation(
        conn, annotation_id, city_slug, int(data["photo_id"]),
    )
    if result.get("success"):
        log_action("link_photo", "annotation", str(annotation_id),
                   f"Photo #{data['photo_id']} liée à l'annotation #{annotation_id} de la ville {city_slug}")
    return jsonify(result)


# ---- Annotation CRUD routes ----

@web.route("/cities/<city_slug>/annotations/years")
def annotation_available_years(city_slug: str) -> Response:
    """AJAX: return years available for annotation linking."""
    from .db import get_db
    conn = get_db()
    rows = conn.execute(
        """
        SELECT fcp.year, fcp.population_id, fcp.annotation_id
        FROM fact_city_population fcp
        JOIN dim_city dc ON dc.city_id = fcp.city_id
        WHERE dc.city_slug = ?
        ORDER BY fcp.year
        """,
        (city_slug,),
    ).fetchall()
    years = [{"year": r["year"], "has_annotation": r["annotation_id"] is not None} for r in rows]
    return jsonify({"years": years})


@web.route("/cities/<city_slug>/annotations", methods=["POST"])
@editor_required
def annotation_create(city_slug: str) -> Response:
    """AJAX: create a new annotation and link it to a year."""
    from .db import get_db
    conn = get_db()
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"success": False, "error": "Données manquantes."})

    label = (data.get("label") or "").strip()
    color = (data.get("color") or "red").strip()
    ann_type = (data.get("type") or "event").strip()
    year = data.get("year")

    if not label or not year:
        return jsonify({"success": False, "error": "Label et année requis."})

    try:
        year = int(year)
    except (ValueError, TypeError):
        return jsonify({"success": False, "error": "Année invalide."})

    # Verify the year exists for this city
    pop_row = conn.execute(
        """
        SELECT fcp.population_id, fcp.annotation_id
        FROM fact_city_population fcp
        JOIN dim_city dc ON dc.city_id = fcp.city_id
        WHERE dc.city_slug = ? AND fcp.year = ?
        """,
        (city_slug, year),
    ).fetchone()
    if not pop_row:
        return jsonify({"success": False, "error": f"Année {year} introuvable pour cette ville."})
    if pop_row["annotation_id"]:
        return jsonify({"success": False, "error": f"L'année {year} a déjà une annotation."})

    # Insert annotation
    cur = conn.execute(
        "INSERT INTO dim_annotation (annotation_label, annotation_color, annotation_type) VALUES (?, ?, ?)",
        (label, color, ann_type),
    )
    annotation_id = cur.lastrowid

    # Link to year
    conn.execute(
        "UPDATE fact_city_population SET annotation_id = ? WHERE population_id = ?",
        (annotation_id, pop_row["population_id"]),
    )
    conn.commit()
    log_action("create", "annotation", str(annotation_id),
               f"Annotation créée pour la ville {city_slug}, année {year}: {label}")
    return jsonify({"success": True, "annotation_id": annotation_id})


@web.route("/cities/<city_slug>/annotations/<int:annotation_id>", methods=["PUT"])
@editor_required
def annotation_update(city_slug: str, annotation_id: int) -> Response:
    """AJAX: update an existing annotation."""
    from .db import get_db
    conn = get_db()
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"success": False, "error": "Données manquantes."})

    label = (data.get("label") or "").strip()
    color = (data.get("color") or "").strip()
    ann_type = (data.get("type") or "").strip()
    new_year = data.get("year")

    if not label:
        return jsonify({"success": False, "error": "Label requis."})

    # Update annotation fields
    updates = ["annotation_label = ?"]
    params: list = [label]
    if color:
        updates.append("annotation_color = ?")
        params.append(color)
    if ann_type:
        updates.append("annotation_type = ?")
        params.append(ann_type)
    params.append(annotation_id)

    conn.execute(
        f"UPDATE dim_annotation SET {', '.join(updates)} WHERE annotation_id = ?",
        params,
    )

    # If year changed, move the annotation link
    if new_year is not None:
        try:
            new_year = int(new_year)
        except (ValueError, TypeError):
            return jsonify({"success": False, "error": "Année invalide."})

        # Find current year link
        old_pop = conn.execute(
            """
            SELECT fcp.population_id, fcp.year
            FROM fact_city_population fcp
            JOIN dim_city dc ON dc.city_id = fcp.city_id
            WHERE dc.city_slug = ? AND fcp.annotation_id = ?
            """,
            (city_slug, annotation_id),
        ).fetchone()

        if not old_pop or old_pop["year"] != new_year:
            # Verify new year exists and is free
            new_pop = conn.execute(
                """
                SELECT fcp.population_id, fcp.annotation_id
                FROM fact_city_population fcp
                JOIN dim_city dc ON dc.city_id = fcp.city_id
                WHERE dc.city_slug = ? AND fcp.year = ?
                """,
                (city_slug, new_year),
            ).fetchone()
            if not new_pop:
                return jsonify({"success": False, "error": f"Année {new_year} introuvable."})
            if new_pop["annotation_id"] and new_pop["annotation_id"] != annotation_id:
                return jsonify({"success": False, "error": f"L'année {new_year} a déjà une annotation."})

            # Unlink old year
            if old_pop:
                conn.execute(
                    "UPDATE fact_city_population SET annotation_id = NULL WHERE population_id = ?",
                    (old_pop["population_id"],),
                )
            # Link new year
            conn.execute(
                "UPDATE fact_city_population SET annotation_id = ? WHERE population_id = ?",
                (annotation_id, new_pop["population_id"]),
            )

    conn.commit()
    log_action("update", "annotation", str(annotation_id),
               f"Annotation #{annotation_id} modifiée pour la ville {city_slug}: {label}")
    return jsonify({"success": True})


@web.route("/cities/<city_slug>/annotations/<int:annotation_id>", methods=["DELETE"])
@editor_required
def annotation_delete(city_slug: str, annotation_id: int) -> Response:
    """AJAX: delete an annotation and unlink it from its year."""
    from .db import get_db
    from .services.city_photos import ANNOTATION_PHOTO_DIR
    conn = get_db()

    # Get annotation info (for photo cleanup)
    ann = conn.execute(
        "SELECT photo_filename FROM dim_annotation WHERE annotation_id = ?",
        (annotation_id,),
    ).fetchone()
    if not ann:
        return jsonify({"success": False, "error": "Annotation introuvable."})

    # Unlink from fact_city_population
    conn.execute(
        "UPDATE fact_city_population SET annotation_id = NULL WHERE annotation_id = ?",
        (annotation_id,),
    )

    # Delete photo file if exists
    if ann["photo_filename"]:
        photo_path = ANNOTATION_PHOTO_DIR / ann["photo_filename"]
        if photo_path.exists():
            photo_path.unlink()

    # Delete annotation
    conn.execute("DELETE FROM dim_annotation WHERE annotation_id = ?", (annotation_id,))
    conn.commit()
    log_action("delete", "annotation", str(annotation_id),
               f"Annotation #{annotation_id} supprimée de la ville {city_slug}")
    return jsonify({"success": True})


@web.route("/cities/<city_slug>/fiche", methods=["POST"])
@editor_required
def city_fiche_import(city_slug: str) -> Response:
    """Import a fiche complète for an existing city."""
    from .db import get_db
    conn = get_db()
    row = conn.execute(
        "SELECT city_id, city_name FROM dim_city WHERE city_slug = ?", (city_slug,)
    ).fetchone()
    if not row:
        flash("Ville introuvable.", "error")
        return redirect(url_for("web.city_directory"))

    city_id, city_name = row["city_id"], row["city_name"]
    fiche_text = request.form.get("fiche_text", "").strip()

    if not fiche_text:
        flash("Le champ fiche complète est vide.", "error")
        return redirect(url_for("web.city_detail", city_slug=city_slug))

    try:
        _header, sections = parse_fiche_text(fiche_text)
        if not sections:
            flash("Aucune section détectée dans le texte.", "error")
            return redirect(url_for("web.city_detail", city_slug=city_slug))

        import_city_fiche(conn, city_id, city_slug, fiche_text, sections)
        conn.commit()
        flash(f"Fiche complète importée pour {city_name} — {len(sections)} sections.", "success")
        log_action("import", "fiche", city_slug, f"Fiche importée pour {city_name}: {len(sections)} sections")
    except Exception as exc:
        conn.rollback()
        flash(f"Erreur fiche complète: {exc}", "error")

    return redirect(url_for("web.city_detail", city_slug=city_slug))


@web.route("/cities/<city_slug>/fiche/delete", methods=["POST"])
@editor_required
def city_fiche_delete(city_slug: str) -> Response:
    """Delete the fiche complète for a city."""
    from .db import get_db
    conn = get_db()
    row = conn.execute(
        "SELECT city_id, city_name FROM dim_city WHERE city_slug = ?", (city_slug,)
    ).fetchone()
    if not row:
        flash("Ville introuvable.", "error")
        return redirect(url_for("web.city_directory"))

    try:
        deleted = delete_city_fiche(conn, row["city_id"], city_slug)
        conn.commit()
        if deleted:
            flash(f"Fiche complète supprimée pour {row['city_name']}.", "success")
            log_action("delete", "fiche", city_slug, f"Fiche supprimée pour {row['city_name']}")
        else:
            flash("Aucune fiche à supprimer.", "error")
    except Exception as exc:
        conn.rollback()
        flash(f"Erreur suppression fiche: {exc}", "error")

    return redirect(url_for("web.city_detail", city_slug=city_slug))


# ------------------------------------------------------------------
# ------------------------------------------------------------------
#  Geographic coverage (regions / states)
# ------------------------------------------------------------------

@web.route("/geo-coverage")
@editor_required
def geo_coverage() -> str:
    """Geographic coverage for every country and region known to the database."""
    from .db import get_db
    from .services.city_import import REGION_ALIASES, _COUNTRY_ISO2, normalize_region_name_fr

    conn = get_db()
    dimension_regions = conn.execute(
        """SELECT country_name, region_name
           FROM dim_region
           WHERE country_name IS NOT NULL AND region_name IS NOT NULL
           ORDER BY LOWER(country_name), LOWER(region_name)"""
    ).fetchall()

    def _region_key(name):
        # Collapse "Departamento de Santa Cruz" / "Département de Santa Cruz" / "Santa Cruz"
        # to the same bucket regardless of source table.
        return (normalize_region_name_fr(name) or name or "").casefold()

    def _clean_label(name):
        return normalize_region_name_fr(name) or name or ""

    region_country_by_key = {
        _region_key(row["region_name"]): row["country_name"]
        for row in dimension_regions
        if _is_dashboard_country_name(row["country_name"])
    }

    raw_rows = conn.execute(
        """SELECT c.city_name, c.city_slug, c.region, c.country,
                  MAX(f.population) AS peak_pop,
                  COUNT(DISTINCT f.year) AS data_points
           FROM dim_city c
           LEFT JOIN fact_city_population f ON f.city_id = c.city_id
           GROUP BY c.city_id
           ORDER BY c.country, c.region, c.city_name"""
    ).fetchall()
    rows = []
    for raw_row in raw_rows:
        row = dict(raw_row)
        if not _is_dashboard_country_name(row["country"]):
            region_key = _region_key(row["region"]) if row["region"] else ""
            row["country"] = region_country_by_key.get(region_key)
        if _is_dashboard_country_name(row["country"]):
            rows.append(row)

    # Load reference cities (if table exists)
    ref_rows: list = []
    try:
        ref_rows = conn.execute(
            "SELECT city_name, region, country, population, rank FROM ref_city ORDER BY country, region, rank"
        ).fetchall()
        ref_rows = [row for row in ref_rows if _is_dashboard_country_name(row["country"])]
    except Exception:
        pass  # table may not exist yet

    dimension_regions = [
        row for row in dimension_regions if _is_dashboard_country_name(row["country_name"])
    ]

    def _country_key(name: str) -> str:
        return _COUNTRY_ISO2.get(name, name.casefold())

    import unicodedata as _ud

    def _ascii(name: str) -> str:
        return _ud.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii").lower().strip()

    def _city_match_key(name: str) -> str:
        normalized = _ascii(name)
        if normalized.endswith(" city"):
            normalized = normalized[:-5].strip()
        for prefix in ("city of ", "ville de "):
            if normalized.startswith(prefix):
                normalized = normalized[len(prefix):].strip()
        return normalized

    country_options = _dashboard_country_options()
    option_by_key = {_country_key(option["value"]): option for option in country_options}
    for option in country_options:
        option_by_key[_country_key(option["label"])] = option

    # Index ref cities by region
    ref_by_region: dict[tuple[str, str], list[dict]] = {}
    seen_ref_names: dict[tuple[str, str], set[str]] = {}
    for rr in ref_rows:
        key = (_country_key(rr["country"]), _region_key(rr["region"]))
        name_key = _ascii(rr["city_name"])
        if name_key in seen_ref_names.setdefault(key, set()):
            continue
        seen_ref_names[key].add(name_key)
        ref_by_region.setdefault(key, []).append({
            "city_name": rr["city_name"],
            "population": rr["population"] or 0,
            "rank": rr["rank"] or 0,
        })

    existing_by_region: dict[tuple[str, str], set[str]] = {}
    existing_ascii_by_region: dict[tuple[str, str], set[str]] = {}
    for r in rows:
        if not r["region"]:
            continue
        key = (_country_key(r["country"]), _region_key(r["region"]))
        if key not in existing_by_region:
            existing_by_region[key] = set()
            existing_ascii_by_region[key] = set()
        existing_by_region[key].add(r["city_name"].lower().strip())
        existing_ascii_by_region[key].add(_city_match_key(r["city_name"]))

    def _ref_in_db(ref_name: str, key: tuple[str, str]) -> bool:
        """Check if a reference city matches a DB city after conservative normalization."""
        names = existing_by_region.get(key, set())
        ascii_names = existing_ascii_by_region.get(key, set())
        rn = ref_name.lower().strip()
        if rn in names:
            return True
        return _city_match_key(ref_name) in ascii_names

    # Build per-region data
    region_data: dict[tuple[str, str], dict] = {}
    for r in rows:
        if not r["region"]:
            continue
        key = (_country_key(r["country"]), _region_key(r["region"]))
        if key not in region_data:
            region_data[key] = {
                "country": r["country"],
                "region": r["region"],
                "cities": [],
            }
        region_data[key]["cities"].append({
            "city_name": r["city_name"],
            "city_slug": r["city_slug"],
            "peak_pop": r["peak_pop"] or 0,
            "data_points": r["data_points"] or 0,
        })

    region_labels: dict[tuple[str, str], str] = {}
    region_country_names: dict[tuple[str, str], str] = {}
    for row in dimension_regions:
        key = (_country_key(row["country_name"]), _region_key(row["region_name"]))
        region_labels[key] = _clean_label(row["region_name"])
        region_country_names[key] = row["country_name"]
    for key, data in region_data.items():
        region_labels.setdefault(key, _clean_label(data["region"]) or "Sans région")
        region_country_names.setdefault(key, data["country"])
    for rr in ref_rows:
        key = (_country_key(rr["country"]), _region_key(rr["region"]))
        region_labels.setdefault(key, _clean_label(rr["region"]))
        region_country_names.setdefault(key, rr["country"])

    country_keys = list(dict.fromkeys(
        [_country_key(option["value"]) for option in country_options]
        + [key[0] for key in region_labels]
    ))
    countries = []
    for country_key in country_keys:
        option = option_by_key.get(country_key)
        fallback_name = next(
            (name for key, name in region_country_names.items() if key[0] == country_key),
            country_key,
        )
        country = option or {"value": fallback_name, "label": fallback_name}
        regions = []
        for key, label in sorted(region_labels.items(), key=lambda item: item[1].casefold()):
            if key[0] != country_key:
                continue
            cities = region_data.get(key, {}).get("cities", [])
            ref_with_status = [
                {**ref, "in_db": _ref_in_db(ref["city_name"], key)}
                for ref in ref_by_region.get(key, [])
            ]
            regions.append({
                "name": label,
                "value": REGION_ALIASES.get(label, label),
                "covered": bool(cities),
                "city_count": len(cities),
                "cities": cities,
                "ref_cities": ref_with_status,
                "ref_total": len(ref_with_status),
                "ref_covered": sum(1 for ref in ref_with_status if ref["in_db"]),
            })
        countries.append({
            **country,
            "regions": regions,
            "region_total": len(regions),
            "region_covered": sum(1 for region in regions if region["covered"]),
            "missing_regions": [region["name"] for region in regions if not region["covered"]],
            "city_count": sum(region["city_count"] for region in regions),
            "ref_total": sum(region["ref_total"] for region in regions),
            "ref_covered": sum(region["ref_covered"] for region in regions),
        })

    total_cities = len(rows)
    total_ref = sum(len(refs) for refs in ref_by_region.values())
    total_ref_covered = sum(country["ref_covered"] for country in countries)
    total_regions = sum(country["region_total"] for country in countries)
    total_regions_covered = sum(country["region_covered"] for country in countries)

    return render_template(
        "web/geo_coverage.html",
        page_title="Couverture géographique",
        total_cities=total_cities,
        total_ref=total_ref,
        total_ref_covered=total_ref_covered,
        total_regions=total_regions,
        total_regions_covered=total_regions_covered,
        countries=countries,
    )


@web.route("/geo-coverage/expand-ref", methods=["POST"])
@editor_required
def geo_coverage_expand_ref():
    """Add 20 more reference cities for a region via Mammouth AI."""
    import json as _json
    from .db import get_db
    from .services.city_import import REGION_ALIASES, _COUNTRY_ISO2
    from .services.ai_service import load_settings, generate_city

    region = request.form.get("region", "").strip()
    country = request.form.get("country", "").strip()
    if not region or not country:
        return jsonify(success=False, error="Région et pays requis"), 400

    country_iso = _COUNTRY_ISO2.get(country)
    country_aliases = {
        name for name, iso in _COUNTRY_ISO2.items() if country_iso and iso == country_iso
    } | {country}
    country_option = next(
        (option for option in _dashboard_country_options() if option["value"] in country_aliases),
        None,
    )
    if country_option:
        country = country_option["value"]
        country_aliases.add(country_option["label"])

    canonical_region = REGION_ALIASES.get(region, region)
    region_aliases = {
        label for label, value in REGION_ALIASES.items() if value == canonical_region
    } | {region, canonical_region}
    region = canonical_region

    conn = get_db()
    existing_ref = conn.execute(
        "SELECT city_name, rank FROM ref_city WHERE region = ANY(?) AND country = ANY(?)",
        (list(region_aliases), list(country_aliases)),
    ).fetchall()
    initial_request = not existing_ref
    known_names = set()
    for r in existing_ref:
        known_names.add(r["city_name"].lower().strip())

    current_max_rank = max((row["rank"] or 0 for row in existing_ref), default=0)
    exclusion_list = ", ".join(sorted(known_names))

    settings = load_settings()
    api_key = settings.get("api_key", "")
    model = request.form.get("model", "").strip() or settings.get("model", "")
    if not api_key:
        return jsonify(success=False, error=f"Clé API {settings.get('provider_label', 'IA')} non configurée"), 500

    new_cities: list[dict] = []
    TARGET = 20

    # Build a disambiguation note when the region name could be confused with a country.
    # e.g. "Niger" is both a Nigerian state and a neighboring country.
    _region_is_also_country = region.lower() != country.lower() and region.lower() in {
        k.lower() for k in _COUNTRY_ISO2
    }
    _disambiguation = (
        f" IMPORTANT: \"{region}\" est ici un État/une région administrative de {country}, "
        f"PAS le pays {region}. Toutes les villes doivent être situées dans l'État/la région "
        f"\"{region}\" à l'intérieur de {country}."
        if _region_is_also_country else ""
    )

    if initial_request:
        prompts = [
            (
                f"Liste les 20 villes les plus peuplées de l'État/région \"{region}\" "
                f"en {country} (subdivision administrative, PAS le pays \"{region}\").\n\n"
                f"Toutes les villes DOIVENT être situées dans l'État/région \"{region}\" "
                f"en {country}.{_disambiguation}\n"
                f"Utilise la population de la ville ou municipalité, pas celle de l'aire métropolitaine. "
                f"Inclus les villes déjà connues si elles font partie des 20 plus importantes.\n"
                f"Réponds en JSON array: "
                f'[] si aucune ville ne peut être identifiée, sinon '
                f'[{{"city_name": "Nom", "population": 12345, "rank": 1}}].\n'
                f"Trie par population décroissante, avec des rangs continus de 1 à 20. "
                f"Utilise les noms courants français si applicable.\n"
                f"UNIQUEMENT le JSON array, aucun markdown, aucun texte autour."
            )
        ]
    else:
        # Try progressively smaller settlements when extending an existing reference list.
        prompts = [
        (
            f"Liste 30 villes et municipalités de l'État/région \"{region}\" "
            f"en {country}.{_disambiguation}\n"
            f"Toutes les villes DOIVENT être situées dans l'État/région \"{region}\" en {country}. "
            f"qui ne sont PAS dans cette liste: [__EXCLUSIONS__].\n\n"
            f"Inclus des villes moyennes et petites (10 000 à 100 000 habitants), "
            f"pas seulement les grandes métropoles.\n"
            f"Réponds en JSON array: "
            f'[{{"city_name": "Nom", "population": 12345, "rank": {current_max_rank + 1}}}]\n'
            f"Trie par population décroissante. "
            f"Utilise les noms courants français si applicable.\n"
            f"UNIQUEMENT le JSON array, aucun markdown, aucun texte autour."
        ),
        (
            f"Liste 30 petites villes et villages de l'État/région \"{region}\" "
            f"en {country}.{_disambiguation}\n"
            f"Toutes les villes DOIVENT être dans l'État/région \"{region}\" en {country}. "
            f"de moins de 50 000 habitants.\n\n"
            f"NE PAS inclure ces villes déjà connues: [__EXCLUSIONS__].\n\n"
            f"Inclus des municipalités, villages, petites villes régionales.\n"
            f"Réponds en JSON array: "
            f'[{{"city_name": "Nom", "population": 5000, "rank": 1}}]\n'
            f"Trie par population décroissante.\n"
            f"UNIQUEMENT le JSON array, aucun markdown."
        ),
        (
            f"Donne-moi 30 localités/municipalités/villages de l'État/région \"{region}\" "
            f"en {country}.{_disambiguation}\n"
            f"Toutes les villes DOIVENT être dans l'État/région \"{region}\" en {country}. "
            f"qui sont moins connues, entre 1 000 et 30 000 habitants.\n\n"
            f"EXCLURE absolument: [__EXCLUSIONS__].\n\n"
            f"Réponds en JSON array: "
            f'[{{"city_name": "Nom", "population": 3000, "rank": 1}}]\n'
            f"UNIQUEMENT le JSON array."
        ),
        (
            f"Nomme 30 autres communautés de l'État/région \"{region}\" "
            f"en {country}.{_disambiguation}\n"
            f"Toutes les villes DOIVENT être dans l'État/région \"{region}\" en {country}. "
            f"qui ne sont dans aucune de ces listes: [__EXCLUSIONS__].\n"
            f"Même les très petits villages de quelques centaines d'habitants.\n"
            f"JSON array: "
            f'[{{"city_name": "Nom", "population": 500, "rank": 1}}]\n'
            f"UNIQUEMENT le JSON array."
        ),
        ]

    for prompt_template in prompts:
        if len(new_cities) >= TARGET:
            break
        prompt = prompt_template.replace("__EXCLUSIONS__", exclusion_list)

        result = generate_city(
            api_key, model, "", prompt,
            max_tokens=2000, temperature=0.2 if initial_request else 0.7, lab_step=True,
        )
        if not result.get("success"):
            continue

        reply = result.get("reply", "").strip()
        if reply.startswith("```"):
            reply = reply.split("\n", 1)[-1]
        if reply.endswith("```"):
            reply = reply.rsplit("```", 1)[0]
        reply = reply.strip()

        start = reply.find("[")
        end = reply.rfind("]")
        if start == -1 or end == -1:
            continue
        try:
            parsed = _json.loads(reply[start:end + 1])
        except _json.JSONDecodeError:
            continue

        for c in parsed:
            if not isinstance(c, dict) or "city_name" not in c:
                continue
            name = c["city_name"].strip()
            if name.lower() in known_names:
                continue
            rank = current_max_rank + len(new_cities) + 1
            new_cities.append({
                "city_name": name,
                "region": region,
                "country": country,
                "population": c.get("population", 0),
                "rank": rank,
            })
            known_names.add(name.lower())

        # Update exclusion list for next prompt round
        exclusion_list = ", ".join(sorted(known_names))

    if not new_cities:
        return jsonify(success=False, error="Aucune nouvelle ville trouvée après plusieurs tentatives"), 500

    # Insert into DB
    inserted = 0
    for c in new_cities[:TARGET]:
        result = conn.execute(
            """INSERT INTO ref_city
               (city_name, region, country, population, rank)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (city_name, region, country) DO NOTHING""",
            (c["city_name"], c["region"], c["country"],
             c["population"], c["rank"]),
        )
        inserted += max(result.rowcount, 0)
    conn.commit()

    if inserted:
        log_action("import", "ref_city", None,
                   f"Expansion référence: {inserted} villes ajoutées pour {region} ({country})")
    return jsonify(success=True, inserted=inserted, cities=[c["city_name"] for c in new_cities[:TARGET]])


@web.route("/geo-coverage/reset-ref", methods=["POST"])
@editor_required
def geo_coverage_reset_ref():
    """Delete all ref_city rows for a given region+country so the user can regenerate cleanly."""
    from .db import get_db
    from .services.city_import import REGION_ALIASES, _COUNTRY_ISO2

    region = request.form.get("region", "").strip()
    country = request.form.get("country", "").strip()
    if not region or not country:
        return jsonify(success=False, error="Région et pays requis"), 400

    # Build alias sets (same logic as expand_ref)
    country_iso = _COUNTRY_ISO2.get(country)
    country_aliases = {
        name for name, iso in _COUNTRY_ISO2.items() if country_iso and iso == country_iso
    } | {country}
    country_option = next(
        (option for option in _dashboard_country_options() if option["value"] in country_aliases),
        None,
    )
    if country_option:
        country = country_option["value"]
        country_aliases.add(country_option["label"])

    canonical_region = REGION_ALIASES.get(region, region)
    region_aliases = {
        label for label, value in REGION_ALIASES.items() if value == canonical_region
    } | {region, canonical_region}

    conn = get_db()
    result = conn.execute(
        "DELETE FROM ref_city WHERE region = ANY(?) AND country = ANY(?)",
        (list(region_aliases), list(country_aliases)),
    )
    deleted = result.rowcount
    conn.commit()

    if deleted:
        log_action("delete", "ref_city", None,
                   f"Réinitialisation références: {deleted} villes supprimées pour {canonical_region} ({country})")
    return jsonify(success=True, deleted=deleted)


@web.route("/geo-coverage/expand-regions", methods=["POST"])
@editor_required
def geo_coverage_expand_regions():
    """Add 20 more regions for a country via Mammouth AI (inserts into dim_region)."""
    import json as _json
    from .db import get_db
    from .services.city_import import REGION_ALIASES, _COUNTRY_ISO2, slugify, normalize_region_name_fr
    from .services.ai_service import load_settings, generate_city

    country = request.form.get("country", "").strip()
    if not country:
        return jsonify(success=False, error="Pays requis"), 400

    country_iso = _COUNTRY_ISO2.get(country)
    country_aliases = {
        name for name, iso in _COUNTRY_ISO2.items() if country_iso and iso == country_iso
    } | {country}
    country_option = next(
        (option for option in _dashboard_country_options() if option["value"] in country_aliases),
        None,
    )
    if country_option:
        country = country_option["value"]
        country_aliases.add(country_option["label"])

    conn = get_db()
    existing = conn.execute(
        "SELECT region_name FROM dim_region WHERE country_name = ANY(?)",
        (list(country_aliases),),
    ).fetchall()
    known_names: set[str] = set()
    for row in existing:
        canonical = REGION_ALIASES.get(row["region_name"], row["region_name"])
        known_names.add(canonical.lower().strip())
        known_names.add(row["region_name"].lower().strip())

    initial_request = not existing
    exclusion_list = ", ".join(sorted(known_names))

    settings = load_settings()
    api_key = settings.get("api_key", "")
    model = request.form.get("model", "").strip() or settings.get("model", "")
    if not api_key:
        return jsonify(success=False, error=f"Clé API {settings.get('provider_label', 'IA')} non configurée"), 500

    TARGET = 20
    new_regions: list[dict[str, str]] = []

    if initial_request:
        prompts = [
            (
                f"Liste les 20 principales régions administratives de premier niveau de {country} "
                f"(provinces, états, régions, gouvernorats, préfectures — selon le pays).\n\n"
                f"Utilise les noms officiels courants en français si applicable, sinon le nom local.\n"
                f"Réponds en JSON array: "
                f'[{{"region_name": "Nom"}}].\n'
                f"Trie par ordre alphabétique. UNIQUEMENT le JSON array, aucun markdown, aucun texte autour."
            )
        ]
    else:
        prompts = [
            (
                f"Liste 30 régions administratives (premier ou deuxième niveau) de {country} "
                f"qui ne sont PAS dans cette liste: [__EXCLUSIONS__].\n\n"
                f"Inclus des subdivisions moins connues, régions historiques, districts.\n"
                f"Réponds en JSON array: "
                f'[{{"region_name": "Nom"}}]\n'
                f"UNIQUEMENT le JSON array, aucun markdown, aucun texte autour."
            ),
            (
                f"Nomme 30 autres subdivisions de {country} "
                f"(comtés, préfectures, districts, régions historiques) "
                f"qui ne sont dans aucune de ces listes: [__EXCLUSIONS__].\n"
                f"JSON array: "
                f'[{{"region_name": "Nom"}}]\n'
                f"UNIQUEMENT le JSON array."
            ),
        ]

    for prompt_template in prompts:
        if len(new_regions) >= TARGET:
            break
        prompt = prompt_template.replace("__EXCLUSIONS__", exclusion_list)

        result = generate_city(
            api_key, model, "", prompt,
            max_tokens=2000, temperature=0.2 if initial_request else 0.7, lab_step=True,
        )
        if not result.get("success"):
            continue

        reply = result.get("reply", "").strip()
        if reply.startswith("```"):
            reply = reply.split("\n", 1)[-1]
        if reply.endswith("```"):
            reply = reply.rsplit("```", 1)[0]
        reply = reply.strip()

        start = reply.find("[")
        end = reply.rfind("]")
        if start == -1 or end == -1:
            continue
        try:
            parsed = _json.loads(reply[start:end + 1])
        except _json.JSONDecodeError:
            continue

        for entry in parsed:
            if not isinstance(entry, dict) or "region_name" not in entry:
                continue
            name = str(entry["region_name"]).strip()
            # Normalize: strip administrative prefixes ("Division de", "District de", etc.)
            # so "Division de Rangpur" collapses to "Rangpur" and doesn't create a duplicate.
            name = normalize_region_name_fr(name) or name
            if not name or name.lower() in known_names:
                continue
            new_regions.append({"region_name": name})
            known_names.add(name.lower())

        exclusion_list = ", ".join(sorted(known_names))

    if not new_regions:
        return jsonify(success=False, error="Aucune nouvelle région trouvée après plusieurs tentatives"), 500

    inserted = 0
    uid = g.user["user_id"] if hasattr(g, "user") and g.user else None
    for reg in new_regions[:TARGET]:
        region_name = reg["region_name"]
        region_slug = slugify(f"{region_name}-{country}")
        try:
            result = conn.execute(
                """INSERT INTO dim_region (region_name, region_slug, country_name, region_color,
                                           source_file, created_by_user_id, updated_by_user_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(region_slug) DO NOTHING""",
                (region_name, region_slug, country, "#4b5563",
                 "geo-coverage-expand", uid, uid),
            )
            inserted += max(result.rowcount, 0)
        except Exception:
            conn.rollback()
            continue
    conn.commit()

    if inserted:
        log_action("import", "dim_region", None,
                   f"Expansion régions: {inserted} régions ajoutées pour {country}")
        # Sync the country_regions JSON so the country detail page stays consistent
        try:
            country_row = conn.execute(
                "SELECT country_slug FROM dim_country WHERE country_name = ?", (country,)
            ).fetchone()
            if country_row:
                _sync_country_regions_json(conn, country_row["country_slug"], country)
        except Exception:
            pass
    return jsonify(success=True, inserted=inserted,
                   regions=[r["region_name"] for r in new_regions[:TARGET]])


# ------------------------------------------------------------------
#  Reference population
# ------------------------------------------------------------------

@web.route("/reference-population")
def reference_population() -> str:
    service = AnalyticsService()
    data = service.get_reference_population_overview()
    return render_template(
        "web/reference_population.html",
        page_title="Population de référence",
        **data,
    )


# ------------------------------------------------------------------
#  Options
# ------------------------------------------------------------------

@web.route("/options/photo", methods=["GET", "POST"])
@login_required
def profile_photo() -> Response:
    import secrets
    from io import BytesIO
    from flask import abort
    from PIL import Image, ImageOps
    from .db import get_db

    uid = g.user["user_id"]
    db = get_db()
    if request.method != "POST":
        row = db.execute("SELECT image FROM user_avatar WHERE user_id=?", (uid,)).fetchone()
        if not row:
            abort(404)
        return Response(bytes(row["image"]), mimetype="image/png",
                        headers={"Cache-Control": "private, no-store"})

    token = session.get("photo_token")
    if not token or not secrets.compare_digest(token.encode(), request.form.get("csrf", "").encode()):
        abort(403)
    destination = url_for("web.options", _anchor="profile-photo")
    if request.form.get("action") == "remove":
        db.execute("DELETE FROM user_avatar WHERE user_id=?", (uid,))
    else:
        upload = request.files.get("photo")
        limit = 5 * 1024 * 1024
        raw = upload.read(limit + 1) if upload else b""
        if len(raw) > limit:
            flash("La photo dépasse la limite de 5 Mo.", "error")
            return redirect(destination)
        try:
            with Image.open(BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as image:
                if image.width * image.height > 25_000_000:
                    flash("Photo trop grande : maximum 25 mégapixels.", "error")
                    return redirect(destination)
                image.draft("RGB", (512, 512))
                square = ImageOps.fit(ImageOps.exif_transpose(image).convert("RGBA"),
                                      (192, 192), method=Image.Resampling.LANCZOS)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            flash("Photo illisible. Choisissez une image JPG, PNG ou WebP.", "error")
            return redirect(destination)
        square.info.clear()
        output = BytesIO()
        square.save(output, format="PNG")
        db.execute("""INSERT INTO user_avatar(user_id,image) VALUES (?,?)
                      ON CONFLICT (user_id) DO UPDATE SET image=excluded.image""", (uid, output.getvalue()))
    db.commit()
    flash("Photo de profil mise à jour.", "success")
    return redirect(destination)


@web.route("/options", methods=["GET"])
@login_required
def options() -> str:
    import secrets
    from .services.ai_service import PROVIDERS, get_default_provider, load_provider_settings
    from .services.app_state import load_json_setting

    session.setdefault("photo_token", secrets.token_urlsafe(32))
    if g.user["role"] not in ("admin", "collaborateur"):
        return render_template("web/options.html", page_title="Options")

    provider_settings = {pid: load_provider_settings(pid) for pid in PROVIDERS}
    countries = _dashboard_country_options()
    saved = load_json_setting("dashboard_settings", {"countries": None})
    saved_values = saved.get("countries")
    if saved_values is None:
        dashboard_countries = [option["value"] for option in countries]
    else:
        dashboard_countries = [str(v) for v in saved_values]
    return render_template(
        "web/options.html",
        page_title="Options",
        providers=PROVIDERS,
        provider_settings=provider_settings,
        default_provider=get_default_provider(),
        carto_api_key=load_json_setting("map_settings", {"carto_api_key": ""}).get("carto_api_key", ""),
        carto_env_key=bool(current_app.config.get("CARTO_API_KEY")),
        countries=countries,
        dashboard_countries=dashboard_countries,
    )


@web.route("/ai-lab")
@collaborator_required
def ai_lab() -> str:
    from .services.ai_service import load_prompt

    prompt_city = load_prompt("city_data_step1.txt")
    prompt_details = load_prompt("city_data_step2.txt")
    prompt_fiche = load_prompt("city_data_step3.txt")
    prompt_event = load_prompt("event_data.txt")
    prompt_country = load_prompt("country_data_step1.txt")
    prompt_country_details = load_prompt("country_data_step2.txt")
    prompt_country_fiche = load_prompt("country_data_step3.txt")
    prompt_region = load_prompt("region_data_step1.txt")
    prompt_region_details = load_prompt("region_data_step2.txt")
    prompt_region_fiche = load_prompt("region_data_step3.txt")
    from .db import get_db
    conn = get_db()
    countries_for_region = [r["country_name"] for r in conn.execute(
        "SELECT country_name FROM dim_country ORDER BY LOWER(country_name), country_name"
    ).fetchall()]
    countries_for_event = countries_for_region
    regions_for_event = [r["region_name"] for r in conn.execute(
        "SELECT region_name FROM dim_region ORDER BY LOWER(region_name), region_name"
    ).fetchall()]
    from .services.event_service import CATEGORY_LABELS, CATEGORY_EMOJIS
    prompt_refine_event = load_prompt("event_refine.txt")
    events_for_refine = [dict(r) for r in conn.execute(
        "SELECT event_name, event_slug, event_year, event_category "
        "FROM dim_event ORDER BY event_year DESC, LOWER(event_name), event_name"
    ).fetchall()]
    prompt_person = load_prompt("person_data.txt")
    prompt_refine_person = load_prompt("person_refine.txt")
    from .services.person_service import CATEGORY_LABELS as PERSON_CATEGORY_LABELS
    from .services.person_service import CATEGORY_EMOJIS as PERSON_CATEGORY_EMOJIS
    persons_for_refine = [dict(r) for r in conn.execute(
        "SELECT person_name, person_slug, birth_year, person_category "
        "FROM dim_person ORDER BY birth_year DESC NULLS LAST, LOWER(person_name), person_name"
    ).fetchall()]
    countries_for_person = countries_for_region
    regions_for_person = regions_for_event
    prompt_monument = load_prompt("monument_data.txt")
    prompt_refine_monument = load_prompt("monument_refine.txt")
    from .services.monument_service import CATEGORY_LABELS as MONUMENT_CATEGORY_LABELS
    from .services.monument_service import CATEGORY_EMOJIS as MONUMENT_CATEGORY_EMOJIS
    monuments_for_refine = [dict(r) for r in conn.execute(
        "SELECT monument_name, monument_slug, construction_year, monument_category "
        "FROM dim_monument ORDER BY construction_year DESC NULLS LAST, LOWER(monument_name), monument_name"
    ).fetchall()]
    countries_for_monument = countries_for_region
    regions_for_monument = regions_for_event
    prompt_legend = load_prompt("legend_data.txt")
    prompt_refine_legend = load_prompt("legend_refine.txt")
    from .services.legend_service import CATEGORY_LABELS as LEGEND_CATEGORY_LABELS
    from .services.legend_service import CATEGORY_EMOJIS as LEGEND_CATEGORY_EMOJIS
    from .services.legend_service import TYPE_LABELS as LEGEND_TYPE_LABELS
    from .services.legend_service import TYPE_EMOJIS as LEGEND_TYPE_EMOJIS
    legends_for_refine = [dict(r) for r in conn.execute(
        "SELECT legend_name, legend_slug, year_reported, legend_category, legend_type "
        "FROM dim_legend ORDER BY year_reported DESC NULLS LAST, LOWER(legend_name), legend_name"
    ).fetchall()]
    countries_for_legend = countries_for_region
    regions_for_legend = regions_for_event
    # --- All available countries & regions for Ville suggestion (dim_country + dim_region + dim_city + ref_city) ---
    _city_countries_set: set[str] = set()
    _city_regions_map: dict[str, set[str]] = {}
    for r in conn.execute("SELECT country_name FROM dim_country WHERE country_name IS NOT NULL").fetchall():
        _city_countries_set.add(r["country_name"].strip())
    for r in conn.execute("SELECT country_name, region_name FROM dim_region WHERE country_name IS NOT NULL").fetchall():
        c = r["country_name"].strip()
        _city_countries_set.add(c)
        if r["region_name"]:
            _city_regions_map.setdefault(c, set()).add(r["region_name"].strip())
    for r in conn.execute("SELECT DISTINCT country, region FROM dim_city WHERE country IS NOT NULL").fetchall():
        c = r["country"].strip()
        _city_countries_set.add(c)
        if r["region"]:
            _city_regions_map.setdefault(c, set()).add(r["region"].strip())
    try:
        for r in conn.execute("SELECT DISTINCT country, region FROM ref_city WHERE country IS NOT NULL").fetchall():
            c = r["country"].strip()
            _city_countries_set.add(c)
            if r["region"]:
                _city_regions_map.setdefault(c, set()).add(r["region"].strip())
    except Exception:
        pass
    countries_for_city_suggest = sorted((c for c in _city_countries_set if c), key=lambda s: s.casefold())
    regions_by_country_for_city = {
        c: sorted(regs, key=lambda s: s.casefold())
        for c, regs in _city_regions_map.items()
    }
    cities_for_legend = [r["city_name"] for r in conn.execute(
        "SELECT city_name FROM dim_city ORDER BY LOWER(city_name), city_name"
    ).fetchall()]
    # --- Inventions & Créations ---
    from .services.invention_service import (
        CATEGORY_EMOJIS as INV_CAT_EMOJIS,
        CATEGORY_LABELS as INV_CAT_LABELS,
        PERIOD_OPTIONS as INV_PERIOD_OPTIONS,
    )
    from .services.creation_service import (
        CATEGORY_EMOJIS as CR_CAT_EMOJIS,
        CATEGORY_LABELS as CR_CAT_LABELS,
        CREATION_SUBCATEGORIES as CR_SUBCATEGORIES,
        SUBCATEGORY_LABELS as CR_SUBCAT_LABELS,
    )
    prompt_invention = load_prompt("invention_data.txt")
    prompt_refine_invention = load_prompt("invention_refine.txt")
    prompt_creation = load_prompt("creation_data.txt")
    prompt_refine_creation = load_prompt("creation_refine.txt")
    inventions_for_refine = [dict(r) for r in conn.execute(
        "SELECT invention_name, invention_slug, invention_year, period_label, invention_category "
        "FROM dim_invention ORDER BY invention_year DESC NULLS LAST, LOWER(invention_name), invention_name"
    ).fetchall()]
    creations_for_refine = [dict(r) for r in conn.execute(
        "SELECT creation_name, creation_slug, creation_year, period_label, creation_category, creation_subcategory "
        "FROM dim_creation ORDER BY creation_year DESC NULLS LAST, LOWER(creation_name), creation_name"
    ).fetchall()]
    # --- Refine: Ville / Région / Pays ---
    prompt_refine_city = load_prompt("city_refine.txt")
    prompt_refine_region = load_prompt("region_refine.txt")
    prompt_refine_country = load_prompt("country_refine.txt")
    prompt_refine_city_dates = load_prompt("city_refine_dates.txt")
    prompt_refine_region_dates = load_prompt("region_refine_dates.txt")
    prompt_refine_country_dates = load_prompt("country_refine_dates.txt")
    try:
        cities_for_refine = [dict(r) for r in conn.execute(
            "SELECT city_name, city_slug, country, region, population_validated "
            "FROM dim_city ORDER BY LOWER(city_name), city_name"
        ).fetchall()]
    except Exception:
        conn.rollback()
        cities_for_refine = [dict(r) for r in conn.execute(
            "SELECT city_name, city_slug, country, region "
            "FROM dim_city ORDER BY LOWER(city_name), city_name"
        ).fetchall()]
    try:
        regions_for_refine = [dict(r) for r in conn.execute(
            "SELECT region_name, region_slug, country_name, population_validated "
            "FROM dim_region ORDER BY LOWER(region_name), region_name"
        ).fetchall()]
    except Exception:
        conn.rollback()
        regions_for_refine = [dict(r) for r in conn.execute(
            "SELECT region_name, region_slug, country_name "
            "FROM dim_region ORDER BY LOWER(region_name), region_name"
        ).fetchall()]
    try:
        countries_for_refine = [dict(r) for r in conn.execute(
            "SELECT country_name, country_slug, population_validated "
            "FROM dim_country ORDER BY LOWER(country_name), country_name"
        ).fetchall()]
    except Exception:
        conn.rollback()
        countries_for_refine = [dict(r) for r in conn.execute(
            "SELECT country_name, country_slug "
            "FROM dim_country ORDER BY LOWER(country_name), country_name"
        ).fetchall()]
    return render_template(
        "web/ai_lab.html",
        page_title="AI Lab",
        prompt_city=prompt_city,
        prompt_details=prompt_details,
        prompt_fiche=prompt_fiche,
        prompt_event=prompt_event,
        prompt_country=prompt_country,
        prompt_country_details=prompt_country_details,
        prompt_country_fiche=prompt_country_fiche,
        prompt_region=prompt_region,
        prompt_region_details=prompt_region_details,
        prompt_region_fiche=prompt_region_fiche,
        countries_for_region=countries_for_region,
        countries_for_event=countries_for_event,
        regions_for_event=regions_for_event,
        event_category_labels=CATEGORY_LABELS,
        event_category_emojis=CATEGORY_EMOJIS,
        prompt_refine_event=prompt_refine_event,
        events_for_refine=events_for_refine,
        prompt_person=prompt_person,
        prompt_refine_person=prompt_refine_person,
        person_category_labels=PERSON_CATEGORY_LABELS,
        person_category_emojis=PERSON_CATEGORY_EMOJIS,
        persons_for_refine=persons_for_refine,
        countries_for_person=countries_for_person,
        regions_for_person=regions_for_person,
        prompt_monument=prompt_monument,
        prompt_refine_monument=prompt_refine_monument,
        monument_category_labels=MONUMENT_CATEGORY_LABELS,
        monument_category_emojis=MONUMENT_CATEGORY_EMOJIS,
        monuments_for_refine=monuments_for_refine,
        countries_for_monument=countries_for_monument,
        regions_for_monument=regions_for_monument,
        prompt_legend=prompt_legend,
        prompt_refine_legend=prompt_refine_legend,
        legend_category_labels=LEGEND_CATEGORY_LABELS,
        legend_category_emojis=LEGEND_CATEGORY_EMOJIS,
        legend_type_labels=LEGEND_TYPE_LABELS,
        legend_type_emojis=LEGEND_TYPE_EMOJIS,
        legends_for_refine=legends_for_refine,
        countries_for_legend=countries_for_legend,
        regions_for_legend=regions_for_legend,
        cities_for_legend=cities_for_legend,
        countries_for_city_suggest=countries_for_city_suggest,
        regions_by_country_for_city=regions_by_country_for_city,
        prompt_invention=prompt_invention,
        prompt_refine_invention=prompt_refine_invention,
        invention_category_labels=INV_CAT_LABELS,
        invention_category_emojis=INV_CAT_EMOJIS,
        inventions_for_refine=inventions_for_refine,
        period_options=INV_PERIOD_OPTIONS,
        prompt_creation=prompt_creation,
        prompt_refine_creation=prompt_refine_creation,
        creation_category_labels=CR_CAT_LABELS,
        creation_category_emojis=CR_CAT_EMOJIS,
        creation_subcategories=CR_SUBCATEGORIES,
        creation_subcategory_labels=CR_SUBCAT_LABELS,
        creations_for_refine=creations_for_refine,
        prompt_refine_city=prompt_refine_city,
        prompt_refine_region=prompt_refine_region,
        prompt_refine_country=prompt_refine_country,
        prompt_refine_city_dates=prompt_refine_city_dates,
        prompt_refine_region_dates=prompt_refine_region_dates,
        prompt_refine_country_dates=prompt_refine_country_dates,
        cities_for_refine=cities_for_refine,
        regions_for_refine=regions_for_refine,
        countries_for_refine=countries_for_refine,
    )


@web.route("/options/save", methods=["POST"])
@collaborator_required
def options_save() -> Response:
    from .services.ai_service import PROVIDERS, load_provider_settings, save_provider_settings, set_default_provider
    from .services.app_state import save_json_setting

    for pid in PROVIDERS:
        key_field, model_field = f"{pid}_api_key", f"{pid}_model"
        # Legacy single-provider form fields (api_key / model) map to Mammouth.
        if pid == "mammouth" and key_field not in request.form and "api_key" in request.form:
            key_field, model_field = "api_key", "model"
        if key_field not in request.form and model_field not in request.form:
            continue
        settings = load_provider_settings(pid)
        if key_field in request.form:
            settings["api_key"] = request.form.get(key_field, "").strip()
        model = request.form.get(model_field, "").strip()
        if model:
            settings["model"] = model
        save_provider_settings(settings, pid)
    if request.form.get("default_provider"):
        set_default_provider(request.form["default_provider"])
    if "carto_api_key" in request.form:
        save_json_setting("map_settings", {"carto_api_key": request.form.get("carto_api_key", "").strip()})
    available_countries = {option["value"] for option in _dashboard_country_options()}
    selected_countries = [
        country for country in request.form.getlist("dashboard_country")
        if country in available_countries
    ]
    save_json_setting("dashboard_settings", {"countries": selected_countries})
    log_action("update", "settings", None, "Paramètres AI sauvegardés")
    flash("Paramètres enregistrés.", "success")
    return redirect(url_for("web.options"))


@web.route("/options/test", methods=["POST"])
@collaborator_required
def options_test() -> Response:
    from .services.ai_service import get_provider_info, load_provider_settings, resolve_provider, test_connection

    provider = resolve_provider()
    info = get_provider_info(provider)
    api_key = request.form.get("api_key", "").strip()
    model = request.form.get("model", "").strip() or info["default_model"]
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {info['label']} fournie."})
    result = test_connection(api_key, model, provider)
    if result.get("success"):
        result["tokens_total"] = load_provider_settings(provider).get("tokens_used", 0)
    return jsonify(result)


@web.route("/options/reset-tokens", methods=["POST"])
@collaborator_required
def options_reset_tokens() -> Response:
    from .services.ai_service import get_provider_info, reset_tokens, resolve_provider
    provider = resolve_provider()
    reset_tokens(provider)
    log_action("update", "settings", None, f"Compteur de tokens {get_provider_info(provider)['label']} réinitialisé")
    return jsonify({"success": True, "tokens_used": 0, "provider": provider})


@web.route("/ai/models", methods=["GET"])
@editor_required
def ai_models() -> Response:
    """Chat-capable models for a provider (``?provider=mammouth|openrouter``)."""
    from .services.ai_service import fetch_models, load_provider_settings, resolve_provider

    provider = resolve_provider()
    settings = load_provider_settings(provider)
    models = fetch_models(provider, settings.get("api_key", ""))
    return jsonify({
        "success": bool(models),
        "provider": provider,
        "default_model": settings.get("model", ""),
        "has_key": bool(settings.get("api_key")),
        "models": models,
        "error": "" if models else "Impossible de récupérer la liste des modèles.",
    })


@web.route("/options/generate", methods=["POST"])
@collaborator_required
def options_generate() -> Response:
    from .services.ai_service import load_settings, generate_city

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": "Aucune clé API configurée. Enregistrez d'abord votre clé."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    city_input = request.form.get("city_input", "").strip()
    prompt_text = request.form.get("prompt_text", "").strip()

    if not city_input:
        return jsonify({"success": False, "error": "Veuillez entrer un nom de ville."})
    if not prompt_text:
        return jsonify({"success": False, "error": "Le prompt est vide."})

    max_tokens = int(request.form.get("max_tokens", 2000))
    result = generate_city(api_key, model, city_input, prompt_text, max_tokens=max_tokens,
                           lab_step=True)
    if result.get("success") or result.get("tokens"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/suggest-city", methods=["POST"])
@editor_required
def ai_lab_suggest_city() -> Response:
    """Suggest a city not yet in the DB — either from Géo-couverture missing cities (ref_city) or randomly via AI."""
    from .services.ai_service import load_settings, generate_suggestion
    from .services.relation_service import _norm_city, _norm_country, _norm_region
    from .db import get_db
    import random

    filter_country = request.form.get("country", "").strip()
    filter_region = request.form.get("region", "").strip()
    use_geo = request.form.get("use_geo_coverage") == "on"

    conn = get_db()
    existing_rows = conn.execute(
        "SELECT city_name, region, country FROM dim_city ORDER BY country, region"
    ).fetchall()

    # ---- Mode 1: Pick directly from missing major cities in Géo-couverture (ref_city) ----
    if use_geo:
        existing_keys = {
            (_norm_city(r["city_name"]), _norm_country(r["country"]))
            for r in existing_rows
        }
        try:
            ref_rows = conn.execute(
                "SELECT city_name, region, country, population, rank FROM ref_city ORDER BY country, region, rank"
            ).fetchall()
        except Exception:
            ref_rows = []

        fc_norm = _norm_country(filter_country) if filter_country else ""
        fr_norm = _norm_region(filter_region) if filter_region else ""
        missing: list[dict] = []
        for rr in ref_rows:
            if fc_norm and _norm_country(rr["country"]) != fc_norm:
                continue
            if fr_norm and _norm_region(rr["region"]) != fr_norm:
                continue
            if (_norm_city(rr["city_name"]), _norm_country(rr["country"])) in existing_keys:
                continue
            missing.append(dict(rr))

        if not missing:
            scope = ", ".join(filter(None, (filter_region, filter_country))) or "tous les pays"
            return jsonify({
                "success": False,
                "error": f"Aucune ville manquante dans Géo-couverture pour {scope}. Décochez l'option pour une suggestion aléatoire IA.",
            })

        picked = random.choice(missing)
        label_parts = [picked["city_name"]]
        if picked.get("region"):
            label_parts.append(picked["region"])
        if picked.get("country") and not filter_country:
            label_parts.append(picked["country"])
        return jsonify({
            "success": True,
            "reply": ", ".join(label_parts),
            "source": "geo_coverage",
            "remaining": len(missing),
        })

    # ---- Mode 2: Completely random city via AI (any country/region) ----
    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    fc_norm = _norm_country(filter_country) if filter_country else ""
    fr_norm = _norm_region(filter_region) if filter_region else ""

    if filter_country and filter_region:
        existing_in_region = [
            r["city_name"] for r in existing_rows
            if _norm_country(r["country"]) == fc_norm and _norm_region(r["region"]) == fr_norm
        ]
        if existing_in_region:
            shuffled = list(existing_in_region)
            random.shuffle(shuffled)
            prompt = (
                f"La région {filter_region} ({filter_country}) a déjà ces villes dans ma base: "
                f"{', '.join(shuffled[:80])}.\n"
                f"Suggère UNE autre ville de {filter_region} qui n'est PAS dans cette liste. "
                f"Varie entre grandes villes, villes moyennes et petites villes connues.\n"
                f"Réponds UNIQUEMENT avec: NomVille, {filter_region}\nAucun autre texte."
            )
        else:
            prompt = (
                f"Suggère une ville notable de: {filter_region} ({filter_country}).\n"
                f"Réponds UNIQUEMENT avec: NomVille, {filter_region}\nAucun autre texte."
            )
    elif filter_country:
        existing_in_country = [
            f"{r['city_name']} ({r['region']})" for r in existing_rows
            if _norm_country(r["country"]) == fc_norm
        ]
        random.shuffle(existing_in_country)
        ex_txt = (
            f"Ma base contient déjà ces villes pour {filter_country}: {', '.join(existing_in_country[:80])}.\n"
            if existing_in_country else ""
        )
        prompt = (
            f"{ex_txt}Suggère UNE ville réelle et notable de {filter_country} qui n'est PAS dans cette liste. "
            f"Choisis aléatoirement dans différentes régions.\n"
            f"Réponds UNIQUEMENT avec: NomVille, Région, {filter_country}\nAucun autre texte."
        )
    else:
        sample = [f"{r['city_name']} ({r['country']})" for r in existing_rows]
        random.shuffle(sample)
        prompt = (
            f"Suggère UNE ville réelle et notable n'importe où dans le monde (varie les continents, pays et tailles) "
            f"qui n'est PAS parmi celles-ci: {', '.join(sample[:80])}.\n"
            f"Réponds UNIQUEMENT avec: NomVille, Région, Pays\nAucun autre texte."
        )

    result = generate_suggestion(api_key, model, prompt, max_tokens=60, temperature=0.95)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/import", methods=["POST"])
@editor_required
def ai_lab_import() -> Response:
    """AJAX import from AI Lab — returns JSON instead of redirect."""
    stats_text = request.form.get("stats_text", "").strip()
    periods_text = request.form.get("periods_text", "").strip()
    fiche_text = request.form.get("fiche_text", "").strip()
    skip_pop = request.form.get("skip_population") == "on"
    skip_periods = request.form.get("skip_periods") == "on"
    skip_fiche = request.form.get("skip_fiche") == "on"
    skip_photo = request.form.get("skip_photo") == "on"

    if not stats_text:
        return jsonify({"success": False, "error": "Le champ population (Step 1) est vide."})

    try:
        stats = parse_stats_text(stats_text)
    except ValueError as exc:
        return jsonify({"success": False, "error": f"Erreur de parsing population: {exc}"})

    from .db import get_db
    conn = get_db()
    messages = []

    if skip_pop:
        uid = g.user["user_id"] if hasattr(g, "user") and g.user else None
        cursor = conn.execute(
            """INSERT INTO dim_city (city_name, city_slug, region, country, city_color, foundation_year, source_file,
                                     created_by_user_id, updated_by_user_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(city_slug) DO UPDATE SET
                   city_name = excluded.city_name, region = excluded.region,
                   country = excluded.country, city_color = excluded.city_color,
                   foundation_year = COALESCE(excluded.foundation_year, dim_city.foundation_year),
                   source_file = excluded.source_file,
                   updated_by_user_id = excluded.updated_by_user_id,
                   updated_at = CURRENT_TIMESTAMP
               RETURNING city_id""",
            (stats["city_name"], stats["city_slug"], stats["region"],
             stats["country"], stats["city_color"], stats.get("foundation_year"), "ai-lab-import",
             uid, uid),
        )
        city_id = cursor.fetchone()[0]
        conn.commit()
        messages.append("Population conservée (non remplacée).")
    else:
        try:
            city_id = import_city_stats(conn, stats)
            conn.commit()
        except Exception as exc:
            conn.rollback()
            return jsonify({"success": False, "error": f"Erreur DB (population): {exc}"})
        messages.append(
            f"Population importée — {len(stats['years'])} années, "
            f"{len(stats['annotations'])} annotations."
        )

    # Auto-geocode
    existing_coords = conn.execute(
        "SELECT latitude, longitude FROM dim_city WHERE city_id = ?", (city_id,)
    ).fetchone()
    if existing_coords and (existing_coords[0] is None or existing_coords[1] is None):
        from .services.city_coordinates import geocode_city
        coords = geocode_city(stats["city_name"], stats["region"], stats["country"])
        if coords:
            conn.execute(
                "UPDATE dim_city SET latitude = ?, longitude = ? WHERE city_id = ?",
                (coords["lat"], coords["lng"], city_id),
            )
            conn.commit()
            messages.append(f"Coordonnées géocodées ({coords['lat']}, {coords['lng']}).")

    # Periods
    if periods_text and not skip_periods:
        sections = parse_period_details_text(periods_text)
        if sections:
            try:
                count = import_city_periods(conn, city_id, stats["city_slug"], sections)
                save_period_details_file(stats["city_slug"], periods_text)
                conn.commit()
                messages.append(f"{count} périodes détaillées importées.")
            except Exception as exc:
                conn.rollback()
                messages.append(f"Erreur périodes: {exc}")
    elif skip_periods:
        messages.append("Périodes conservées (non remplacées).")

    # Fiche
    if fiche_text and not skip_fiche:
        try:
            _header, fiche_sections = parse_fiche_text(fiche_text)
            if fiche_sections:
                import_city_fiche(conn, city_id, stats["city_slug"], fiche_text, fiche_sections)
                conn.commit()
                messages.append(f"{len(fiche_sections)} sections fiche complète importées.")
        except Exception as exc:
            conn.rollback()
            messages.append(f"Erreur fiche complète: {exc}")

    # Photo
    if not skip_photo:
        try:
            photo_result = fetch_and_save_city_photo(
                stats["city_slug"], stats["city_name"], stats["region"], stats["country"],
            )
            if photo_result["success"]:
                messages.append(f"Photo importée: {photo_result['filename']}")
                # Also register in photo library (dim_city_photo)
                try:
                    from .services.city_photos import save_photo_to_library, CITY_PHOTO_DIR
                    photo_path = CITY_PHOTO_DIR / photo_result["filename"]
                    if photo_path.exists():
                        save_photo_to_library(
                            conn, city_id, stats["city_slug"],
                            photo_path.read_bytes(), photo_result["filename"],
                            source_url=photo_result.get("source_page", ""),
                            attribution="Wikipedia/Wikimedia — vérifier les licences.",
                        )
                except Exception as exc_lib:
                    messages.append(f"⚠️ Bibliothèque photo: {exc_lib}")
            else:
                messages.append(f"Photo: {photo_result['error']}")
        except Exception as exc:
            messages.append(f"Erreur photo: {exc}")
    else:
        messages.append("Photo conservée (non remplacée).")

    # Sync villestats_RAW.py
    try:
        from scripts.export_villestats_raw import export_all
        from pathlib import Path
        raw_path = Path(__file__).resolve().parent.parent / "villestats_RAW.py"
        raw_path.write_text(export_all(), encoding="utf-8")
        messages.append("villestats_RAW.py synchronisé.")
    except Exception as exc:
        messages.append(f"⚠️ villestats_RAW.py: {exc}")

    # Auto-link existing monuments in this city
    try:
        from .services.relation_service import auto_link_monument_locations
        auto_link_monument_locations(conn, city_id=city_id)
    except Exception:
        pass

    log_action("import", "city", stats["city_slug"],
               f"AI Lab import: {stats['city_name']} ({stats['region']}, {stats['country']})",
               {"steps": messages})
    return jsonify({
        "success": True,
        "city_name": stats["city_name"],
        "city_slug": stats["city_slug"],
        "messages": messages,
        "redirect": url_for("web.city_detail", city_slug=stats["city_slug"]),
    })


@web.route("/ai-lab/country-import", methods=["POST"])
@editor_required
def ai_lab_country_import() -> Response:
    """AJAX import for country population + details — returns JSON."""
    stats_text = request.form.get("stats_text", "").strip()
    details_text = request.form.get("details_text", "").strip()
    fiche_text = request.form.get("fiche_text", "").strip()
    if not stats_text:
        return jsonify({"success": False, "error": "Le champ population (Step 1) est vide."})

    try:
        stats = parse_country_stats_text(stats_text)
    except ValueError as exc:
        return jsonify({"success": False, "error": f"Erreur de parsing population: {exc}"})

    from .db import get_db
    conn = get_db()
    messages = []

    try:
        country_id = import_country_stats(conn, stats)
        conn.commit()
    except Exception as exc:
        conn.rollback()
        return jsonify({"success": False, "error": f"Erreur DB: {exc}"})
    messages.append(
        f"Population importée — {len(stats['years'])} années, "
        f"{len(stats['annotations'])} annotations."
    )

    # Save details text file
    if details_text:
        try:
            save_country_details_file(stats["country_slug"], details_text)
            messages.append("Fiche détaillée sauvegardée.")
        except Exception as exc:
            messages.append(f"⚠️ Fiche détaillée: {exc}")

    # Save fiche complète file
    if fiche_text:
        try:
            save_country_fiche_file(stats["country_slug"], fiche_text)
            messages.append("Fiche complète sauvegardée.")
        except Exception as exc:
            messages.append(f"⚠️ Fiche complète: {exc}")

    # Sync paysstats_RAW.py
    try:
        from scripts.export_paysstats_raw import export_all
        from pathlib import Path
        raw_path = Path(__file__).resolve().parent.parent / "paysstats_RAW.py"
        raw_path.write_text(export_all(), encoding="utf-8")
        messages.append("paysstats_RAW.py synchronisé.")
    except Exception as exc:
        messages.append(f"⚠️ paysstats_RAW.py: {exc}")

    # Download flag
    try:
        from .services.city_import import download_country_flag
        flag_path = download_country_flag(stats["country_name"], stats["country_slug"])
        if flag_path:
            messages.append(f"Drapeau téléchargé: {flag_path}")
        else:
            messages.append("⚠️ Drapeau non trouvé (code ISO inconnu).")
    except Exception as exc:
        messages.append(f"⚠️ Drapeau: {exc}")

    # Auto-import primary country photo if none exists yet
    try:
        existing_photo = conn.execute(
            "SELECT 1 FROM dim_country_photo WHERE country_id = ? LIMIT 1",
            (country_id,),
        ).fetchone()
        if existing_photo:
            messages.append("Photos existantes conservées.")
        else:
            from .services.city_photos import save_country_photo_to_library
            from .services.photo_search import country_image, download_validated_image

            img = country_image(stats["country_name"])
            downloaded = download_validated_image(img) if img else None
            if img and downloaded:
                content, ext = downloaded
                saved = save_country_photo_to_library(
                    conn, country_id, stats["country_slug"],
                    content, f"auto-photo{ext}",
                    source_url=img.get("source_page", ""),
                    attribution=img.get("title", "Wikipedia/Wikimedia"),
                    caption=stats["country_name"],
                    set_primary=True,
                    image_url=img.get("url", ""),
                )
                if saved.get("success"):
                    messages.append(f"Photo importée: {saved['filename']}")
                else:
                    messages.append("⚠️ Import photo impossible.")
            else:
                messages.append("⚠️ Aucune photo fiable trouvée.")
    except Exception as exc:
        messages.append(f"⚠️ Photo: {exc}")

    # Auto-link existing monuments in this country
    try:
        from .services.relation_service import auto_link_monument_locations
        auto_link_monument_locations(conn, country_id=country_id)
    except Exception:
        pass

    log_action("import", "country", stats["country_slug"],
               f"AI Lab import pays: {stats['country_name']}",
               {"steps": messages})
    return jsonify({
        "success": True,
        "country_name": stats["country_name"],
        "country_slug": stats["country_slug"],
        "messages": messages,
    })


@web.route("/ai-lab/suggest-country", methods=["POST"])
@editor_required
def ai_lab_suggest_country() -> Response:
    """Suggest a random country not yet in the DB."""
    from .services.ai_service import load_settings, generate_suggestion
    from .db import get_db

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    conn = get_db()

    existing_rows = conn.execute(
        "SELECT country_name FROM dim_country ORDER BY country_name"
    ).fetchall()
    existing_names = [r["country_name"] for r in existing_rows]

    if existing_names:
        prompt = (
            f"Ma base contient déjà ces pays: {', '.join(existing_names)}.\n"
            f"Suggère UN pays du monde qui n'est PAS dans cette liste. "
            f"Varie entre grands pays, pays moyens et petits pays connus. "
            f"Choisis un pays différent à chaque fois.\n"
            f"Réponds UNIQUEMENT avec le nom du pays en anglais.\n"
            f"Aucun autre texte."
        )
    else:
        prompt = (
            "Suggère UN pays du monde au hasard. "
            "Varie entre grands pays, pays moyens et petits pays connus.\n"
            "Réponds UNIQUEMENT avec le nom du pays en anglais.\n"
            "Aucun autre texte."
        )

    result = generate_suggestion(api_key, model, prompt, max_tokens=50, temperature=0.9)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/region-import", methods=["POST"])
@editor_required
def ai_lab_region_import() -> Response:
    """AJAX import for region population + period details + fiche — returns JSON."""
    stats_text = request.form.get("stats_text", "").strip()
    periods_text = request.form.get("periods_text", "").strip()
    fiche_text = request.form.get("fiche_text", "").strip()
    if not stats_text:
        return jsonify({"success": False, "error": "Le champ population (Step 1) est vide."})

    try:
        stats = parse_region_stats_text(stats_text)
    except ValueError as exc:
        return jsonify({"success": False, "error": f"Erreur de parsing population: {exc}"})

    from .db import get_db
    conn = get_db()
    messages: list[str] = []

    try:
        region_id = import_region_stats(conn, stats)
        conn.commit()
    except Exception as exc:
        conn.rollback()
        return jsonify({"success": False, "error": f"Erreur DB: {exc}"})
    messages.append(
        f"Population importée — {len(stats['years'])} années, "
        f"{len(stats['annotations'])} annotations."
    )

    # Import period details into DB
    if periods_text:
        try:
            sections = parse_region_period_details_text(periods_text)
            if sections:
                count = import_region_periods(conn, region_id, stats["region_slug"], sections)
                conn.commit()
                messages.append(f"Périodes importées — {count} périodes.")
                save_region_details_file(stats["region_slug"], periods_text)
            else:
                messages.append("⚠️ Aucune période trouvée dans le Step 2.")
        except Exception as exc:
            conn.rollback()
            messages.append(f"⚠️ Périodes: {exc}")

    # Save fiche complète file
    if fiche_text:
        try:
            save_region_fiche_file(stats["region_slug"], fiche_text)
            messages.append("Fiche complète sauvegardée.")
        except Exception as exc:
            messages.append(f"⚠️ Fiche complète: {exc}")

    # Sync regionstats_RAW.py in background thread (avoids Flask reloader restart)
    try:
        import threading
        from scripts.export_regionstats_raw import export_all
        from pathlib import Path
        def _sync_raw():
            try:
                raw_path = Path(__file__).resolve().parent.parent / "regionstats_RAW.py"
                raw_path.write_text(export_all(), encoding="utf-8")
            except Exception:
                pass
        threading.Thread(target=_sync_raw, daemon=True).start()
        messages.append("regionstats_RAW.py synchronisé.")
    except Exception as exc:
        messages.append(f"⚠️ regionstats_RAW.py: {exc}")

    # Download flag
    try:
        flag_path = fetch_and_save_region_flag(stats["region_name"], stats["region_slug"])
        if flag_path:
            messages.append(f"Drapeau téléchargé: {flag_path}")
        else:
            messages.append("⚠️ Drapeau non trouvé (Wikimedia Commons).")
    except Exception as exc:
        messages.append(f"⚠️ Drapeau: {exc}")

    # Download primary photo
    try:
        conn2 = get_db()
        photo_path = fetch_and_save_region_photo(
            conn2, region_id, stats["region_name"],
            stats["region_slug"], stats.get("region_country", ""),
        )
        conn2.commit()
        if photo_path:
            messages.append(f"Photo téléchargée: {photo_path}")
        else:
            messages.append("⚠️ Photo Wikipedia non trouvée.")
    except Exception as exc:
        messages.append(f"⚠️ Photo: {exc}")
        photo_path = None

    # Also save flag to region photo library (album)
    try:
        import shutil as _shutil
        from pathlib import Path as _Path
        flag_dest = _Path(current_app.static_folder) / "images" / "flags" / "regions" / f"{stats['region_slug']}.png"
        if flag_dest.exists():
            region_lib_dir = _Path(current_app.static_folder) / "images" / "regions" / stats["region_slug"]
            region_lib_dir.mkdir(parents=True, exist_ok=True)
            flag_lib_copy = region_lib_dir / "flag.png"
            if not flag_lib_copy.exists():
                _shutil.copy2(str(flag_dest), str(flag_lib_copy))
            # Register in dim_region_photo if not already there
            conn3 = get_db()
            existing_flag = conn3.execute(
                "SELECT photo_id FROM dim_region_photo WHERE region_id = ? AND filename = 'flag.png'",
                (region_id,),
            ).fetchone()
            if not existing_flag:
                flag_is_primary = not photo_path
                conn3.execute(
                    "INSERT INTO dim_region_photo (region_id, filename, caption, source_url, attribution, is_primary) "
                    "VALUES (?, 'flag.png', ?, ?, 'Wikimedia Commons', ?)",
                    (region_id, f"Drapeau de {stats['region_name']}",
                     "images/flags/regions/" + stats["region_slug"] + ".png", flag_is_primary),
                )
                conn3.commit()
                messages.append("Drapeau ajouté à l'album de la région.")
    except Exception as exc:
        messages.append(f"⚠️ Drapeau album: {exc}")

    # Auto-link existing monuments in this region
    try:
        from .services.relation_service import auto_link_monument_locations
        auto_link_monument_locations(conn, region_id=region_id)
    except Exception:
        pass

    log_action("import", "region", stats["region_slug"],
               f"AI Lab import r\u00e9gion: {stats['region_name']}",
               {"steps": messages})
    return jsonify({
        "success": True,
        "region_name": stats["region_name"],
        "region_slug": stats["region_slug"],
        "messages": messages,
    })


# --- Token budget per (entity, step) for the regen endpoint. ---
_REGEN_MAX_TOKENS = {
    ("city",   1): 2000,
    ("city",   2): 4000,
    ("city",   3): 8000,
    ("region", 1): 2000,
    ("region", 2): 4000,
    ("region", 3): 8000,
    ("country", 1): 2000,
    ("country", 2): 4000,
    ("country", 3): 8000,
}


@web.route("/ai-lab/regen-step", methods=["POST"])
@editor_required
def ai_lab_regen_step() -> Response:
    """Regenerate + import a single step (1/2/3) for a given entity (city/region/country).

    Form fields: entity_type, slug, step, model (optional).
    """
    from .db import get_db
    from .services.ai_service import load_settings, generate_city, load_prompt

    entity_type = request.form.get("entity_type", "").strip().lower()
    slug = request.form.get("slug", "").strip()
    step_raw = request.form.get("step", "").strip()
    try:
        step = int(step_raw)
    except ValueError:
        step = 0

    if entity_type not in {"city", "region", "country"} or not slug or step not in {1, 2, 3}:
        return jsonify({"success": False, "error": "Paramètres invalides (entity_type, slug, step)."})

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})
    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")

    conn = get_db()

    if entity_type == "city":
        row = conn.execute(
            "SELECT city_id, city_name, region, country, city_slug FROM dim_city WHERE city_slug = ?",
            (slug,),
        ).fetchone()
        if not row:
            return jsonify({"success": False, "error": "Ville introuvable."})
        entity_id = row["city_id"]
        prompt_input = f"{row['city_name']}, {row['region']}, {row['country']}"
        display_name = row["city_name"]
        prompt_file = f"city_data_step{step}.txt"
    elif entity_type == "region":
        row = conn.execute(
            "SELECT region_id, region_name, country_name, region_slug FROM dim_region WHERE region_slug = ?",
            (slug,),
        ).fetchone()
        if not row:
            return jsonify({"success": False, "error": "Région introuvable."})
        entity_id = row["region_id"]
        prompt_input = f"{row['region_name']}, {row['country_name']}"
        display_name = row["region_name"]
        prompt_file = f"region_data_step{step}.txt"
    else:  # country
        row = conn.execute(
            "SELECT country_id, country_name, country_slug FROM dim_country WHERE country_slug = ?",
            (slug,),
        ).fetchone()
        if not row:
            return jsonify({"success": False, "error": "Pays introuvable."})
        entity_id = row["country_id"]
        prompt_input = row["country_name"]
        display_name = row["country_name"]
        prompt_file = f"country_data_step{step}.txt"

    prompt_text = load_prompt(prompt_file)
    if not prompt_text:
        return jsonify({"success": False, "error": f"Prompt introuvable : {prompt_file}"})

    max_tokens = _REGEN_MAX_TOKENS[entity_type, step]
    ai_result = generate_city(api_key, model, prompt_input, prompt_text, max_tokens=max_tokens,
                              lab_step=True)
    if not ai_result.get("success"):
        return jsonify({"success": False, "error": f"IA: {ai_result.get('error', 'inconnu')}"})

    reply = (ai_result.get("reply") or "").strip()
    if step == 1:
        reply = re.sub(r"^```(?:python)?\s*", "", reply, flags=re.IGNORECASE)
        reply = re.sub(r"\s*```$", "", reply)
    if not reply:
        return jsonify({"success": False, "error": "Réponse IA vide."})

    messages: list[str] = []

    try:
        if entity_type == "city" and step == 1:
            stats = parse_stats_text(reply)
            stats["city_slug"] = slug
            city_id = import_city_stats(conn, stats)
            conn.commit()
            entity_id = city_id
            messages.append(f"Step 1 — {len(stats['years'])} années, {len(stats['annotations'])} annotations.")
            try:
                from scripts.export_villestats_raw import export_all as _exp
                (Path(__file__).resolve().parent.parent / "villestats_RAW.py").write_text(_exp(), encoding="utf-8")
            except Exception:
                pass

        elif entity_type == "city" and step == 2:
            sections = parse_period_details_text(reply)
            if not sections:
                return jsonify({"success": False, "error": "Aucune période détectée dans la réponse IA."})
            count = import_city_periods(conn, entity_id, slug, sections)
            save_period_details_file(slug, reply)
            conn.commit()
            messages.append(f"Step 2 — {count} périodes importées.")

        elif entity_type == "city" and step == 3:
            _header, fiche_sections = parse_fiche_text(reply)
            if not fiche_sections:
                return jsonify({"success": False, "error": "Aucune section de fiche détectée."})
            import_city_fiche(conn, entity_id, slug, reply, fiche_sections)
            conn.commit()
            messages.append(f"Step 3 — {len(fiche_sections)} sections fiche.")

        elif entity_type == "region" and step == 1:
            stats = parse_region_stats_text(reply)
            stats["region_slug"] = slug
            region_id = import_region_stats(conn, stats)
            conn.commit()
            entity_id = region_id
            messages.append(f"Step 1 — {len(stats['years'])} années, {len(stats['annotations'])} annotations.")
            try:
                from scripts.export_regionstats_raw import export_all as _exp
                (Path(__file__).resolve().parent.parent / "regionstats_RAW.py").write_text(_exp(), encoding="utf-8")
            except Exception:
                pass

        elif entity_type == "region" and step == 2:
            sections = parse_region_period_details_text(reply)
            if not sections:
                return jsonify({"success": False, "error": "Aucune période détectée dans la réponse IA."})
            count = import_region_periods(conn, entity_id, slug, sections)
            save_region_details_file(slug, reply)
            conn.commit()
            messages.append(f"Step 2 — {count} périodes importées.")

        elif entity_type == "region" and step == 3:
            save_region_fiche_file(slug, reply)
            messages.append("Step 3 — fiche complète sauvegardée.")

        elif entity_type == "country" and step == 1:
            stats = parse_country_stats_text(reply)
            stats["country_slug"] = slug
            country_id = import_country_stats(conn, stats)
            conn.commit()
            entity_id = country_id
            messages.append(f"Step 1 — {len(stats['years'])} années, {len(stats['annotations'])} annotations.")
            try:
                from scripts.export_paysstats_raw import export_all as _exp
                (Path(__file__).resolve().parent.parent / "paysstats_RAW.py").write_text(_exp(), encoding="utf-8")
            except Exception:
                pass

        elif entity_type == "country" and step == 2:
            save_country_details_file(slug, reply)
            messages.append("Step 2 — fiche détaillée sauvegardée.")

        elif entity_type == "country" and step == 3:
            save_country_fiche_file(slug, reply)
            messages.append("Step 3 — fiche complète sauvegardée.")

    except ValueError as exc:
        conn.rollback()
        return jsonify({"success": False, "error": f"Parsing: {exc}"})
    except Exception as exc:
        conn.rollback()
        return jsonify({"success": False, "error": f"Erreur DB: {exc}"})

    log_action(
        "regen", entity_type, slug,
        f"AI regen step {step} — {display_name}",
        {"messages": messages, "model": model},
    )
    return jsonify({
        "success": True,
        "entity_type": entity_type,
        "slug": slug,
        "step": step,
        "messages": messages,
    })


@web.route("/ai-lab/fetch-media", methods=["POST"])
@editor_required
def ai_lab_fetch_media() -> Response:
    """Auto-fetch the flag (country/region) and/or primary photo (city/region) for an existing entity.

    Mirrors the behavior of the official AI Lab import — Wikimedia Commons / flagcdn / Wikipedia REST.
    Form fields: entity_type, slug.
    """
    from .db import get_db

    entity_type = request.form.get("entity_type", "").strip().lower()
    slug = request.form.get("slug", "").strip()
    if entity_type not in {"city", "region", "country"} or not slug:
        return jsonify({"success": False, "error": "Paramètres invalides (entity_type, slug)."})

    conn = get_db()
    messages: list[str] = []

    if entity_type == "country":
        row = conn.execute(
            "SELECT country_id, country_name FROM dim_country WHERE country_slug = ?", (slug,),
        ).fetchone()
        if not row:
            return jsonify({"success": False, "error": "Pays introuvable."})
        from .services.city_import import download_country_flag
        try:
            flag_path = download_country_flag(row["country_name"], slug)
            if flag_path:
                messages.append(f"🚩 Drapeau : {flag_path}")
            else:
                messages.append("⚠️ Drapeau introuvable (code ISO inconnu).")
        except Exception as exc:
            messages.append(f"❌ Drapeau : {exc}")

    elif entity_type == "region":
        row = conn.execute(
            "SELECT region_id, region_name, country_name FROM dim_region WHERE region_slug = ?", (slug,),
        ).fetchone()
        if not row:
            return jsonify({"success": False, "error": "Région introuvable."})
        region_id = row["region_id"]

        try:
            flag_path = fetch_and_save_region_flag(row["region_name"], slug)
            if flag_path:
                messages.append(f"🚩 Drapeau : {flag_path}")
            else:
                messages.append("⚠️ Drapeau introuvable (Wikimedia).")
        except Exception as exc:
            messages.append(f"❌ Drapeau : {exc}")

        photo_path = None
        try:
            photo_path = fetch_and_save_region_photo(
                conn, region_id, row["region_name"], slug, row["country_name"] or "",
            )
            conn.commit()
            if photo_path:
                messages.append(f"🖼️ Photo : {photo_path}")
            else:
                messages.append("⚠️ Photo Wikipedia introuvable.")
        except Exception as exc:
            conn.rollback()
            messages.append(f"❌ Photo : {exc}")

        # Also register the flag in the region photo album (like the AI Lab import does).
        try:
            import shutil as _shutil
            static_root = Path(current_app.static_folder or "")
            flag_dest = static_root / "images" / "flags" / "regions" / f"{slug}.png"
            if flag_dest.exists():
                region_lib_dir = static_root / "images" / "regions" / slug
                region_lib_dir.mkdir(parents=True, exist_ok=True)
                flag_lib_copy = region_lib_dir / "flag.png"
                if not flag_lib_copy.exists():
                    _shutil.copy2(str(flag_dest), str(flag_lib_copy))
                existing_flag = conn.execute(
                    "SELECT photo_id FROM dim_region_photo WHERE region_id = ? AND filename = 'flag.png'",
                    (region_id,),
                ).fetchone()
                if not existing_flag:
                    flag_is_primary = not photo_path
                    conn.execute(
                        "INSERT INTO dim_region_photo (region_id, filename, caption, source_url, attribution, is_primary) "
                        "VALUES (?, 'flag.png', ?, ?, 'Wikimedia Commons', ?)",
                        (region_id, f"Drapeau de {row['region_name']}",
                         f"images/flags/regions/{slug}.png", flag_is_primary),
                    )
                    conn.commit()
                    messages.append("🚩 Drapeau ajouté à l'album de la région.")
        except Exception as exc:
            messages.append(f"⚠️ Album drapeau : {exc}")

    else:  # city
        row = conn.execute(
            "SELECT city_id, city_name, region, country FROM dim_city WHERE city_slug = ?", (slug,),
        ).fetchone()
        if not row:
            return jsonify({"success": False, "error": "Ville introuvable."})
        try:
            photo_result = fetch_and_save_city_photo(
                slug, row["city_name"], row["region"], row["country"],
            )
            if photo_result.get("success"):
                messages.append(f"🖼️ Photo : {photo_result['filename']}")
                try:
                    from .services.city_photos import save_photo_to_library, CITY_PHOTO_DIR
                    photo_path = CITY_PHOTO_DIR / photo_result["filename"]
                    if photo_path.exists():
                        save_photo_to_library(
                            conn, row["city_id"], slug,
                            photo_path.read_bytes(), photo_result["filename"],
                            source_url=photo_result.get("source_page", ""),
                            attribution="Wikipedia/Wikimedia — vérifier les licences.",
                        )
                        conn.commit()
                        messages.append("🖼️ Ajoutée à la bibliothèque.")
                except Exception as exc_lib:
                    messages.append(f"⚠️ Bibliothèque photo : {exc_lib}")
            else:
                messages.append(f"⚠️ Photo : {photo_result.get('error', 'introuvable')}")
        except Exception as exc:
            messages.append(f"❌ Photo : {exc}")

    log_action(
        "fetch_media", entity_type, slug,
        f"Auto-fetch media pour {slug}",
        {"messages": messages},
    )
    return jsonify({
        "success": True,
        "entity_type": entity_type,
        "slug": slug,
        "messages": messages,
    })


@web.route("/ai-lab/suggest-region", methods=["POST"])
@editor_required
def ai_lab_suggest_region() -> Response:
    """Suggest a region/province not yet in the DB for a given country."""
    from .services.ai_service import load_settings, generate_suggestion
    from .db import get_db

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    country = request.form.get("country", "").strip()
    conn = get_db()

    query = "SELECT region_name FROM dim_region"
    params: tuple = ()
    if country:
        query += " WHERE country_name = ?"
        params = (country,)
    query += " ORDER BY region_name"

    existing_rows = conn.execute(query, params).fetchall()
    existing_names = [r["region_name"] for r in existing_rows]

    country_ctx = f" de {country}" if country else ""
    if existing_names:
        prompt = (
            f"Ma base contient déjà ces régions{country_ctx}: {', '.join(existing_names)}.\n"
            f"Suggère UNE région, province ou état{country_ctx} qui n'est PAS dans cette liste. "
            f"Choisis une région importante ou bien connue.\n"
            f"Réponds UNIQUEMENT avec le nom de la région EN FRANÇAIS (nom officiel ou usuel en français). "
            f"Si le français n'existe pas (ex: certaines régions du Japon, de Chine, etc.), utilise la translittération latine standard. "
            f"N'utilise JAMAIS le nom anglais si un nom français existe (ex: 'Bavière' et non 'Bavaria', 'Rhénanie' et non 'Rhineland').\n"
            f"Aucun autre texte."
        )
    else:
        prompt = (
            f"Suggère UNE région, province ou état{country_ctx} au hasard. "
            f"Choisis une région importante ou bien connue.\n"
            f"Réponds UNIQUEMENT avec le nom de la région EN FRANÇAIS (nom officiel ou usuel en français). "
            f"Si le français n'existe pas (ex: certaines régions du Japon, de Chine, etc.), utilise la translittération latine standard. "
            f"N'utilise JAMAIS le nom anglais si un nom français existe (ex: 'Bavière' et non 'Bavaria').\n"
            f"Aucun autre texte."
        )

    result = generate_suggestion(api_key, model, prompt, max_tokens=50, temperature=0.9)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/suggest-event", methods=["POST"])
@editor_required
def ai_lab_suggest_event() -> Response:
    """Suggest a historical event not yet in the DB."""
    from .services.ai_service import load_settings, generate_suggestion
    from .services.event_service import CATEGORY_LABELS
    from .db import get_db

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    filter_country  = request.form.get("country", "").strip()
    filter_region   = request.form.get("region", "").strip()
    filter_category = request.form.get("category", "").strip()
    filter_decade   = request.form.get("decade", "").strip()

    conn = get_db()

    # Collect existing event names + slugs to exclude
    existing_rows = conn.execute(
        "SELECT event_name, event_slug, event_year FROM dim_event ORDER BY event_name"
    ).fetchall()
    existing_entries = [
        f"{r['event_name']} ({r['event_year']})" if r["event_year"] else r["event_name"]
        for r in existing_rows
    ]

    # Build context filters description
    context_parts: list[str] = []
    if filter_country:
        context_parts.append(f"lié au pays '{filter_country}'")
    if filter_region:
        context_parts.append(f"lié à la région '{filter_region}'")
    if filter_category:
        label = CATEGORY_LABELS.get(filter_category, filter_category)
        context_parts.append(f"dans la catégorie '{label}'")
    if filter_decade:
        context_parts.append(f"datant de la période {filter_decade}")
    context_str = ", ".join(context_parts) if context_parts else "de n'importe quel pays, région ou catégorie"

    if existing_entries:
        exclusion_block = (
            f"Ma base contient déjà ces {len(existing_entries)} événements (nom + année) :\n"
            f"{chr(10).join('- ' + e for e in existing_entries[:100])}\n"
            f"{'[… et plus]' if len(existing_entries) > 100 else ''}\n\n"
            f"RÈGLE ABSOLUE : ne suggère PAS un événement déjà présent dans cette liste, "
            f"ni un synonyme, ni une variante du même événement "
            f"(ex: si 'Ouragan Katrina' est listé, ne suggère pas 'Katrina 2005' ou 'Hurricane Katrina').\n\n"
        )
    else:
        exclusion_block = ""

    prompt = (
        f"{exclusion_block}"
        f"Suggère UN événement historique important {context_str} qui N'EST PAS déjà dans la liste ci-dessus.\n"
        f"\nRÈGLES STRICTES :\n"
        f"- L'événement DOIT être RÉEL et documenté dans des sources vérifiables (encyclopédies, archives).\n"
        f"- N'INVENTE PAS d'événement. Ne combine PAS plusieurs événements distincts en un seul.\n"
        f"- Le nom doit correspondre EXACTEMENT au nom historique connu de cet événement.\n"
        f"- NE PAS mélanger des dates, lieux ou faits provenant d'événements différents.\n"
        f"Réponds UNIQUEMENT avec le nom court et clair de l'événement (en français ou en anglais selon l'usage courant).\n"
        f"Aucun autre texte, aucune explication."
    )

    result = generate_suggestion(api_key, model, prompt, max_tokens=80, temperature=0.5)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


# ---------------------------------------------------------------------------
# AI Lab — Raffinement (Event)
# ---------------------------------------------------------------------------

@web.route("/ai-lab/refine/event/<event_slug>")
@editor_required
def ai_lab_refine_event_load(event_slug: str) -> Response:
    """Load an event's current data as JSON for the Raffinement tab."""
    from .db import get_db
    from .services.event_service import get_event

    conn = get_db()
    event = get_event(conn, event_slug)
    if event is None:
        return jsonify({"success": False, "error": "Événement introuvable."})

    # Use stored source_text or reconstruct from fields
    source_text = event.get("source_text") or ""
    if not source_text:
        lines = [
            f'EVENT_NAME = "{event["event_name"]}"',
            f'EVENT_DATE_START = "{event.get("event_date_start") or ""}"',
            f'EVENT_DATE_END = "{event.get("event_date_end") or ""}"',
            f'EVENT_YEAR = {event.get("event_year") or ""}',
            f'EVENT_LEVEL = {event.get("event_level") or 1}',
            f'EVENT_CATEGORY = "{event.get("event_category") or "autre"}"',
            "",
            "=== DESCRIPTION ===",
            event.get("description") or "",
            "",
            "=== IMPACT POPULATION ===",
            event.get("impact_population") or "",
            "",
            "=== IMPACT MIGRATION ===",
            event.get("impact_migration") or "",
            "",
            "=== LOCATIONS ===",
        ]
        for loc in event.get("locations", []):
            if loc.get("city_name"):
                lines.append(f"{loc['city_name']}, {loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
            else:
                lines.append(f"{loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
        source_text = "\n".join(lines)

    return jsonify({
        "success": True,
        "event_name": event["event_name"],
        "event_year": event.get("event_year"),
        "event_category": event.get("event_category"),
        "event_level": event.get("event_level"),
        "description": (event.get("description") or "")[:300],
        "location_count": len(event.get("locations", [])),
        "source_text": source_text,
    })


@web.route("/ai-lab/refine/event/generate", methods=["POST"])
@editor_required
def ai_lab_refine_event_generate() -> Response:
    """Generate a refined version of an event via AI."""
    from .services.ai_service import load_settings, generate_city
    from .db import get_db
    from .services.event_service import get_event

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    event_slug = request.form.get("event_slug", "").strip()
    prompt_text = request.form.get("prompt_text", "").strip()

    if not event_slug:
        return jsonify({"success": False, "error": "Événement non spécifié."})
    if not prompt_text:
        return jsonify({"success": False, "error": "Le prompt est vide."})

    # Load current event text from DB
    conn = get_db()
    event = get_event(conn, event_slug)
    if event is None:
        return jsonify({"success": False, "error": "Événement introuvable."})

    source_text = event.get("source_text") or ""
    if not source_text:
        lines = [
            f'EVENT_NAME = "{event["event_name"]}"',
            f'EVENT_DATE_START = "{event.get("event_date_start") or ""}"',
            f'EVENT_DATE_END = "{event.get("event_date_end") or ""}"',
            f'EVENT_YEAR = {event.get("event_year") or ""}',
            f'EVENT_LEVEL = {event.get("event_level") or 1}',
            f'EVENT_CATEGORY = "{event.get("event_category") or "autre"}"',
            "",
            "=== DESCRIPTION ===",
            event.get("description") or "",
            "",
            "=== IMPACT POPULATION ===",
            event.get("impact_population") or "",
            "",
            "=== IMPACT MIGRATION ===",
            event.get("impact_migration") or "",
            "",
            "=== LOCATIONS ===",
        ]
        for loc in event.get("locations", []):
            if loc.get("city_name"):
                lines.append(f"{loc['city_name']}, {loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
            else:
                lines.append(f"{loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
        source_text = "\n".join(lines)

    # city_input = source_text so {CITY_INPUT} in prompt gets replaced with event text
    result = generate_city(api_key, model, source_text, prompt_text, max_tokens=4000, temperature=0.3, lab_step=True)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/event/synthesize", methods=["POST"])
@editor_required
def ai_lab_refine_event_synthesize() -> Response:
    """Ask AI to reconcile the original and refined event versions."""
    from .services.ai_service import load_settings, generate_city, load_prompt
    from .db import get_db
    from .services.event_service import get_event

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    event_slug = request.form.get("event_slug", "").strip()
    new_text = request.form.get("new_text", "").strip()

    if not event_slug or not new_text:
        return jsonify({"success": False, "error": "Données manquantes pour la synthèse."})

    # Load original event text
    conn = get_db()
    event = get_event(conn, event_slug)
    if event is None:
        return jsonify({"success": False, "error": "Événement introuvable."})

    source_text = event.get("source_text") or ""
    if not source_text:
        lines = [
            f'EVENT_NAME = "{event["event_name"]}"',
            f'EVENT_DATE_START = "{event.get("event_date_start") or ""}"',
            f'EVENT_DATE_END = "{event.get("event_date_end") or ""}"',
            f'EVENT_YEAR = {event.get("event_year") or ""}',
            f'EVENT_LEVEL = {event.get("event_level") or 1}',
            f'EVENT_CATEGORY = "{event.get("event_category") or "autre"}"',
            "",
            "=== DESCRIPTION ===",
            event.get("description") or "",
            "",
            "=== IMPACT POPULATION ===",
            event.get("impact_population") or "",
            "",
            "=== IMPACT MIGRATION ===",
            event.get("impact_migration") or "",
            "",
            "=== LOCATIONS ===",
        ]
        for loc in event.get("locations", []):
            if loc.get("city_name"):
                lines.append(f"{loc['city_name']}, {loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
            else:
                lines.append(f"{loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
        source_text = "\n".join(lines)

    prompt_text = load_prompt("event_synthesize.txt").replace("{NEW_TEXT}", new_text)
    # {CITY_INPUT} will be replaced with source_text (original) by generate_city
    result = generate_city(api_key, model, source_text, prompt_text, max_tokens=4000, temperature=0.2, lab_step=True)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/event/save", methods=["POST"])
@editor_required
def ai_lab_refine_event_save() -> Response:
    """Save the (refined or synthesized) event text to the database."""
    from .db import get_db
    from .services.event_service import parse_event_text, import_event

    text = request.form.get("event_text", "").strip()
    if not text:
        return jsonify({"success": False, "error": "Texte vide."})

    try:
        data = parse_event_text(text)
        data["source_text"] = text
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)})

    conn = get_db()
    event_id = import_event(conn, data)
    log_action("import", "event", data["event_slug"],
               f"Événement raffiné sauvegardé: {data['event_name']}")
    return jsonify({
        "success": True,
        "event_name": data["event_name"],
        "event_slug": data["event_slug"],
        "event_id": event_id,
        "redirect": url_for("web.event_detail", event_slug=data["event_slug"]),
    })


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------

@web.route("/events")
def events_list() -> str:
    from .db import get_db
    from .services.event_service import get_events_list, get_event_primary_photo, EVENT_CATEGORIES, CATEGORY_LABELS, CATEGORY_EMOJIS

    conn = get_db()
    filters = {
        "category": request.args.get("category", ""),
        "level": request.args.get("level", ""),
        "search": request.args.get("search", ""),
    }
    view_mode = request.args.get("view", "small").strip().lower()
    if view_mode not in {"large", "medium", "small", "compact"}:
        view_mode = "small"
    events = get_events_list(conn, filters)
    for ev in events:
        ev["primary_photo"] = get_event_primary_photo(conn, ev["event_slug"])
    return render_template(
        "web/events.html",
        page_title="Événements historiques",
        events=events,
        filters=filters,
        view_mode=view_mode,
        categories=EVENT_CATEGORIES,
        category_labels=CATEGORY_LABELS,
        category_emojis=CATEGORY_EMOJIS,
    )


@web.route("/events/<event_slug>")
def event_detail(event_slug: str) -> str:
    from .db import get_db
    from .services.event_service import get_event, CATEGORY_LABELS, CATEGORY_EMOJIS
    from .services.city_photos import count_missing_photos

    conn = get_db()
    event = get_event(conn, event_slug)
    if event is None:
        flash("Événement introuvable.", "error")
        return redirect(url_for("web.events_list"))
    return render_template(
        "web/event_detail.html",
        page_title=event["event_name"],
        event=event,
        category_labels=CATEGORY_LABELS,
        category_emojis=CATEGORY_EMOJIS,
        missing_photos_count=count_missing_photos(conn, "event", event_slug),
    )


@web.route("/events/import", methods=["POST"])
@editor_required
def event_import() -> Response:
    from .db import get_db
    from .services.event_service import parse_event_text, import_event

    text = request.form.get("event_text", "").strip()
    if not text:
        return jsonify({"success": False, "error": "Texte vide."})
    try:
        data = parse_event_text(text)
        data["source_text"] = text
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)})

    conn = get_db()
    event_id = import_event(conn, data)
    log_action("import", "event", data["event_slug"], f"Événement importé: {data['event_name']} ({data.get('event_year', '')})")
    photo_status = _auto_import_event_photo(conn, event_id, data)
    return jsonify({
        "success": True,
        "event_name": data["event_name"],
        "event_slug": data["event_slug"],
        "event_id": event_id,
        "photo_status": photo_status,
        "redirect": url_for("web.event_detail", event_slug=data["event_slug"]),
    })


def _auto_import_event_photo(conn, event_id: int, data: dict) -> str:
    """Auto-import a representative photo for an event from Wikidata/Wikipedia/Commons."""
    from .services.event_service import save_event_photo
    from .services.photo_search import download_validated_image, event_image

    try:
        if conn.execute("SELECT 1 FROM dim_event_photo WHERE event_id=? LIMIT 1", (event_id,)).fetchone():
            return "existing"
        locs = data.get("locations") or []
        primary_loc = next((l for l in locs if l.get("role") == "primary"), locs[0] if locs else {})
        image = event_image(
            data["event_name"],
            year=data.get("event_year"),
            city=primary_loc.get("city_name") or "",
            region=primary_loc.get("region") or "",
            country=primary_loc.get("country") or "",
        )
        if not image:
            return "unmatched"
        downloaded = download_validated_image(image)
        if not downloaded:
            return "failed"
        content, ext = downloaded
        saved = save_event_photo(
            conn, event_id, data["event_slug"], content, f"auto-photo{ext}",
            source_url=image.get("source_page", ""),
            attribution=image.get("title", "Wikipedia/Wikimedia"),
            caption=data["event_name"], set_primary=True, image_url=image.get("url", ""),
        )
        return "imported" if saved.get("success") else "failed"
    except Exception:
        conn.rollback()
        current_app.logger.exception("Photo import failed for event %s", event_id)
        return "failed"


@web.route("/events/<event_slug>/delete", methods=["POST"])
@editor_required
def event_delete(event_slug: str) -> Response:
    from .db import get_db
    from .services.event_service import get_event, delete_event

    conn = get_db()
    event = get_event(conn, event_slug)
    if event is None:
        flash("Événement introuvable.", "error")
        return redirect(url_for("web.events_list"))
    delete_event(conn, event["event_id"])
    log_action("delete", "event", event_slug, f"Événement '{event['event_name']}' supprimé")
    flash(f"Événement « {event['event_name']} » supprimé.", "success")
    return redirect(url_for("web.events_list"))


@web.route("/events/<event_slug>/photos/upload", methods=["POST"])
@editor_required
def event_photo_upload(event_slug: str) -> Response:
    from .db import get_db
    from .services.event_service import get_event, save_event_photo

    conn = get_db()
    event = get_event(conn, event_slug)
    if event is None:
        return jsonify({"success": False, "error": "Événement introuvable."})

    file = request.files.get("photo")
    if not file or not file.filename:
        return jsonify({"success": False, "error": "Aucun fichier sélectionné."})

    result = save_event_photo(
        conn,
        event["event_id"],
        event_slug,
        file.read(),
        file.filename,
        source_url=request.form.get("source_url", ""),
        attribution=request.form.get("attribution", ""),
        caption=request.form.get("caption", ""),
        set_primary=request.form.get("set_primary") == "on",
    )
    if result.get("success"):
        log_action("upload_photo", "event", event_slug, f"Photo uploadée pour l'événement {event['event_name']}")
    return jsonify(result)


@web.route("/events/<event_slug>/photos/<int:photo_id>/delete", methods=["POST"])
@editor_required
def event_photo_delete(event_slug: str, photo_id: int) -> Response:
    from .db import get_db
    from .services.event_service import delete_event_photo

    conn = get_db()
    delete_event_photo(conn, photo_id, event_slug)
    log_action("delete_photo", "event", event_slug, f"Photo #{photo_id} supprimée de l'événement {event_slug}")
    return jsonify({"success": True})


@web.route("/events/<event_slug>/photos/<int:photo_id>/primary", methods=["POST"])
@editor_required
def event_photo_primary(event_slug: str, photo_id: int) -> Response:
    from .db import get_db
    from .services.event_service import get_event, set_event_photo_primary

    conn = get_db()
    event = get_event(conn, event_slug)
    if event is None:
        return jsonify({"success": False, "error": "Événement introuvable."})
    set_event_photo_primary(conn, photo_id, event["event_id"])
    log_action("update_photo", "event", event_slug, f"Photo #{photo_id} définie comme principale pour l'événement {event['event_name']}")
    return jsonify({"success": True})


@web.route("/events/<event_slug>/photos/search")
def event_photo_search(event_slug: str) -> Response:
    """AJAX: smart multi-tier search for event photos (Wikipedia + Commons)."""
    import re
    from .db import get_db
    from .services.event_service import get_event
    from .services.city_photos import search_annotation_images

    conn = get_db()
    event = get_event(conn, event_slug)
    if event is None:
        return jsonify({"error": "Événement introuvable.", "images": []})

    # Build a label similar to annotation format for the tiered search
    event_name = event["event_name"]
    year = event.get("event_year")

    # Clean emoji and extract a concise label
    clean_name = re.sub(r'[\U00010000-\U0010ffff]', '', event_name).strip()

    # For long event names, build a shorter search-friendly version
    _stop = {"le", "la", "les", "de", "du", "des", "un", "une", "et", "en",
             "au", "aux", "ce", "ces", "se", "sa", "son", "ses", "sur", "par",
             "pour", "dans", "est", "qui", "que", "avec", "vers", "pas", "plus",
             "très", "tout", "mais", "remporte", "lors", "entre", "sans",
             "leur", "leurs", "sont", "ont", "été", "fait", "elle", "ils",
             "aussi", "même", "être", "nous", "vous", "comme", "après",
             "soirée", "jour", "fois", "cette", "autre", "contre",
             "album", "essor", "dont", "puis", "avant", "selon",
             "sous", "chez", "dès", "hors", "via", "notre", "votre"}
    # Common French event-start words (not useful as search terms)
    _fr_event_words = {
        "sortie", "création", "construction", "inauguration", "ouverture",
        "fermeture", "fondation", "début", "arrivée", "découverte",
        "naissance", "mort", "adoption", "abolition", "introduction",
        "apparition", "disparition", "lancement", "publication",
        "signature", "proclamation", "déclaration", "série",
        "établissement", "installation", "invention", "ratification",
        "première", "explosion", "incendie", "inondation",
        "victoire", "défaite", "assassinat", "attentat", "attentats",
        "diffusion", "présentation", "annonce", "séisme",
        "tremblement", "fusion", "annexion", "démolition",
        "reconstruction", "rénovation", "effondrement",
        "épidémie", "pandémie", "grève", "émeute",
    }
    # Tokenize properly: split on apostrophes and non-letter chars
    stripped = re.sub(r'\(\d{4}\)', '', clean_name)
    tokens = re.findall(r"[a-zA-ZÀ-ÿ]{2,}", stripped)
    meaningful = [w for w in tokens
                  if w.lower() not in _stop and len(w) >= 3]

    orig_words = clean_name.split()
    if len(orig_words) > 8 or len(clean_name) > 60:
        # True proper nouns: capitalized + acronyms + digits, excluding
        # common French event-start words
        proper = [w for w in meaningful
                  if (w[0].isupper() or w.isupper() or w.isdigit())
                  and w.lower() not in _fr_event_words]
        other = [w for w in meaningful
                 if w not in proper and w.lower() not in _fr_event_words]
        if proper:
            condensed = list(proper[:5])
            remaining = max(5 - len(condensed), 1)
            condensed.extend(other[:remaining])
            clean_name = ' '.join(condensed[:5])
        elif len(meaningful) > 5:
            filtered = [w for w in meaningful
                        if w.lower() not in _fr_event_words]
            clean_name = ' '.join(filtered[:5])

    label = f"{clean_name} ({year})" if year else clean_name

    # Use the first location's city/region/country for context, or empty
    locs = event.get("locations", [])
    city_name = ""
    region = None
    country = None
    for loc in locs:
        if loc.get("role") == "primary":
            city_name = loc.get("matched_city_name") or loc.get("region") or ""
            region = loc.get("region")
            country = loc.get("country")
            break
    if not city_name and locs:
        loc = locs[0]
        city_name = loc.get("matched_city_name") or loc.get("region") or ""
        region = loc.get("region")
        country = loc.get("country")

    from .services.photo_search import search_entity_gallery
    lang = request.args.get("lang", "auto")
    images = search_entity_gallery(
        clean_name,
        context=city_name or country or "",
        allow_portrait=True,
        lang=lang,
        limit=40,
    )
    if len(images) < 6:
        fallback = search_annotation_images(label, city_name, region, country)
        seen = {img["url"] for img in images}
        images.extend(img for img in fallback if img.get("url") not in seen)
    return jsonify({"images": images[:40]})


@web.route("/events/<event_slug>/photos/manual-search")
def event_photo_manual_search(event_slug: str) -> Response:
    """AJAX: multi-source manual keyword search (Wikidata + Wikipedia + Commons + Openverse) for event photos."""
    from .services.photo_search import search_entity_gallery

    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"images": []})
    lang = request.args.get("lang", "auto")
    return jsonify({"images": search_entity_gallery("", query=query, allow_portrait=True, lang=lang, limit=40)})


@web.route("/events/<event_slug>/photos/import-web", methods=["POST"])
@editor_required
def event_photo_import_web(event_slug: str) -> Response:
    """Import multiple web images into an event's photo library."""
    from .db import get_db
    from .services.event_service import get_event, save_event_photo
    from .services.city_photos import download_web_image

    conn = get_db()
    event = get_event(conn, event_slug)
    if event is None:
        return jsonify({"error": "Événement introuvable.", "imported": 0})

    data = request.get_json(silent=True)
    if not data or not isinstance(data.get("images"), list):
        return jsonify({"error": "Aucune image sélectionnée.", "imported": 0})

    imported = 0
    for img in data["images"]:
        url = img.get("url", "")
        if not url:
            continue
        result = download_web_image(url)
        if not result:
            continue
        file_bytes, ext = result
        save_result = save_event_photo(
            conn,
            event["event_id"],
            event_slug,
            file_bytes,
            f"web-import{ext}",
            source_url=img.get("source_page", ""),
            attribution=img.get("title", "Wikipedia/Wikimedia"),
            caption=img.get("caption", ""),
            set_primary=(imported == 0 and not event.get("photos")),
            image_url=url,
        )
        if save_result.get("success"):
            imported += 1
    if imported:
        log_action("upload_photo", "event", event_slug, f"{imported} photo(s) importée(s) depuis le web pour l'événement {event['event_name']}")
    return jsonify({"imported": imported})


# ---------------------------------------------------------------------------
# AI Lab — Person (suggest / refine / synthesize / save)
# ---------------------------------------------------------------------------

@web.route("/ai-lab/suggest-person", methods=["POST"])
@editor_required
def ai_lab_suggest_person() -> Response:
    """Suggest a historical figure not yet in the DB."""
    from .services.ai_service import load_settings, generate_suggestion
    from .services.person_service import CATEGORY_LABELS
    from .db import get_db

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    filter_country  = request.form.get("country", "").strip()
    filter_region   = request.form.get("region", "").strip()
    filter_category = request.form.get("category", "").strip()
    filter_decade   = request.form.get("decade", "").strip()

    conn = get_db()
    existing_rows = conn.execute(
        "SELECT person_name, person_slug, birth_year FROM dim_person ORDER BY person_name"
    ).fetchall()
    existing_entries = [
        f"{r['person_name']} ({r['birth_year']})" if r["birth_year"] else r["person_name"]
        for r in existing_rows
    ]

    context_parts: list[str] = []
    if filter_country:
        context_parts.append(f"lié au pays '{filter_country}'")
    if filter_region:
        context_parts.append(f"lié à la région '{filter_region}'")
    if filter_category:
        label = CATEGORY_LABELS.get(filter_category, filter_category)
        context_parts.append(f"dans la catégorie '{label}'")
    if filter_decade:
        context_parts.append(f"ayant vécu durant la période {filter_decade}")
    context_str = ", ".join(context_parts) if context_parts else "de n'importe quel pays, région ou catégorie"

    if existing_entries:
        exclusion_block = (
            f"Ma base contient déjà ces {len(existing_entries)} personnages (nom + année de naissance) :\n"
            f"{chr(10).join('- ' + e for e in existing_entries[:100])}\n"
            f"{'[… et plus]' if len(existing_entries) > 100 else ''}\n\n"
            f"RÈGLE ABSOLUE : ne suggère PAS un personnage déjà présent dans cette liste, "
            f"ni un synonyme, ni une variante du même nom.\n\n"
        )
    else:
        exclusion_block = ""

    prompt = (
        f"{exclusion_block}"
        f"Suggère UN personnage historique important {context_str} qui N'EST PAS déjà dans la liste ci-dessus.\n"
        f"\nRÈGLES STRICTES :\n"
        f"- Le personnage DOIT être RÉEL et documenté dans des sources vérifiables (encyclopédies, biographies).\n"
        f"- N'INVENTE PAS de personnage fictif ou composite.\n"
        f"- Le nom doit correspondre EXACTEMENT au nom historique connu de cette personne.\n"
        f"- NE PAS confondre des personnages homonymes ou mélanger des biographies distinctes.\n"
        f"Réponds UNIQUEMENT avec le nom complet du personnage (prénom + nom).\n"
        f"Aucun autre texte, aucune explication."
    )

    result = generate_suggestion(api_key, model, prompt, max_tokens=80, temperature=0.5)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/person/<person_slug>")
@editor_required
def ai_lab_refine_person_load(person_slug: str) -> Response:
    """Load a person's current data as JSON for the Raffinement tab."""
    from .db import get_db
    from .services.person_service import get_person

    conn = get_db()
    person = get_person(conn, person_slug)
    if person is None:
        return jsonify({"success": False, "error": "Personnage introuvable."})

    source_text = person.get("source_text") or ""
    if not source_text:
        lines = [
            f'PERSON_NAME = "{person["person_name"]}"',
            f'BIRTH_DATE = "{person.get("birth_date") or ""}"',
            f'DEATH_DATE = "{person.get("death_date") or ""}"',
            f'BIRTH_YEAR = {person.get("birth_year") or ""}',
            f'DEATH_YEAR = {person.get("death_year") or ""}',
            f'BIRTH_CITY = "{person.get("birth_city") or ""}"',
            f'BIRTH_COUNTRY = "{person.get("birth_country") or ""}"',
            f'DEATH_CITY = "{person.get("death_city") or ""}"',
            f'DEATH_COUNTRY = "{person.get("death_country") or ""}"',
            f'PERSON_LEVEL = {person.get("person_level") or 2}',
            f'PERSON_CATEGORY = "{person.get("person_category") or "autre"}"',
            "",
            "=== RÉSUMÉ ===",
            person.get("summary") or "",
            "",
            "=== BIOGRAPHIE ===",
            person.get("biography") or "",
            "",
            "=== RÉALISATIONS ===",
            person.get("achievements") or "",
            "",
            "=== IMPACT ===",
            person.get("impact_population") or "",
            "",
            "=== LIEUX ===",
        ]
        for loc in person.get("locations", []):
            if loc.get("city_name") or loc.get("matched_city_name"):
                city_name = loc.get("matched_city_name") or loc.get("city_name") or ""
                lines.append(f"{city_name}, {loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
            else:
                lines.append(f"{loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
        source_text = "\n".join(lines)

    return jsonify({
        "success": True,
        "person_name": person["person_name"],
        "birth_year": person.get("birth_year"),
        "death_year": person.get("death_year"),
        "person_category": person.get("person_category"),
        "person_level": person.get("person_level"),
        "summary": (person.get("summary") or "")[:300],
        "location_count": len(person.get("locations", [])),
        "source_text": source_text,
    })


@web.route("/ai-lab/refine/person/generate", methods=["POST"])
@editor_required
def ai_lab_refine_person_generate() -> Response:
    """Generate a refined version of a person via AI."""
    from .services.ai_service import load_settings, generate_city
    from .db import get_db
    from .services.person_service import get_person

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    person_slug = request.form.get("person_slug", "").strip()
    prompt_text = request.form.get("prompt_text", "").strip()

    if not person_slug:
        return jsonify({"success": False, "error": "Personnage non spécifié."})
    if not prompt_text:
        return jsonify({"success": False, "error": "Le prompt est vide."})

    conn = get_db()
    person = get_person(conn, person_slug)
    if person is None:
        return jsonify({"success": False, "error": "Personnage introuvable."})

    source_text = person.get("source_text") or ""
    if not source_text:
        lines = [
            f'PERSON_NAME = "{person["person_name"]}"',
            f'BIRTH_DATE = "{person.get("birth_date") or ""}"',
            f'DEATH_DATE = "{person.get("death_date") or ""}"',
            f'BIRTH_YEAR = {person.get("birth_year") or ""}',
            f'DEATH_YEAR = {person.get("death_year") or ""}',
            f'BIRTH_CITY = "{person.get("birth_city") or ""}"',
            f'BIRTH_COUNTRY = "{person.get("birth_country") or ""}"',
            f'DEATH_CITY = "{person.get("death_city") or ""}"',
            f'DEATH_COUNTRY = "{person.get("death_country") or ""}"',
            f'PERSON_LEVEL = {person.get("person_level") or 2}',
            f'PERSON_CATEGORY = "{person.get("person_category") or "autre"}"',
            "",
            "=== RÉSUMÉ ===",
            person.get("summary") or "",
            "",
            "=== BIOGRAPHIE ===",
            person.get("biography") or "",
            "",
            "=== RÉALISATIONS ===",
            person.get("achievements") or "",
            "",
            "=== IMPACT ===",
            person.get("impact_population") or "",
            "",
            "=== LIEUX ===",
        ]
        for loc in person.get("locations", []):
            if loc.get("city_name") or loc.get("matched_city_name"):
                city_name = loc.get("matched_city_name") or loc.get("city_name") or ""
                lines.append(f"{city_name}, {loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
            else:
                lines.append(f"{loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
        source_text = "\n".join(lines)

    result = generate_city(api_key, model, source_text, prompt_text, max_tokens=4000, temperature=0.3, lab_step=True)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/person/synthesize", methods=["POST"])
@editor_required
def ai_lab_refine_person_synthesize() -> Response:
    """Ask AI to reconcile the original and refined person versions."""
    from .services.ai_service import load_settings, generate_city, load_prompt
    from .db import get_db
    from .services.person_service import get_person

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    person_slug = request.form.get("person_slug", "").strip()
    new_text = request.form.get("new_text", "").strip()

    if not person_slug or not new_text:
        return jsonify({"success": False, "error": "Données manquantes pour la synthèse."})

    conn = get_db()
    person = get_person(conn, person_slug)
    if person is None:
        return jsonify({"success": False, "error": "Personnage introuvable."})

    source_text = person.get("source_text") or ""
    if not source_text:
        lines = [
            f'PERSON_NAME = "{person["person_name"]}"',
            f'BIRTH_DATE = "{person.get("birth_date") or ""}"',
            f'DEATH_DATE = "{person.get("death_date") or ""}"',
            f'BIRTH_YEAR = {person.get("birth_year") or ""}',
            f'DEATH_YEAR = {person.get("death_year") or ""}',
            f'BIRTH_CITY = "{person.get("birth_city") or ""}"',
            f'BIRTH_COUNTRY = "{person.get("birth_country") or ""}"',
            f'DEATH_CITY = "{person.get("death_city") or ""}"',
            f'DEATH_COUNTRY = "{person.get("death_country") or ""}"',
            f'PERSON_LEVEL = {person.get("person_level") or 2}',
            f'PERSON_CATEGORY = "{person.get("person_category") or "autre"}"',
            "",
            "=== RÉSUMÉ ===",
            person.get("summary") or "",
            "",
            "=== BIOGRAPHIE ===",
            person.get("biography") or "",
            "",
            "=== RÉALISATIONS ===",
            person.get("achievements") or "",
            "",
            "=== IMPACT ===",
            person.get("impact_population") or "",
            "",
            "=== LIEUX ===",
        ]
        for loc in person.get("locations", []):
            if loc.get("city_name") or loc.get("matched_city_name"):
                city_name = loc.get("matched_city_name") or loc.get("city_name") or ""
                lines.append(f"{city_name}, {loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
            else:
                lines.append(f"{loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
        source_text = "\n".join(lines)

    prompt_text = load_prompt("person_synthesize.txt").replace("{NEW_TEXT}", new_text)
    result = generate_city(api_key, model, source_text, prompt_text, max_tokens=4000, temperature=0.2, lab_step=True)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/person/save", methods=["POST"])
@editor_required
def ai_lab_refine_person_save() -> Response:
    """Save the (refined or synthesized) person text to the database."""
    from .db import get_db
    from .services.person_service import parse_person_text, import_person

    text = request.form.get("person_text", "").strip()
    if not text:
        return jsonify({"success": False, "error": "Texte vide."})

    try:
        data = parse_person_text(text)
        data["source_text"] = text
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)})

    conn = get_db()
    person_id = import_person(conn, data)
    log_action("import", "person", data["person_slug"],
               f"Personnage raffiné sauvegardé: {data['person_name']}")
    return jsonify({
        "success": True,
        "person_name": data["person_name"],
        "person_slug": data["person_slug"],
        "person_id": person_id,
        "redirect": url_for("web.person_detail", person_slug=data["person_slug"]),
    })


# ---------------------------------------------------------------------------
# Persons (Historical Figures)
# ---------------------------------------------------------------------------

@web.route("/persons")
def persons_list() -> str:
    from .db import get_db
    from .services.person_service import get_persons_list, get_person_primary_photo, PERSON_CATEGORIES, CATEGORY_LABELS, CATEGORY_EMOJIS

    conn = get_db()
    filters = {
        "category": request.args.get("category", ""),
        "level": request.args.get("level", ""),
        "search": request.args.get("search", ""),
    }
    view_mode = request.args.get("view", "small").strip().lower()
    if view_mode not in {"large", "medium", "small", "compact"}:
        view_mode = "small"
    persons = get_persons_list(conn, filters)
    for p in persons:
        p["primary_photo"] = get_person_primary_photo(conn, p["person_slug"])
    return render_template(
        "web/persons.html",
        page_title="Personnages historiques",
        persons=persons,
        filters=filters,
        view_mode=view_mode,
        categories=PERSON_CATEGORIES,
        category_labels=CATEGORY_LABELS,
        category_emojis=CATEGORY_EMOJIS,
    )


@web.route("/persons/<person_slug>")
def person_detail(person_slug: str) -> str:
    from .db import get_db
    from .services.person_service import get_person, CATEGORY_LABELS, CATEGORY_EMOJIS
    from .services.city_photos import count_missing_photos
    from .services.event_service import CATEGORY_EMOJIS as EVENT_CATEGORY_EMOJIS
    from .services.invention_service import CATEGORY_EMOJIS as INVENTION_CATEGORY_EMOJIS
    from .services.creation_service import CATEGORY_EMOJIS as CREATION_CATEGORY_EMOJIS, SUBCATEGORY_LABELS as CREATION_SUBCATEGORY_LABELS
    from .services.relation_service import (
        detect_person_achievement_target,
        get_entity_event_suggestions,
        get_entity_suggestions,
        get_person_creations,
        get_person_events,
        get_person_inventions,
        get_person_monuments,
        parse_person_achievements,
        PERSON_CREATION_RELATIONS,
        PERSON_INVENTION_RELATIONS,
        PERSON_MONUMENT_RELATIONS,
    )

    conn = get_db()
    person = get_person(conn, person_slug)
    if person is None:
        flash("Personnage introuvable.", "error")
        return redirect(url_for("web.persons_list"))
    related_monuments = get_person_monuments(conn, person["person_id"])
    related_events = get_person_events(conn, person["person_id"])
    related_inventions = get_person_inventions(conn, person["person_id"])
    related_creations = get_person_creations(conn, person["person_id"])
    all_monuments = [
        dict(r) for r in conn.execute(
            "SELECT monument_id, monument_name, monument_slug, construction_year FROM dim_monument ORDER BY monument_name ASC"
        ).fetchall()
    ]
    all_events = [
        dict(r) for r in conn.execute(
            "SELECT event_id, event_name, event_slug, event_year FROM dim_event ORDER BY event_name ASC"
        ).fetchall()
    ]
    all_inventions = [
        dict(r) for r in conn.execute(
            "SELECT invention_id, invention_name, invention_slug, invention_year FROM dim_invention ORDER BY invention_name ASC"
        ).fetchall()
    ]
    all_creations = [
        dict(r) for r in conn.execute(
            "SELECT creation_id, creation_name, creation_slug, creation_year FROM dim_creation ORDER BY creation_name ASC"
        ).fetchall()
    ]
    achievement_target = detect_person_achievement_target(
        person, related_monuments, related_inventions, related_creations
    )
    # Unified per-bullet matching across ALL 4 tables (creations, inventions, monuments, events)
    achievement_items = parse_person_achievements(
        person.get("achievements") or "",
        default_target=achievement_target,
        monuments=related_monuments + all_monuments,
        creations=related_creations + all_creations,
        inventions=related_inventions + all_inventions,
        events=related_events + all_events,
        url_builders={
            "monument": lambda slug: url_for("web.monument_detail", monument_slug=slug),
            "creation": lambda slug: url_for("web.creation_detail", creation_slug=slug),
            "invention": lambda slug: url_for("web.invention_detail", invention_slug=slug),
            "event": lambda slug: url_for("web.event_detail", event_slug=slug),
        },
    )
    discovered_monuments = (
        get_entity_suggestions(conn, "person", person["person_id"], "monument", related_monuments, all_monuments)
        if achievement_target == "monument" else []
    )
    discovered_events = (
        get_entity_event_suggestions(conn, "person", person["person_id"], related_events, all_events)
        if achievement_target == "event" else []
    )
    return render_template(
        "web/person_detail.html",
        page_title=person["person_name"],
        person=person,
        category_labels=CATEGORY_LABELS,
        category_emojis=CATEGORY_EMOJIS,
        event_category_emojis=EVENT_CATEGORY_EMOJIS,
        invention_category_emojis=INVENTION_CATEGORY_EMOJIS,
        creation_category_emojis=CREATION_CATEGORY_EMOJIS,
        creation_subcategory_labels=CREATION_SUBCATEGORY_LABELS,
        missing_photos_count=count_missing_photos(conn, "person", person_slug),
        related_monuments=related_monuments,
        related_events=related_events,
        related_inventions=related_inventions,
        related_creations=related_creations,
        all_monuments=all_monuments,
        all_events=all_events,
        all_inventions=all_inventions,
        all_creations=all_creations,
        person_monument_relations=PERSON_MONUMENT_RELATIONS,
        person_invention_relations=PERSON_INVENTION_RELATIONS,
        person_creation_relations=PERSON_CREATION_RELATIONS,
        achievement_target=achievement_target,
        achievement_items=achievement_items,
        discovered_monuments=discovered_monuments,
        discovered_events=discovered_events,
    )


@web.route("/persons/import", methods=["POST"])
@editor_required
def person_import() -> Response:
    from .db import get_db
    from .services.person_service import parse_person_text, import_person

    text = request.form.get("person_text", "").strip()
    if not text:
        return jsonify({"success": False, "error": "Texte vide."})
    try:
        data = parse_person_text(text)
        data["source_text"] = text
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)})

    conn = get_db()
    person_id = import_person(conn, data)
    log_action("import", "person", data["person_slug"], f"Personnage importé: {data['person_name']} ({data.get('birth_year', '')})")

    # Auto-link with existing monuments, inventions, and creations
    try:
        from .services.relation_service import (
            auto_link_person_creations,
            auto_link_person_inventions,
            auto_link_person_monuments,
        )
        auto_link_person_monuments(conn, person_id=person_id)
        auto_link_person_inventions(conn, person_id=person_id)
        auto_link_person_creations(conn, person_id=person_id)
    except Exception:
        pass

    # Auto-search portrait photo from Wikidata/Wikipedia/Commons
    photo_status = _auto_import_person_photo(
        conn, person_id, data["person_slug"], data["person_name"],
        person_category=data.get("person_category") or "",
        birth_year=data.get("birth_year"),
        birth_country=data.get("birth_country") or "",
    )

    return jsonify({
        "success": True,
        "person_name": data["person_name"],
        "person_slug": data["person_slug"],
        "person_id": person_id,
        "photo_status": photo_status,
        "redirect": url_for("web.person_detail", person_slug=data["person_slug"]),
    })


def _auto_import_person_photo(
    conn,
    person_id: int,
    person_slug: str,
    person_name: str,
    *,
    person_category: str = "",
    birth_year: int | None = None,
    birth_country: str = "",
) -> str:
    """Try to auto-import a portrait photo from Wikidata/Wikipedia/Commons."""
    from .services.person_service import save_person_photo
    from .services.photo_search import download_validated_image, person_image

    try:
        if conn.execute("SELECT 1 FROM dim_person_photo WHERE person_id=? LIMIT 1", (person_id,)).fetchone():
            return "existing"
        image = person_image(
            person_name,
            category=person_category,
            birth_year=birth_year,
            country=birth_country,
        )
        if not image:
            return "unmatched"
        downloaded = download_validated_image(image)
        if not downloaded:
            return "failed"
        file_bytes, ext = downloaded
        saved = save_person_photo(
            conn, person_id, person_slug,
            file_bytes, f"auto-portrait{ext}",
            source_url=image.get("source_page", ""),
            attribution=image.get("title", "Wikipedia/Wikimedia"),
            caption=f"Portrait de {person_name}",
            set_primary=True,
            image_url=image.get("url", ""),
        )
        return "imported" if saved.get("success") else "failed"
    except Exception:
        conn.rollback()
        current_app.logger.exception("Photo import failed for person %s", person_id)
        return "failed"


@web.route("/persons/<person_slug>/delete", methods=["POST"])
@editor_required
def person_delete(person_slug: str) -> Response:
    from .db import get_db
    from .services.person_service import get_person, delete_person

    conn = get_db()
    person = get_person(conn, person_slug)
    if person is None:
        flash("Personnage introuvable.", "error")
        return redirect(url_for("web.persons_list"))
    delete_person(conn, person["person_id"])
    log_action("delete", "person", person_slug, f"Personnage '{person['person_name']}' supprimé")
    flash(f"Personnage « {person['person_name']} » supprimé.", "success")
    return redirect(url_for("web.persons_list"))


@web.route("/persons/<person_slug>/photos/upload", methods=["POST"])
@editor_required
def person_photo_upload(person_slug: str) -> Response:
    from .db import get_db
    from .services.person_service import get_person, save_person_photo

    conn = get_db()
    person = get_person(conn, person_slug)
    if person is None:
        return jsonify({"success": False, "error": "Personnage introuvable."})

    file = request.files.get("photo")
    if not file or not file.filename:
        return jsonify({"success": False, "error": "Aucun fichier sélectionné."})

    result = save_person_photo(
        conn,
        person["person_id"],
        person_slug,
        file.read(),
        file.filename,
        source_url=request.form.get("source_url", ""),
        attribution=request.form.get("attribution", ""),
        caption=request.form.get("caption", ""),
        set_primary=request.form.get("set_primary") == "on",
    )
    if result.get("success"):
        log_action("upload_photo", "person", person_slug, f"Photo uploadée pour le personnage {person['person_name']}")
    return jsonify(result)


@web.route("/persons/<person_slug>/photos/<int:photo_id>/delete", methods=["POST"])
@editor_required
def person_photo_delete(person_slug: str, photo_id: int) -> Response:
    from .db import get_db
    from .services.person_service import delete_person_photo

    conn = get_db()
    delete_person_photo(conn, photo_id, person_slug)
    log_action("delete_photo", "person", person_slug, f"Photo #{photo_id} supprimée du personnage {person_slug}")
    return jsonify({"success": True})


@web.route("/persons/<person_slug>/photos/<int:photo_id>/primary", methods=["POST"])
@editor_required
def person_photo_primary(person_slug: str, photo_id: int) -> Response:
    from .db import get_db
    from .services.person_service import get_person, set_person_photo_primary

    conn = get_db()
    person = get_person(conn, person_slug)
    if person is None:
        return jsonify({"success": False, "error": "Personnage introuvable."})
    set_person_photo_primary(conn, photo_id, person["person_id"])
    log_action("update_photo", "person", person_slug, f"Photo #{photo_id} définie comme principale pour {person['person_name']}")
    return jsonify({"success": True})


@web.route("/persons/<person_slug>/photos/search")
def person_photo_search(person_slug: str) -> Response:
    """AJAX: smart multi-source search for person photos (Wikidata + Wikipedia + Commons + Openverse)."""
    from .db import get_db
    from .services.person_service import get_person
    from .services.photo_search import search_entity_gallery

    conn = get_db()
    person = get_person(conn, person_slug)
    if person is None:
        return jsonify({"error": "Personnage introuvable.", "images": []})

    images = search_entity_gallery(
        person["person_name"],
        context=person.get("birth_country") or "",
        allow_portrait=True,
        lang=request.args.get("lang", "auto"),
        limit=40,
    )
    return jsonify({"images": images})


@web.route("/persons/<person_slug>/photos/manual-search")
def person_photo_manual_search(person_slug: str) -> Response:
    """AJAX: multi-source manual keyword search for person photos."""
    from .services.photo_search import search_entity_gallery

    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"images": []})
    return jsonify({"images": search_entity_gallery("", query=query, allow_portrait=True, lang=request.args.get("lang", "auto"), limit=40)})


@web.route("/persons/<person_slug>/photos/import-web", methods=["POST"])
@editor_required
def person_photo_import_web(person_slug: str) -> Response:
    """Import multiple web images into a person's photo library."""
    from .db import get_db
    from .services.person_service import get_person, save_person_photo
    from .services.city_photos import download_web_image

    conn = get_db()
    person = get_person(conn, person_slug)
    if person is None:
        return jsonify({"error": "Personnage introuvable.", "imported": 0})

    data = request.get_json(silent=True)
    if not data or not isinstance(data.get("images"), list):
        return jsonify({"error": "Aucune image sélectionnée.", "imported": 0})

    imported = 0
    for img in data["images"]:
        url = img.get("url", "")
        if not url:
            continue
        result = download_web_image(url)
        if not result:
            continue
        file_bytes, ext = result
        save_result = save_person_photo(
            conn,
            person["person_id"],
            person_slug,
            file_bytes,
            f"web-import{ext}",
            source_url=img.get("source_page", ""),
            attribution=img.get("title", "Wikipedia/Wikimedia"),
            caption=img.get("caption", ""),
            set_primary=(imported == 0 and not person.get("photos")),
            image_url=url,
        )
        if save_result.get("success"):
            imported += 1
    if imported:
        log_action("upload_photo", "person", person_slug, f"{imported} photo(s) importée(s) depuis le web pour {person['person_name']}")
    return jsonify({"imported": imported})


# ---------------------------------------------------------------------------
# Monuments – AI Lab routes
# ---------------------------------------------------------------------------

@web.route("/ai-lab/suggest-monument", methods=["POST"])
@editor_required
def ai_lab_suggest_monument() -> Response:
    """Suggest a monument not yet in the DB."""
    from .services.ai_service import load_settings, generate_suggestion
    from .services.monument_service import CATEGORY_LABELS
    from .db import get_db

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    filter_country  = request.form.get("country", "").strip()
    filter_region   = request.form.get("region", "").strip()
    filter_category = request.form.get("category", "").strip()
    filter_decade   = request.form.get("decade", "").strip()

    conn = get_db()
    existing_rows = conn.execute(
        "SELECT monument_name, monument_slug, construction_year FROM dim_monument ORDER BY monument_name"
    ).fetchall()
    existing_entries = [
        f"{r['monument_name']} ({r['construction_year']})" if r["construction_year"] else r["monument_name"]
        for r in existing_rows
    ]

    context_parts: list[str] = []
    if filter_country:
        context_parts.append(f"situé dans le pays '{filter_country}'")
    if filter_region:
        context_parts.append(f"situé dans la région '{filter_region}'")
    if filter_category:
        label = CATEGORY_LABELS.get(filter_category, filter_category)
        context_parts.append(f"dans la catégorie '{label}'")
    if filter_decade:
        context_parts.append(f"construit durant la période {filter_decade}")
    context_str = ", ".join(context_parts) if context_parts else "de n'importe quel pays, région ou catégorie"

    if existing_entries:
        exclusion_block = (
            f"Ma base contient déjà ces {len(existing_entries)} monuments (nom + année de construction) :\n"
            f"{chr(10).join('- ' + e for e in existing_entries[:100])}\n"
            f"{'[… et plus]' if len(existing_entries) > 100 else ''}\n\n"
            f"RÈGLE ABSOLUE : ne suggère PAS un monument déjà présent dans cette liste, "
            f"ni un synonyme, ni une variante du même nom.\n\n"
        )
    else:
        exclusion_block = ""

    prompt = (
        f"{exclusion_block}"
        f"Suggère UN monument ou bâtiment remarquable {context_str} qui N'EST PAS déjà dans la liste ci-dessus.\n"
        f"\nRÈGLES STRICTES :\n"
        f"- Le monument DOIT être RÉEL et documenté dans des sources vérifiables.\n"
        f"- N'INVENTE PAS de monument fictif. Ne combine PAS plusieurs monuments distincts.\n"
        f"- Le nom doit correspondre EXACTEMENT au nom officiel ou couramment utilisé du monument.\n"
        f"- NE PAS confondre des monuments homonymes situés dans des villes différentes.\n"
        f"Réponds UNIQUEMENT avec le nom complet du monument.\n"
        f"Aucun autre texte, aucune explication."
    )

    result = generate_suggestion(api_key, model, prompt, max_tokens=80, temperature=0.5)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/monument/<monument_slug>")
@editor_required
def ai_lab_refine_monument_load(monument_slug: str) -> Response:
    """Load a monument's current data as JSON for the Raffinement tab."""
    from .db import get_db
    from .services.monument_service import get_monument

    conn = get_db()
    monument = get_monument(conn, monument_slug)
    if monument is None:
        return jsonify({"success": False, "error": "Monument introuvable."})

    source_text = monument.get("source_text") or ""
    if not source_text:
        lines = [
            f'MONUMENT_NAME = "{monument["monument_name"]}"',
            f'CONSTRUCTION_DATE = "{monument.get("construction_date") or ""}"',
            f'INAUGURATION_DATE = "{monument.get("inauguration_date") or ""}"',
            f'CONSTRUCTION_YEAR = {monument.get("construction_year") or ""}',
            f'DEMOLITION_YEAR = {monument.get("demolition_year") or ""}',
            f'ARCHITECT = "{monument.get("architect") or ""}"',
            f'ARCHITECTURAL_STYLE = "{monument.get("architectural_style") or ""}"',
            f'HEIGHT_METERS = {monument.get("height_meters") or ""}',
            f'FLOORS = {monument.get("floors") or ""}',
            f'MONUMENT_LEVEL = {monument.get("monument_level") or 2}',
            f'MONUMENT_CATEGORY = "{monument.get("monument_category") or "autre"}"',
            "",
            "=== RÉSUMÉ ===",
            monument.get("summary") or "",
            "",
            "=== DESCRIPTION ===",
            monument.get("description") or "",
            "",
            "=== HISTOIRE ===",
            monument.get("history") or "",
            "",
            "=== SIGNIFICATION ===",
            monument.get("significance") or "",
            "",
            "=== LIEUX ===",
        ]
        for loc in monument.get("locations", []):
            if loc.get("city_name") or loc.get("matched_city_name"):
                city_name = loc.get("matched_city_name") or loc.get("city_name") or ""
                lines.append(f"{city_name}, {loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
            else:
                lines.append(f"{loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
        source_text = "\n".join(lines)

    return jsonify({
        "success": True,
        "monument_name": monument["monument_name"],
        "construction_year": monument.get("construction_year"),
        "demolition_year": monument.get("demolition_year"),
        "monument_category": monument.get("monument_category"),
        "monument_level": monument.get("monument_level"),
        "summary": (monument.get("summary") or "")[:300],
        "location_count": len(monument.get("locations", [])),
        "source_text": source_text,
    })


@web.route("/ai-lab/refine/monument/generate", methods=["POST"])
@editor_required
def ai_lab_refine_monument_generate() -> Response:
    """Generate a refined version of a monument via AI."""
    from .services.ai_service import load_settings, generate_city
    from .db import get_db
    from .services.monument_service import get_monument

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    monument_slug = request.form.get("monument_slug", "").strip()
    prompt_text = request.form.get("prompt_text", "").strip()

    if not monument_slug:
        return jsonify({"success": False, "error": "Monument non spécifié."})
    if not prompt_text:
        return jsonify({"success": False, "error": "Le prompt est vide."})

    conn = get_db()
    monument = get_monument(conn, monument_slug)
    if monument is None:
        return jsonify({"success": False, "error": "Monument introuvable."})

    source_text = monument.get("source_text") or ""
    if not source_text:
        lines = [
            f'MONUMENT_NAME = "{monument["monument_name"]}"',
            f'CONSTRUCTION_DATE = "{monument.get("construction_date") or ""}"',
            f'INAUGURATION_DATE = "{monument.get("inauguration_date") or ""}"',
            f'CONSTRUCTION_YEAR = {monument.get("construction_year") or ""}',
            f'DEMOLITION_YEAR = {monument.get("demolition_year") or ""}',
            f'ARCHITECT = "{monument.get("architect") or ""}"',
            f'ARCHITECTURAL_STYLE = "{monument.get("architectural_style") or ""}"',
            f'HEIGHT_METERS = {monument.get("height_meters") or ""}',
            f'FLOORS = {monument.get("floors") or ""}',
            f'MONUMENT_LEVEL = {monument.get("monument_level") or 2}',
            f'MONUMENT_CATEGORY = "{monument.get("monument_category") or "autre"}"',
            "",
            "=== RÉSUMÉ ===",
            monument.get("summary") or "",
            "",
            "=== DESCRIPTION ===",
            monument.get("description") or "",
            "",
            "=== HISTOIRE ===",
            monument.get("history") or "",
            "",
            "=== SIGNIFICATION ===",
            monument.get("significance") or "",
            "",
            "=== LIEUX ===",
        ]
        for loc in monument.get("locations", []):
            if loc.get("city_name") or loc.get("matched_city_name"):
                city_name = loc.get("matched_city_name") or loc.get("city_name") or ""
                lines.append(f"{city_name}, {loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
            else:
                lines.append(f"{loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
        source_text = "\n".join(lines)

    result = generate_city(api_key, model, source_text, prompt_text, max_tokens=4000, temperature=0.3, lab_step=True)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/monument/synthesize", methods=["POST"])
@editor_required
def ai_lab_refine_monument_synthesize() -> Response:
    """Ask AI to reconcile the original and refined monument versions."""
    from .services.ai_service import load_settings, generate_city, load_prompt
    from .db import get_db
    from .services.monument_service import get_monument

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    monument_slug = request.form.get("monument_slug", "").strip()
    new_text = request.form.get("new_text", "").strip()

    if not monument_slug or not new_text:
        return jsonify({"success": False, "error": "Données manquantes pour la synthèse."})

    conn = get_db()
    monument = get_monument(conn, monument_slug)
    if monument is None:
        return jsonify({"success": False, "error": "Monument introuvable."})

    source_text = monument.get("source_text") or ""
    if not source_text:
        lines = [
            f'MONUMENT_NAME = "{monument["monument_name"]}"',
            f'CONSTRUCTION_DATE = "{monument.get("construction_date") or ""}"',
            f'INAUGURATION_DATE = "{monument.get("inauguration_date") or ""}"',
            f'CONSTRUCTION_YEAR = {monument.get("construction_year") or ""}',
            f'DEMOLITION_YEAR = {monument.get("demolition_year") or ""}',
            f'ARCHITECT = "{monument.get("architect") or ""}"',
            f'ARCHITECTURAL_STYLE = "{monument.get("architectural_style") or ""}"',
            f'HEIGHT_METERS = {monument.get("height_meters") or ""}',
            f'FLOORS = {monument.get("floors") or ""}',
            f'MONUMENT_LEVEL = {monument.get("monument_level") or 2}',
            f'MONUMENT_CATEGORY = "{monument.get("monument_category") or "autre"}"',
            "",
            "=== RÉSUMÉ ===",
            monument.get("summary") or "",
            "",
            "=== DESCRIPTION ===",
            monument.get("description") or "",
            "",
            "=== HISTOIRE ===",
            monument.get("history") or "",
            "",
            "=== SIGNIFICATION ===",
            monument.get("significance") or "",
            "",
            "=== LIEUX ===",
        ]
        for loc in monument.get("locations", []):
            if loc.get("city_name") or loc.get("matched_city_name"):
                city_name = loc.get("matched_city_name") or loc.get("city_name") or ""
                lines.append(f"{city_name}, {loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
            else:
                lines.append(f"{loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
        source_text = "\n".join(lines)

    prompt_text = load_prompt("monument_synthesize.txt").replace("{NEW_TEXT}", new_text)
    result = generate_city(api_key, model, source_text, prompt_text, max_tokens=4000, temperature=0.2, lab_step=True)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/monument/save", methods=["POST"])
@editor_required
def ai_lab_refine_monument_save() -> Response:
    """Save the (refined or synthesized) monument text to the database."""
    from .db import get_db
    from .services.monument_service import parse_monument_text, import_monument

    text = request.form.get("monument_text", "").strip()
    if not text:
        return jsonify({"success": False, "error": "Texte vide."})

    try:
        data = parse_monument_text(text)
        data["source_text"] = text
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)})

    conn = get_db()
    monument_id = import_monument(conn, data)
    log_action("import", "monument", data["monument_slug"],
               f"Monument raffiné sauvegardé: {data['monument_name']}")
    return jsonify({
        "success": True,
        "monument_name": data["monument_name"],
        "monument_slug": data["monument_slug"],
        "monument_id": monument_id,
        "redirect": url_for("web.monument_detail", monument_slug=data["monument_slug"]),
    })


# ---------------------------------------------------------------------------
# AI Lab – Legend suggest & refine
# ---------------------------------------------------------------------------

@web.route("/ai-lab/suggest-legend", methods=["POST"])
@editor_required
def ai_lab_suggest_legend() -> Response:
    """Suggest a legend/unexplained event not yet in the DB."""
    from .services.ai_service import load_settings, generate_suggestion
    from .services.legend_service import CATEGORY_LABELS, TYPE_LABELS
    from .db import get_db

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    filter_country  = request.form.get("country", "").strip()
    filter_region   = request.form.get("region", "").strip()
    filter_city     = request.form.get("city", "").strip()
    filter_type     = request.form.get("legend_type", "").strip()
    filter_category = request.form.get("category", "").strip()

    conn = get_db()
    existing_rows = conn.execute(
        "SELECT legend_name, legend_slug, year_reported FROM dim_legend ORDER BY legend_name"
    ).fetchall()
    existing_entries = [
        f"{r['legend_name']} ({r['year_reported']})" if r["year_reported"] else r["legend_name"]
        for r in existing_rows
    ]

    context_parts: list[str] = []
    if filter_city:
        context_parts.append(f"associé à la ville de '{filter_city}'")
    if filter_country:
        context_parts.append(f"situé dans le pays '{filter_country}'")
    if filter_region:
        context_parts.append(f"situé dans la région '{filter_region}'")
    if filter_type:
        label = TYPE_LABELS.get(filter_type, filter_type)
        context_parts.append(f"de type '{label}'")
    if filter_category:
        label = CATEGORY_LABELS.get(filter_category, filter_category)
        context_parts.append(f"dans la catégorie '{label}'")
    context_str = ", ".join(context_parts) if context_parts else "de n'importe quel pays, région ou catégorie"

    if existing_entries:
        exclusion_block = (
            f"Ma base contient déjà ces {len(existing_entries)} légendes/événements inexpliqués (nom + année) :\n"
            f"{chr(10).join('- ' + e for e in existing_entries[:100])}\n"
            f"{'[… et plus]' if len(existing_entries) > 100 else ''}\n\n"
            f"RÈGLE ABSOLUE : ne suggère PAS un élément déjà présent dans cette liste, "
            f"ni un synonyme, ni une variante du même nom.\n\n"
        )
    else:
        exclusion_block = ""

    no_result_note = ""
    if filter_city or filter_region:
        no_result_note = (
            "\nSi aucune légende ou événement inexpliqué RÉELLEMENT documenté n'est associé à ce lieu, "
            "réponds UNIQUEMENT : AUCUN_RESULTAT"
            "\nNe fabrique PAS de légende fictive. Ne combine PAS plusieurs histoires différentes.\n"
        )

    prompt = (
        f"{exclusion_block}"
        f"Suggère UNE légende, un mythe, ou un événement inexpliqué {context_str} qui N'EST PAS déjà dans la liste ci-dessus.\n"
        f"\nRÈGLES STRICTES :\n"
        f"- L'élément DOIT être RÉEL et documenté dans des sources vérifiables (livres, articles, archives).\n"
        f"- N'INVENTE PAS de légende. Ne combine PAS des éléments de plusieurs histoires différentes.\n"
        f"- Le nom doit correspondre EXACTEMENT au nom connu et référencé de cette légende.\n"
        f"- NE PAS mélanger des créatures, lieux ou événements provenant de légendes distinctes.\n"
        f"{no_result_note}"
        f"Réponds UNIQUEMENT avec le nom complet de la légende.\n"
        f"Aucun autre texte, aucune explication."
    )

    result = generate_suggestion(api_key, model, prompt, max_tokens=80, temperature=0.5)
    if result.get("success") and result.get("reply", "").strip().upper() == "AUCUN_RESULTAT":
        location_label = filter_city or filter_region or filter_country or "ce lieu"
        result["reply"] = ""
        result["success"] = False
        result["error"] = f"Aucune légende ou événement inexpliqué documenté trouvé pour {location_label}."
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/legend/<legend_slug>")
@editor_required
def ai_lab_refine_legend_load(legend_slug: str) -> Response:
    """Load a legend's current data as JSON for the Raffinement tab."""
    from .db import get_db
    from .services.legend_service import get_legend

    conn = get_db()
    legend = get_legend(conn, legend_slug)
    if legend is None:
        return jsonify({"success": False, "error": "Légende introuvable."})

    source_text = legend.get("source_text") or ""
    if not source_text:
        lines = [
            f'LEGEND_NAME = "{legend["legend_name"]}"',
            f'LEGEND_TYPE = "{legend.get("legend_type") or "legende"}"',
            f'LEGEND_CATEGORY = "{legend.get("legend_category") or "origine_inconnue"}"',
            f'LEGEND_LEVEL = {legend.get("legend_level") or 2}',
            f'DATE_REPORTED = "{legend.get("date_reported") or ""}"',
            f'YEAR_REPORTED = {legend.get("year_reported") or ""}',
            f'LATITUDE = {legend.get("latitude") or ""}',
            f'LONGITUDE = {legend.get("longitude") or ""}',
            "",
            "=== RÉSUMÉ ===",
            legend.get("summary") or "",
            "",
            "=== DESCRIPTION ===",
            legend.get("description") or "",
            "",
            "=== HISTOIRE ===",
            legend.get("history") or "",
            "",
            "=== PREUVES ===",
            legend.get("evidence") or "",
            "",
            "=== LIEUX ===",
        ]
        for loc in legend.get("locations", []):
            if loc.get("city_name") or loc.get("matched_city_name"):
                city_name = loc.get("matched_city_name") or loc.get("city_name") or ""
                lines.append(f"{city_name}, {loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
            else:
                lines.append(f"{loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
        source_text = "\n".join(lines)

    return jsonify({
        "success": True,
        "legend_name": legend["legend_name"],
        "year_reported": legend.get("year_reported"),
        "legend_type": legend.get("legend_type"),
        "legend_category": legend.get("legend_category"),
        "legend_level": legend.get("legend_level"),
        "summary": (legend.get("summary") or "")[:300],
        "location_count": len(legend.get("locations", [])),
        "source_text": source_text,
    })


@web.route("/ai-lab/refine/legend/generate", methods=["POST"])
@editor_required
def ai_lab_refine_legend_generate() -> Response:
    """Generate a refined version of a legend via AI."""
    from .services.ai_service import load_settings, generate_city
    from .db import get_db
    from .services.legend_service import get_legend

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    legend_slug = request.form.get("legend_slug", "").strip()
    prompt_text = request.form.get("prompt_text", "").strip()

    if not legend_slug:
        return jsonify({"success": False, "error": "Légende non spécifiée."})
    if not prompt_text:
        return jsonify({"success": False, "error": "Le prompt est vide."})

    conn = get_db()
    legend = get_legend(conn, legend_slug)
    if legend is None:
        return jsonify({"success": False, "error": "Légende introuvable."})

    source_text = legend.get("source_text") or ""
    if not source_text:
        lines = [
            f'LEGEND_NAME = "{legend["legend_name"]}"',
            f'LEGEND_TYPE = "{legend.get("legend_type") or "legende"}"',
            f'LEGEND_CATEGORY = "{legend.get("legend_category") or "origine_inconnue"}"',
            f'LEGEND_LEVEL = {legend.get("legend_level") or 2}',
            f'DATE_REPORTED = "{legend.get("date_reported") or ""}"',
            f'YEAR_REPORTED = {legend.get("year_reported") or ""}',
            "",
            "=== RÉSUMÉ ===",
            legend.get("summary") or "",
            "",
            "=== DESCRIPTION ===",
            legend.get("description") or "",
            "",
            "=== HISTOIRE ===",
            legend.get("history") or "",
            "",
            "=== PREUVES ===",
            legend.get("evidence") or "",
            "",
            "=== LIEUX ===",
        ]
        for loc in legend.get("locations", []):
            if loc.get("city_name") or loc.get("matched_city_name"):
                city_name = loc.get("matched_city_name") or loc.get("city_name") or ""
                lines.append(f"{city_name}, {loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
            else:
                lines.append(f"{loc.get('region', '')}, {loc.get('country', '')}, {loc.get('role', 'primary')}")
        source_text = "\n".join(lines)

    result = generate_city(api_key, model, source_text, prompt_text, max_tokens=4000, temperature=0.3, lab_step=True)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/legend/save", methods=["POST"])
@editor_required
def ai_lab_refine_legend_save() -> Response:
    """Save the (refined) legend text to the database."""
    from .db import get_db
    from .services.legend_service import parse_legend_text, import_legend

    text = request.form.get("legend_text", "").strip()
    if not text:
        return jsonify({"success": False, "error": "Texte vide."})

    try:
        data = parse_legend_text(text)
        data["source_text"] = text
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)})

    conn = get_db()
    legend_id = import_legend(conn, data)
    log_action("import", "legend", data["legend_slug"],
               f"Légende raffinée sauvegardée: {data['legend_name']}")
    return jsonify({
        "success": True,
        "legend_name": data["legend_name"],
        "legend_slug": data["legend_slug"],
        "legend_id": legend_id,
        "redirect": url_for("web.legend_detail", legend_slug=data["legend_slug"]),
    })


# ---------------------------------------------------------------------------
# Raffinement — Ville (City)
# ---------------------------------------------------------------------------

def _reconstruct_city_source_text(conn, city_slug: str) -> tuple[dict | None, str]:
    """Load city + population data and reconstruct Python-format source text."""
    row = conn.execute(
        "SELECT city_id, city_name, city_slug, region, country, city_color, foundation_year "
        "FROM dim_city WHERE city_slug = ?", (city_slug,)
    ).fetchone()
    if row is None:
        return None, ""
    city = dict(row)
    try:
        pops = conn.execute(
            "SELECT year, population, source_url, source_label FROM fact_city_population "
            "WHERE city_id = ? ORDER BY year", (city["city_id"],)
        ).fetchall()
    except Exception:
        conn.rollback()
        pops = conn.execute(
            "SELECT year, population FROM fact_city_population "
            "WHERE city_id = ? ORDER BY year", (city["city_id"],)
        ).fetchall()
    annotations = conn.execute(
        "SELECT fcp.year, fcp.population, a.annotation_label, a.annotation_color "
        "FROM fact_city_population fcp "
        "JOIN dim_annotation a ON fcp.annotation_id = a.annotation_id "
        "WHERE fcp.city_id = ? AND fcp.annotation_id IS NOT NULL ORDER BY fcp.year",
        (city["city_id"],)
    ).fetchall()

    years_list = ", ".join(str(p["year"]) for p in pops)
    pop_list = ", ".join(str(p["population"]) for p in pops)
    ann_lines = []
    for a in annotations:
        ann_lines.append(f'    ({a["year"]}, {a["population"]}, "{a["annotation_label"]}", \'{a["annotation_color"]}\')')

    lines = [
        f'CITY_NAME = "{city["city_name"]}"',
        f'CITY_COLOR = \'{city["city_color"] or "#2f6fed"}\'',
        f'fondation = {city.get("foundation_year") or "None"}',
        "",
        f"years = [{years_list}]",
        f"population = [{pop_list}]",
        "",
        "annotations = [",
    ]
    lines.extend(ann_lines)
    lines.append("]")

    # Add existing sources if any
    try:
        sources = [p for p in pops if p["source_url"] or p["source_label"]]
    except (KeyError, Exception):
        sources = []
    if sources:
        lines.append("")
        lines.append("=== SOURCES ===")
        for s in sources:
            lines.append(f'year={s["year"]} | population={dict([(pp["year"], pp["population"]) for pp in pops]).get(s["year"], "")} | source={s["source_label"] or ""} | url={s["source_url"] or ""}')

    return city, "\n".join(lines)


@web.route("/ai-lab/refine/city/<city_slug>")
@editor_required
def ai_lab_refine_city_load(city_slug: str) -> Response:
    """Load a city's current data as JSON for the Raffinement tab."""
    from .db import get_db
    conn = get_db()
    city, source_text = _reconstruct_city_source_text(conn, city_slug)
    if city is None:
        return jsonify({"success": False, "error": "Ville introuvable."})

    latest = conn.execute(
        "SELECT year, population FROM fact_city_population WHERE city_id = ? ORDER BY year DESC LIMIT 1",
        (city["city_id"],)
    ).fetchone()
    earliest = conn.execute(
        "SELECT MIN(year) AS y FROM fact_city_population WHERE city_id = ?", (city["city_id"],)
    ).fetchone()
    has_2026 = conn.execute(
        "SELECT 1 FROM fact_city_population WHERE city_id = ? AND year = 2026 LIMIT 1", (city["city_id"],)
    ).fetchone() is not None
    pop_count = conn.execute(
        "SELECT COUNT(*) FROM fact_city_population WHERE city_id = ?", (city["city_id"],)
    ).fetchone()[0]
    try:
        is_validated = bool(conn.execute(
            "SELECT population_validated FROM dim_city WHERE city_id = ?", (city["city_id"],)
        ).fetchone()[0])
    except Exception:
        conn.rollback()
        is_validated = False

    earliest_year = earliest["y"] if earliest and earliest["y"] is not None else None
    dates_done = bool(earliest_year is not None and earliest_year <= 1800 and has_2026)

    return jsonify({
        "success": True,
        "city_name": city["city_name"],
        "city_slug": city["city_slug"],
        "country": city["country"],
        "region": city["region"],
        "latest_population": latest["population"] if latest else None,
        "latest_year": latest["year"] if latest else None,
        "earliest_year": earliest_year,
        "has_2026": has_2026,
        "dates_done": dates_done,
        "is_validated": is_validated,
        "pop_count": pop_count,
        "source_text": source_text,
    })


@web.route("/ai-lab/refine/city/generate", methods=["POST"])
@editor_required
def ai_lab_refine_city_generate() -> Response:
    """Generate a refined version of a city's population data via AI."""
    from .services.ai_service import load_settings, generate_city
    from .db import get_db

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    city_slug = request.form.get("city_slug", "").strip()
    prompt_text = request.form.get("prompt_text", "").strip()

    if not city_slug:
        return jsonify({"success": False, "error": "Ville non spécifiée."})
    if not prompt_text:
        return jsonify({"success": False, "error": "Le prompt est vide."})

    conn = get_db()
    city, source_text = _reconstruct_city_source_text(conn, city_slug)
    if city is None:
        return jsonify({"success": False, "error": "Ville introuvable."})

    result = generate_city(api_key, model, source_text, prompt_text, max_tokens=4000, temperature=0.3, lab_step=True)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/city/synthesize", methods=["POST"])
@editor_required
def ai_lab_refine_city_synthesize() -> Response:
    """Ask AI to reconcile the original and refined city versions."""
    from .services.ai_service import load_settings, generate_city, load_prompt
    from .db import get_db

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    city_slug = request.form.get("city_slug", "").strip()
    new_text = request.form.get("new_text", "").strip()

    if not city_slug or not new_text:
        return jsonify({"success": False, "error": "Données manquantes pour la synthèse."})

    conn = get_db()
    city, source_text = _reconstruct_city_source_text(conn, city_slug)
    if city is None:
        return jsonify({"success": False, "error": "Ville introuvable."})

    prompt_text = load_prompt("city_refine.txt").replace("{NEW_TEXT}", new_text)
    result = generate_city(api_key, model, source_text, prompt_text, max_tokens=4000, temperature=0.2, lab_step=True)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/city/save", methods=["POST"])
@editor_required
def ai_lab_refine_city_save() -> Response:
    """Save the refined city population data + sources to the database."""
    from .db import get_db
    from .services.city_import import (
        parse_stats_text, _build_time_cache, upsert_time_dimension, _upsert_annotation,
    )

    text = request.form.get("city_text", "").strip()
    is_validate = request.form.get("is_validate", "") == "1"
    city_slug = request.form.get("city_slug", "").strip()
    if not text:
        return jsonify({"success": False, "error": "Texte vide."})
    if not city_slug:
        return jsonify({"success": False, "error": "Ville non spécifiée."})

    conn = get_db()
    city_row = conn.execute(
        "SELECT city_id, city_name FROM dim_city WHERE city_slug = ?", (city_slug,)
    ).fetchone()
    if city_row is None:
        return jsonify({"success": False, "error": "Ville introuvable."})
    city_id = city_row["city_id"]

    clean_text = text.replace("```python", "").replace("```", "").strip()
    sources_match = re.search(r'={2,}\s*SOURCES\s*={2,}', clean_text)
    stats_block = clean_text[:sources_match.start()] if sources_match else clean_text

    sources_by_year: dict[int, dict] = {}
    if sources_match:
        for line in clean_text[sources_match.end():].strip().splitlines():
            line = line.strip()
            if not line or "|" not in line:
                continue
            parts = {}
            for segment in line.split("|"):
                segment = segment.strip()
                if "=" in segment:
                    key, val = segment.split("=", 1)
                    parts[key.strip().lower()] = val.strip()
            try:
                yr = int(parts.get("year", ""))
                sources_by_year[yr] = {
                    "source_label": parts.get("source", ""),
                    "source_url": parts.get("url", ""),
                }
            except (ValueError, TypeError):
                continue

    try:
        stats = parse_stats_text(stats_block)
    except ValueError as exc:
        return jsonify({"success": False, "error": f"Bloc population invalide : {exc}"})

    # Persist foundation_year if the AI kept/added one
    if stats.get("foundation_year"):
        try:
            conn.execute(
                "UPDATE dim_city SET foundation_year = ? WHERE city_id = ?",
                (stats["foundation_year"], city_id),
            )
        except Exception:
            conn.rollback()

    time_cache = _build_time_cache(conn)
    annotation_by_year: dict[int, int] = {}
    for ann in stats["annotations"]:
        if len(ann) < 4:
            continue
        yr, _p, lbl, col = ann[:4]
        if not (isinstance(yr, int) and isinstance(lbl, str) and isinstance(col, str)):
            continue
        annotation_by_year[yr] = _upsert_annotation(conn, lbl, col)

    try:
        conn.execute("DELETE FROM fact_city_population WHERE city_id = ?", (city_id,))
        for year, population in zip(stats["years"], stats["population"]):
            time_id = upsert_time_dimension(conn, time_cache, year)
            src = sources_by_year.get(year, {})
            conn.execute(
                """INSERT INTO fact_city_population
                   (city_id, time_id, year, population, is_key_year, annotation_id,
                    source_file, source_url, source_label, validated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (city_id, time_id, year, population,
                 bool(year in annotation_by_year), annotation_by_year.get(year),
                 "ai-refine",
                 src.get("source_url") or None,
                 src.get("source_label") or None,
                 datetime.utcnow() if src else None),
            )
    except Exception as exc:
        conn.rollback()
        return jsonify({"success": False, "error": f"Erreur DB : {exc}"})

    if is_validate:
        uid = g.user["user_id"] if hasattr(g, "user") and g.user else None
        conn.execute(
            "UPDATE dim_city SET population_validated = TRUE, population_validated_at = CURRENT_TIMESTAMP, "
            "updated_by_user_id = COALESCE(?, updated_by_user_id), updated_at = CURRENT_TIMESTAMP "
            "WHERE city_id = ?", (uid, city_id)
        )

    conn.commit()

    # Regenerate villestats_RAW.py
    try:
        from scripts.export_villestats_raw import export_all
        raw_path = Path(__file__).resolve().parent.parent / "villestats_RAW.py"
        raw_path.write_text(export_all(), encoding="utf-8")
    except Exception:
        pass

    log_action("import", "city", city_slug,
               f"Ville raffinée sauvegardée: {city_row['city_name']} "
               f"({len(stats['years'])} années, {len(sources_by_year)} sources)",
               details={
                   "is_validated": bool(is_validate),
                   "years_count": len(stats["years"]),
                   "sources_count": len(sources_by_year),
                   "earliest_year": min(stats["years"]) if stats["years"] else None,
                   "latest_year": max(stats["years"]) if stats["years"] else None,
               })
    earliest_year = min(stats["years"]) if stats["years"] else None
    dates_done = bool(earliest_year is not None and earliest_year <= 1800 and 2026 in stats["years"])
    return jsonify({
        "success": True,
        "city_name": city_row["city_name"],
        "city_slug": city_slug,
        "years_count": len(stats["years"]),
        "sources_count": len(sources_by_year),
        "dates_done": dates_done,
        "is_validated": is_validate,
    })


# ---------------------------------------------------------------------------
# Raffinement — Région
# ---------------------------------------------------------------------------

def _reconstruct_region_source_text(conn, region_slug: str) -> tuple[dict | None, str]:
    """Load region + population data and reconstruct Python-format source text."""
    row = conn.execute(
        "SELECT region_id, region_name, region_slug, country_name, region_color "
        "FROM dim_region WHERE region_slug = ?", (region_slug,)
    ).fetchone()
    if row is None:
        return None, ""
    region = dict(row)
    try:
        pops = conn.execute(
            "SELECT year, population, source_url, source_label FROM fact_region_population "
            "WHERE region_id = ? ORDER BY year", (region["region_id"],)
        ).fetchall()
    except Exception:
        conn.rollback()
        pops = conn.execute(
            "SELECT year, population FROM fact_region_population "
            "WHERE region_id = ? ORDER BY year", (region["region_id"],)
        ).fetchall()
    annotations = conn.execute(
        "SELECT frp.year, frp.population, a.annotation_label, a.annotation_color "
        "FROM fact_region_population frp "
        "JOIN dim_annotation a ON frp.annotation_id = a.annotation_id "
        "WHERE frp.region_id = ? AND frp.annotation_id IS NOT NULL ORDER BY frp.year",
        (region["region_id"],)
    ).fetchall()

    years_list = ", ".join(str(p["year"]) for p in pops)
    pop_list = ", ".join(str(p["population"]) for p in pops)
    ann_lines = []
    for a in annotations:
        ann_lines.append(f'    ({a["year"]}, {a["population"]}, "{a["annotation_label"]}", \'{a["annotation_color"]}\')')

    lines = [
        f'REGION_NAME = "{region["region_name"]}"',
        f'REGION_COUNTRY = "{region["country_name"]}"',
        f'REGION_COLOR = \'{region["region_color"] or "#2f6fed"}\'',
        "",
        f"years = [{years_list}]",
        f"population = [{pop_list}]",
        "",
        "annotations = [",
    ]
    lines.extend(ann_lines)
    lines.append("]")

    try:
        sources = [p for p in pops if p["source_url"] or p["source_label"]]
    except (KeyError, Exception):
        sources = []
    if sources:
        lines.append("")
        lines.append("=== SOURCES ===")
        for s in sources:
            lines.append(f'year={s["year"]} | population={dict([(pp["year"], pp["population"]) for pp in pops]).get(s["year"], "")} | source={s["source_label"] or ""} | url={s["source_url"] or ""}')

    return region, "\n".join(lines)


@web.route("/ai-lab/refine/region/<region_slug>")
@editor_required
def ai_lab_refine_region_load(region_slug: str) -> Response:
    """Load a region's current data as JSON for the Raffinement tab."""
    from .db import get_db
    conn = get_db()
    region, source_text = _reconstruct_region_source_text(conn, region_slug)
    if region is None:
        return jsonify({"success": False, "error": "Région introuvable."})

    latest = conn.execute(
        "SELECT year, population FROM fact_region_population WHERE region_id = ? ORDER BY year DESC LIMIT 1",
        (region["region_id"],)
    ).fetchone()
    earliest = conn.execute(
        "SELECT MIN(year) AS y FROM fact_region_population WHERE region_id = ?", (region["region_id"],)
    ).fetchone()
    has_2026 = conn.execute(
        "SELECT 1 FROM fact_region_population WHERE region_id = ? AND year = 2026 LIMIT 1", (region["region_id"],)
    ).fetchone() is not None
    pop_count = conn.execute(
        "SELECT COUNT(*) FROM fact_region_population WHERE region_id = ?", (region["region_id"],)
    ).fetchone()[0]
    try:
        is_validated = bool(conn.execute(
            "SELECT population_validated FROM dim_region WHERE region_id = ?", (region["region_id"],)
        ).fetchone()[0])
    except Exception:
        conn.rollback()
        is_validated = False

    earliest_year = earliest["y"] if earliest and earliest["y"] is not None else None
    dates_done = bool(earliest_year is not None and earliest_year <= 1800 and has_2026)

    return jsonify({
        "success": True,
        "region_name": region["region_name"],
        "region_slug": region["region_slug"],
        "country_name": region["country_name"],
        "latest_population": latest["population"] if latest else None,
        "latest_year": latest["year"] if latest else None,
        "earliest_year": earliest_year,
        "has_2026": has_2026,
        "dates_done": dates_done,
        "is_validated": is_validated,
        "pop_count": pop_count,
        "source_text": source_text,
    })


@web.route("/ai-lab/refine/region/generate", methods=["POST"])
@editor_required
def ai_lab_refine_region_generate() -> Response:
    """Generate a refined version of a region's population data via AI."""
    from .services.ai_service import load_settings, generate_city
    from .db import get_db

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    region_slug = request.form.get("region_slug", "").strip()
    prompt_text = request.form.get("prompt_text", "").strip()

    if not region_slug:
        return jsonify({"success": False, "error": "Région non spécifiée."})
    if not prompt_text:
        return jsonify({"success": False, "error": "Le prompt est vide."})

    conn = get_db()
    region, source_text = _reconstruct_region_source_text(conn, region_slug)
    if region is None:
        return jsonify({"success": False, "error": "Région introuvable."})

    result = generate_city(api_key, model, source_text, prompt_text, max_tokens=4000, temperature=0.3, lab_step=True)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/region/synthesize", methods=["POST"])
@editor_required
def ai_lab_refine_region_synthesize() -> Response:
    """Ask AI to reconcile the original and refined region versions."""
    from .services.ai_service import load_settings, generate_city, load_prompt
    from .db import get_db

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    region_slug = request.form.get("region_slug", "").strip()
    new_text = request.form.get("new_text", "").strip()

    if not region_slug or not new_text:
        return jsonify({"success": False, "error": "Données manquantes pour la synthèse."})

    conn = get_db()
    region, source_text = _reconstruct_region_source_text(conn, region_slug)
    if region is None:
        return jsonify({"success": False, "error": "Région introuvable."})

    prompt_text = load_prompt("region_refine.txt").replace("{NEW_TEXT}", new_text)
    result = generate_city(api_key, model, source_text, prompt_text, max_tokens=4000, temperature=0.2, lab_step=True)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/region/save", methods=["POST"])
@editor_required
def ai_lab_refine_region_save() -> Response:
    """Save the refined region population data + sources to the database."""
    from .db import get_db
    from .services.city_import import (
        parse_region_stats_text, _build_time_cache, upsert_time_dimension, _upsert_annotation,
    )

    text = request.form.get("region_text", "").strip()
    is_validate = request.form.get("is_validate", "") == "1"
    region_slug = request.form.get("region_slug", "").strip()
    if not text:
        return jsonify({"success": False, "error": "Texte vide."})
    if not region_slug:
        return jsonify({"success": False, "error": "Région non spécifiée."})

    conn = get_db()
    region_row = conn.execute(
        "SELECT region_id, region_name FROM dim_region WHERE region_slug = ?", (region_slug,)
    ).fetchone()
    if region_row is None:
        return jsonify({"success": False, "error": "Région introuvable."})
    region_id = region_row["region_id"]

    clean_text = text.replace("```python", "").replace("```", "").strip()
    sources_match = re.search(r'={2,}\s*SOURCES\s*={2,}', clean_text)
    stats_block = clean_text[:sources_match.start()] if sources_match else clean_text

    sources_by_year: dict[int, dict] = {}
    if sources_match:
        for line in clean_text[sources_match.end():].strip().splitlines():
            line = line.strip()
            if not line or "|" not in line:
                continue
            parts = {}
            for segment in line.split("|"):
                segment = segment.strip()
                if "=" in segment:
                    key, val = segment.split("=", 1)
                    parts[key.strip().lower()] = val.strip()
            try:
                yr = int(parts.get("year", ""))
                sources_by_year[yr] = {
                    "source_label": parts.get("source", ""),
                    "source_url": parts.get("url", ""),
                }
            except (ValueError, TypeError):
                continue

    try:
        stats = parse_region_stats_text(stats_block)
    except ValueError as exc:
        return jsonify({"success": False, "error": f"Bloc population invalide : {exc}"})

    time_cache = _build_time_cache(conn)
    annotation_by_year: dict[int, int] = {}
    for ann in stats["annotations"]:
        if len(ann) < 4:
            continue
        yr, _p, lbl, col = ann[:4]
        if not (isinstance(yr, int) and isinstance(lbl, str) and isinstance(col, str)):
            continue
        annotation_by_year[yr] = _upsert_annotation(conn, lbl, col)

    try:
        conn.execute("DELETE FROM fact_region_population WHERE region_id = ?", (region_id,))
        for year, population in zip(stats["years"], stats["population"]):
            time_id = upsert_time_dimension(conn, time_cache, year)
            src = sources_by_year.get(year, {})
            conn.execute(
                """INSERT INTO fact_region_population
                   (region_id, time_id, year, population, is_key_year, annotation_id,
                    source_file, source_url, source_label, validated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (region_id, time_id, year, population,
                 bool(year in annotation_by_year), annotation_by_year.get(year),
                 "ai-refine",
                 src.get("source_url") or None,
                 src.get("source_label") or None,
                 datetime.utcnow() if src else None),
            )
    except Exception as exc:
        conn.rollback()
        return jsonify({"success": False, "error": f"Erreur DB : {exc}"})

    if is_validate:
        uid = g.user["user_id"] if hasattr(g, "user") and g.user else None
        conn.execute(
            "UPDATE dim_region SET population_validated = TRUE, population_validated_at = CURRENT_TIMESTAMP, "
            "updated_by_user_id = COALESCE(?, updated_by_user_id), updated_at = CURRENT_TIMESTAMP "
            "WHERE region_id = ?", (uid, region_id)
        )

    conn.commit()

    # Regenerate regionstats_RAW.py
    try:
        from scripts.export_regionstats_raw import export_all
        raw_path = Path(__file__).resolve().parent.parent / "regionstats_RAW.py"
        raw_path.write_text(export_all(), encoding="utf-8")
    except Exception:
        pass

    log_action("import", "region", region_slug,
               f"Région raffinée sauvegardée: {region_row['region_name']} "
               f"({len(stats['years'])} années, {len(sources_by_year)} sources)",
               details={
                   "is_validated": bool(is_validate),
                   "years_count": len(stats["years"]),
                   "sources_count": len(sources_by_year),
                   "earliest_year": min(stats["years"]) if stats["years"] else None,
                   "latest_year": max(stats["years"]) if stats["years"] else None,
               })
    earliest_year = min(stats["years"]) if stats["years"] else None
    dates_done = bool(earliest_year is not None and earliest_year <= 1800 and 2026 in stats["years"])
    return jsonify({
        "success": True,
        "region_name": region_row["region_name"],
        "region_slug": region_slug,
        "years_count": len(stats["years"]),
        "sources_count": len(sources_by_year),
        "dates_done": dates_done,
        "is_validated": is_validate,
    })


# ---------------------------------------------------------------------------
# Raffinement — Pays (Country)
# ---------------------------------------------------------------------------

def _reconstruct_country_source_text(conn, country_slug: str) -> tuple[dict | None, str]:
    """Load country + population data and reconstruct Python-format source text."""
    row = conn.execute(
        "SELECT country_id, country_name, country_slug, country_color "
        "FROM dim_country WHERE country_slug = ?", (country_slug,)
    ).fetchone()
    if row is None:
        return None, ""
    country = dict(row)
    try:
        pops = conn.execute(
            "SELECT year, population, source_url, source_label FROM fact_country_population "
            "WHERE country_id = ? ORDER BY year", (country["country_id"],)
        ).fetchall()
    except Exception:
        conn.rollback()
        pops = conn.execute(
            "SELECT year, population FROM fact_country_population "
            "WHERE country_id = ? ORDER BY year", (country["country_id"],)
        ).fetchall()
    annotations = conn.execute(
        "SELECT fcp.year, fcp.population, a.annotation_label, a.annotation_color "
        "FROM fact_country_population fcp "
        "JOIN dim_annotation a ON fcp.annotation_id = a.annotation_id "
        "WHERE fcp.country_id = ? AND fcp.annotation_id IS NOT NULL ORDER BY fcp.year",
        (country["country_id"],)
    ).fetchall()

    years_list = ", ".join(str(p["year"]) for p in pops)
    pop_list = ", ".join(str(p["population"]) for p in pops)
    ann_lines = []
    for a in annotations:
        ann_lines.append(f'    ({a["year"]}, {a["population"]}, "{a["annotation_label"]}", \'{a["annotation_color"]}\')')

    lines = [
        f'COUNTRY_NAME = "{country["country_name"]}"',
        f'COUNTRY_COLOR = \'{country["country_color"] or "#2f6fed"}\'',
        "",
        f"years = [{years_list}]",
        f"population = [{pop_list}]",
        "",
        "annotations = [",
    ]
    lines.extend(ann_lines)
    lines.append("]")

    try:
        sources = [p for p in pops if p["source_url"] or p["source_label"]]
    except (KeyError, Exception):
        sources = []
    if sources:
        lines.append("")
        lines.append("=== SOURCES ===")
        for s in sources:
            lines.append(f'year={s["year"]} | population={dict([(pp["year"], pp["population"]) for pp in pops]).get(s["year"], "")} | source={s["source_label"] or ""} | url={s["source_url"] or ""}')

    return country, "\n".join(lines)


@web.route("/ai-lab/refine/country/<country_slug>")
@editor_required
def ai_lab_refine_country_load(country_slug: str) -> Response:
    """Load a country's current data as JSON for the Raffinement tab."""
    from .db import get_db
    conn = get_db()
    country, source_text = _reconstruct_country_source_text(conn, country_slug)
    if country is None:
        return jsonify({"success": False, "error": "Pays introuvable."})

    latest = conn.execute(
        "SELECT year, population FROM fact_country_population WHERE country_id = ? ORDER BY year DESC LIMIT 1",
        (country["country_id"],)
    ).fetchone()
    earliest = conn.execute(
        "SELECT MIN(year) AS y FROM fact_country_population WHERE country_id = ?", (country["country_id"],)
    ).fetchone()
    has_2026 = conn.execute(
        "SELECT 1 FROM fact_country_population WHERE country_id = ? AND year = 2026 LIMIT 1", (country["country_id"],)
    ).fetchone() is not None
    pop_count = conn.execute(
        "SELECT COUNT(*) FROM fact_country_population WHERE country_id = ?", (country["country_id"],)
    ).fetchone()[0]
    try:
        is_validated = bool(conn.execute(
            "SELECT population_validated FROM dim_country WHERE country_id = ?", (country["country_id"],)
        ).fetchone()[0])
    except Exception:
        conn.rollback()
        is_validated = False

    earliest_year = earliest["y"] if earliest and earliest["y"] is not None else None
    dates_done = bool(earliest_year is not None and earliest_year <= 1800 and has_2026)

    return jsonify({
        "success": True,
        "country_name": country["country_name"],
        "country_slug": country["country_slug"],
        "latest_population": latest["population"] if latest else None,
        "latest_year": latest["year"] if latest else None,
        "earliest_year": earliest_year,
        "has_2026": has_2026,
        "dates_done": dates_done,
        "is_validated": is_validated,
        "pop_count": pop_count,
        "source_text": source_text,
    })


@web.route("/ai-lab/refine/country/generate", methods=["POST"])
@editor_required
def ai_lab_refine_country_generate() -> Response:
    """Generate a refined version of a country's population data via AI."""
    from .services.ai_service import load_settings, generate_city
    from .db import get_db

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    country_slug = request.form.get("country_slug", "").strip()
    prompt_text = request.form.get("prompt_text", "").strip()

    if not country_slug:
        return jsonify({"success": False, "error": "Pays non spécifié."})
    if not prompt_text:
        return jsonify({"success": False, "error": "Le prompt est vide."})

    conn = get_db()
    country, source_text = _reconstruct_country_source_text(conn, country_slug)
    if country is None:
        return jsonify({"success": False, "error": "Pays introuvable."})

    result = generate_city(api_key, model, source_text, prompt_text, max_tokens=4000, temperature=0.3, lab_step=True)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/country/synthesize", methods=["POST"])
@editor_required
def ai_lab_refine_country_synthesize() -> Response:
    """Ask AI to reconcile the original and refined country versions."""
    from .services.ai_service import load_settings, generate_city, load_prompt
    from .db import get_db

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    country_slug = request.form.get("country_slug", "").strip()
    new_text = request.form.get("new_text", "").strip()

    if not country_slug or not new_text:
        return jsonify({"success": False, "error": "Données manquantes pour la synthèse."})

    conn = get_db()
    country, source_text = _reconstruct_country_source_text(conn, country_slug)
    if country is None:
        return jsonify({"success": False, "error": "Pays introuvable."})

    prompt_text = load_prompt("country_refine.txt").replace("{NEW_TEXT}", new_text)
    result = generate_city(api_key, model, source_text, prompt_text, max_tokens=4000, temperature=0.2, lab_step=True)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/country/save", methods=["POST"])
@editor_required
def ai_lab_refine_country_save() -> Response:
    """Save the refined country population data + sources to the database."""
    from .db import get_db
    from .services.city_import import (
        parse_country_stats_text, _build_time_cache, upsert_time_dimension, _upsert_annotation,
    )

    text = request.form.get("country_text", "").strip()
    is_validate = request.form.get("is_validate", "") == "1"
    country_slug = request.form.get("country_slug", "").strip()
    if not text:
        return jsonify({"success": False, "error": "Texte vide."})
    if not country_slug:
        return jsonify({"success": False, "error": "Pays non spécifié."})

    conn = get_db()
    country_row = conn.execute(
        "SELECT country_id, country_name FROM dim_country WHERE country_slug = ?", (country_slug,)
    ).fetchone()
    if country_row is None:
        return jsonify({"success": False, "error": "Pays introuvable."})
    country_id = country_row["country_id"]

    clean_text = text.replace("```python", "").replace("```", "").strip()
    sources_match = re.search(r'={2,}\s*SOURCES\s*={2,}', clean_text)
    stats_block = clean_text[:sources_match.start()] if sources_match else clean_text

    # Parse SOURCES section
    sources_by_year: dict[int, dict] = {}
    if sources_match:
        for line in clean_text[sources_match.end():].strip().splitlines():
            line = line.strip()
            if not line or "|" not in line:
                continue
            parts = {}
            for segment in line.split("|"):
                segment = segment.strip()
                if "=" in segment:
                    key, val = segment.split("=", 1)
                    parts[key.strip().lower()] = val.strip()
            try:
                yr = int(parts.get("year", ""))
                sources_by_year[yr] = {
                    "source_label": parts.get("source", ""),
                    "source_url": parts.get("url", ""),
                }
            except (ValueError, TypeError):
                continue

    try:
        stats = parse_country_stats_text(stats_block)
    except ValueError as exc:
        return jsonify({"success": False, "error": f"Bloc population invalide : {exc}"})

    time_cache = _build_time_cache(conn)
    annotation_by_year: dict[int, int] = {}
    for ann in stats["annotations"]:
        if len(ann) < 4:
            continue
        yr, _p, lbl, col = ann[:4]
        if not (isinstance(yr, int) and isinstance(lbl, str) and isinstance(col, str)):
            continue
        annotation_by_year[yr] = _upsert_annotation(conn, lbl, col)

    try:
        conn.execute("DELETE FROM fact_country_population WHERE country_id = ?", (country_id,))
        for year, population in zip(stats["years"], stats["population"]):
            time_id = upsert_time_dimension(conn, time_cache, year)
            src = sources_by_year.get(year, {})
            conn.execute(
                """INSERT INTO fact_country_population
                   (country_id, time_id, year, population, is_key_year, annotation_id,
                    source_file, source_url, source_label, validated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (country_id, time_id, year, population,
                 bool(year in annotation_by_year), annotation_by_year.get(year),
                 "ai-refine",
                 src.get("source_url") or None,
                 src.get("source_label") or None,
                 datetime.utcnow() if src else None),
            )
    except Exception as exc:
        conn.rollback()
        return jsonify({"success": False, "error": f"Erreur DB : {exc}"})

    if is_validate:
        uid = g.user["user_id"] if hasattr(g, "user") and g.user else None
        conn.execute(
            "UPDATE dim_country SET population_validated = TRUE, population_validated_at = CURRENT_TIMESTAMP, "
            "updated_by_user_id = COALESCE(?, updated_by_user_id), updated_at = CURRENT_TIMESTAMP "
            "WHERE country_id = ?", (uid, country_id)
        )

    conn.commit()

    # Regenerate paysstats_RAW.py
    try:
        from scripts.export_paysstats_raw import export_all
        raw_path = Path(__file__).resolve().parent.parent / "paysstats_RAW.py"
        raw_path.write_text(export_all(), encoding="utf-8")
    except Exception:
        pass

    log_action("import", "country", country_slug,
               f"Pays raffiné sauvegardé: {country_row['country_name']} "
               f"({len(stats['years'])} années, {len(sources_by_year)} sources)",
               details={
                   "is_validated": bool(is_validate),
                   "years_count": len(stats["years"]),
                   "sources_count": len(sources_by_year),
                   "earliest_year": min(stats["years"]) if stats["years"] else None,
                   "latest_year": max(stats["years"]) if stats["years"] else None,
               })
    earliest_year = min(stats["years"]) if stats["years"] else None
    dates_done = bool(earliest_year is not None and earliest_year <= 1800 and 2026 in stats["years"])
    return jsonify({
        "success": True,
        "country_name": country_row["country_name"],
        "country_slug": country_slug,
        "years_count": len(stats["years"]),
        "sources_count": len(sources_by_year),
        "dates_done": dates_done,
        "is_validated": is_validate,
    })


# ---------------------------------------------------------------------------
# Monuments (Buildings & Landmarks)
# ---------------------------------------------------------------------------

@web.route("/monuments")
def monuments_list() -> str:
    from .db import get_db
    from .services.monument_service import get_monuments_list, get_monument_primary_photo, MONUMENT_CATEGORIES, CATEGORY_LABELS, CATEGORY_EMOJIS

    conn = get_db()
    filters = {
        "category": request.args.get("category", ""),
        "level": request.args.get("level", ""),
        "search": request.args.get("search", ""),
    }
    view_mode = request.args.get("view", "small").strip().lower()
    if view_mode not in {"large", "medium", "small", "compact"}:
        view_mode = "small"
    monuments = get_monuments_list(conn, filters)
    for m in monuments:
        m["primary_photo"] = get_monument_primary_photo(conn, m["monument_slug"])
    return render_template(
        "web/monuments.html",
        page_title="Monuments et bâtiments",
        monuments=monuments,
        filters=filters,
        view_mode=view_mode,
        categories=MONUMENT_CATEGORIES,
        category_labels=CATEGORY_LABELS,
        category_emojis=CATEGORY_EMOJIS,
    )


@web.route("/monuments/<monument_slug>")
def monument_detail(monument_slug: str) -> str:
    from .db import get_db
    from .services.monument_service import get_monument, CATEGORY_LABELS, CATEGORY_EMOJIS
    from .services.city_photos import count_missing_photos
    from .services.relation_service import get_monument_persons, PERSON_MONUMENT_RELATIONS

    conn = get_db()
    monument = get_monument(conn, monument_slug)
    if monument is None:
        flash("Monument introuvable.", "error")
        return redirect(url_for("web.monuments_list"))
    related_persons = get_monument_persons(conn, monument["monument_id"])
    all_persons = [
        dict(r) for r in conn.execute(
            "SELECT person_id, person_name, birth_year, death_year FROM dim_person ORDER BY person_name ASC"
        ).fetchall()
    ]
    return render_template(
        "web/monument_detail.html",
        page_title=monument["monument_name"],
        monument=monument,
        category_labels=CATEGORY_LABELS,
        category_emojis=CATEGORY_EMOJIS,
        missing_photos_count=count_missing_photos(conn, "monument", monument_slug),
        related_persons=related_persons,
        all_persons=all_persons,
        person_monument_relations=PERSON_MONUMENT_RELATIONS,
    )


@web.route("/monuments/import", methods=["POST"])
@editor_required
def monument_import() -> Response:
    from .db import get_db
    from .services.monument_service import parse_monument_text, import_monument

    text = request.form.get("monument_text", "").strip()
    if not text:
        return jsonify({"success": False, "error": "Texte vide."})
    try:
        data = parse_monument_text(text)
        data["source_text"] = text
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)})

    conn = get_db()
    try:
        monument_id = import_monument(conn, data)
    except Exception as exc:
        return jsonify({"success": False, "error": f"Erreur BD : {exc}"})
    log_action("import", "monument", data["monument_slug"], f"Monument importé: {data['monument_name']} ({data.get('construction_year', '')})")

    # Auto-geocode if no coordinates provided by the AI
    primary_loc = next((loc for loc in data["locations"] if loc["role"] == "primary"), {})
    if data.get("latitude") is None or data.get("longitude") is None:
        from .services.city_coordinates import geocode_monument
        coords = geocode_monument(
            data["monument_name"],
            city_name=primary_loc["city_name"] if primary_loc else None,
            region=primary_loc.get("region") if primary_loc else None,
            country=primary_loc.get("country") if primary_loc else None,
        )
        if coords:
            data["latitude"], data["longitude"] = coords["lat"], coords["lng"]
            conn.execute(
                "UPDATE dim_monument SET latitude = ?, longitude = ? WHERE monument_id = ?",
                (coords["lat"], coords["lng"], monument_id),
            )
            conn.commit()

    photo_status = _auto_import_monument_photo(conn, monument_id, data, primary_loc.get("city_name") or "")

    # Auto-link with existing persons (architect/engineer/sculptor/etc.) and cities/regions/countries
    try:
        from .services.relation_service import auto_link_monument_locations, auto_link_person_monuments
        auto_link_person_monuments(conn, monument_id=monument_id)
        auto_link_monument_locations(conn, monument_id=monument_id)
    except Exception:
        pass

    return jsonify({
        "success": True,
        "monument_name": data["monument_name"],
        "monument_slug": data["monument_slug"],
        "monument_id": monument_id,
        "photo_status": photo_status,
        "redirect": url_for("web.monument_detail", monument_slug=data["monument_slug"]),
    })


def _auto_import_monument_photo(conn, monument_id: int, data: dict, city: str) -> str:
    from requests import RequestException
    from .db import DatabaseError
    from .services.monument_service import save_monument_photo
    from .services.photo_search import download_validated_image, monument_image

    def has_photo():
        return conn.execute("SELECT 1 FROM dim_monument_photo WHERE monument_id=? LIMIT 1",
                            (monument_id,)).fetchone() is not None

    try:
        if has_photo():
            return "existing"
        image = monument_image(data["monument_name"], city, data["latitude"], data["longitude"])
        if not image:
            return "unmatched"
        downloaded = download_validated_image(image)
        if not downloaded:
            return "failed"
        content, ext = downloaded
        conn.execute("SELECT monument_id FROM dim_monument WHERE monument_id=? FOR UPDATE", (monument_id,))
        if has_photo():
            return "existing"
        saved = save_monument_photo(
            conn, monument_id, data["monument_slug"], content, f"auto-photo{ext}",
            source_url=image["source_page"], attribution=image["title"],
            caption=data["monument_name"], set_primary=True, image_url=image["url"],
        )
        return "imported" if saved["success"] else "failed"
    except (DatabaseError, RequestException, OSError, ValueError, KeyError, TypeError):
        conn.rollback()
        current_app.logger.exception("Photo import failed for monument %s", monument_id)
        return "failed"


@web.route("/monuments/geocode-missing", methods=["POST"])
@editor_required
def monuments_geocode_missing() -> Response:
    """Geocode all monuments that have no latitude/longitude."""
    import time
    from .db import get_db
    from .services.city_coordinates import geocode_monument

    conn = get_db()
    rows = conn.execute(
        """SELECT m.monument_id, m.monument_name,
                  ml.region, ml.country,
                  dc.city_name
           FROM dim_monument m
           LEFT JOIN dim_monument_location ml ON ml.monument_id = m.monument_id AND ml.role = 'primary'
           LEFT JOIN dim_city dc ON dc.city_id = ml.city_id
           WHERE m.latitude IS NULL OR m.longitude IS NULL"""
    ).fetchall()

    results = []
    for row in rows:
        coords = geocode_monument(
            row["monument_name"],
            city_name=row["city_name"],
            region=row["region"],
            country=row["country"],
        )
        if coords:
            conn.execute(
                "UPDATE dim_monument SET latitude = ?, longitude = ? WHERE monument_id = ?",
                (coords["lat"], coords["lng"], row["monument_id"]),
            )
            conn.commit()
            results.append({"monument": row["monument_name"], "lat": coords["lat"], "lng": coords["lng"], "ok": True})
        else:
            results.append({"monument": row["monument_name"], "ok": False})
        time.sleep(1)  # respect Nominatim rate limit

    geocoded = sum(1 for r in results if r["ok"])
    if geocoded:
        log_action("geocode", "monument", None, f"Géocodage: {geocoded}/{len(rows)} monuments géocodés")
    return jsonify({"total": len(rows), "geocoded": geocoded, "results": results})


@web.route("/monuments/<monument_slug>/coordinates", methods=["POST"])
@editor_required
def monument_save_coordinates(monument_slug: str) -> Response:
    """Save manually placed coordinates for a monument."""
    from .db import get_db

    data = request.get_json(silent=True) or {}
    lat = data.get("latitude")
    lng = data.get("longitude")
    if lat is None or lng is None:
        return jsonify({"success": False, "error": "latitude et longitude requis."})
    try:
        lat = round(float(lat), 4)
        lng = round(float(lng), 4)
    except (ValueError, TypeError):
        return jsonify({"success": False, "error": "Coordonnées invalides."})

    conn = get_db()
    row = conn.execute(
        "SELECT monument_id FROM dim_monument WHERE monument_slug = ?", (monument_slug,)
    ).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Monument introuvable."})

    conn.execute(
        "UPDATE dim_monument SET latitude = ?, longitude = ? WHERE monument_slug = ?",
        (lat, lng, monument_slug),
    )
    conn.commit()
    log_action("geocode_manual", "monument", monument_slug,
               f"Coordonnées manuelles: {lat}, {lng}")
    return jsonify({"success": True, "latitude": lat, "longitude": lng})


@web.route("/monuments/<monument_slug>/delete", methods=["POST"])
@editor_required
def monument_delete(monument_slug: str) -> Response:
    from .db import get_db
    from .services.monument_service import get_monument, delete_monument

    conn = get_db()
    monument = get_monument(conn, monument_slug)
    if monument is None:
        flash("Monument introuvable.", "error")
        return redirect(url_for("web.monuments_list"))
    delete_monument(conn, monument["monument_id"])
    log_action("delete", "monument", monument_slug, f"Monument '{monument['monument_name']}' supprimé")
    flash(f"Monument « {monument['monument_name']} » supprimé.", "success")
    return redirect(url_for("web.monuments_list"))


@web.route("/monuments/<monument_slug>/photos/upload", methods=["POST"])
@editor_required
def monument_photo_upload(monument_slug: str) -> Response:
    from .db import get_db
    from .services.monument_service import get_monument, save_monument_photo

    conn = get_db()
    monument = get_monument(conn, monument_slug)
    if monument is None:
        return jsonify({"success": False, "error": "Monument introuvable."})

    file = request.files.get("photo")
    if not file or not file.filename:
        return jsonify({"success": False, "error": "Aucun fichier sélectionné."})

    result = save_monument_photo(
        conn,
        monument["monument_id"],
        monument_slug,
        file.read(),
        file.filename,
        source_url=request.form.get("source_url", ""),
        attribution=request.form.get("attribution", ""),
        caption=request.form.get("caption", ""),
        set_primary=request.form.get("set_primary") == "on",
    )
    if result.get("success"):
        log_action("upload_photo", "monument", monument_slug, f"Photo uploadée pour le monument {monument['monument_name']}")
    return jsonify(result)


@web.route("/monuments/<monument_slug>/photos/<int:photo_id>/delete", methods=["POST"])
@editor_required
def monument_photo_delete(monument_slug: str, photo_id: int) -> Response:
    from .db import get_db
    from .services.monument_service import delete_monument_photo

    conn = get_db()
    delete_monument_photo(conn, photo_id, monument_slug)
    log_action("delete_photo", "monument", monument_slug, f"Photo #{photo_id} supprimée du monument {monument_slug}")
    return jsonify({"success": True})


@web.route("/monuments/<monument_slug>/photos/<int:photo_id>/primary", methods=["POST"])
@editor_required
def monument_photo_primary(monument_slug: str, photo_id: int) -> Response:
    from .db import get_db
    from .services.monument_service import get_monument, set_monument_photo_primary

    conn = get_db()
    monument = get_monument(conn, monument_slug)
    if monument is None:
        return jsonify({"success": False, "error": "Monument introuvable."})
    set_monument_photo_primary(conn, photo_id, monument["monument_id"])
    log_action("update_photo", "monument", monument_slug, f"Photo #{photo_id} définie comme principale pour {monument['monument_name']}")
    return jsonify({"success": True})


@web.route("/monuments/<monument_slug>/photos/search")
def monument_photo_search(monument_slug: str) -> Response:
    """AJAX: smart multi-source search for monument photos (Wikidata + Wikipedia + Commons + Openverse)."""
    from .db import get_db
    from .services.monument_service import get_monument
    from .services.photo_search import search_entity_gallery

    conn = get_db()
    monument = get_monument(conn, monument_slug)
    if monument is None:
        return jsonify({"error": "Monument introuvable.", "images": []})

    monument_name = monument["monument_name"]
    city_name = ""
    for loc in monument.get("locations", []):
        if loc.get("matched_city_name"):
            city_name = loc["matched_city_name"]
            break
        if loc.get("city_name"):
            city_name = loc["city_name"]
            break
    if not city_name:
        for loc in monument.get("locations", []):
            if loc.get("country"):
                city_name = loc["country"]
                break

    images = search_entity_gallery(
        monument_name,
        context=city_name,
        allow_portrait=True,
        lang=request.args.get("lang", "auto"),
        limit=40,
    )
    return jsonify({"images": images})


@web.route("/monuments/<monument_slug>/photos/manual-search")
def monument_photo_manual_search(monument_slug: str) -> Response:
    """AJAX: multi-source manual keyword search for monument photos."""
    from .services.photo_search import search_entity_gallery

    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"images": []})
    return jsonify({"images": search_entity_gallery("", query=query, allow_portrait=True, lang=request.args.get("lang", "auto"), limit=40)})


@web.route("/monuments/<monument_slug>/photos/import-web", methods=["POST"])
@editor_required
def monument_photo_import_web(monument_slug: str) -> Response:
    """Import multiple web images into a monument's photo library."""
    from .db import get_db
    from .services.monument_service import get_monument, save_monument_photo
    from .services.city_photos import download_web_image

    conn = get_db()
    monument = get_monument(conn, monument_slug)
    if monument is None:
        return jsonify({"error": "Monument introuvable.", "imported": 0})

    data = request.get_json(silent=True)
    if not data or not isinstance(data.get("images"), list):
        return jsonify({"error": "Aucune image sélectionnée.", "imported": 0})

    imported = 0
    for img in data["images"]:
        url = img.get("url", "")
        if not url:
            continue
        result = download_web_image(url)
        if not result:
            continue
        file_bytes, ext = result
        save_result = save_monument_photo(
            conn,
            monument["monument_id"],
            monument_slug,
            file_bytes,
            f"web-import{ext}",
            source_url=img.get("source_page", ""),
            attribution=img.get("title", "Wikipedia/Wikimedia"),
            caption=img.get("caption", ""),
            set_primary=(imported == 0 and not monument.get("photos")),
            image_url=url,
        )
        if save_result.get("success"):
            imported += 1
    if imported:
        log_action("upload_photo", "monument", monument_slug, f"{imported} photo(s) importée(s) depuis le web pour {monument['monument_name']}")
    return jsonify({"imported": imported})


# ---------------------------------------------------------------------------
# Legends & Unexplained Events
# ---------------------------------------------------------------------------

@web.route("/legends")
def legends_list() -> str:
    from .db import get_db
    from .services.legend_service import (
        get_legends_list, get_legend_primary_photo,
        LEGEND_TYPES, ALL_CATEGORIES, CATEGORIES_BY_TYPE,
        CATEGORY_LABELS, CATEGORY_EMOJIS, TYPE_LABELS, TYPE_EMOJIS,
    )

    conn = get_db()
    filters = {
        "type": request.args.get("type", ""),
        "category": request.args.get("category", ""),
        "level": request.args.get("level", ""),
        "search": request.args.get("search", ""),
        "country": request.args.get("country", ""),
        "region": request.args.get("region", ""),
    }
    view_mode = request.args.get("view", "small").strip().lower()
    if view_mode not in {"large", "medium", "small", "compact"}:
        view_mode = "small"
    legends = get_legends_list(conn, filters)
    for lg in legends:
        lg["primary_photo"] = get_legend_primary_photo(conn, lg["legend_slug"])
    countries_list = [r[1] for r in conn.execute(
        "SELECT DISTINCT LOWER(country), country FROM dim_legend WHERE country IS NOT NULL AND country != '' ORDER BY LOWER(country)"
    ).fetchall()]
    regions_list = [r[1] for r in conn.execute(
        "SELECT DISTINCT LOWER(region), region FROM dim_legend WHERE region IS NOT NULL AND region != '' ORDER BY LOWER(region)"
    ).fetchall()]
    return render_template(
        "web/legends.html",
        page_title="Légendes et événements inexpliqués",
        legends=legends,
        filters=filters,
        view_mode=view_mode,
        legend_types=LEGEND_TYPES,
        all_categories=ALL_CATEGORIES,
        categories_by_type=CATEGORIES_BY_TYPE,
        category_labels=CATEGORY_LABELS,
        category_emojis=CATEGORY_EMOJIS,
        type_labels=TYPE_LABELS,
        type_emojis=TYPE_EMOJIS,
        countries_list=countries_list,
        regions_list=regions_list,
    )


@web.route("/legends/<legend_slug>")
def legend_detail(legend_slug: str) -> str:
    from .db import get_db
    from .services.legend_service import get_legend, CATEGORY_LABELS, CATEGORY_EMOJIS, TYPE_LABELS, TYPE_EMOJIS
    from .services.city_photos import count_missing_photos

    conn = get_db()
    legend = get_legend(conn, legend_slug)
    if legend is None:
        flash("Légende introuvable.", "error")
        return redirect(url_for("web.legends_list"))
    return render_template(
        "web/legend_detail.html",
        page_title=legend["legend_name"],
        legend=legend,
        category_labels=CATEGORY_LABELS,
        category_emojis=CATEGORY_EMOJIS,
        type_labels=TYPE_LABELS,
        type_emojis=TYPE_EMOJIS,
        missing_photos_count=count_missing_photos(conn, "legend", legend_slug),
    )


@web.route("/legends/import", methods=["POST"])
@editor_required
def legend_import() -> Response:
    from .db import get_db
    from .services.legend_service import parse_legend_text, import_legend

    text = request.form.get("legend_text", "").strip()
    if not text:
        return jsonify({"success": False, "error": "Texte vide."})
    try:
        data = parse_legend_text(text)
        data["source_text"] = text
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)})

    conn = get_db()
    try:
        legend_id = import_legend(conn, data)
    except Exception as exc:
        return jsonify({"success": False, "error": f"Erreur BD : {exc}"})
    log_action("import", "legend", data["legend_slug"], f"Légende importée: {data['legend_name']} ({data.get('year_reported', '')})")

    # Auto-geocode if no coordinates provided
    if data.get("latitude") is None or data.get("longitude") is None:
        from .services.city_coordinates import geocode_monument
        primary_loc = next((l for l in data.get("locations", []) if l.get("role") == "primary"), None)
        coords = geocode_monument(
            data["legend_name"],
            city_name=primary_loc["city_name"] if primary_loc else None,
            region=primary_loc.get("region") if primary_loc else None,
            country=primary_loc.get("country") if primary_loc else None,
        )
        if coords:
            conn.execute(
                "UPDATE dim_legend SET latitude = ?, longitude = ? WHERE legend_id = ?",
                (coords["lat"], coords["lng"], legend_id),
            )
            conn.commit()

    # Auto-search photo from Wikidata/Wikipedia/Commons
    photo_status = _auto_import_legend_photo(
        conn, legend_id, data["legend_slug"], data["legend_name"],
        legend_category=data.get("legend_category"),
        summary=data.get("summary"),
        country=data.get("country"),
        year_reported=data.get("year_reported"),
    )

    return jsonify({
        "success": True,
        "legend_name": data["legend_name"],
        "legend_slug": data["legend_slug"],
        "legend_id": legend_id,
        "photo_status": photo_status,
        "redirect": url_for("web.legend_detail", legend_slug=data["legend_slug"]),
    })


def _auto_import_legend_photo(
    conn, legend_id: int, legend_slug: str, legend_name: str,
    legend_category: str | None = None, summary: str | None = None,
    country: str | None = None, year_reported: int | None = None,
) -> str:
    """Try to auto-import a photo from Wikidata/Wikipedia/Commons."""
    from .services.legend_service import save_legend_photo
    from .services.photo_search import download_validated_image, legend_image

    try:
        if conn.execute("SELECT 1 FROM dim_legend_photo WHERE legend_id=? LIMIT 1", (legend_id,)).fetchone():
            return "existing"
        image = legend_image(
            legend_name,
            category=legend_category or "",
            summary=summary or "",
            country=country or "",
            year=year_reported,
        )
        if not image:
            return "unmatched"
        downloaded = download_validated_image(image)
        if not downloaded:
            return "failed"
        file_bytes, ext = downloaded
        saved = save_legend_photo(
            conn, legend_id, legend_slug,
            file_bytes, f"auto-photo{ext}",
            source_url=image.get("source_page", ""),
            attribution=image.get("title", "Wikipedia/Wikimedia"),
            caption=f"Photo de {legend_name}",
            set_primary=True,
            image_url=image.get("url", ""),
        )
        return "imported" if saved.get("success") else "failed"
    except Exception:
        conn.rollback()
        current_app.logger.exception("Photo import failed for legend %s", legend_id)
        return "failed"


@web.route("/legends/geocode-missing", methods=["POST"])
@editor_required
def legends_geocode_missing() -> Response:
    """Geocode all legends that have no latitude/longitude."""
    import time
    from .db import get_db
    from .services.city_coordinates import geocode_monument

    conn = get_db()
    rows = conn.execute(
        """SELECT l.legend_id, l.legend_name,
                  ll.region, ll.country,
                  dc.city_name
           FROM dim_legend l
           LEFT JOIN dim_legend_location ll ON ll.legend_id = l.legend_id AND ll.role = 'primary'
           LEFT JOIN dim_city dc ON dc.city_id = ll.city_id
           WHERE l.latitude IS NULL OR l.longitude IS NULL"""
    ).fetchall()

    results = []
    for row in rows:
        coords = geocode_monument(
            row["legend_name"],
            city_name=row["city_name"],
            region=row["region"],
            country=row["country"],
        )
        if coords:
            conn.execute(
                "UPDATE dim_legend SET latitude = ?, longitude = ? WHERE legend_id = ?",
                (coords["lat"], coords["lng"], row["legend_id"]),
            )
            conn.commit()
            results.append({"legend": row["legend_name"], "lat": coords["lat"], "lng": coords["lng"], "ok": True})
        else:
            results.append({"legend": row["legend_name"], "ok": False})
        time.sleep(1)

    geocoded = sum(1 for r in results if r["ok"])
    if geocoded:
        log_action("geocode", "legend", None, f"Géocodage: {geocoded}/{len(rows)} légendes géocodées")
    return jsonify({"total": len(rows), "geocoded": geocoded, "results": results})


@web.route("/legends/<legend_slug>/coordinates", methods=["POST"])
@editor_required
def legend_save_coordinates(legend_slug: str) -> Response:
    """Save manually placed coordinates for a legend."""
    from .db import get_db

    data = request.get_json(silent=True) or {}
    lat = data.get("latitude")
    lng = data.get("longitude")
    if lat is None or lng is None:
        return jsonify({"success": False, "error": "latitude et longitude requis."})
    try:
        lat = round(float(lat), 4)
        lng = round(float(lng), 4)
    except (ValueError, TypeError):
        return jsonify({"success": False, "error": "Coordonnées invalides."})

    conn = get_db()
    row = conn.execute(
        "SELECT legend_id FROM dim_legend WHERE legend_slug = ?", (legend_slug,)
    ).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Légende introuvable."})

    conn.execute(
        "UPDATE dim_legend SET latitude = ?, longitude = ? WHERE legend_slug = ?",
        (lat, lng, legend_slug),
    )
    conn.commit()
    log_action("geocode_manual", "legend", legend_slug,
               f"Coordonnées manuelles: {lat}, {lng}")
    return jsonify({"success": True, "latitude": lat, "longitude": lng})


@web.route("/legends/<legend_slug>/delete", methods=["POST"])
@editor_required
def legend_delete(legend_slug: str) -> Response:
    from .db import get_db
    from .services.legend_service import get_legend, delete_legend

    conn = get_db()
    legend = get_legend(conn, legend_slug)
    if legend is None:
        flash("Légende introuvable.", "error")
        return redirect(url_for("web.legends_list"))
    delete_legend(conn, legend["legend_id"])
    log_action("delete", "legend", legend_slug, f"Légende '{legend['legend_name']}' supprimée")
    flash(f"Légende « {legend['legend_name']} » supprimée.", "success")
    return redirect(url_for("web.legends_list"))


@web.route("/legends/<legend_slug>/photos/upload", methods=["POST"])
@editor_required
def legend_photo_upload(legend_slug: str) -> Response:
    from .db import get_db
    from .services.legend_service import get_legend, save_legend_photo

    conn = get_db()
    legend = get_legend(conn, legend_slug)
    if legend is None:
        return jsonify({"success": False, "error": "Légende introuvable."})

    file = request.files.get("photo")
    if not file or not file.filename:
        return jsonify({"success": False, "error": "Aucun fichier sélectionné."})

    result = save_legend_photo(
        conn,
        legend["legend_id"],
        legend_slug,
        file.read(),
        file.filename,
        source_url=request.form.get("source_url", ""),
        attribution=request.form.get("attribution", ""),
        caption=request.form.get("caption", ""),
        set_primary=request.form.get("set_primary") == "on",
    )
    if result.get("success"):
        log_action("upload_photo", "legend", legend_slug, f"Photo uploadée pour la légende {legend['legend_name']}")
    return jsonify(result)


@web.route("/legends/<legend_slug>/photos/<int:photo_id>/delete", methods=["POST"])
@editor_required
def legend_photo_delete(legend_slug: str, photo_id: int) -> Response:
    from .db import get_db
    from .services.legend_service import delete_legend_photo

    conn = get_db()
    delete_legend_photo(conn, photo_id, legend_slug)
    log_action("delete_photo", "legend", legend_slug, f"Photo #{photo_id} supprimée de la légende {legend_slug}")
    return jsonify({"success": True})


@web.route("/legends/<legend_slug>/photos/<int:photo_id>/primary", methods=["POST"])
@editor_required
def legend_photo_primary(legend_slug: str, photo_id: int) -> Response:
    from .db import get_db
    from .services.legend_service import get_legend, set_legend_photo_primary

    conn = get_db()
    legend = get_legend(conn, legend_slug)
    if legend is None:
        return jsonify({"success": False, "error": "Légende introuvable."})
    set_legend_photo_primary(conn, photo_id, legend["legend_id"])
    log_action("update_photo", "legend", legend_slug, f"Photo #{photo_id} définie comme principale pour {legend['legend_name']}")
    return jsonify({"success": True})


@web.route("/legends/<legend_slug>/photos/search")
def legend_photo_search(legend_slug: str) -> Response:
    """AJAX: smart multi-source search for legend photos (Wikidata + Wikipedia + Commons + Openverse)."""
    from .db import get_db
    from .services.legend_service import get_legend
    from .services.city_photos import search_legend_images
    from .services.photo_search import search_entity_gallery

    conn = get_db()
    legend = get_legend(conn, legend_slug)
    if legend is None:
        return jsonify({"error": "Légende introuvable.", "images": []})

    country = ""
    for loc in legend.get("locations", []):
        if loc.get("country"):
            country = loc["country"]
            break

    images = search_entity_gallery(
        legend["legend_name"],
        context=country,
        allow_portrait=True,
        lang=request.args.get("lang", "auto"),
        limit=40,
    )
    if len(images) < 6:
        fallback = search_legend_images(
            legend_name=legend["legend_name"],
            legend_category=legend.get("legend_category"),
            summary=legend.get("summary"),
            country=country or None,
            year_reported=legend.get("year_reported"),
        )
        seen = {img["url"] for img in images}
        images.extend(img for img in fallback if img.get("url") not in seen)
    return jsonify({"images": images[:40]})


@web.route("/legends/<legend_slug>/photos/manual-search")
def legend_photo_manual_search(legend_slug: str) -> Response:
    """AJAX: multi-source manual keyword search for legend photos."""
    from .services.photo_search import search_entity_gallery

    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"images": []})
    return jsonify({"images": search_entity_gallery("", query=query, allow_portrait=True, lang=request.args.get("lang", "auto"), limit=40)})


@web.route("/legends/<legend_slug>/photos/import-web", methods=["POST"])
@editor_required
def legend_photo_import_web(legend_slug: str) -> Response:
    """Import multiple web images into a legend's photo library."""
    from .db import get_db
    from .services.legend_service import get_legend, save_legend_photo
    from .services.city_photos import download_web_image

    conn = get_db()
    legend = get_legend(conn, legend_slug)
    if legend is None:
        return jsonify({"error": "Légende introuvable.", "imported": 0})

    data = request.get_json(silent=True)
    if not data or not isinstance(data.get("images"), list):
        return jsonify({"error": "Aucune image sélectionnée.", "imported": 0})

    imported = 0
    for img in data["images"]:
        url = img.get("url", "")
        if not url:
            continue
        result = download_web_image(url)
        if not result:
            continue
        file_bytes, ext = result
        save_result = save_legend_photo(
            conn,
            legend["legend_id"],
            legend_slug,
            file_bytes,
            f"web-import{ext}",
            source_url=img.get("source_page", ""),
            attribution=img.get("title", "Wikipedia/Wikimedia"),
            caption=img.get("caption", ""),
            set_primary=(imported == 0 and not legend.get("photos")),
            image_url=url,
        )
        if save_result.get("success"):
            imported += 1
    if imported:
        log_action("upload_photo", "legend", legend_slug, f"{imported} photo(s) importée(s) depuis le web pour {legend['legend_name']}")
    return jsonify({"imported": imported})


# ---------------------------------------------------------------------------
# Photo ZIP export / import  (generic for all entity types)
# ---------------------------------------------------------------------------

@web.route("/photos/export/<entity_type>/<entity_slug>")
@editor_required
def photo_export_zip(entity_type: str, entity_slug: str) -> Response:
    from .db import get_db
    from .services.photo_zip import export_photos_zip, ENTITY_CONFIG

    if entity_type not in ENTITY_CONFIG:
        flash("Type d'entité inconnu.", "error")
        return redirect(request.referrer or url_for("web.dashboard"))

    conn = get_db()
    buf = export_photos_zip(conn, entity_type, entity_slug)
    if buf is None:
        flash("Aucune photo à exporter.", "warning")
        return redirect(request.referrer or url_for("web.dashboard"))

    zip_filename = f"photos-{entity_type}-{entity_slug}.zip"
    return Response(
        buf.getvalue(),
        mimetype="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{zip_filename}"'},
    )


@web.route("/photos/import/<entity_type>/<entity_slug>", methods=["POST"])
@editor_required
def photo_import_zip(entity_type: str, entity_slug: str) -> Response:
    from .db import get_db
    from .services.photo_zip import import_photos_zip, ENTITY_CONFIG

    if entity_type not in ENTITY_CONFIG:
        return jsonify({"success": False, "error": "Type d'entité inconnu."})

    file = request.files.get("zip_file")
    if not file or not file.filename:
        return jsonify({"success": False, "error": "Aucun fichier ZIP sélectionné."})

    if not file.filename.lower().endswith(".zip"):
        return jsonify({"success": False, "error": "Le fichier doit être un .zip."})

    conn = get_db()
    result = import_photos_zip(conn, entity_type, entity_slug, file.read())
    if result.get("success"):
        log_action(
            "import_photos_zip",
            entity_type,
            entity_slug,
            f"{result['imported']} photo(s) importée(s) depuis ZIP",
        )
    return jsonify(result)


@web.route("/photos/refetch-missing/<entity_type>/<entity_slug>", methods=["POST"])
@editor_required
def photo_refetch_missing(entity_type: str, entity_slug: str) -> Response:
    """Re-download photos that exist in the DB (with image_url) but are missing from disk."""
    from .db import get_db
    from .services.photo_zip import ENTITY_CONFIG
    from .services.city_photos import download_web_image

    cfg = ENTITY_CONFIG.get(entity_type)
    if cfg is None:
        return jsonify({"success": False, "error": "Type d'entité inconnu."})

    conn = get_db()
    photo_tbl = cfg["photo_table"]
    fk_col = cfg["fk_col"]
    slug_col = cfg["slug_col"]
    entity_tbl = cfg["entity_table"]
    photo_dir = Path(current_app.root_path).parent / cfg["photo_dir"]

    rows = conn.execute(
        f"SELECT p.filename, p.image_url "
        f"FROM {photo_tbl} p "
        f"JOIN {entity_tbl} e ON e.{fk_col} = p.{fk_col} "
        f"WHERE e.{slug_col} = ? AND p.image_url IS NOT NULL AND p.image_url != ''",
        (entity_slug,),
    ).fetchall()

    missing = []
    for r in rows:
        file_path = photo_dir / entity_slug / r["filename"]
        if not file_path.is_file():
            missing.append({"filename": r["filename"], "image_url": r["image_url"]})

    if not missing:
        return jsonify({"success": True, "fetched": 0, "failed": 0, "message": "Aucune photo manquante."})

    fetched = 0
    failed = 0
    for item in missing:
        result = download_web_image(item["image_url"])
        if result is None:
            failed += 1
            continue
        data, _ext = result
        dest_dir = photo_dir / entity_slug
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / item["filename"]
        dest.write_bytes(data)
        fetched += 1

    return jsonify({
        "success": True,
        "fetched": fetched,
        "failed": failed,
        "total_missing": len(missing),
        "message": f"{fetched} photo(s) récupérée(s), {failed} échouée(s).",
    })


@web.route("/photos/refetch-all", methods=["POST"])
@editor_required
def photo_refetch_all() -> Response:
    """Re-download ALL missing photos across every entity type. Streams SSE progress."""
    import json as _json
    from .services.photo_zip import ENTITY_CONFIG
    from .services.city_photos import download_web_image

    db_url = current_app.config.get("DATABASE_URL", "")

    def generate():
        from .db import _connect_postgres
        conn = _connect_postgres(db_url)
        grand_fetched = 0
        grand_failed = 0

        try:
            for etype, cfg in ENTITY_CONFIG.items():
                photo_tbl = cfg["photo_table"]
                fk_col = cfg["fk_col"]
                slug_col = cfg["slug_col"]
                entity_tbl = cfg["entity_table"]
                photo_base = Path(__file__).resolve().parent.parent / cfg["photo_dir"]

                rows = conn.execute(
                    f"SELECT e.{slug_col} AS slug, p.filename, p.image_url "
                    f"FROM {photo_tbl} p "
                    f"JOIN {entity_tbl} e ON e.{fk_col} = p.{fk_col} "
                    f"WHERE p.image_url IS NOT NULL AND p.image_url != ''"
                ).fetchall()

                missing = []
                for r in rows:
                    fp = photo_base / r["slug"] / r["filename"]
                    if not fp.is_file():
                        missing.append({"slug": r["slug"], "filename": r["filename"], "image_url": r["image_url"]})

                if not missing:
                    yield f"data: {_json.dumps({'type': 'entity_skip', 'entity_type': etype, 'total_db': len(rows)})}\n\n"
                    continue

                yield f"data: {_json.dumps({'type': 'entity_start', 'entity_type': etype, 'missing': len(missing), 'total_db': len(rows)})}\n\n"

                for i, item in enumerate(missing, 1):
                    result = download_web_image(item["image_url"])
                    if result is None:
                        grand_failed += 1
                        status = "failed"
                    else:
                        img_data, _ext = result
                        dest_dir = photo_base / item["slug"]
                        dest_dir.mkdir(parents=True, exist_ok=True)
                        (dest_dir / item["filename"]).write_bytes(img_data)
                        grand_fetched += 1
                        status = "ok"

                    yield f"data: {_json.dumps({'type': 'photo_progress', 'entity_type': etype, 'current': i, 'total': len(missing), 'file': item['slug'] + '/' + item['filename'], 'status': status})}\n\n"

                yield f"data: {_json.dumps({'type': 'entity_done', 'entity_type': etype})}\n\n"

        except Exception as exc:
            yield f"data: {_json.dumps({'type': 'error', 'message': str(exc)})}\n\n"
        finally:
            conn.close()

        yield f"data: {_json.dumps({'type': 'summary', 'fetched': grand_fetched, 'failed': grand_failed, 'message': str(grand_fetched) + ' photo(s) récupérée(s), ' + str(grand_failed) + ' échouée(s).'})}\n\n"

    return Response(generate(), mimetype="text/event-stream")


# ---------------------------------------------------------------------------
# Admin panel
# ---------------------------------------------------------------------------

@web.route("/admin")
@admin_required
def admin_dashboard() -> str:
    from .services.auth import get_all_users
    from .services.audit import count_audit_logs, get_audit_logs
    users = get_all_users()
    recent_logs = get_audit_logs(limit=20)
    total_logs = count_audit_logs()
    return render_template(
        "web/admin_dashboard.html",
        page_title="Administration",
        users=users,
        recent_logs=recent_logs,
        total_logs=total_logs,
    )


@web.route("/admin/users")
@admin_required
def admin_users() -> str:
    from .services.auth import get_all_users
    users = get_all_users()
    return render_template("web/admin_users.html", page_title="Gestion des utilisateurs", users=users)


@web.route("/admin/users/create", methods=["POST"])
@admin_required
def admin_user_create() -> Response:
    from .services.auth import create_user
    username = request.form.get("username", "").strip()
    email = request.form.get("email", "").strip()
    password = request.form.get("password", "")
    role = request.form.get("role", "lecteur")
    display_name = request.form.get("display_name", "").strip() or username
    if not username or not email or not password:
        flash("Tous les champs sont obligatoires.", "error")
        return redirect(url_for("web.admin_users"))
    if role not in ("admin", "editeur", "collaborateur", "lecteur"):
        role = "lecteur"
    try:
        create_user(username=username, email=email, password=password,
                     role=role, display_name=display_name, is_approved=True)
        log_action("create", "user", None, f"Utilisateur {username} créé avec le rôle {role}")
        flash(f"Utilisateur {username} créé avec le rôle {role}.", "success")
    except Exception:
        flash("Erreur : nom d'utilisateur ou email déjà utilisé.", "error")
    return redirect(url_for("web.admin_users"))


@web.route("/admin/users/<int:user_id>/update", methods=["POST"])
@admin_required
def admin_user_update(user_id: int) -> Response:
    from .services.auth import update_user
    role = request.form.get("role")
    is_active = request.form.get("is_active")
    is_approved = request.form.get("is_approved")
    display_name = request.form.get("display_name")
    update_user(
        user_id,
        role=role if role in ("admin", "editeur", "collaborateur", "lecteur") else None,
        is_active=is_active == "1" if is_active is not None else None,
        is_approved=is_approved == "1" if is_approved is not None else None,
        display_name=display_name if display_name else None,
    )
    log_action("update", "user", str(user_id), f"Utilisateur #{user_id} mis à jour")
    flash("Utilisateur mis à jour.", "success")
    return redirect(url_for("web.admin_users"))


@web.route("/admin/users/<int:user_id>/delete", methods=["POST"])
@admin_required
def admin_user_delete(user_id: int) -> Response:
    from .services.auth import delete_user, get_user_by_id
    user = get_user_by_id(user_id)
    if user and user["role"] == "admin":
        flash("Impossible de supprimer un administrateur.", "error")
        return redirect(url_for("web.admin_users"))
    delete_user(user_id)
    log_action("delete", "user", str(user_id), f"Utilisateur #{user_id} supprimé")
    flash("Utilisateur supprimé.", "success")
    return redirect(url_for("web.admin_users"))


@web.route("/admin/logs")
@admin_required
def admin_logs() -> str:
    from .services.audit import count_audit_logs, get_audit_logs
    from .services.auth import get_all_users
    page = max(1, request.args.get("page", 1, type=int))
    per_page = 50
    user_id = request.args.get("user_id", type=int)
    action = request.args.get("action", "").strip() or None
    entity_type = request.args.get("entity_type", "").strip() or None
    total = count_audit_logs(user_id=user_id, action=action, entity_type=entity_type)
    logs = get_audit_logs(limit=per_page, offset=(page - 1) * per_page,
                          user_id=user_id, action=action, entity_type=entity_type)
    users = get_all_users()
    total_pages = max(1, (total + per_page - 1) // per_page)
    return render_template(
        "web/admin_logs.html",
        page_title="Journal d'audit",
        logs=logs,
        users=users,
        total=total,
        page=page,
        total_pages=total_pages,
        filter_user_id=user_id,
        filter_action=action,
        filter_entity_type=entity_type,
    )


@web.route("/admin/logs/export")
@admin_required
def admin_logs_export() -> Response:
    import csv
    import io
    from .services.audit import get_audit_logs
    logs = get_audit_logs(limit=10000)
    si = io.StringIO()
    writer = csv.writer(si)
    writer.writerow(["date", "user", "action", "entity_type", "entity_id", "entity_label", "ip", "details"])
    for log in logs:
        writer.writerow([
            log.get("created_at", ""),
            log.get("username", ""),
            log.get("action", ""),
            log.get("entity_type", ""),
            log.get("entity_id", ""),
            log.get("entity_label", ""),
            log.get("ip_address", ""),
            log.get("details", ""),
        ])
    output = si.getvalue()
    return Response(output, mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=audit_logs.csv"})


# ---------------------------------------------------------------------------
# Photo Gallery
# ---------------------------------------------------------------------------

@web.route("/gallery")
def photo_gallery():
    """Unified photo gallery — all photos from all entity types."""
    from .db import get_db

    conn = get_db()

    photos: list[dict] = []

    # ── City photos ──
    rows = conn.execute("""
        SELECT cp.photo_id AS id, cp.filename, cp.caption, cp.source_url,
               cp.attribution, cp.is_primary, cp.created_at, cp.photo_date,
               cp.exif_date, cp.exif_camera,
               c.city_name AS entity_name, c.city_slug AS entity_slug,
               c.foundation_year
        FROM dim_city_photo cp
        JOIN dim_city c ON c.city_id = cp.city_id
    """).fetchall()
    for r in rows:
        entity_date = str(r["foundation_year"]) if r["foundation_year"] else ""
        photos.append({
            "id": r["id"], "table": "dim_city_photo", "pk": "photo_id",
            "category": "city", "category_label": "Ville", "category_emoji": "🏙️",
            "filename": r["filename"],
            "path": f"images/cities/{r['entity_slug']}/{r['filename']}",
            "caption": r["caption"] or "",
            "source_url": r["source_url"] or "",
            "attribution": r["attribution"] or "",
            "is_primary": r["is_primary"],
            "photo_date": r["photo_date"] or r["exif_date"] or "",
            "exif_camera": r["exif_camera"] or "",
            "created_at": str(r["created_at"] or ""),
            "entity_name": r["entity_name"],
            "entity_slug": r["entity_slug"],
            "entity_url": f"/cities/{r['entity_slug']}",
            "entity_date": entity_date,
            "entity_date_label": f"Fondation : {entity_date}" if entity_date else "",
        })

    # ── Event photos ──
    rows = conn.execute("""
        SELECT ep.event_photo_id AS id, ep.filename, ep.caption, ep.source_url,
               ep.attribution, ep.is_primary, ep.created_at, ep.photo_date,
               e.event_name AS entity_name, e.event_slug AS entity_slug,
               e.event_date_start, e.event_year
        FROM dim_event_photo ep
        JOIN dim_event e ON e.event_id = ep.event_id
    """).fetchall()
    for r in rows:
        entity_date = r["event_date_start"] or (str(r["event_year"]) if r["event_year"] else "")
        photos.append({
            "id": r["id"], "table": "dim_event_photo", "pk": "event_photo_id",
            "category": "event", "category_label": "Événement", "category_emoji": "📜",
            "filename": r["filename"],
            "path": f"images/events/{r['entity_slug']}/{r['filename']}",
            "caption": r["caption"] or "",
            "source_url": r["source_url"] or "",
            "attribution": r["attribution"] or "",
            "is_primary": r["is_primary"],
            "photo_date": r["photo_date"] or "",
            "exif_camera": "",
            "created_at": str(r["created_at"] or ""),
            "entity_name": r["entity_name"],
            "entity_slug": r["entity_slug"],
            "entity_url": f"/events/{r['entity_slug']}",
            "entity_date": entity_date,
            "entity_date_label": f"Date événement : {entity_date}" if entity_date else "",
        })

    # ── Person photos ──
    rows = conn.execute("""
        SELECT pp.person_photo_id AS id, pp.filename, pp.caption, pp.source_url,
               pp.attribution, pp.is_primary, pp.created_at, pp.photo_date,
               p.person_name AS entity_name, p.person_slug AS entity_slug,
               p.birth_date, p.birth_year
        FROM dim_person_photo pp
        JOIN dim_person p ON p.person_id = pp.person_id
    """).fetchall()
    for r in rows:
        entity_date = r["birth_date"] or (str(r["birth_year"]) if r["birth_year"] else "")
        photos.append({
            "id": r["id"], "table": "dim_person_photo", "pk": "person_photo_id",
            "category": "person", "category_label": "Personnage", "category_emoji": "🧑",
            "filename": r["filename"],
            "path": f"images/persons/{r['entity_slug']}/{r['filename']}",
            "caption": r["caption"] or "",
            "source_url": r["source_url"] or "",
            "attribution": r["attribution"] or "",
            "is_primary": r["is_primary"],
            "photo_date": r["photo_date"] or "",
            "exif_camera": "",
            "created_at": str(r["created_at"] or ""),
            "entity_name": r["entity_name"],
            "entity_slug": r["entity_slug"],
            "entity_url": f"/persons/{r['entity_slug']}",
            "entity_date": entity_date,
            "entity_date_label": f"Naissance : {entity_date}" if entity_date else "",
        })

    # ── Monument photos ──
    rows = conn.execute("""
        SELECT mp.monument_photo_id AS id, mp.filename, mp.caption, mp.source_url,
               mp.attribution, mp.is_primary, mp.created_at, mp.photo_date,
               m.monument_name AS entity_name, m.monument_slug AS entity_slug,
               m.construction_date, m.construction_year
        FROM dim_monument_photo mp
        JOIN dim_monument m ON m.monument_id = mp.monument_id
    """).fetchall()
    for r in rows:
        entity_date = r["construction_date"] or (str(r["construction_year"]) if r["construction_year"] else "")
        photos.append({
            "id": r["id"], "table": "dim_monument_photo", "pk": "monument_photo_id",
            "category": "monument", "category_label": "Monument", "category_emoji": "🏛️",
            "filename": r["filename"],
            "path": f"images/monuments/{r['entity_slug']}/{r['filename']}",
            "caption": r["caption"] or "",
            "source_url": r["source_url"] or "",
            "attribution": r["attribution"] or "",
            "is_primary": r["is_primary"],
            "photo_date": r["photo_date"] or "",
            "exif_camera": "",
            "created_at": str(r["created_at"] or ""),
            "entity_name": r["entity_name"],
            "entity_slug": r["entity_slug"],
            "entity_url": f"/monuments/{r['entity_slug']}",
            "entity_date": entity_date,
            "entity_date_label": f"Construction : {entity_date}" if entity_date else "",
        })

    # ── Country photos ──
    rows = conn.execute("""
        SELECT cp.photo_id AS id, cp.filename, cp.caption, cp.source_url,
               cp.attribution, cp.is_primary, cp.created_at, cp.photo_date,
               c.country_name AS entity_name, c.country_slug AS entity_slug
        FROM dim_country_photo cp
        JOIN dim_country c ON c.country_id = cp.country_id
    """).fetchall()
    for r in rows:
        photos.append({
            "id": r["id"], "table": "dim_country_photo", "pk": "photo_id",
            "category": "country", "category_label": "Pays", "category_emoji": "🌍",
            "filename": r["filename"],
            "path": f"images/countries/{r['entity_slug']}/{r['filename']}",
            "caption": r["caption"] or "",
            "source_url": r["source_url"] or "",
            "attribution": r["attribution"] or "",
            "is_primary": r["is_primary"],
            "photo_date": r["photo_date"] or "",
            "exif_camera": "",
            "created_at": str(r["created_at"] or ""),
            "entity_name": r["entity_name"],
            "entity_slug": r["entity_slug"],
            "entity_url": f"/countries/{r['entity_slug']}",
            "entity_date": "",
            "entity_date_label": "",
        })

    # ── Region photos ──
    rows = conn.execute("""
        SELECT rp.photo_id AS id, rp.filename, rp.caption, rp.source_url,
               rp.attribution, rp.is_primary, rp.created_at, rp.photo_date,
               r.region_name AS entity_name, r.region_slug AS entity_slug
        FROM dim_region_photo rp
        JOIN dim_region r ON r.region_id = rp.region_id
    """).fetchall()
    for r in rows:
        photos.append({
            "id": r["id"], "table": "dim_region_photo", "pk": "photo_id",
            "category": "region", "category_label": "Région", "category_emoji": "📍",
            "filename": r["filename"],
            "path": f"images/regions/{r['entity_slug']}/{r['filename']}",
            "caption": r["caption"] or "",
            "source_url": r["source_url"] or "",
            "attribution": r["attribution"] or "",
            "is_primary": r["is_primary"],
            "photo_date": r["photo_date"] or "",
            "exif_camera": "",
            "created_at": str(r["created_at"] or ""),
            "entity_name": r["entity_name"],
            "entity_slug": r["entity_slug"],
            "entity_url": f"/regions/{r['entity_slug']}",
            "entity_date": "",
            "entity_date_label": "",
        })

    # ── Legend photos ──
    rows = conn.execute("""
        SELECT lp.legend_photo_id AS id, lp.filename, lp.caption, lp.source_url,
               lp.attribution, lp.is_primary, lp.created_at, lp.photo_date,
               l.legend_name AS entity_name, l.legend_slug AS entity_slug,
               l.date_reported, l.year_reported
        FROM dim_legend_photo lp
        JOIN dim_legend l ON l.legend_id = lp.legend_id
    """).fetchall()
    for r in rows:
        entity_date = r["date_reported"] or (str(r["year_reported"]) if r["year_reported"] else "")
        photos.append({
            "id": r["id"], "table": "dim_legend_photo", "pk": "legend_photo_id",
            "category": "legend", "category_label": "Légende", "category_emoji": "👻",
            "filename": r["filename"],
            "path": f"images/legends/{r['entity_slug']}/{r['filename']}",
            "caption": r["caption"] or "",
            "source_url": r["source_url"] or "",
            "attribution": r["attribution"] or "",
            "is_primary": r["is_primary"],
            "photo_date": r["photo_date"] or "",
            "exif_camera": "",
            "created_at": str(r["created_at"] or ""),
            "entity_name": r["entity_name"],
            "entity_slug": r["entity_slug"],
            "entity_url": f"/legends/{r['entity_slug']}",
            "entity_date": entity_date,
            "entity_date_label": f"Signalé : {entity_date}" if entity_date else "",
        })

    # ── Invention photos ──
    rows = conn.execute("""
        SELECT ip.invention_photo_id AS id, ip.filename, ip.caption, ip.source_url,
               ip.attribution, ip.is_primary, ip.created_at, ip.photo_date,
               i.invention_name AS entity_name, i.invention_slug AS entity_slug,
               i.invention_date, i.invention_year
        FROM dim_invention_photo ip
        JOIN dim_invention i ON i.invention_id = ip.invention_id
    """).fetchall()
    for r in rows:
        entity_date = r["invention_date"] or (str(r["invention_year"]) if r["invention_year"] else "")
        photos.append({
            "id": r["id"], "table": "dim_invention_photo", "pk": "invention_photo_id",
            "category": "invention", "category_label": "Invention", "category_emoji": "💡",
            "filename": r["filename"],
            "path": f"images/inventions/{r['entity_slug']}/{r['filename']}",
            "caption": r["caption"] or "",
            "source_url": r["source_url"] or "",
            "attribution": r["attribution"] or "",
            "is_primary": r["is_primary"],
            "photo_date": r["photo_date"] or "",
            "exif_camera": "",
            "created_at": str(r["created_at"] or ""),
            "entity_name": r["entity_name"],
            "entity_slug": r["entity_slug"],
            "entity_url": f"/inventions/{r['entity_slug']}",
            "entity_date": entity_date,
            "entity_date_label": f"Année : {entity_date}" if entity_date else "",
        })

    # ── Creation photos ──
    rows = conn.execute("""
        SELECT cp.creation_photo_id AS id, cp.filename, cp.caption, cp.source_url,
               cp.attribution, cp.is_primary, cp.created_at, cp.photo_date,
               c.creation_name AS entity_name, c.creation_slug AS entity_slug,
               c.creation_date, c.creation_year
        FROM dim_creation_photo cp
        JOIN dim_creation c ON c.creation_id = cp.creation_id
    """).fetchall()
    for r in rows:
        entity_date = r["creation_date"] or (str(r["creation_year"]) if r["creation_year"] else "")
        photos.append({
            "id": r["id"], "table": "dim_creation_photo", "pk": "creation_photo_id",
            "category": "creation", "category_label": "Création", "category_emoji": "🎨",
            "filename": r["filename"],
            "path": f"images/creations/{r['entity_slug']}/{r['filename']}",
            "caption": r["caption"] or "",
            "source_url": r["source_url"] or "",
            "attribution": r["attribution"] or "",
            "is_primary": r["is_primary"],
            "photo_date": r["photo_date"] or "",
            "exif_camera": "",
            "created_at": str(r["created_at"] or ""),
            "entity_name": r["entity_name"],
            "entity_slug": r["entity_slug"],
            "entity_url": f"/creations/{r['entity_slug']}",
            "entity_date": entity_date,
            "entity_date_label": f"Année : {entity_date}" if entity_date else "",
        })

    # Sort by newest first by default
    photos.sort(key=lambda p: p["created_at"], reverse=True)

    user = getattr(g, "user", None)
    is_admin = bool(user and user.get("role") == "admin")

    return render_template("web/gallery.html", photos=photos, total=len(photos), is_admin=is_admin)


@web.route("/gallery/photo/update", methods=["POST"])
@editor_required
def gallery_photo_update():
    """Update a single photo's metadata (caption, attribution, photo_date, etc.)."""
    from .db import get_db

    data = request.get_json(silent=True) or {}
    table = data.get("table", "")
    pk_col = data.get("pk", "")
    photo_id = data.get("id")

    # Whitelist of allowed tables/pk combos
    ALLOWED = {
        ("dim_city_photo", "photo_id"),
        ("dim_event_photo", "event_photo_id"),
        ("dim_person_photo", "person_photo_id"),
        ("dim_monument_photo", "monument_photo_id"),
        ("dim_legend_photo", "legend_photo_id"),
        ("dim_invention_photo", "invention_photo_id"),
        ("dim_creation_photo", "creation_photo_id"),
        ("dim_country_photo", "photo_id"),
        ("dim_region_photo", "photo_id"),
    }
    if (table, pk_col) not in ALLOWED or not photo_id:
        return jsonify({"success": False, "error": "Paramètres invalides."}), 400

    conn = get_db()
    sets: list[str] = []
    vals: list = []
    for field in ("caption", "attribution", "source_url", "photo_date"):
        if field in data:
            sets.append(f"{field} = ?")
            vals.append(data[field])

    if not sets:
        return jsonify({"success": False, "error": "Aucun champ à modifier."})

    vals.append(photo_id)
    conn.execute(
        f"UPDATE {table} SET {', '.join(sets)} WHERE {pk_col} = ?",
        vals,
    )
    conn.commit()
    return jsonify({"success": True})


@web.route("/gallery/photo/delete", methods=["POST"])
@admin_required
def gallery_photo_delete():
    """Delete a photo from the gallery (admin only). Removes DB row + file on disk."""
    from .db import get_db

    data = request.get_json(silent=True) or {}
    table = data.get("table", "")
    pk_col = data.get("pk", "")
    photo_id = data.get("id")
    entity_slug = data.get("entity_slug", "")

    ALLOWED = {
        ("dim_city_photo", "photo_id"),
        ("dim_event_photo", "event_photo_id"),
        ("dim_person_photo", "person_photo_id"),
        ("dim_monument_photo", "monument_photo_id"),
        ("dim_legend_photo", "legend_photo_id"),
        ("dim_invention_photo", "invention_photo_id"),
        ("dim_creation_photo", "creation_photo_id"),
        ("dim_country_photo", "photo_id"),
        ("dim_region_photo", "photo_id"),
    }
    if (table, pk_col) not in ALLOWED or not photo_id or not entity_slug:
        return jsonify({"success": False, "error": "Paramètres invalides."}), 400

    conn = get_db()

    # Dispatch to existing delete helpers per entity type
    deleted = False
    if table == "dim_city_photo":
        from .services.city_photos import delete_photo_from_library
        deleted = delete_photo_from_library(conn, photo_id, entity_slug)
    elif table == "dim_event_photo":
        from .services.event_service import delete_event_photo
        delete_event_photo(conn, photo_id, entity_slug)
        deleted = True
    elif table == "dim_person_photo":
        from .services.person_service import delete_person_photo
        delete_person_photo(conn, photo_id, entity_slug)
        deleted = True
    elif table == "dim_monument_photo":
        from .services.monument_service import delete_monument_photo
        delete_monument_photo(conn, photo_id, entity_slug)
        deleted = True
    elif table == "dim_legend_photo":
        from .services.legend_service import delete_legend_photo
        delete_legend_photo(conn, photo_id, entity_slug)
        deleted = True
    elif table == "dim_invention_photo":
        from .services.invention_service import delete_invention_photo
        delete_invention_photo(conn, photo_id, entity_slug)
        deleted = True
    elif table == "dim_creation_photo":
        from .services.creation_service import delete_creation_photo
        delete_creation_photo(conn, photo_id, entity_slug)
        deleted = True
    elif table == "dim_country_photo":
        from .services.city_photos import delete_country_photo_from_library
        deleted = delete_country_photo_from_library(conn, photo_id, entity_slug)
    elif table == "dim_region_photo":
        from .services.city_photos import delete_region_photo_from_library
        deleted = delete_region_photo_from_library(conn, photo_id, entity_slug)

    if deleted:
        log_action("delete_photo", table, entity_slug, f"Photo #{photo_id} supprimée via galerie ({table})")
    return jsonify({"success": True})


# ---------------------------------------------------------------------------
# Entity-to-entity relations (extensible: person <-> monument, etc.)
# ---------------------------------------------------------------------------

@web.route("/relations/add", methods=["POST"])
@editor_required
def relation_add() -> Response:
    from .db import get_db
    from .services.relation_service import add_relation

    source_type = (request.form.get("source_type") or "").strip()
    target_type = (request.form.get("target_type") or "").strip()
    relation_type = (request.form.get("relation_type") or "architect").strip()
    role_detail = (request.form.get("role_detail") or "").strip() or None
    try:
        source_id = int(request.form.get("source_id", ""))
        target_id = int(request.form.get("target_id", ""))
    except (ValueError, TypeError):
        return jsonify({"success": False, "error": "Identifiants invalides."}), 400

    conn = get_db()
    try:
        res = add_relation(
            conn, source_type, source_id, target_type, target_id,
            relation_type, role_detail=role_detail, source="manual",
        )
        conn.commit()
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400

    if res["created"]:
        log_action(
            "create", "relation", f"{source_type}:{source_id}->{target_type}:{target_id}",
            f"Relation {relation_type} ajoutée ({source_type}#{source_id} → {target_type}#{target_id})",
        )
    return jsonify({"success": True, **res})


@web.route("/relations/<int:relation_id>/delete", methods=["POST"])
@editor_required
def relation_delete(relation_id: int) -> Response:
    from .db import get_db
    from .services.relation_service import delete_relation

    conn = get_db()
    removed = delete_relation(conn, relation_id)
    if removed:
        log_action("delete", "relation", str(relation_id), f"Relation #{relation_id} supprimée")
    return jsonify({"success": True, "deleted": removed})


@web.route("/relations/auto-link-person-monuments", methods=["POST"])
@editor_required
def relation_auto_link_person_monuments() -> Response:
    """Run an automatic pass linking persons <-> monuments AND monuments <-> cities/regions/countries."""
    from .db import get_db
    from .services.relation_service import auto_link_monument_locations, auto_link_person_monuments

    conn = get_db()
    stats = auto_link_person_monuments(conn)
    loc_stats = auto_link_monument_locations(conn)
    total_created = stats["created"] + loc_stats["city_links"] + loc_stats["region_links"] + loc_stats["country_links"]
    if total_created:
        log_action(
            "auto_link", "relation", "monuments",
            f"Association auto : {stats['created']} personnage↔monument, "
            f"{loc_stats['city_links']} ville, {loc_stats['region_links']} région, {loc_stats['country_links']} pays",
        )
    return jsonify({
        "success": True,
        "created": total_created,
        "matched": stats["matched"] + loc_stats["city_links"] + loc_stats["region_links"] + loc_stats["country_links"],
        "person_monument": stats,
        "monument_locations": loc_stats,
    })


@web.route("/persons/<person_slug>/discover-monuments", methods=["POST"])
@editor_required
def person_discover_monuments(person_slug: str) -> Response:
    """Use AI to discover other real monuments designed/engineered/built by this person."""
    from .db import get_db
    from .services.ai_service import chat_completion, load_settings, resolve_provider
    from .services.person_service import get_person
    from .services.relation_service import (
        get_entity_suggestions,
        get_person_monuments,
        parse_discovered_monuments,
        save_entity_suggestions,
    )

    conn = get_db()
    person = get_person(conn, person_slug)
    if person is None:
        return jsonify({"success": False, "error": "Personnage introuvable."}), 404

    provider = resolve_provider()
    settings = load_settings(provider)
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = (request.form.get("model") or "").strip() or settings.get("model", "gpt-4.1-mini")
    related = get_person_monuments(conn, person["person_id"])
    all_monuments = [
        dict(r) for r in conn.execute(
            "SELECT monument_id, monument_name, monument_slug FROM dim_monument ORDER BY monument_name ASC"
        ).fetchall()
    ]
    existing_suggestions = get_entity_suggestions(
        conn, "person", person["person_id"], "monument", related, all_monuments
    )

    exclude_names = [m["monument_name"] for m in related] + [s["name"] for s in existing_suggestions]
    extra_exclude = (request.form.get("exclude") or "").strip()
    if extra_exclude:
        exclude_names.extend(x.strip() for x in extra_exclude.split("||") if x.strip())

    years_hint = ""
    if person.get("birth_year") or person.get("death_year"):
        years_hint = f" ({person.get('birth_year') or '?'}–{person.get('death_year') or '?'})"

    exclude_block = ""
    if exclude_names:
        exclude_block = (
            "\nN'inclus PAS ces monuments déjà présents ou déjà proposés :\n- "
            + "\n- ".join(exclude_names[:60])
            + "\n"
        )

    prompt = (
        f"Liste entre 6 et 10 autres monuments, bâtiments, palais de justice, ponts ou œuvres architecturales réels, individuels et vérifiables "
        f"conçus, construits, sculptés ou auxquels a contribué {person['person_name']}{years_hint}.\n"
        f"INTERDIT de donner des groupes génériques (ex. JAMAIS « Plusieurs palais de justice » ou « Divers bâtiments ») : chaque ligne doit être UN monument précis et nommé.\n"
        f"{exclude_block}\n"
        f"Format STRICT : UNE ligne par monument, sans titre, sans numérotation, sans commentaire :\n"
        f"Nom exact du monument | Ville, Pays | Année | Rôle (Architecte/Ingénieur/Sculpteur/etc.) | Courte description en français (1 phrase courte)\n"
        f"Si tu n'en connais aucun autre réel, réponds simplement : AUCUN"
    )

    budget = 4000 if provider == "openrouter" else 1500
    result = chat_completion(
        api_key, model, prompt,
        provider=provider, max_tokens=budget, temperature=0.3, lab_step=True,
    )
    if not result.get("success"):
        return jsonify({"success": False, "error": result.get("error", "Erreur IA.")})

    reply = (result.get("reply") or "").strip()
    suggestions = [] if reply.upper() == "AUCUN" else parse_discovered_monuments(reply, related, all_monuments)
    suggestions = save_entity_suggestions(conn, "person", person["person_id"], "monument", suggestions)
    for item in suggestions:
        item["ai_lab_url"] = url_for("web.ai_lab", tab="monument", monument=item["query"])
        if item.get("monument_slug"):
            item["monument_url"] = url_for("web.monument_detail", monument_slug=item["monument_slug"])

    return jsonify({
        "success": True,
        "suggestions": suggestions,
        "count": len(suggestions),
    })


@web.route("/relations/suggestions/<int:suggestion_id>/delete", methods=["POST"])
@editor_required
def relation_suggestion_delete(suggestion_id: int) -> Response:
    from .db import get_db
    from .services.relation_service import delete_entity_suggestion

    conn = get_db()
    removed = delete_entity_suggestion(conn, suggestion_id)
    return jsonify({"success": True, "deleted": removed})


@web.route("/cities/<city_slug>/discover-monuments", methods=["POST"])
@editor_required
def city_discover_monuments(city_slug: str) -> Response:
    """Use AI to suggest batches of 10 major monuments for a city (persisted in entity_suggestion)."""
    from .db import get_db
    from .services.ai_service import chat_completion, load_settings, resolve_provider
    from .services.relation_service import (
        get_city_monuments,
        get_entity_suggestions,
        parse_discovered_monuments,
        save_entity_suggestions,
    )

    conn = get_db()
    city = conn.execute(
        "SELECT city_id, city_name, region, country FROM dim_city WHERE city_slug = ?",
        (city_slug,),
    ).fetchone()
    if city is None:
        return jsonify({"success": False, "error": "Ville introuvable."}), 404

    provider = resolve_provider()
    settings = load_settings(provider)
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = (request.form.get("model") or "").strip() or settings.get("model", "gpt-4.1-mini")
    related = get_city_monuments(conn, city["city_id"])
    all_monuments = [
        dict(r) for r in conn.execute(
            "SELECT monument_id, monument_name, monument_slug, construction_year FROM dim_monument ORDER BY monument_name ASC"
        ).fetchall()
    ]
    existing_suggestions = get_entity_suggestions(
        conn, "city", city["city_id"], "monument", related, all_monuments
    )

    exclude_names = [m["monument_name"] for m in related] + [s["name"] for s in existing_suggestions]
    extra_exclude = (request.form.get("exclude") or "").strip()
    if extra_exclude:
        exclude_names.extend(x.strip() for x in extra_exclude.split("||") if x.strip())

    place_label = ", ".join(filter(None, (city["city_name"], city["region"], city["country"])))
    exclude_block = ""
    if exclude_names:
        exclude_block = (
            "\nN'inclus PAS ces monuments déjà présents ou déjà proposés :\n- "
            + "\n- ".join(exclude_names[:80])
            + "\n"
        )

    prompt = (
        f"Liste exactement 10 monuments, bâtiments historiques, gratte-ciel, églises, ponts, gares ou lieux emblématiques "
        f"réels, individuels et parmi les plus importants de {place_label}.\n"
        f"INTERDIT de donner des groupes génériques : chaque ligne doit être UN monument précis et nommé.\n"
        f"{exclude_block}\n"
        f"Format STRICT : UNE ligne par monument, sans titre, sans numérotation, sans commentaire :\n"
        f"Nom exact du monument | {city['city_name']}, {city['country'] or ''} | Année | Catégorie (Gratte-ciel/Église/Pont/Gare/Musée/Monument/etc.) | Courte description en français (1 phrase courte)\n"
        f"Si tu n'en connais aucun autre réel, réponds simplement : AUCUN"
    )

    budget = 4000 if provider == "openrouter" else 1800
    result = chat_completion(
        api_key, model, prompt,
        provider=provider, max_tokens=budget, temperature=0.3, lab_step=True,
    )
    if not result.get("success"):
        return jsonify({"success": False, "error": result.get("error", "Erreur IA.")})

    reply = (result.get("reply") or "").strip()
    suggestions = [] if reply.upper() == "AUCUN" else parse_discovered_monuments(reply, related, all_monuments)
    suggestions = save_entity_suggestions(conn, "city", city["city_id"], "monument", suggestions)
    for item in suggestions:
        item["ai_lab_url"] = url_for("web.ai_lab", tab="monument", monument=item["query"])
        if item.get("monument_slug"):
            item["monument_url"] = url_for("web.monument_detail", monument_slug=item["monument_slug"])

    return jsonify({
        "success": True,
        "suggestions": suggestions,
        "count": len(suggestions),
    })


@web.route("/cities/<city_slug>/discover-persons", methods=["POST"])
@editor_required
def city_discover_persons(city_slug: str) -> Response:
    """Use AI to suggest batches of 10 major historical persons linked to a city (persisted in entity_suggestion)."""
    from .db import get_db
    from .services.ai_service import chat_completion, load_settings, resolve_provider
    from .services.relation_service import (
        get_city_persons,
        get_entity_person_suggestions,
        parse_discovered_persons,
        save_entity_suggestions,
    )

    conn = get_db()
    city = conn.execute(
        "SELECT city_id, city_name, region, country FROM dim_city WHERE city_slug = ?",
        (city_slug,),
    ).fetchone()
    if city is None:
        return jsonify({"success": False, "error": "Ville introuvable."}), 404

    provider = resolve_provider()
    settings = load_settings(provider)
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = (request.form.get("model") or "").strip() or settings.get("model", "gpt-4.1-mini")
    related = get_city_persons(conn, city["city_id"])
    all_persons = [
        dict(r) for r in conn.execute(
            "SELECT person_id, person_name, person_slug, birth_year, death_year FROM dim_person ORDER BY person_name ASC"
        ).fetchall()
    ]
    existing_suggestions = get_entity_person_suggestions(
        conn, "city", city["city_id"], related, all_persons
    )

    exclude_names = [p["person_name"] for p in related] + [s["name"] for s in existing_suggestions]
    extra_exclude = (request.form.get("exclude") or "").strip()
    if extra_exclude:
        exclude_names.extend(x.strip() for x in extra_exclude.split("||") if x.strip())

    place_label = ", ".join(filter(None, (city["city_name"], city["region"], city["country"])))
    exclude_block = ""
    if exclude_names:
        exclude_block = (
            "\nN'inclus PAS ces personnages déjà présents ou déjà proposés :\n- "
            + "\n- ".join(exclude_names[:80])
            + "\n"
        )

    prompt = (
        f"Liste exactement 10 personnages historiques réels et notables (fondateurs, politiciens, architectes, "
        f"scientifiques, artistes, écrivains, explorateurs, bâtisseurs, etc.) fortement liés à {place_label} "
        f"(nés, décédés ou ayant marqué l'histoire de cette ville).\n"
        f"{exclude_block}\n"
        f"Format STRICT : UNE ligne par personnage, sans titre, sans numérotation, sans commentaire :\n"
        f"Nom complet | Années (ex: 1807-1864) | Domaine / Rôle | Lien concret avec {city['city_name']} en français (1 phrase courte)\n"
        f"Si tu n'en connais aucun autre réel, réponds simplement : AUCUN"
    )

    budget = 4000 if provider == "openrouter" else 1800
    result = chat_completion(
        api_key, model, prompt,
        provider=provider, max_tokens=budget, temperature=0.3, lab_step=True,
    )
    if not result.get("success"):
        return jsonify({"success": False, "error": result.get("error", "Erreur IA.")})

    reply = (result.get("reply") or "").strip()
    suggestions = [] if reply.upper() == "AUCUN" else parse_discovered_persons(reply, related, all_persons)
    suggestions = save_entity_suggestions(conn, "city", city["city_id"], "person", suggestions)
    for item in suggestions:
        item["ai_lab_url"] = url_for("web.ai_lab", tab="personnage", person=item["query"])
        if item.get("person_slug"):
            item["person_url"] = url_for("web.person_detail", person_slug=item["person_slug"])

    return jsonify({
        "success": True,
        "suggestions": suggestions,
        "count": len(suggestions),
    })


@web.route("/persons/<person_slug>/discover-events", methods=["POST"])
@editor_required
def person_discover_events(person_slug: str) -> Response:
    """Use AI to discover other real historical events involving this person (persisted in entity_suggestion)."""
    from .db import get_db
    from .services.ai_service import chat_completion, load_settings, resolve_provider
    from .services.person_service import get_person
    from .services.relation_service import (
        get_entity_event_suggestions,
        get_person_events,
        parse_discovered_events,
        save_entity_suggestions,
    )

    conn = get_db()
    person = get_person(conn, person_slug)
    if person is None:
        return jsonify({"success": False, "error": "Personnage introuvable."}), 404

    provider = resolve_provider()
    settings = load_settings(provider)
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})

    model = (request.form.get("model") or "").strip() or settings.get("model", "gpt-4.1-mini")
    related = get_person_events(conn, person["person_id"])
    all_events = [
        dict(r) for r in conn.execute(
            "SELECT event_id, event_name, event_slug, event_year FROM dim_event ORDER BY event_name ASC"
        ).fetchall()
    ]
    existing_suggestions = get_entity_event_suggestions(
        conn, "person", person["person_id"], related, all_events
    )

    exclude_names = [e["event_name"] for e in related] + [s["name"] for s in existing_suggestions]
    extra_exclude = (request.form.get("exclude") or "").strip()
    if extra_exclude:
        exclude_names.extend(x.strip() for x in extra_exclude.split("||") if x.strip())

    years_hint = ""
    if person.get("birth_year") or person.get("death_year"):
        years_hint = f" ({person.get('birth_year') or '?'}–{person.get('death_year') or '?'})"

    exclude_block = ""
    if exclude_names:
        exclude_block = (
            "\nN'inclus PAS ces événements déjà présents ou déjà proposés :\n- "
            + "\n- ".join(exclude_names[:60])
            + "\n"
        )

    prompt = (
        f"Liste entre 6 et 10 événements historiques réels, précis et vérifiables auxquels a participé "
        f"ou qu'a déclenchés {person['person_name']}{years_hint} (batailles, traités, fondations, expéditions, "
        f"missions diplomatiques, crises politiques, découvertes, réformes, etc.).\n"
        f"{exclude_block}\n"
        f"Format STRICT : UNE ligne par événement, sans titre, sans numérotation, sans commentaire :\n"
        f"Nom exact de l'événement | Lieu (Ville, Pays) | Année | Courte description en français (1 phrase courte)\n"
        f"Si tu n'en connais aucun autre réel, réponds simplement : AUCUN"
    )

    budget = 4000 if provider == "openrouter" else 1800
    result = chat_completion(
        api_key, model, prompt,
        provider=provider, max_tokens=budget, temperature=0.3, lab_step=True,
    )
    if not result.get("success"):
        return jsonify({"success": False, "error": result.get("error", "Erreur IA.")})

    reply = (result.get("reply") or "").strip()
    suggestions = [] if reply.upper() == "AUCUN" else parse_discovered_events(reply, related, all_events)
    suggestions = save_entity_suggestions(conn, "person", person["person_id"], "event", suggestions)
    for item in suggestions:
        item["ai_lab_url"] = url_for("web.ai_lab", tab="evenement", event=item["query"])
        if item.get("event_slug"):
            item["event_url"] = url_for("web.event_detail", event_slug=item["event_slug"])

    return jsonify({
        "success": True,
        "suggestions": suggestions,
        "count": len(suggestions),
    })


# ---------------------------------------------------------------------------
# Inventions (patented or habit-changing breakthroughs)
# ---------------------------------------------------------------------------

@web.route("/inventions")
def inventions_list() -> str:
    from .db import get_db
    from .services.invention_service import (
        CATEGORY_EMOJIS,
        CATEGORY_LABELS,
        INVENTION_CATEGORIES,
        PERIOD_OPTIONS,
        get_invention_primary_photo,
        get_inventions_list,
    )

    conn = get_db()
    filters = {
        "category": request.args.get("category", ""),
        "period": request.args.get("period", ""),
        "level": request.args.get("level", ""),
        "search": request.args.get("search", ""),
    }
    view_mode = request.args.get("view", "small").strip().lower()
    if view_mode not in {"large", "medium", "small", "compact"}:
        view_mode = "small"
    inventions = get_inventions_list(conn, filters)
    for inv in inventions:
        inv["primary_photo"] = get_invention_primary_photo(conn, inv["invention_slug"])
    return render_template(
        "web/inventions.html",
        page_title="Inventions",
        inventions=inventions,
        filters=filters,
        view_mode=view_mode,
        categories=INVENTION_CATEGORIES,
        category_labels=CATEGORY_LABELS,
        category_emojis=CATEGORY_EMOJIS,
        period_options=PERIOD_OPTIONS,
    )


@web.route("/inventions/<invention_slug>")
def invention_detail(invention_slug: str) -> str:
    from .db import get_db
    from .services.invention_service import CATEGORY_EMOJIS, CATEGORY_LABELS, get_invention
    from .services.relation_service import PERSON_INVENTION_RELATIONS, get_invention_persons

    conn = get_db()
    invention = get_invention(conn, invention_slug)
    if invention is None:
        flash("Invention introuvable.", "error")
        return redirect(url_for("web.inventions_list"))
    related_persons = get_invention_persons(conn, invention["invention_id"])
    all_persons = [
        dict(r) for r in conn.execute(
            "SELECT person_id, person_name, birth_year, death_year FROM dim_person ORDER BY person_name ASC"
        ).fetchall()
    ]
    return render_template(
        "web/invention_detail.html",
        page_title=invention["invention_name"],
        invention=invention,
        category_labels=CATEGORY_LABELS,
        category_emojis=CATEGORY_EMOJIS,
        related_persons=related_persons,
        all_persons=all_persons,
        person_invention_relations=PERSON_INVENTION_RELATIONS,
    )


def _auto_import_invention_photo(conn, invention_id: int, data: dict) -> str:
    from .services.invention_service import save_invention_photo
    from .services.photo_search import download_validated_image, invention_image

    try:
        if conn.execute("SELECT 1 FROM dim_invention_photo WHERE invention_id=? LIMIT 1", (invention_id,)).fetchone():
            return "existing"
        img = invention_image(
            data["invention_name"],
            inventor=data.get("inventor_text") or "",
            year=data.get("invention_year"),
        )
        if not img:
            return "unmatched"
        dl = download_validated_image(img)
        if not dl:
            return "failed"
        content, ext = dl
        saved = save_invention_photo(
            conn, invention_id, data["invention_slug"], content, f"auto-photo{ext}",
            source_url=img.get("source_page", ""),
            attribution=img.get("title", "Wikipedia/Wikimedia"),
            caption=data["invention_name"], set_primary=True, image_url=img.get("url", ""),
        )
        return "imported" if saved.get("success") else "failed"
    except Exception:
        conn.rollback()
        current_app.logger.exception("Photo import failed for invention %s", invention_id)
        return "failed"


@web.route("/inventions/import", methods=["POST"])
@editor_required
def invention_import() -> Response:
    from .db import get_db
    from .services.invention_service import import_invention, parse_invention_text
    from .services.relation_service import auto_link_person_inventions

    text = request.form.get("invention_text", "").strip()
    if not text:
        return jsonify({"success": False, "error": "Texte vide."})
    try:
        data = parse_invention_text(text)
        data["source_text"] = text
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)})

    conn = get_db()
    try:
        invention_id = import_invention(conn, data)
    except Exception as exc:
        conn.rollback()
        return jsonify({"success": False, "error": f"Erreur BD : {exc}"})

    log_action("import", "invention", data["invention_slug"], f"Invention importée: {data['invention_name']}")
    photo_status = _auto_import_invention_photo(conn, invention_id, data)

    # Optional: auto-generate & import every checked missing inventor in dim_person before linking
    created_persons: list[dict] = []
    raw_auto = (request.form.get("auto_create_inventors") or "").strip()
    if raw_auto:
        try:
            from .services.ai_service import generate_city, load_prompt, load_settings, resolve_provider
            from .services.person_service import import_person, parse_person_text
            from .services.relation_service import _match_person_in_list

            requested_names = [n.strip() for n in raw_auto.split("||") if n.strip()]
            all_persons = [
                dict(r) for r in conn.execute("SELECT person_id, person_name, person_slug FROM dim_person").fetchall()
            ]
            provider = resolve_provider()
            settings = load_settings(provider)
            api_key = settings.get("api_key", "")
            model = (request.form.get("model") or "").strip() or settings.get("model", "gpt-4.1-mini")
            person_prompt = load_prompt("person_data.txt") if api_key else ""

            for inv_name in requested_names[:6]:
                if not api_key or _match_person_in_list(inv_name, all_persons):
                    continue
                try:
                    p_res = generate_city(
                        api_key, model, inv_name, person_prompt,
                        max_tokens=4000, temperature=0.3, provider=provider, lab_step=True,
                    )
                    if p_res.get("success") and p_res.get("reply"):
                        p_data = parse_person_text(p_res["reply"])
                        p_data["source_text"] = p_res["reply"]
                        pid = import_person(conn, p_data)
                        p_photo_status = _auto_import_person_photo(
                            conn, pid, p_data["person_slug"], p_data["person_name"],
                            person_category=p_data.get("person_category") or "",
                            birth_year=p_data.get("birth_year"),
                            birth_country=p_data.get("birth_country") or "",
                        )
                        all_persons.append({
                            "person_id": pid,
                            "person_name": p_data["person_name"],
                            "person_slug": p_data["person_slug"],
                        })
                        log_action("import", "person", p_data["person_slug"],
                                   f"Inventeur auto-importé avec invention: {p_data['person_name']}")
                        created_persons.append({
                            "person_name": p_data["person_name"],
                            "person_slug": p_data["person_slug"],
                            "photo_status": p_photo_status,
                            "redirect": url_for("web.person_detail", person_slug=p_data["person_slug"]),
                        })
                except Exception:
                    conn.rollback()
                    current_app.logger.exception("Auto-create inventor %s failed for invention %s", inv_name, invention_id)
        except Exception:
            conn.rollback()
            current_app.logger.exception("Auto-create inventors failed for invention %s", invention_id)

    try:
        auto_link_person_inventions(conn, invention_id=invention_id)
    except Exception:
        pass
    return jsonify({
        "success": True,
        "invention_name": data["invention_name"],
        "invention_slug": data["invention_slug"],
        "invention_id": invention_id,
        "photo_status": photo_status,
        "created_persons": created_persons,
        "redirect": url_for("web.invention_detail", invention_slug=data["invention_slug"]),
    })


@web.route("/inventions/<invention_slug>/delete", methods=["POST"])
@editor_required
def invention_delete(invention_slug: str) -> Response:
    from .db import get_db
    from .services.invention_service import delete_invention, get_invention

    conn = get_db()
    inv = get_invention(conn, invention_slug)
    if inv is None:
        flash("Invention introuvable.", "error")
        return redirect(url_for("web.inventions_list"))
    delete_invention(conn, inv["invention_id"])
    log_action("delete", "invention", invention_slug, f"Invention '{inv['invention_name']}' supprimée")
    flash(f"Invention « {inv['invention_name']} » supprimée.", "success")
    return redirect(url_for("web.inventions_list"))


@web.route("/inventions/<invention_slug>/patents/add", methods=["POST"])
@editor_required
def invention_patent_add(invention_slug: str) -> Response:
    from .db import get_db
    from .services.invention_service import add_invention_patent, get_invention

    conn = get_db()
    inv = get_invention(conn, invention_slug)
    if inv is None:
        return jsonify({"success": False, "error": "Invention introuvable."}), 404
    try:
        pid = add_invention_patent(
            conn, inv["invention_id"],
            request.form.get("patent_number", ""),
            patent_office=request.form.get("patent_office", ""),
            patent_date=request.form.get("patent_date", ""),
            patent_title=request.form.get("patent_title", ""),
            patent_url=request.form.get("patent_url", ""),
            notes=request.form.get("notes", ""),
        )
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    return jsonify({"success": True, "patent_id": pid})


@web.route("/inventions/<invention_slug>/patents/<int:patent_id>/delete", methods=["POST"])
@editor_required
def invention_patent_delete(invention_slug: str, patent_id: int) -> Response:
    from .db import get_db
    from .services.invention_service import delete_invention_patent

    conn = get_db()
    return jsonify({"success": True, "deleted": delete_invention_patent(conn, patent_id)})


@web.route("/inventions/<invention_slug>/photos/upload", methods=["POST"])
@editor_required
def invention_photo_upload(invention_slug: str) -> Response:
    from .db import get_db
    from .services.invention_service import get_invention, save_invention_photo

    conn = get_db()
    inv = get_invention(conn, invention_slug)
    if inv is None:
        return jsonify({"success": False, "error": "Invention introuvable."})
    file = request.files.get("photo")
    if not file or not file.filename:
        return jsonify({"success": False, "error": "Aucun fichier sélectionné."})
    result = save_invention_photo(
        conn, inv["invention_id"], invention_slug, file.read(), file.filename,
        source_url=request.form.get("source_url", ""),
        attribution=request.form.get("attribution", ""),
        caption=request.form.get("caption", ""),
        set_primary=request.form.get("set_primary") == "on",
    )
    return jsonify(result)


@web.route("/inventions/<invention_slug>/photos/<int:photo_id>/delete", methods=["POST"])
@editor_required
def invention_photo_delete(invention_slug: str, photo_id: int) -> Response:
    from .db import get_db
    from .services.invention_service import delete_invention_photo

    conn = get_db()
    delete_invention_photo(conn, photo_id, invention_slug)
    return jsonify({"success": True})


@web.route("/inventions/<invention_slug>/photos/<int:photo_id>/primary", methods=["POST"])
@editor_required
def invention_photo_primary(invention_slug: str, photo_id: int) -> Response:
    from .db import get_db
    from .services.invention_service import get_invention, set_invention_photo_primary

    conn = get_db()
    inv = get_invention(conn, invention_slug)
    if inv is None:
        return jsonify({"success": False, "error": "Invention introuvable."})
    set_invention_photo_primary(conn, photo_id, inv["invention_id"])
    return jsonify({"success": True})


@web.route("/inventions/<invention_slug>/photos/search")
def invention_photo_search(invention_slug: str) -> Response:
    from .db import get_db
    from .services.invention_service import get_invention
    from .services.photo_search import search_entity_gallery

    conn = get_db()
    inv = get_invention(conn, invention_slug)
    if inv is None:
        return jsonify({"error": "Invention introuvable.", "images": []})
    images = search_entity_gallery(
        inv["invention_name"],
        context=(inv.get("inventor_text") or "").split(",")[0].strip(),
        allow_portrait=True,
        lang=request.args.get("lang", "auto"),
        limit=40,
    )
    return jsonify({"images": images})


@web.route("/inventions/<invention_slug>/photos/manual-search")
def invention_photo_manual_search(invention_slug: str) -> Response:
    from .services.photo_search import search_entity_gallery

    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"images": []})
    return jsonify({"images": search_entity_gallery("", query=query, allow_portrait=True, lang=request.args.get("lang", "auto"), limit=40)})


@web.route("/inventions/<invention_slug>/photos/import-web", methods=["POST"])
@editor_required
def invention_photo_import_web(invention_slug: str) -> Response:
    from .db import get_db
    from .services.city_photos import download_web_image
    from .services.invention_service import get_invention, save_invention_photo

    conn = get_db()
    inv = get_invention(conn, invention_slug)
    if inv is None:
        return jsonify({"success": False, "error": "Invention introuvable."})
    payload = request.get_json(silent=True) or {}
    items = payload.get("images", [])
    imported = 0
    for item in items[:15]:
        dl = download_web_image(item.get("url", ""))
        if not dl:
            continue
        file_bytes, ext = dl
        res = save_invention_photo(
            conn, inv["invention_id"], invention_slug, file_bytes, f"web-photo{ext}",
            source_url=item.get("source_page", ""),
            attribution=item.get("title", "Wikipedia/Wikimedia"),
            caption=item.get("caption") or inv["invention_name"],
            image_url=item.get("url", ""),
        )
        if res.get("success"):
            imported += 1
    return jsonify({"success": True, "imported": imported})


@web.route("/ai-lab/suggest-invention", methods=["POST"])
@editor_required
def ai_lab_suggest_invention() -> Response:
    from .db import get_db
    from .services.ai_service import generate_suggestion, load_settings

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})
    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    category = request.form.get("category", "").strip()
    period = request.form.get("period", "").strip()
    conn = get_db()
    existing = [r["invention_name"] for r in conn.execute("SELECT invention_name FROM dim_invention ORDER BY invention_name").fetchall()]
    constraints = []
    if category:
        constraints.append(f"Catégorie : {category}")
    if period:
        constraints.append(f"Période : {period}")
    c_txt = ("\nCritères : " + ", ".join(constraints)) if constraints else ""
    ex_txt = (f"\nInventions déjà dans ma base (NE PAS proposer) : {', '.join(existing[:80])}") if existing else ""
    prompt = (
        f"Suggère UNE invention réelle et notable ayant un brevet officiel ou ayant transformé durablement les habitudes humaines.{c_txt}{ex_txt}\n"
        f"Réponds UNIQUEMENT avec le nom précis de l'invention en français (et le nom de l'inventeur principal entre parenthèses si connu, ex: Dynamite (Alfred Nobel)), sans commentaire."
    )
    result = generate_suggestion(api_key, model, prompt, max_tokens=80, temperature=0.9)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/invention/<invention_slug>")
@editor_required
def ai_lab_refine_invention_data(invention_slug: str) -> Response:
    from .db import get_db
    from .services.invention_service import get_invention

    conn = get_db()
    inv = get_invention(conn, invention_slug)
    if inv is None:
        return jsonify({"success": False, "error": "Invention introuvable."}), 404
    source_text = inv.get("source_text") or (
        f'INVENTION_NAME = "{inv["invention_name"]}"\n'
        f'INVENTION_YEAR = {inv.get("invention_year") or ""}\n'
        f'PERIOD_LABEL = "{inv.get("period_label") or ""}"\n'
        f'INVENTOR = "{inv.get("inventor_text") or ""}"\n'
        f'INVENTION_CATEGORY = "{inv.get("invention_category") or "autre"}"\n'
        f'INVENTION_LEVEL = {inv.get("invention_level") or 2}\n\n'
        f'=== RÉSUMÉ ===\n{inv.get("summary") or ""}\n'
    )
    return jsonify({"success": True, "invention": inv, "source_text": source_text})


@web.route("/ai-lab/refine/invention/synthesize", methods=["POST"])
@editor_required
def ai_lab_refine_invention_synthesize() -> Response:
    from .services.ai_service import generate_city, load_prompt, load_settings

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": "Aucune clé API configurée."})
    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    orig = request.form.get("source_text", "").strip()
    new_text = request.form.get("new_text", "").strip()
    prompt_text = load_prompt("invention_synthesize.txt").replace("{NEW_TEXT}", new_text)
    result = generate_city(api_key, model, orig, prompt_text, max_tokens=4000, temperature=0.2, lab_step=True)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/relations/auto-link-inventions-creations", methods=["POST"])
@editor_required
def relation_auto_link_inventions_creations() -> Response:
    from .db import get_db
    from .services.relation_service import auto_link_person_creations, auto_link_person_inventions

    conn = get_db()
    inv_stats = auto_link_person_inventions(conn)
    cr_stats = auto_link_person_creations(conn)
    total = inv_stats["created"] + cr_stats["created"]
    return jsonify({"success": True, "created": total, "inventions": inv_stats, "creations": cr_stats})


# ---------------------------------------------------------------------------
# Créations (music, albums, books, paintings, sculpture, film, art, etc.)
# ---------------------------------------------------------------------------

@web.route("/creations")
def creations_list() -> str:
    from .db import get_db
    from .services.creation_service import (
        CATEGORY_EMOJIS,
        CATEGORY_LABELS,
        CREATION_CATEGORIES,
        CREATION_SUBCATEGORIES,
        SUBCATEGORY_LABELS,
        get_creation_primary_photo,
        get_creations_list,
    )
    from .services.invention_service import PERIOD_OPTIONS

    conn = get_db()
    filters = {
        "category": request.args.get("category", ""),
        "subcategory": request.args.get("subcategory", ""),
        "period": request.args.get("period", ""),
        "level": request.args.get("level", ""),
        "search": request.args.get("search", ""),
    }
    view_mode = request.args.get("view", "small").strip().lower()
    if view_mode not in {"large", "medium", "small", "compact"}:
        view_mode = "small"
    creations = get_creations_list(conn, filters)
    for cr in creations:
        cr["primary_photo"] = get_creation_primary_photo(conn, cr["creation_slug"])
    return render_template(
        "web/creations.html",
        page_title="Créations",
        creations=creations,
        filters=filters,
        view_mode=view_mode,
        categories=CREATION_CATEGORIES,
        category_labels=CATEGORY_LABELS,
        category_emojis=CATEGORY_EMOJIS,
        subcategories_map=CREATION_SUBCATEGORIES,
        subcategory_labels=SUBCATEGORY_LABELS,
        period_options=PERIOD_OPTIONS,
    )


@web.route("/creations/<creation_slug>")
def creation_detail(creation_slug: str) -> str:
    from .db import get_db
    from .services.creation_service import (
        CATEGORY_EMOJIS,
        CATEGORY_LABELS,
        SUBCATEGORY_LABELS,
        get_creation,
    )
    from .services.relation_service import PERSON_CREATION_RELATIONS, get_creation_persons

    conn = get_db()
    creation = get_creation(conn, creation_slug)
    if creation is None:
        flash("Création introuvable.", "error")
        return redirect(url_for("web.creations_list"))
    related_persons = get_creation_persons(conn, creation["creation_id"])
    all_persons = [
        dict(r) for r in conn.execute(
            "SELECT person_id, person_name, birth_year, death_year FROM dim_person ORDER BY person_name ASC"
        ).fetchall()
    ]
    return render_template(
        "web/creation_detail.html",
        page_title=creation["creation_name"],
        creation=creation,
        category_labels=CATEGORY_LABELS,
        category_emojis=CATEGORY_EMOJIS,
        subcategory_labels=SUBCATEGORY_LABELS,
        related_persons=related_persons,
        all_persons=all_persons,
        person_creation_relations=PERSON_CREATION_RELATIONS,
    )


def _auto_import_creation_photo(conn, creation_id: int, data: dict) -> str:
    from .services.creation_service import save_creation_photo
    from .services.photo_search import creation_image, download_validated_image

    try:
        if conn.execute("SELECT 1 FROM dim_creation_photo WHERE creation_id=? LIMIT 1", (creation_id,)).fetchone():
            return "existing"
        img = creation_image(
            data["creation_name"],
            creator=data.get("creator_text") or "",
            category=data.get("creation_category") or "",
            year=data.get("creation_year"),
        )
        if not img:
            return "unmatched"
        dl = download_validated_image(img)
        if not dl:
            return "failed"
        content, ext = dl
        saved = save_creation_photo(
            conn, creation_id, data["creation_slug"], content, f"auto-photo{ext}",
            source_url=img.get("source_page", ""),
            attribution=img.get("title", "Wikipedia/Wikimedia"),
            caption=data["creation_name"], set_primary=True, image_url=img.get("url", ""),
        )
        return "imported" if saved.get("success") else "failed"
    except Exception:
        conn.rollback()
        current_app.logger.exception("Photo import failed for creation %s", creation_id)
        return "failed"


@web.route("/creations/import", methods=["POST"])
@editor_required
def creation_import() -> Response:
    from .db import get_db
    from .services.creation_service import import_creation, parse_creation_text
    from .services.relation_service import auto_link_person_creations

    text = request.form.get("creation_text", "").strip()
    if not text:
        return jsonify({"success": False, "error": "Texte vide."})
    try:
        data = parse_creation_text(text)
        data["source_text"] = text
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)})

    conn = get_db()
    try:
        creation_id = import_creation(conn, data)
    except Exception as exc:
        conn.rollback()
        return jsonify({"success": False, "error": f"Erreur BD : {exc}"})

    log_action("import", "creation", data["creation_slug"], f"Création importée: {data['creation_name']}")
    photo_status = _auto_import_creation_photo(conn, creation_id, data)

    # Optional: auto-generate & import missing creator in dim_person before linking
    created_person = None
    if request.form.get("auto_create_creator") == "on" and data.get("creator_text"):
        try:
            from .services.ai_service import generate_city, load_prompt, load_settings, resolve_provider
            from .services.person_service import import_person, parse_person_text
            from .services.relation_service import _match_person_in_list

            creator_name = (request.form.get("creator_override") or data["creator_text"].split(",")[0]).strip()
            all_persons = [
                dict(r) for r in conn.execute("SELECT person_id, person_name, person_slug FROM dim_person").fetchall()
            ]
            if creator_name and not _match_person_in_list(creator_name, all_persons):
                provider = resolve_provider()
                settings = load_settings(provider)
                api_key = settings.get("api_key", "")
                model = (request.form.get("model") or "").strip() or settings.get("model", "gpt-4.1-mini")
                if api_key:
                    p_res = generate_city(
                        api_key, model, creator_name, load_prompt("person_data.txt"),
                        max_tokens=4000, temperature=0.3, provider=provider, lab_step=True,
                    )
                    if p_res.get("success") and p_res.get("reply"):
                        p_data = parse_person_text(p_res["reply"])
                        p_data["source_text"] = p_res["reply"]
                        pid = import_person(conn, p_data)
                        p_photo_status = _auto_import_person_photo(
                            conn, pid, p_data["person_slug"], p_data["person_name"],
                            person_category=p_data.get("person_category") or "",
                            birth_year=p_data.get("birth_year"),
                            birth_country=p_data.get("birth_country") or "",
                        )
                        log_action("import", "person", p_data["person_slug"],
                                   f"Créateur auto-importé avec création: {p_data['person_name']}")
                        created_person = {
                            "person_name": p_data["person_name"],
                            "person_slug": p_data["person_slug"],
                            "photo_status": p_photo_status,
                            "redirect": url_for("web.person_detail", person_slug=p_data["person_slug"]),
                        }
        except Exception:
            conn.rollback()
            current_app.logger.exception("Auto-create person failed for creation %s", creation_id)

    try:
        auto_link_person_creations(conn, creation_id=creation_id)
    except Exception:
        pass
    # Auto-resolve IMSLP public domain score via Wikidata P839 for musical creations
    if data.get("creation_category") == "musique":
        try:
            existing_imslp = conn.execute(
                "SELECT 1 FROM dim_creation_score WHERE creation_id = ? AND score_source = 'IMSLP' LIMIT 1",
                (creation_id,),
            ).fetchone()
            if not existing_imslp:
                from .services.creation_service import add_creation_score, resolve_imslp_score
                imslp = resolve_imslp_score(data["creation_name"], data.get("creator_text") or "")
                if imslp:
                    add_creation_score(conn, creation_id, data["creation_slug"], **imslp)
        except Exception:
            pass
    return jsonify({
        "success": True,
        "creation_name": data["creation_name"],
        "creation_slug": data["creation_slug"],
        "creation_id": creation_id,
        "photo_status": photo_status,
        "created_person": created_person,
        "redirect": url_for("web.creation_detail", creation_slug=data["creation_slug"]),
    })


@web.route("/creations/<creation_slug>/delete", methods=["POST"])
@editor_required
def creation_delete(creation_slug: str) -> Response:
    from .db import get_db
    from .services.creation_service import delete_creation, get_creation

    conn = get_db()
    cr = get_creation(conn, creation_slug)
    if cr is None:
        flash("Création introuvable.", "error")
        return redirect(url_for("web.creations_list"))
    delete_creation(conn, cr["creation_id"])
    log_action("delete", "creation", creation_slug, f"Création '{cr['creation_name']}' supprimée")
    flash(f"Création « {cr['creation_name']} » supprimée.", "success")
    return redirect(url_for("web.creations_list"))


@web.route("/creations/<creation_slug>/scores/add", methods=["POST"])
@editor_required
def creation_score_add(creation_slug: str) -> Response:
    from .db import get_db
    from .services.creation_service import add_creation_score, get_creation

    conn = get_db()
    cr = get_creation(conn, creation_slug)
    if cr is None:
        return jsonify({"success": False, "error": "Création introuvable."}), 404

    pdf_file = request.files.get("pdf_file")
    pdf_bytes = pdf_file.read() if (pdf_file and pdf_file.filename) else None
    pdf_name = pdf_file.filename if (pdf_file and pdf_file.filename) else ""
    try:
        sid = add_creation_score(
            conn, cr["creation_id"], creation_slug,
            score_title=request.form.get("score_title", ""),
            score_source=request.form.get("score_source", "Autre"),
            score_url=request.form.get("score_url", ""),
            pdf_bytes=pdf_bytes,
            pdf_original_name=pdf_name,
            abc_notation=request.form.get("abc_notation", ""),
            notes=request.form.get("notes", ""),
        )
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    return jsonify({"success": True, "score_id": sid})


@web.route("/creations/<creation_slug>/scores/<int:score_id>/delete", methods=["POST"])
@editor_required
def creation_score_delete(creation_slug: str, score_id: int) -> Response:
    from .db import get_db
    from .services.creation_service import delete_creation_score

    conn = get_db()
    return jsonify({"success": True, "deleted": delete_creation_score(conn, score_id, creation_slug)})


@web.route("/creations/<creation_slug>/scores/find-imslp", methods=["POST"])
@editor_required
def creation_score_find_imslp(creation_slug: str) -> Response:
    from .db import get_db
    from .services.creation_service import add_creation_score, get_creation, resolve_imslp_score

    conn = get_db()
    cr = get_creation(conn, creation_slug)
    if cr is None:
        return jsonify({"success": False, "error": "Création introuvable."}), 404

    found = resolve_imslp_score(cr["creation_name"], cr.get("creator_text") or "")
    if not found:
        return jsonify({"success": False, "error": "Aucune page IMSLP (Wikidata P839) trouvée pour cette œuvre."})

    existing = conn.execute(
        "SELECT score_id FROM dim_creation_score WHERE creation_id = ? AND score_url = ? LIMIT 1",
        (cr["creation_id"], found["score_url"]),
    ).fetchone()
    if existing:
        return jsonify({"success": True, "already_exists": True, "score_url": found["score_url"]})

    sid = add_creation_score(conn, cr["creation_id"], creation_slug, **found)
    return jsonify({"success": True, "score_id": sid, "score_url": found["score_url"]})


@web.route("/creations/<creation_slug>/photos/upload", methods=["POST"])
@editor_required
def creation_photo_upload(creation_slug: str) -> Response:
    from .db import get_db
    from .services.creation_service import get_creation, save_creation_photo

    conn = get_db()
    cr = get_creation(conn, creation_slug)
    if cr is None:
        return jsonify({"success": False, "error": "Création introuvable."})
    file = request.files.get("photo")
    if not file or not file.filename:
        return jsonify({"success": False, "error": "Aucun fichier sélectionné."})
    result = save_creation_photo(
        conn, cr["creation_id"], creation_slug, file.read(), file.filename,
        source_url=request.form.get("source_url", ""),
        attribution=request.form.get("attribution", ""),
        caption=request.form.get("caption", ""),
        set_primary=request.form.get("set_primary") == "on",
    )
    return jsonify(result)


@web.route("/creations/<creation_slug>/photos/<int:photo_id>/delete", methods=["POST"])
@editor_required
def creation_photo_delete(creation_slug: str, photo_id: int) -> Response:
    from .db import get_db
    from .services.creation_service import delete_creation_photo

    conn = get_db()
    delete_creation_photo(conn, photo_id, creation_slug)
    return jsonify({"success": True})


@web.route("/creations/<creation_slug>/photos/<int:photo_id>/primary", methods=["POST"])
@editor_required
def creation_photo_primary(creation_slug: str, photo_id: int) -> Response:
    from .db import get_db
    from .services.creation_service import get_creation, set_creation_photo_primary

    conn = get_db()
    cr = get_creation(conn, creation_slug)
    if cr is None:
        return jsonify({"success": False, "error": "Création introuvable."})
    set_creation_photo_primary(conn, photo_id, cr["creation_id"])
    return jsonify({"success": True})


@web.route("/creations/<creation_slug>/photos/search")
def creation_photo_search(creation_slug: str) -> Response:
    from .db import get_db
    from .services.creation_service import get_creation
    from .services.photo_search import search_entity_gallery

    conn = get_db()
    cr = get_creation(conn, creation_slug)
    if cr is None:
        return jsonify({"error": "Création introuvable.", "images": []})
    images = search_entity_gallery(
        cr["creation_name"],
        context=(cr.get("creator_text") or "").split(",")[0].strip(),
        allow_portrait=True,
        lang=request.args.get("lang", "auto"),
        limit=40,
    )
    return jsonify({"images": images})


@web.route("/creations/<creation_slug>/photos/manual-search")
def creation_photo_manual_search(creation_slug: str) -> Response:
    from .services.photo_search import search_entity_gallery

    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"images": []})
    return jsonify({"images": search_entity_gallery("", query=query, allow_portrait=True, lang=request.args.get("lang", "auto"), limit=40)})


@web.route("/creations/<creation_slug>/photos/import-web", methods=["POST"])
@editor_required
def creation_photo_import_web(creation_slug: str) -> Response:
    from .db import get_db
    from .services.city_photos import download_web_image
    from .services.creation_service import get_creation, save_creation_photo

    conn = get_db()
    cr = get_creation(conn, creation_slug)
    if cr is None:
        return jsonify({"success": False, "error": "Création introuvable."})
    payload = request.get_json(silent=True) or {}
    items = payload.get("images", [])
    imported = 0
    for item in items[:15]:
        dl = download_web_image(item.get("url", ""))
        if not dl:
            continue
        file_bytes, ext = dl
        res = save_creation_photo(
            conn, cr["creation_id"], creation_slug, file_bytes, f"web-photo{ext}",
            source_url=item.get("source_page", ""),
            attribution=item.get("title", "Wikipedia/Wikimedia"),
            caption=item.get("caption") or cr["creation_name"],
            image_url=item.get("url", ""),
        )
        if res.get("success"):
            imported += 1
    return jsonify({"success": True, "imported": imported})


@web.route("/ai-lab/check-person")
@editor_required
def ai_lab_check_person() -> Response:
    """Check whether one (`?name=...`) or several (`?names=A||B`) persons already exist in dim_person."""
    from .db import get_db
    from .services.relation_service import _match_person_in_list

    raw_multi = (request.args.get("names") or "").strip()
    conn = get_db()
    all_persons = [
        dict(r) for r in conn.execute("SELECT person_id, person_name, person_slug FROM dim_person").fetchall()
    ]

    if raw_multi:
        results = []
        seen: set[str] = set()
        for raw_n in raw_multi.split("||"):
            n = raw_n.strip()
            if len(n) < 2 or n.casefold() in seen:
                continue
            seen.add(n.casefold())
            m = _match_person_in_list(n, all_persons)
            if m:
                results.append({
                    "exists": True, "name": n,
                    "person_name": m["person_name"], "person_slug": m["person_slug"],
                    "person_url": url_for("web.person_detail", person_slug=m["person_slug"]),
                })
            else:
                results.append({"exists": False, "name": n})
        return jsonify({"results": results})

    name = (request.args.get("name") or "").strip()
    if not name or len(name) < 2:
        return jsonify({"exists": False, "name": name})
    match = _match_person_in_list(name, all_persons)
    if match:
        return jsonify({
            "exists": True,
            "name": name,
            "person_name": match["person_name"],
            "person_slug": match["person_slug"],
            "person_url": url_for("web.person_detail", person_slug=match["person_slug"]),
        })
    return jsonify({"exists": False, "name": name})


@web.route("/ai-lab/suggest-creation", methods=["POST"])
@editor_required
def ai_lab_suggest_creation() -> Response:
    from .db import get_db
    from .services.ai_service import generate_suggestion, load_settings

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": f"Aucune clé API {settings.get('provider_label', 'IA')} configurée."})
    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    category = request.form.get("category", "").strip()
    subcategory = request.form.get("subcategory", "").strip()
    period = request.form.get("period", "").strip()
    creator = request.form.get("creator", "").strip()
    conn = get_db()
    existing = [r["creation_name"] for r in conn.execute("SELECT creation_name FROM dim_creation ORDER BY creation_name").fetchall()]
    constraints = []
    if category:
        constraints.append(f"Catégorie : {category}")
    if subcategory:
        constraints.append(f"Sous-catégorie : {subcategory}")
    if period:
        constraints.append(f"Période : {period}")
    if creator:
        constraints.append(f"Créateur / Artiste : {creator}")
    c_txt = ("\nCritères : " + ", ".join(constraints)) if constraints else ""
    ex_txt = (f"\nCréations déjà dans ma base (NE PAS proposer) : {', '.join(existing[:80])}") if existing else ""
    prompt = (
        f"Suggère UNE création artistique ou culturelle réelle et notable (œuvre musicale, opéra, messe, album, livre, peinture, sculpture, film, etc.).{c_txt}{ex_txt}\n"
        f"Réponds UNIQUEMENT avec le titre précis de l'œuvre (et le nom de l'artiste/compositeur entre parenthèses si utile), sans commentaire."
    )
    result = generate_suggestion(api_key, model, prompt, max_tokens=80, temperature=0.9)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)


@web.route("/ai-lab/refine/creation/<creation_slug>")
@editor_required
def ai_lab_refine_creation_data(creation_slug: str) -> Response:
    from .db import get_db
    from .services.creation_service import get_creation

    conn = get_db()
    cr = get_creation(conn, creation_slug)
    if cr is None:
        return jsonify({"success": False, "error": "Création introuvable."}), 404
    source_text = cr.get("source_text") or (
        f'CREATION_NAME = "{cr["creation_name"]}"\n'
        f'CREATION_YEAR = {cr.get("creation_year") or ""}\n'
        f'PERIOD_LABEL = "{cr.get("period_label") or ""}"\n'
        f'CREATOR = "{cr.get("creator_text") or ""}"\n'
        f'CREATION_CATEGORY = "{cr.get("creation_category") or "autre"}"\n'
        f'CREATION_SUBCATEGORY = "{cr.get("creation_subcategory") or "autre"}"\n'
        f'CREATION_LEVEL = {cr.get("creation_level") or 2}\n\n'
        f'=== RÉSUMÉ ===\n{cr.get("summary") or ""}\n'
    )
    return jsonify({"success": True, "creation": cr, "source_text": source_text})


@web.route("/ai-lab/refine/creation/synthesize", methods=["POST"])
@editor_required
def ai_lab_refine_creation_synthesize() -> Response:
    from .services.ai_service import generate_city, load_prompt, load_settings

    settings = load_settings()
    api_key = settings.get("api_key", "")
    if not api_key:
        return jsonify({"success": False, "error": "Aucune clé API configurée."})
    model = request.form.get("model", "").strip() or settings.get("model", "gpt-4.1-mini")
    orig = request.form.get("source_text", "").strip()
    new_text = request.form.get("new_text", "").strip()
    prompt_text = load_prompt("creation_synthesize.txt").replace("{NEW_TEXT}", new_text)
    result = generate_city(api_key, model, orig, prompt_text, max_tokens=4000, temperature=0.2, lab_step=True)
    if result.get("success"):
        result["tokens_total"] = load_settings().get("tokens_used", 0)
    return jsonify(result)
