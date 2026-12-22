"""Service for cultural/artistic creations: parse, import, CRUD, categories/subcategories, albums/tracks, periods, photos."""
from __future__ import annotations

import re
import unicodedata
import uuid
from pathlib import Path
from typing import Any

from flask import g

from .invention_service import PERIOD_OPTIONS, normalize_period_label


def _current_user_id() -> int | None:
    user = getattr(g, "user", None)
    return user["user_id"] if user else None


PROJECT_ROOT = Path(__file__).resolve().parents[2]
CREATION_PHOTO_DIR = PROJECT_ROOT / "static" / "images" / "creations"
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}

CREATION_CATEGORIES = [
    "musique",
    "livre",
    "peinture",
    "sculpture",
    "film",
    "art_general",
    "theatre",
    "photographie",
    "bande_dessinee",
    "jeu_video",
    "autre",
]

CATEGORY_LABELS = {
    "musique": "Musique",
    "livre": "Livre & Littérature",
    "peinture": "Peinture",
    "sculpture": "Sculpture",
    "film": "Film & Cinéma",
    "art_general": "Art général",
    "theatre": "Théâtre & Spectacle",
    "photographie": "Photographie",
    "bande_dessinee": "Bande dessinée & Manga",
    "jeu_video": "Jeu vidéo",
    "autre": "Autre",
}

CATEGORY_EMOJIS = {
    "musique": "🎵",
    "livre": "📚",
    "peinture": "🖼️",
    "sculpture": "🗿",
    "film": "🎬",
    "art_general": "🎨",
    "theatre": "🎭",
    "photographie": "📷",
    "bande_dessinee": "💬",
    "jeu_video": "🎮",
    "autre": "✨",
}

CREATION_SUBCATEGORIES: dict[str, list[tuple[str, str]]] = {
    "musique": [
        ("opera", "Opéra"),
        ("messe", "Messe / Musique sacrée"),
        ("symphonie", "Symphonie"),
        ("concerto", "Concerto"),
        ("sonate", "Sonate"),
        ("oratorio", "Oratorio / Cantate"),
        ("musique_chambre", "Musique de chambre"),
        ("album", "Album d'artiste / LP"),
        ("chanson", "Chanson / Single"),
        ("ballet", "Ballet"),
        ("musique_film", "Musique de film"),
        ("jazz", "Jazz / Blues"),
        ("rock_pop", "Rock / Pop / Électro"),
        ("autre", "Autre"),
    ],
    "livre": [
        ("roman", "Roman"),
        ("essai", "Essai"),
        ("poesie", "Poésie"),
        ("philosophie", "Philosophie"),
        ("traite_scientifique", "Traité scientifique"),
        ("biographie", "Biographie / Mémoires"),
        ("theatre_texte", "Texte de théâtre"),
        ("nouvelle", "Nouvelle / Conte"),
        ("autre", "Autre"),
    ],
    "peinture": [
        ("huile", "Peinture à l'huile"),
        ("fresque", "Fresque"),
        ("aquarelle", "Aquarelle / Gouache"),
        ("gravure_estampe", "Gravure / Estampe"),
        ("portrait", "Portrait"),
        ("paysage", "Paysage"),
        ("mural", "Peinture murale"),
        ("autre", "Autre"),
    ],
    "sculpture": [
        ("statue", "Statue"),
        ("bas_relief", "Bas-relief"),
        ("buste", "Buste"),
        ("installation", "Installation"),
        ("fontaine", "Fontaine sculptée"),
        ("autre", "Autre"),
    ],
    "film": [
        ("long_metrage", "Long-métrage"),
        ("documentaire", "Documentaire"),
        ("animation", "Film d'animation"),
        ("court_metrage", "Court-métrage"),
        ("serie", "Série télévisée"),
        ("autre", "Autre"),
    ],
    "art_general": [
        ("tapisserie", "Tapisserie"),
        ("vitrail", "Vitrail"),
        ("ceramique", "Céramique / Porcelaine"),
        ("orfevrerie", "Orfèvrerie"),
        ("art_decoratif", "Art décoratif / Design"),
        ("autre", "Autre"),
    ],
    "theatre": [
        ("tragedie", "Tragédie"),
        ("comedie", "Comédie"),
        ("drame", "Drame"),
        ("comedie_musicale", "Comédie musicale"),
        ("autre", "Autre"),
    ],
    "photographie": [
        ("photojournalisme", "Photojournalisme"),
        ("portrait_photo", "Portrait photographique"),
        ("paysage_photo", "Paysage photographique"),
        ("serie_photo", "Série / Livre photo"),
        ("autre", "Autre"),
    ],
    "bande_dessinee": [
        ("album_bd", "Album BD"),
        ("manga", "Manga"),
        ("comics", "Comics"),
        ("serie_bd", "Série BD"),
        ("autre", "Autre"),
    ],
    "jeu_video": [
        ("action_aventure", "Action / Aventure"),
        ("rpg", "Jeu de rôle (RPG)"),
        ("strategie", "Stratégie"),
        ("plateforme", "Plateforme"),
        ("autre", "Autre"),
    ],
    "autre": [("autre", "Autre")],
}

