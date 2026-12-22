"""Service for inventions: parse, import, CRUD, official patents, periods, photos."""
from __future__ import annotations

import re
import unicodedata
import uuid
from pathlib import Path
from typing import Any

from flask import g


def _current_user_id() -> int | None:
    user = getattr(g, "user", None)
    return user["user_id"] if user else None


PROJECT_ROOT = Path(__file__).resolve().parents[2]
INVENTION_PHOTO_DIR = PROJECT_ROOT / "static" / "images" / "inventions"
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}

PERIOD_OPTIONS: list[tuple[str, str]] = [
    ("Antiquité (< 500)", "Antiquité (< 500)"),
    ("Moyen Âge (500-1499)", "Moyen Âge (500–1499)"),
    ("Renaissance (1500-1599)", "Renaissance (1500–1599)"),
    ("XVIIe siècle (1600-1699)", "XVIIe siècle (1600–1699)"),
    ("XVIIIe siècle (1700-1799)", "XVIIIe siècle (1700–1799)"),
    ("1800-1899", "1800–1899"),
    ("1900-1949", "1900–1949"),
    ("1950-1999", "1950–1999"),
    ("2000+", "2000+"),
]

VALID_PERIOD_KEYS = {k for k, _ in PERIOD_OPTIONS}

INVENTION_CATEGORIES = [
    "transport",
    "energie",
    "communication",
    "medecine",
    "informatique",
    "industrie",
    "agriculture",
    "physique_optique",
    "chimie_materiaux",
    "vie_quotidienne",
    "armement",
    "autre",
]

CATEGORY_LABELS = {
    "transport": "Transport",
    "energie": "Énergie",
    "communication": "Communication",
    "medecine": "Médecine & Santé",
    "informatique": "Informatique & Électronique",
    "industrie": "Industrie & Mécanique",
    "agriculture": "Agriculture",
    "physique_optique": "Physique & Optique",
    "chimie_materiaux": "Chimie & Matériaux",
    "vie_quotidienne": "Vie quotidienne",
    "armement": "Armement & Défense",
    "autre": "Autre",
}

CATEGORY_EMOJIS = {
    "transport": "🚂",
    "energie": "⚡",
    "communication": "📡",
    "medecine": "🩺",
    "informatique": "💻",
    "industrie": "⚙️",
    "agriculture": "🌾",
    "physique_optique": "🔭",
    "chimie_materiaux": "🧪",
    "vie_quotidienne": "🏠",
    "armement": "🛡️",
    "autre": "💡",
}