SUBCATEGORY_LABELS: dict[str, str] = {
    sub_key: sub_label
    for subs in CREATION_SUBCATEGORIES.values()
    for sub_key, sub_label in subs
}


def slugify(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    normalized = re.sub(r"[^a-zA-Z0-9]+", "-", normalized.strip().lower())
    return normalized.strip("-")


def normalize_subcategory(category: str, raw_sub: str | None) -> str:
    sub = (raw_sub or "autre").strip().lower()
    valid = {k for k, _ in CREATION_SUBCATEGORIES.get(category, [("autre", "Autre")])}
    return sub if sub in valid else "autre"


# ---------------------------------------------------------------------------
# Parse AI-generated creation text
# ---------------------------------------------------------------------------

def parse_creation_text(text: str) -> dict[str, Any]:
    """Parse structured AI-generated creation text into a dict."""
    result: dict[str, Any] = {
        "creation_name": "",
        "creation_slug": "",
        "creation_date": None,
        "creation_year": None,
        "creation_end_year": None,
        "period_label": "",
        "creator_text": None,
        "creation_category": "autre",
        "creation_subcategory": "autre",
        "movement_style": None,
        "medium_or_format": None,
        "location_kept": None,
        "tracklist_or_parts": "",
        "creation_level": 2,
        "summary": "",
        "description": "",
        "history": "",
        "significance": "",
        "locations": [],
    }

    current_section: str | None = None
    section_lines: dict[str, list[str]] = {
        "summary": [],
        "description": [],
        "history": [],
        "significance": [],
        "tracklist_or_parts": [],
        "locations": [],
    }

    section_map = {
        "résumé": "summary",
        "resume": "summary",
        "summary": "summary",
        "description": "description",
        "histoire": "history",
        "history": "history",
        "signification": "significance",
        "significance": "significance",
        "pistes / parties": "tracklist_or_parts",
        "pistes": "tracklist_or_parts",
        "parties": "tracklist_or_parts",
        "mouvements": "tracklist_or_parts",
        "tracklist": "tracklist_or_parts",
        "lieux": "locations",
        "locations": "locations",
    }

    for raw_line in text.splitlines():
        line = raw_line.strip()
        m_sec = re.match(r"^===\s*(.+?)\s*===$", line)
        if m_sec:
            current_section = section_map.get(m_sec.group(1).strip().lower())
            continue

        if current_section is not None:
            section_lines[current_section].append(raw_line)
            continue

        if not line or line.startswith("#"):
            continue

        m = re.match(r'^CREATION_NAME\s*=\s*["\'](.+?)["\']$', line)
        if m:
            result["creation_name"] = m.group(1).strip()
            result["creation_slug"] = slugify(result["creation_name"])
            continue

        m = re.match(r'^CREATION_DATE\s*=\s*["\']?(.*?)["\']?$', line)
        if m:
            val = m.group(1).strip()
            if val:
                result["creation_date"] = val
            continue

        m = re.match(r"^CREATION_YEAR\s*=\s*(-?\d+)", line)
        if m:
            result["creation_year"] = int(m.group(1))
            continue

        m = re.match(r"^CREATION_END_YEAR\s*=\s*(-?\d+)", line)
        if m:
            result["creation_end_year"] = int(m.group(1))
            continue

        m = re.match(r'^PERIOD_LABEL\s*=\s*["\']?(.*?)["\']?$', line)
        if m:
            val = m.group(1).strip()
            if val:
                result["period_label"] = val
            continue

        m = re.match(r'^CREATOR\s*=\s*["\'](.*?)["\']$', line)
        if m:
            val = m.group(1).strip()
            if val:
                result["creator_text"] = val
            continue

        m = re.match(r'^CREATION_CATEGORY\s*=\s*["\'](.+?)["\']$', line)
        if m:
            cat = m.group(1).strip().lower()
            if cat in CREATION_CATEGORIES:
                result["creation_category"] = cat
            continue

        m = re.match(r'^CREATION_SUBCATEGORY\s*=\s*["\'](.+?)["\']$', line)
        if m:
            result["creation_subcategory"] = m.group(1).strip().lower()
            continue

        m = re.match(r'^MOVEMENT_STYLE\s*=\s*["\'](.*?)["\']$', line)
        if m:
            val = m.group(1).strip()
            if val:
                result["movement_style"] = val
            continue

        m = re.match(r'^MEDIUM_OR_FORMAT\s*=\s*["\'](.*?)["\']$', line)
        if m:
            val = m.group(1).strip()
            if val:
                result["medium_or_format"] = val
            continue

        m = re.match(r'^LOCATION_KEPT\s*=\s*["\'](.*?)["\']$', line)
        if m:
            val = m.group(1).strip()
            if val:
                result["location_kept"] = val
            continue

        m = re.match(r"^CREATION_LEVEL\s*=\s*(\d+)", line)
        if m:
            lvl = int(m.group(1))
            result["creation_level"] = lvl if lvl in (1, 2) else 2
            continue

    result["summary"] = "\n".join(section_lines["summary"]).strip()
    result["description"] = "\n".join(section_lines["description"]).strip()
    result["history"] = "\n".join(section_lines["history"]).strip()
    result["significance"] = "\n".join(section_lines["significance"]).strip()
    track_lines = [
        l.strip() for l in section_lines["tracklist_or_parts"]
        if l.strip() and not l.strip().startswith("(Optionnel")
    ]
    result["tracklist_or_parts"] = "\n".join(track_lines).strip()

    if result["creation_year"] is None and result["creation_date"]:
        ym = re.match(r"^(-?\d{3,4})", result["creation_date"])
        if ym:
            result["creation_year"] = int(ym.group(1))
    result["period_label"] = normalize_period_label(result["period_label"], result["creation_year"])
    result["creation_subcategory"] = normalize_subcategory(result["creation_category"], result["creation_subcategory"])

    # Parse locations
    for raw in section_lines["locations"]:
        line = raw.strip().lstrip("-•* ").strip()
        if not line or "," not in line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 3:
            role = parts[3].lower() if len(parts) >= 4 and parts[3].lower() in ("primary", "secondary") else "primary"
            result["locations"].append({
                "city_name": parts[0],
                "region": parts[1],
                "country": parts[2],
                "role": role,
            })
        elif len(parts) == 2:
            result["locations"].append({
                "city_name": "",
                "region": parts[0],
                "country": parts[1],
                "role": "primary",
            })

    if not result["creation_name"]:
        raise ValueError("CREATION_NAME manquant dans le texte.")
    if len(result["creation_name"]) < 2:
        raise ValueError(f"CREATION_NAME trop court ({result['creation_name']!r}).")

    return result


# ---------------------------------------------------------------------------
# Import / Upsert & CRUD
# ---------------------------------------------------------------------------

def import_creation(conn: Any, data: dict[str, Any]) -> int:
    """Upsert a creation and its locations. Returns creation_id."""
    uid = _current_user_id()
    period_label = normalize_period_label(data.get("period_label"), data.get("creation_year"))
    category = data.get("creation_category", "autre")
    subcategory = normalize_subcategory(category, data.get("creation_subcategory"))
    cursor = conn.execute(
        """INSERT INTO dim_creation
           (creation_name, creation_slug, creation_date, creation_year, creation_end_year,
            period_label, creator_text, creation_category, creation_subcategory,
            movement_style, medium_or_format, location_kept, tracklist_or_parts,
            creation_level, summary, description, history, significance, source_text,
            created_by_user_id, updated_by_user_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(creation_slug) DO UPDATE SET
               creation_name = excluded.creation_name,
               creation_date = excluded.creation_date,
               creation_year = excluded.creation_year,
               creation_end_year = excluded.creation_end_year,
               period_label = excluded.period_label,
               creator_text = excluded.creator_text,
               creation_category = excluded.creation_category,
               creation_subcategory = excluded.creation_subcategory,
               movement_style = excluded.movement_style,
               medium_or_format = excluded.medium_or_format,
               location_kept = excluded.location_kept,
               tracklist_or_parts = excluded.tracklist_or_parts,
               creation_level = excluded.creation_level,
               summary = excluded.summary,
               description = excluded.description,
               history = excluded.history,
               significance = excluded.significance,
               source_text = excluded.source_text,
               updated_by_user_id = excluded.updated_by_user_id,
               updated_at = CURRENT_TIMESTAMP
           RETURNING creation_id""",
        (
            data["creation_name"], data["creation_slug"],
            data.get("creation_date"), data.get("creation_year"), data.get("creation_end_year"),
            period_label, data.get("creator_text"), category, subcategory,
            data.get("movement_style"), data.get("medium_or_format"),
            data.get("location_kept"), data.get("tracklist_or_parts", ""),
            data.get("creation_level", 2),
            data.get("summary", ""), data.get("description", ""),
            data.get("history", ""), data.get("significance", ""),
            data.get("source_text", ""), uid, uid,
        ),
    )
    creation_id = cursor.fetchone()[0]

    conn.execute("DELETE FROM dim_creation_location WHERE creation_id = ?", (creation_id,))
    for loc in data.get("locations", []):
        city_id = None
        if loc.get("city_name"):
            row = conn.execute(
                "SELECT city_id FROM dim_city WHERE LOWER(city_name) = LOWER(?) AND country = ?",
                (loc["city_name"], loc.get("country", "")),
            ).fetchone()
            if row:
                city_id = row[0]
        conn.execute(
            """INSERT INTO dim_creation_location (creation_id, city_id, region, country, role)
               VALUES (?, ?, ?, ?, ?)""",
            (creation_id, city_id, loc.get("region"), loc.get("country"), loc.get("role", "primary")),
        )

    conn.commit()
    return creation_id


def get_creation(conn: Any, creation_slug: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM dim_creation WHERE creation_slug = ?", (creation_slug,)).fetchone()
    if not row:
        return None
    cr = dict(row)
    cr_id = cr["creation_id"]

    cr["locations"] = [
        dict(l) for l in conn.execute(
            """SELECT cl.*, dc.city_name AS matched_city_name, dc.city_slug AS matched_city_slug
               FROM dim_creation_location cl
               LEFT JOIN dim_city dc ON dc.city_id = cl.city_id
               WHERE cl.creation_id = ?
               ORDER BY cl.role, cl.creation_location_id""",
            (cr_id,),
        ).fetchall()
    ]
    photos = conn.execute(
        "SELECT * FROM dim_creation_photo WHERE creation_id = ? ORDER BY is_primary DESC, photo_order, creation_photo_id",
        (cr_id,),
    ).fetchall()
    cr["photos"] = [
        {**dict(p), "photo_path": f"images/creations/{creation_slug}/{p['filename']}"}
        for p in photos
    ]
    cr["track_items"] = [
        re.sub(r"^(?:[-•*]\s+|\d+[.)]\s+)", "", l.strip()).strip()
        for l in (cr.get("tracklist_or_parts") or "").splitlines()
        if l.strip()
    ]
    return cr


def get_creations_list(conn: Any, filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    sql = (
        "SELECT vs.*, dc.created_at AS entity_created_at, dc.updated_at AS entity_updated_at"
        " FROM vw_creation_summary vs"
        " LEFT JOIN dim_creation dc ON dc.creation_id = vs.creation_id"
        " WHERE 1=1"
    )
    params: list[Any] = []
    if filters:
        if filters.get("category"):
            sql += " AND vs.creation_category = ?"
            params.append(filters["category"])
        if filters.get("subcategory"):
            sql += " AND vs.creation_subcategory = ?"
            params.append(filters["subcategory"])
        if filters.get("period"):
            sql += " AND vs.period_label = ?"
            params.append(filters["period"])
        if filters.get("level"):
            sql += " AND vs.creation_level = ?"
            params.append(int(filters["level"]))
        if filters.get("search"):
            sql += (
                " AND (LOWER(vs.creation_name) LIKE LOWER(?)"
                " OR LOWER(COALESCE(vs.creator_text, '')) LIKE LOWER(?)"
                " OR LOWER(COALESCE(vs.movement_style, '')) LIKE LOWER(?)"
                " OR LOWER(COALESCE(vs.summary, '')) LIKE LOWER(?))"
            )
            q = f"%{filters['search']}%"
            params.extend([q, q, q, q])
    sql += " ORDER BY vs.creation_year DESC NULLS LAST, vs.creation_name ASC"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def get_creation_primary_photo(conn: Any, creation_slug: str) -> str | None:
    row = conn.execute(
        """SELECT cp.filename FROM dim_creation_photo cp
           JOIN dim_creation c ON c.creation_id = cp.creation_id
           WHERE c.creation_slug = ?
           ORDER BY cp.is_primary DESC, cp.photo_order, cp.creation_photo_id
           LIMIT 1""",
        (creation_slug,),
    ).fetchone()
    return f"images/creations/{creation_slug}/{row[0]}" if row else None


def delete_creation(conn: Any, creation_id: int) -> None:
    row = conn.execute("SELECT creation_slug FROM dim_creation WHERE creation_id = ?", (creation_id,)).fetchone()
    if row:
        photo_dir = CREATION_PHOTO_DIR / row[0]
        if photo_dir.exists():
            import shutil
            shutil.rmtree(photo_dir, ignore_errors=True)
    from .relation_service import delete_entity_relations
    delete_entity_relations(conn, "creation", creation_id)
    conn.execute("DELETE FROM dim_creation_photo WHERE creation_id = ?", (creation_id,))
    conn.execute("DELETE FROM dim_creation_location WHERE creation_id = ?", (creation_id,))
    conn.execute("DELETE FROM dim_creation WHERE creation_id = ?", (creation_id,))
    conn.commit()


# ---------------------------------------------------------------------------
# Photos
# ---------------------------------------------------------------------------

def save_creation_photo(
    conn: Any,
    creation_id: int,
    creation_slug: str,
    file_bytes: bytes,
    original_filename: str,
    source_url: str = "",
    attribution: str = "",
    caption: str = "",
    set_primary: bool = False,
    image_url: str = "",
) -> dict[str, Any]:
    suffix = Path(original_filename).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        return {"success": False, "error": "Format non supporté. Utilisez JPG, PNG ou WebP."}

    photo_dir = CREATION_PHOTO_DIR / creation_slug
    photo_dir.mkdir(parents=True, exist_ok=True)
    unique_name = f"{uuid.uuid4().hex[:12]}{suffix}"
    dest = photo_dir / unique_name
    dest.write_bytes(file_bytes)
    from app.services.city_photos import generate_thumbnail
    generate_thumbnail(dest)

    if set_primary:
        conn.execute("UPDATE dim_creation_photo SET is_primary = FALSE WHERE creation_id = ?", (creation_id,))

    max_order = conn.execute(
        "SELECT COALESCE(MAX(photo_order), -1) FROM dim_creation_photo WHERE creation_id = ?",
        (creation_id,),
    ).fetchone()[0]
    existing_count = conn.execute(
        "SELECT COUNT(*) FROM dim_creation_photo WHERE creation_id = ?",
        (creation_id,),
    ).fetchone()[0]
    if existing_count == 0:
        set_primary = True

    cursor = conn.execute(
        """INSERT INTO dim_creation_photo
           (creation_id, filename, caption, source_url, attribution, is_primary, photo_order, image_url)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING creation_photo_id""",
        (creation_id, unique_name, caption, source_url, attribution, bool(set_primary), max_order + 1, image_url),
    )
    photo_id = cursor.fetchone()[0]
    conn.commit()
    return {
        "success": True,
        "photo_id": photo_id,
        "filename": unique_name,
        "photo_path": f"images/creations/{creation_slug}/{unique_name}",
    }


def delete_creation_photo(conn: Any, creation_photo_id: int, creation_slug: str) -> None:
    row = conn.execute(
        "SELECT filename, is_primary, creation_id FROM dim_creation_photo WHERE creation_photo_id = ?",
        (creation_photo_id,),
    ).fetchone()
    if not row:
        return
    filepath = CREATION_PHOTO_DIR / creation_slug / row["filename"]
    if filepath.exists():
        filepath.unlink()
    was_primary = row["is_primary"]
    creation_id = row["creation_id"]
    conn.execute("DELETE FROM dim_creation_photo WHERE creation_photo_id = ?", (creation_photo_id,))
    if was_primary:
        nxt = conn.execute(
            "SELECT creation_photo_id FROM dim_creation_photo WHERE creation_id = ? ORDER BY photo_order, creation_photo_id LIMIT 1",
            (creation_id,),
        ).fetchone()
        if nxt:
            conn.execute("UPDATE dim_creation_photo SET is_primary = TRUE WHERE creation_photo_id = ?", (nxt[0],))
    conn.commit()


def set_creation_photo_primary(conn: Any, creation_photo_id: int, creation_id: int) -> None:
    conn.execute("UPDATE dim_creation_photo SET is_primary = FALSE WHERE creation_id = ?", (creation_id,))
    conn.execute("UPDATE dim_creation_photo SET is_primary = TRUE WHERE creation_photo_id = ?", (creation_photo_id,))
    conn.commit()