def slugify(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    normalized = re.sub(r"[^a-zA-Z0-9]+", "-", normalized.strip().lower())
    return normalized.strip("-")


def derive_period_label(year: int | None) -> str:
    """Derive a standardized historical period label from a numeric year."""
    if year is None:
        return ""
    if year < 500:
        return "Antiquité (< 500)"
    if year < 1500:
        return "Moyen Âge (500-1499)"
    if year < 1600:
        return "Renaissance (1500-1599)"
    if year < 1700:
        return "XVIIe siècle (1600-1699)"
    if year < 1800:
        return "XVIIIe siècle (1700-1799)"
    if year < 1900:
        return "1800-1899"
    if year < 1950:
        return "1900-1949"
    if year < 2000:
        return "1950-1999"
    return "2000+"


def normalize_period_label(raw: str | None, year: int | None) -> str:
    val = (raw or "").strip().replace("–", "-")
    if val in VALID_PERIOD_KEYS:
        return val
    return derive_period_label(year)


def build_patent_url(patent_number: str, explicit_url: str = "") -> str:
    """Return explicit official URL or build a direct Google Patents link from a patent code."""
    url = (explicit_url or "").strip()
    if url.startswith(("https://", "http://")):
        return url
    code = re.sub(r"[^A-Za-z0-9]", "", (patent_number or "").strip()).upper()
    if len(code) >= 4:
        return f"https://patents.google.com/patent/{code}"
    return ""


# ---------------------------------------------------------------------------
# Parse AI-generated invention text
# ---------------------------------------------------------------------------

def parse_invention_text(text: str) -> dict[str, Any]:
    """Parse structured AI-generated invention text into a dict."""
    result: dict[str, Any] = {
        "invention_name": "",
        "invention_slug": "",
        "invention_date": None,
        "invention_year": None,
        "period_label": "",
        "inventor_text": None,
        "invention_category": "autre",
        "invention_level": 2,
        "summary": "",
        "description": "",
        "how_it_works": "",
        "impact_society": "",
        "patents": [],
        "locations": [],
    }

    current_section: str | None = None
    section_lines: dict[str, list[str]] = {
        "summary": [],
        "description": [],
        "how_it_works": [],
        "impact_society": [],
        "patents": [],
        "locations": [],
    }

    section_map = {
        "résumé": "summary",
        "resume": "summary",
        "summary": "summary",
        "description": "description",
        "fonctionnement": "how_it_works",
        "how_it_works": "how_it_works",
        "impact": "impact_society",
        "impact_society": "impact_society",
        "brevets": "patents",
        "brevet": "patents",
        "patents": "patents",
        "lieux": "locations",
        "locations": "locations",
    }

    for raw_line in text.splitlines():
        line = raw_line.strip()
        m_sec = re.match(r"^===\s*(.+?)\s*===$", line)
        if m_sec:
            sec_key = section_map.get(m_sec.group(1).strip().lower())
            current_section = sec_key
            continue

        if current_section is not None:
            section_lines[current_section].append(raw_line)
            continue

        if not line or line.startswith("#"):
            continue

        m = re.match(r'^INVENTION_NAME\s*=\s*["\'](.+?)["\']$', line)
        if m:
            result["invention_name"] = m.group(1).strip()
            result["invention_slug"] = slugify(result["invention_name"])
            continue

        m = re.match(r'^INVENTION_DATE\s*=\s*["\']?(.*?)["\']?$', line)
        if m:
            val = m.group(1).strip()
            if val:
                result["invention_date"] = val
            continue

        m = re.match(r"^INVENTION_YEAR\s*=\s*(-?\d+)", line)
        if m:
            result["invention_year"] = int(m.group(1))
            continue

        m = re.match(r'^PERIOD_LABEL\s*=\s*["\']?(.*?)["\']?$', line)
        if m:
            val = m.group(1).strip()
            if val:
                result["period_label"] = val
            continue

        m = re.match(r'^INVENTOR\s*=\s*["\'](.*?)["\']$', line)
        if m:
            val = m.group(1).strip()
            if val:
                result["inventor_text"] = val
            continue

        m = re.match(r"^INVENTION_LEVEL\s*=\s*(\d+)", line)
        if m:
            lvl = int(m.group(1))
            result["invention_level"] = lvl if lvl in (1, 2) else 2
            continue

        m = re.match(r'^INVENTION_CATEGORY\s*=\s*["\'](.+?)["\']$', line)
        if m:
            cat = m.group(1).strip().lower()
            if cat in INVENTION_CATEGORIES:
                result["invention_category"] = cat
            continue

    result["summary"] = "\n".join(section_lines["summary"]).strip()
    result["description"] = "\n".join(section_lines["description"]).strip()
    result["how_it_works"] = "\n".join(section_lines["how_it_works"]).strip()
    result["impact_society"] = "\n".join(section_lines["impact_society"]).strip()

    if result["invention_year"] is None and result["invention_date"]:
        ym = re.match(r"^(-?\d{3,4})", result["invention_date"])
        if ym:
            result["invention_year"] = int(ym.group(1))
    result["period_label"] = normalize_period_label(result["period_label"], result["invention_year"])

    # Parse patents: Number | Office | Date | Title | URL
    for raw in section_lines["patents"]:
        line = raw.strip().lstrip("-•* ").strip()
        if not line or line.lower().startswith("numéro") or line.lower().startswith("aucun"):
            continue
        if "|" in line:
            parts = [p.strip() for p in line.split("|")]
            pnum = parts[0]
            if not pnum or pnum.lower() in ("aucun", "n/a", "-"):
                continue
            poff = parts[1] if len(parts) > 1 else ""
            pdate = parts[2] if len(parts) > 2 else ""
            ptitle = parts[3] if len(parts) > 3 else ""
            purl = parts[4] if len(parts) > 4 else ""
            result["patents"].append({
                "patent_number": pnum,
                "patent_office": poff,
                "patent_date": pdate,
                "patent_title": ptitle,
                "patent_url": build_patent_url(pnum, purl),
            })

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

    if not result["invention_name"]:
        raise ValueError("INVENTION_NAME manquant dans le texte.")
    if len(result["invention_name"]) < 2:
        raise ValueError(f"INVENTION_NAME trop court ({result['invention_name']!r}).")

    return result


# ---------------------------------------------------------------------------
# Import / Upsert & CRUD
# ---------------------------------------------------------------------------

def import_invention(conn: Any, data: dict[str, Any]) -> int:
    """Upsert an invention, its patents, and its locations. Returns invention_id."""
    uid = _current_user_id()
    period_label = normalize_period_label(data.get("period_label"), data.get("invention_year"))
    cursor = conn.execute(
        """INSERT INTO dim_invention
           (invention_name, invention_slug, invention_date, invention_year, period_label,
            inventor_text, invention_category, invention_level,
            summary, description, how_it_works, impact_society, source_text,
            created_by_user_id, updated_by_user_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(invention_slug) DO UPDATE SET
               invention_name = excluded.invention_name,
               invention_date = excluded.invention_date,
               invention_year = excluded.invention_year,
               period_label = excluded.period_label,
               inventor_text = excluded.inventor_text,
               invention_category = excluded.invention_category,
               invention_level = excluded.invention_level,
               summary = excluded.summary,
               description = excluded.description,
               how_it_works = excluded.how_it_works,
               impact_society = excluded.impact_society,
               source_text = excluded.source_text,
               updated_by_user_id = excluded.updated_by_user_id,
               updated_at = CURRENT_TIMESTAMP
           RETURNING invention_id""",
        (
            data["invention_name"], data["invention_slug"],
            data.get("invention_date"), data.get("invention_year"), period_label,
            data.get("inventor_text"), data.get("invention_category", "autre"),
            data.get("invention_level", 2),
            data.get("summary", ""), data.get("description", ""),
            data.get("how_it_works", ""), data.get("impact_society", ""),
            data.get("source_text", ""), uid, uid,
        ),
    )
    invention_id = cursor.fetchone()[0]

    # Replace patents if provided
    if data.get("patents"):
        conn.execute("DELETE FROM dim_invention_patent WHERE invention_id = ?", (invention_id,))
        for pat in data["patents"]:
            conn.execute(
                """INSERT INTO dim_invention_patent
                   (invention_id, patent_number, patent_office, patent_date, patent_title, patent_url, notes)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    invention_id,
                    pat["patent_number"],
                    pat.get("patent_office") or None,
                    pat.get("patent_date") or None,
                    pat.get("patent_title") or None,
                    build_patent_url(pat["patent_number"], pat.get("patent_url", "")) or None,
                    pat.get("notes") or None,
                ),
            )

    # Replace locations
    conn.execute("DELETE FROM dim_invention_location WHERE invention_id = ?", (invention_id,))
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
            """INSERT INTO dim_invention_location (invention_id, city_id, region, country, role)
               VALUES (?, ?, ?, ?, ?)""",
            (invention_id, city_id, loc.get("region"), loc.get("country"), loc.get("role", "primary")),
        )

    conn.commit()
    return invention_id


def add_invention_patent(
    conn: Any,
    invention_id: int,
    patent_number: str,
    *,
    patent_office: str = "",
    patent_date: str = "",
    patent_title: str = "",
    patent_url: str = "",
    notes: str = "",
) -> int:
    patent_number = (patent_number or "").strip()
    if not patent_number:
        raise ValueError("Numéro de brevet requis.")
    url = build_patent_url(patent_number, patent_url)
    cur = conn.execute(
        """INSERT INTO dim_invention_patent
           (invention_id, patent_number, patent_office, patent_date, patent_title, patent_url, notes)
           VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING patent_id""",
        (
            int(invention_id), patent_number,
            patent_office.strip() or None, patent_date.strip() or None,
            patent_title.strip() or None, url or None, notes.strip() or None,
        ),
    )
    pid = cur.fetchone()[0]
    conn.commit()
    return pid


def delete_invention_patent(conn: Any, patent_id: int) -> bool:
    cur = conn.execute("DELETE FROM dim_invention_patent WHERE patent_id = ?", (int(patent_id),))
    conn.commit()
    return cur.rowcount > 0


def get_invention(conn: Any, invention_slug: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM dim_invention WHERE invention_slug = ?", (invention_slug,)).fetchone()
    if not row:
        return None
    inv = dict(row)
    inv_id = inv["invention_id"]

    inv["patents"] = [
        dict(p) for p in conn.execute(
            "SELECT * FROM dim_invention_patent WHERE invention_id = ? ORDER BY patent_date ASC NULLS LAST, patent_id ASC",
            (inv_id,),
        ).fetchall()
    ]
    inv["locations"] = [
        dict(l) for l in conn.execute(
            """SELECT il.*, dc.city_name AS matched_city_name, dc.city_slug AS matched_city_slug
               FROM dim_invention_location il
               LEFT JOIN dim_city dc ON dc.city_id = il.city_id
               WHERE il.invention_id = ?
               ORDER BY il.role, il.invention_location_id""",
            (inv_id,),
        ).fetchall()
    ]
    photos = conn.execute(
        "SELECT * FROM dim_invention_photo WHERE invention_id = ? ORDER BY is_primary DESC, photo_order, invention_photo_id",
        (inv_id,),
    ).fetchall()
    inv["photos"] = [
        {**dict(p), "photo_path": f"images/inventions/{invention_slug}/{p['filename']}"}
        for p in photos
    ]
    return inv


def get_inventions_list(conn: Any, filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    sql = (
        "SELECT vs.*, di.created_at AS entity_created_at, di.updated_at AS entity_updated_at"
        " FROM vw_invention_summary vs"
        " LEFT JOIN dim_invention di ON di.invention_id = vs.invention_id"
        " WHERE 1=1"
    )
    params: list[Any] = []
    if filters:
        if filters.get("category"):
            sql += " AND vs.invention_category = ?"
            params.append(filters["category"])
        if filters.get("period"):
            sql += " AND vs.period_label = ?"
            params.append(filters["period"])
        if filters.get("level"):
            sql += " AND vs.invention_level = ?"
            params.append(int(filters["level"]))
        if filters.get("search"):
            sql += (
                " AND (LOWER(vs.invention_name) LIKE LOWER(?)"
                " OR LOWER(COALESCE(vs.inventor_text, '')) LIKE LOWER(?)"
                " OR LOWER(COALESCE(vs.summary, '')) LIKE LOWER(?))"
            )
            q = f"%{filters['search']}%"
            params.extend([q, q, q])
    sql += " ORDER BY vs.invention_year DESC NULLS LAST, vs.invention_name ASC"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def get_invention_primary_photo(conn: Any, invention_slug: str) -> str | None:
    row = conn.execute(
        """SELECT ip.filename FROM dim_invention_photo ip
           JOIN dim_invention i ON i.invention_id = ip.invention_id
           WHERE i.invention_slug = ?
           ORDER BY ip.is_primary DESC, ip.photo_order, ip.invention_photo_id
           LIMIT 1""",
        (invention_slug,),
    ).fetchone()
    return f"images/inventions/{invention_slug}/{row[0]}" if row else None


def delete_invention(conn: Any, invention_id: int) -> None:
    row = conn.execute("SELECT invention_slug FROM dim_invention WHERE invention_id = ?", (invention_id,)).fetchone()
    if row:
        photo_dir = INVENTION_PHOTO_DIR / row[0]
        if photo_dir.exists():
            import shutil
            shutil.rmtree(photo_dir, ignore_errors=True)
    from .relation_service import delete_entity_relations
    delete_entity_relations(conn, "invention", invention_id)
    conn.execute("DELETE FROM dim_invention_patent WHERE invention_id = ?", (invention_id,))
    conn.execute("DELETE FROM dim_invention_photo WHERE invention_id = ?", (invention_id,))
    conn.execute("DELETE FROM dim_invention_location WHERE invention_id = ?", (invention_id,))
    conn.execute("DELETE FROM dim_invention WHERE invention_id = ?", (invention_id,))
    conn.commit()


# ---------------------------------------------------------------------------
# Photos
# ---------------------------------------------------------------------------

def save_invention_photo(
    conn: Any,
    invention_id: int,
    invention_slug: str,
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

    photo_dir = INVENTION_PHOTO_DIR / invention_slug
    photo_dir.mkdir(parents=True, exist_ok=True)
    unique_name = f"{uuid.uuid4().hex[:12]}{suffix}"
    dest = photo_dir / unique_name
    dest.write_bytes(file_bytes)
    from app.services.city_photos import generate_thumbnail
    generate_thumbnail(dest)

    if set_primary:
        conn.execute("UPDATE dim_invention_photo SET is_primary = FALSE WHERE invention_id = ?", (invention_id,))

    max_order = conn.execute(
        "SELECT COALESCE(MAX(photo_order), -1) FROM dim_invention_photo WHERE invention_id = ?",
        (invention_id,),
    ).fetchone()[0]
    existing_count = conn.execute(
        "SELECT COUNT(*) FROM dim_invention_photo WHERE invention_id = ?",
        (invention_id,),
    ).fetchone()[0]
    if existing_count == 0:
        set_primary = True

    cursor = conn.execute(
        """INSERT INTO dim_invention_photo
           (invention_id, filename, caption, source_url, attribution, is_primary, photo_order, image_url)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING invention_photo_id""",
        (invention_id, unique_name, caption, source_url, attribution, bool(set_primary), max_order + 1, image_url),
    )
    photo_id = cursor.fetchone()[0]
    conn.commit()
    return {
        "success": True,
        "photo_id": photo_id,
        "filename": unique_name,
        "photo_path": f"images/inventions/{invention_slug}/{unique_name}",
    }


def delete_invention_photo(conn: Any, invention_photo_id: int, invention_slug: str) -> None:
    row = conn.execute(
        "SELECT filename, is_primary, invention_id FROM dim_invention_photo WHERE invention_photo_id = ?",
        (invention_photo_id,),
    ).fetchone()
    if not row:
        return
    filepath = INVENTION_PHOTO_DIR / invention_slug / row["filename"]
    if filepath.exists():
        filepath.unlink()
    was_primary = row["is_primary"]
    invention_id = row["invention_id"]
    conn.execute("DELETE FROM dim_invention_photo WHERE invention_photo_id = ?", (invention_photo_id,))
    if was_primary:
        nxt = conn.execute(
            "SELECT invention_photo_id FROM dim_invention_photo WHERE invention_id = ? ORDER BY photo_order, invention_photo_id LIMIT 1",
            (invention_id,),
        ).fetchone()
        if nxt:
            conn.execute("UPDATE dim_invention_photo SET is_primary = TRUE WHERE invention_photo_id = ?", (nxt[0],))
    conn.commit()


def set_invention_photo_primary(conn: Any, invention_photo_id: int, invention_id: int) -> None:
    conn.execute("UPDATE dim_invention_photo SET is_primary = FALSE WHERE invention_id = ?", (invention_id,))
    conn.execute("UPDATE dim_invention_photo SET is_primary = TRUE WHERE invention_photo_id = ?", (invention_photo_id,))
    conn.commit()
