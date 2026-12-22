"""Generic entity-to-entity relation service (starting with Person <-> Monument)."""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from flask import g

ENTITY_TYPES = ("person", "monument", "city", "region", "country", "event", "legend", "invention", "creation")

PERSON_MONUMENT_RELATIONS: dict[str, tuple[str, str, str]] = {
    "architect":           ("🏗️", "Architecte", "Architect"),
    "engineer":            ("⚙️", "Ingénieur", "Engineer"),
    "sculptor":            ("🗿", "Sculpteur", "Sculptor"),
    "designer":            ("📐", "Concepteur / Designer", "Designer"),
    "landscape_architect": ("🌳", "Architecte paysagiste", "Landscape architect"),
    "builder":             ("🔨", "Constructeur / Bâtisseur", "Builder"),
    "restorer":            ("🛠️", "Restaurateur", "Restorer"),
    "patron":              ("👑", "Commanditaire / Mécène", "Patron"),
    "associated":          ("🔗", "Associé", "Associated"),
}

PERSON_INVENTION_RELATIONS: dict[str, tuple[str, str, str]] = {
    "inventor":    ("💡", "Inventeur", "Inventor"),
    "co_inventor": ("⚙️", "Co-inventeur", "Co-inventor"),
    "pioneer":     ("🔬", "Pionnier / Précurseur", "Pioneer"),
    "associated":  ("🔗", "Associé", "Associated"),
}

PERSON_CREATION_RELATIONS: dict[str, tuple[str, str, str]] = {
    "composer":   ("🎼", "Compositeur", "Composer"),
    "painter":    ("🖼️", "Peintre", "Painter"),
    "sculptor":   ("🗿", "Sculpteur", "Sculptor"),
    "author":     ("✍️", "Auteur / Écrivain", "Author"),
    "director":   ("🎬", "Réalisateur", "Director"),
    "musician":   ("🎵", "Musicien / Artiste", "Musician / Artist"),
    "performer":  ("🎤", "Interprète", "Performer"),
    "creator":    ("🎨", "Créateur", "Creator"),
    "associated": ("🔗", "Associé", "Associated"),
}

_ALL_REL_META = {**PERSON_MONUMENT_RELATIONS, **PERSON_INVENTION_RELATIONS, **PERSON_CREATION_RELATIONS}
RELATION_EMOJIS = {k: v[0] for k, v in _ALL_REL_META.items()}
RELATION_LABELS_FR = {k: v[1] for k, v in _ALL_REL_META.items()}
RELATION_LABELS_EN = {k: v[2] for k, v in _ALL_REL_META.items()}

_CREATOR_KEYWORDS = (
    "architect", "architecte", "ingenieur", "engineer", "sculpteur", "sculptor",
    "urbaniste", "paysagiste", "batisseur", "constructeur", "builder", "designer",
    "maitre d oeuvre", "maitre doeuvre", "restaurateur",
)

_COMMON_SURNAMES_SKIP = {
    "saint", "sainte", "de", "du", "des", "la", "le", "les", "van", "von", "del",
    "della", "jr", "sr", "ii", "iii", "iv", "fils", "pere", "sons", "brothers",
    "partners", "associates", "company", "firm", "studio", "group",
}


def _current_user_id() -> int | None:
    user = getattr(g, "user", None)
    return user["user_id"] if user else None


def _norm(text: str | None) -> str:
    if not text:
        return ""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", ascii_text.lower()).strip()


def _strip_parens(text: str) -> str:
    return re.sub(r"\s*\([^)]*\)\s*", " ", text or "").strip()


def _word_match(needle: str, haystack: str) -> bool:
    if not needle or not haystack:
        return False
    return bool(re.search(rf"(?:^|\s){re.escape(needle)}(?:\s|$)", haystack))


def _find_person_name_match(person_name: str, text_norm: str) -> re.Match[str] | None:
    """Find a high-confidence mention of person_name (full name, first+last, or first+initial+last) in text_norm."""
    if not text_norm:
        return None
    name_norm = _norm(_strip_parens(person_name))
    parts = [p for p in name_norm.split() if p]
    if len(parts) < 2:
        return None

    first, last = parts[0], parts[-1]
    if last in _COMMON_SURNAMES_SKIP or len(last) < 3:
        return None

    candidates = [name_norm]
    if len(parts) >= 3:
        candidates.append(f"{first} {parts[1][0]} {last}")
        candidates.append(f"{first} {last}")

    for cand in candidates:
        m = re.search(rf"(?:^|\s)({re.escape(cand)})(?:\s|$)", text_norm)
        if m:
            return m
    return None


def _person_matches_architect_field(
    person_name: str,
    architect_field: str,
    person_corpus_norm: str,
    monument_name: str,
) -> bool:
    """Return True when a person reliably matches a monument's architect field."""
    arch_norm = _norm(architect_field)
    if not arch_norm:
        return False

    if _find_person_name_match(person_name, arch_norm):
        return True

    name_norm = _norm(_strip_parens(person_name))
    parts = [p for p in name_norm.split() if p]
    if len(parts) < 2:
        return False
    first, last = parts[0], parts[-1]
    if last in _COMMON_SURNAMES_SKIP or len(last) < 3:
        return False

    # Initial + Last (e.g. "G. B. Post" or "G. Post") confirmed by monument mention or creator profile
    if _word_match(f"{first[0]} {last}", arch_norm) or (
        len(parts) >= 3 and _word_match(f"{first[0]} {parts[1][0]} {last}", arch_norm)
    ):
        mon_clean = _norm(_strip_parens(monument_name))
        if (len(mon_clean) >= 6 and _word_match(mon_clean, person_corpus_norm)) or any(
            kw in person_corpus_norm for kw in _CREATOR_KEYWORDS
        ):
            return True

    # Surname appears in firm/architect string (e.g. "Post & Sons", "Eiffel") AND person's profile names the monument
    if len(last) >= 4 and _word_match(last, arch_norm):
        mon_clean = _norm(_strip_parens(monument_name))
        if len(mon_clean) >= 6 and _word_match(mon_clean, person_corpus_norm):
            return True

    return False


def _person_matches_monument_text(
    person_name: str,
    monument_text_norm: str,
    person_corpus_norm: str,
) -> str | None:
    """Return the local context snippet if a creator is named in a monument's summary/description/history."""
    if not monument_text_norm:
        return None
    m = _find_person_name_match(person_name, monument_text_norm)
    if not m:
        return None
    start = max(0, m.start() - 80)
    end = min(len(monument_text_norm), m.end() + 80)
    snippet = monument_text_norm[start:end]
    # Confirm either the person is a creator OR the local context uses a creator/construction role word
    if any(kw in snippet for kw in _CREATOR_KEYWORDS) or any(kw in person_corpus_norm for kw in _CREATOR_KEYWORDS):
        return snippet
    return None


def _person_mentions_monument_as_creator(
    person_corpus_norm: str,
    person_achievements_norm: str,
    monument_name: str,
    monument_architect: str | None,
) -> bool:
    """Match when monument.architect is empty and a creator's achievements/summary explicitly name the monument."""
    if monument_architect and monument_architect.strip():
        return False
    if not any(kw in person_corpus_norm for kw in _CREATOR_KEYWORDS):
        return False
    mon_clean = _norm(_strip_parens(monument_name))
    mon_words = [w for w in mon_clean.split() if len(w) >= 3]
    if len(mon_clean) < 8 or len(mon_words) < 2:
        return False
    return _word_match(mon_clean, person_achievements_norm)


def _infer_relation_type(
    architect_field: str | None,
    person_corpus_norm: str,
    *,
    local_context_norm: str = "",
) -> str:
    """Infer the most specific creator role from local context, monument.architect, and person's profile."""
    arch_norm = _norm(architect_field)
    for text in (local_context_norm, arch_norm, person_corpus_norm):
        if not text:
            continue
        if "paysagiste" in text or "landscape" in text:
            return "landscape_architect"
        if "sculpteur" in text or "sculptor" in text:
            return "sculptor"
        if "restaurateur" in text or "restoration" in text:
            return "restorer"
        if "ingenieur" in text or "engineer" in text:
            return "engineer"
        if "architecte" in text or "architect" in text:
            return "architect"
        if "constructeur" in text or "batisseur" in text or "builder" in text:
            return "builder"
        if "commanditaire" in text or "mecene" in text or "patron" in text:
            return "patron"
        if "designer" in text or "concepteur" in text:
            return "designer"
    return "architect"


# ---------------------------------------------------------------------------
# Generic CRUD on entity_relation
# ---------------------------------------------------------------------------

def add_relation(
    conn: Any,
    source_type: str,
    source_id: int,
    target_type: str,
    target_id: int,
    relation_type: str = "architect",
    *,
    role_detail: str | None = None,
    source: str = "manual",
) -> dict[str, Any]:
    """Create (or keep existing) typed relation between two entities."""
    if source_type not in ENTITY_TYPES or target_type not in ENTITY_TYPES:
        raise ValueError("Type d'entité invalide.")
    relation_type = (relation_type or "associated").strip().lower()
    if source not in ("auto", "manual"):
        source = "manual"

    uid = _current_user_id()
    cur = conn.execute(
        """INSERT INTO entity_relation
           (source_type, source_id, target_type, target_id, relation_type, role_detail, source, created_by_user_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (source_type, source_id, target_type, target_id, relation_type) DO NOTHING
           RETURNING relation_id""",
        (source_type, int(source_id), target_type, int(target_id), relation_type,
         (role_detail or "").strip() or None, source, uid),
    )
    row = cur.fetchone()
    if row:
        return {"created": True, "relation_id": row[0]}
    existing = conn.execute(
        """SELECT relation_id FROM entity_relation
           WHERE source_type = ? AND source_id = ?
             AND target_type = ? AND target_id = ?
             AND relation_type = ?""",
        (source_type, int(source_id), target_type, int(target_id), relation_type),
    ).fetchone()
    return {"created": False, "relation_id": existing[0] if existing else None}


def delete_relation(conn: Any, relation_id: int) -> bool:
    cur = conn.execute("DELETE FROM entity_relation WHERE relation_id = ?", (int(relation_id),))
    conn.commit()
    return cur.rowcount > 0


def delete_entity_relations(conn: Any, entity_type: str, entity_id: int) -> None:
    """Remove all relations and saved suggestions where the given entity is source or target."""
    conn.execute(
        """DELETE FROM entity_relation
           WHERE (source_type = ? AND source_id = ?)
              OR (target_type = ? AND target_id = ?)""",
        (entity_type, int(entity_id), entity_type, int(entity_id)),
    )
    conn.execute(
        "DELETE FROM entity_suggestion WHERE source_type = ? AND source_id = ?",
        (entity_type, int(entity_id)),
    )


# ---------------------------------------------------------------------------
# Queries for Person <-> Monument views
# ---------------------------------------------------------------------------

def get_person_monuments(conn: Any, person_id: int) -> list[dict[str, Any]]:
    """Return monuments linked to a person (person -> monument), with primary photo."""
    rows = conn.execute(
        """SELECT r.relation_id, r.relation_type, r.role_detail, r.source,
                  m.monument_id, m.monument_name, m.monument_slug,
                  m.construction_year, m.demolition_year, m.monument_category,
                  m.architectural_style,
                  (SELECT mp.filename FROM dim_monument_photo mp
                   WHERE mp.monument_id = m.monument_id
                   ORDER BY mp.is_primary DESC, mp.photo_order ASC, mp.monument_photo_id ASC
                   LIMIT 1) AS photo_filename
           FROM entity_relation r
           JOIN dim_monument m ON m.monument_id = r.target_id
           WHERE r.source_type = 'person' AND r.source_id = ?
             AND r.target_type = 'monument'
           ORDER BY m.construction_year ASC NULLS LAST, m.monument_name ASC""",
        (int(person_id),),
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["photo_path"] = (
            f"images/monuments/{item['monument_slug']}/{item['photo_filename']}"
            if item.get("photo_filename") else None
        )
        item["relation_emoji"] = RELATION_EMOJIS.get(item["relation_type"], "🔗")
        item["relation_label"] = RELATION_LABELS_FR.get(item["relation_type"], item["relation_type"])
        result.append(item)
    return result


def get_monument_persons(conn: Any, monument_id: int) -> list[dict[str, Any]]:
    """Return persons linked to a monument (person -> monument), with primary portrait."""
    rows = conn.execute(
        """SELECT r.relation_id, r.relation_type, r.role_detail, r.source,
                  p.person_id, p.person_name, p.person_slug,
                  p.birth_year, p.death_year, p.person_category,
                  (SELECT pp.filename FROM dim_person_photo pp
                   WHERE pp.person_id = p.person_id
                   ORDER BY pp.is_primary DESC, pp.photo_order ASC, pp.person_photo_id ASC
                   LIMIT 1) AS photo_filename
           FROM entity_relation r
           JOIN dim_person p ON p.person_id = r.source_id
           WHERE r.source_type = 'person'
             AND r.target_type = 'monument' AND r.target_id = ?
           ORDER BY r.relation_type ASC, p.person_name ASC""",
        (int(monument_id),),
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["photo_path"] = (
            f"images/persons/{item['person_slug']}/{item['photo_filename']}"
            if item.get("photo_filename") else None
        )
        item["relation_emoji"] = RELATION_EMOJIS.get(item["relation_type"], "🔗")
        item["relation_label"] = RELATION_LABELS_FR.get(item["relation_type"], item["relation_type"])
        result.append(item)
    return result


# ---------------------------------------------------------------------------
# Automatic first-pass & incremental linking: Person <-> Monument
# ---------------------------------------------------------------------------

def auto_link_person_monuments(
    conn: Any,
    *,
    person_id: int | None = None,
    monument_id: int | None = None,
) -> dict[str, Any]:
    """Automatically link architects/engineers/sculptors in dim_person with monuments in dim_monument.

    Can run across the full DB (default) or scoped to a single newly imported person or monument.
    Idempotent: existing relations are preserved and never duplicated.
    """
    if person_id is not None:
        persons = conn.execute(
            "SELECT person_id, person_name, summary, biography, achievements FROM dim_person WHERE person_id = ?",
            (int(person_id),),
        ).fetchall()
    else:
        persons = conn.execute(
            "SELECT person_id, person_name, summary, biography, achievements FROM dim_person"
        ).fetchall()

    if monument_id is not None:
        monuments = conn.execute(
            "SELECT monument_id, monument_name, architect, summary, description, history FROM dim_monument WHERE monument_id = ?",
            (int(monument_id),),
        ).fetchall()
    else:
        monuments = conn.execute(
            "SELECT monument_id, monument_name, architect, summary, description, history FROM dim_monument"
        ).fetchall()

    if not persons or not monuments:
        return {"created": 0, "matched": 0, "pairs": []}

    # Pre-normalize person text once for fast O(P * M) scanning
    prepared_persons = []
    for p in persons:
        corpus = _norm(" ".join(filter(None, (p["summary"], p["biography"], p["achievements"]))))
        ach_sum = _norm(" ".join(filter(None, (p["summary"], p["achievements"]))))
        prepared_persons.append((p["person_id"], p["person_name"], corpus, ach_sum))

    created = 0
    matched = 0
    pairs: list[dict[str, Any]] = []

    for m in monuments:
        m_id = m["monument_id"]
        m_name = m["monument_name"] or ""
        m_arch = m["architect"] or ""
        m_text = _norm(" ".join(filter(None, (m["summary"], m["description"], m["history"]))))
        for p_id, p_name, p_corpus, p_ach_sum in prepared_persons:
            local_ctx = ""
            is_match = _person_matches_architect_field(p_name, m_arch, p_corpus, m_name)
            if not is_match:
                ctx = _person_matches_monument_text(p_name, m_text, p_corpus)
                if ctx:
                    is_match = True
                    local_ctx = ctx
            if not is_match:
                is_match = _person_mentions_monument_as_creator(p_corpus, p_ach_sum, m_name, m_arch)
            if not is_match:
                continue
            matched += 1
            rel_type = _infer_relation_type(m_arch, p_corpus, local_context_norm=local_ctx)
            res = add_relation(
                conn, "person", p_id, "monument", m_id, rel_type,
                source="auto",
            )
            if res["created"]:
                created += 1
                pairs.append({
                    "person_id": p_id,
                    "person_name": p_name,
                    "monument_id": m_id,
                    "monument_name": m_name,
                    "relation_type": rel_type,
                })

    if created:
        conn.commit()
    return {"created": created, "matched": matched, "pairs": pairs}


def linkify_monument_mentions(text: str, monuments: list[dict[str, Any]], url_builder: Any) -> Any:
    """Safely turn mentions of associated monuments in plain text into links opening in a new tab."""
    from markupsafe import Markup, escape

    if not text or not monuments:
        return escape(text or "")

    # Build candidate phrases (longest first) for each linked monument
    phrases: list[tuple[str, str]] = []
    seen_phrases: set[str] = set()
    for m in monuments:
        name = (m.get("monument_name") or "").strip()
        slug = m.get("monument_slug") or ""
        if not name or not slug:
            continue
        url = url_builder(slug)
        variants = [_strip_parens(name)]
        # Also include parenthetical alternate name ONLY if it contains a distinctive proper name
        # (never generic descriptors like "(bande originale)", "(soundtrack)", "(album)", "(film)")
        for paren in re.findall(r"\(([^)]+)\)", name):
            paren = paren.strip()
            if len(paren) >= 6 and (_semantic_tokens(paren, include_parens=False) - _GENERIC_BUILDING_TOKENS):
                variants.append(paren)
        # Also include shortened variant dropping a middle word like "Assurance" ("Equitable Life Building")
        words = _strip_parens(name).split()
        if len(words) >= 4:
            variants.append(f"{words[0]} {words[1]} {words[-1]}")
        for v in variants:
            v = v.strip()
            key = v.casefold()
            if len(v) >= 6 and key not in seen_phrases:
                seen_phrases.add(key)
                phrases.append((v, url))

    if not phrases:
        return escape(text)

    phrases.sort(key=lambda pair: len(pair[0]), reverse=True)
    url_by_key = {p.casefold(): u for p, u in phrases}
    pattern = re.compile(
        r"(?<!\w)(" + "|".join(re.escape(p) for p, _ in phrases) + r")(?!\w)",
        re.IGNORECASE,
    )

    parts: list[Any] = []
    last = 0
    for match in pattern.finditer(text):
        if match.start() > last:
            parts.append(escape(text[last:match.start()]))
        matched_text = match.group(1)
        href = url_by_key[matched_text.casefold()]
        parts.append(
            Markup('<a href="{href}" target="_blank" rel="noopener" style="text-decoration:underline;font-weight:600;">{label} ↗</a>').format(
                href=href, label=matched_text,
            )
        )
        last = match.end()
    if last < len(text):
        parts.append(escape(text[last:]))
    return Markup("").join(parts)


_ACH_ACTION_PREFIX_RE = re.compile(
    r"^(?:construction|conception|r[ée]alisation|[ée]dification|restauration|cr[ée]ation|agrandissement|ach[èe]vement)\s+"
    r"(?:du|de\s+la|de\s+l['’]|des|d['’])\s*",
    re.IGNORECASE,
)

_ACH_STOPWORDS = {
    "de", "du", "des", "la", "le", "les", "l", "d", "et", "en", "au", "aux", "un", "une", "a",
    "the", "of", "and", "in", "on", "at", "for", "an", "to", "by",
    "actuel", "actuelle", "aujourd", "hui", "ancien", "ancienne", "anciennement",
    "ukraine", "autriche", "croatie", "suisse", "allemagne", "slovaquie", "france",
    "republique", "tcheque", "etats", "unis", "canada", "italie", "espagne", "hongrie",
}

_FR_EN_BUILDING_EQUIV = {
    "residence": "house",
    "maison": "house",
    "manoir": "house",
    "mansion": "house",
    "capitole": "capitol",
    "etat": "state",
    "bourse": "exchange",
    "immeuble": "building",
    "edifice": "building",
    "batiment": "building",
    "cathedrale": "cathedral",
    "eglise": "church",
    "basilique": "basilica",
    "palais": "palace",
    "chateau": "castle",
    "tour": "tower",
    "pont": "bridge",
    "gare": "station",
    "musee": "museum",
    "mairie": "hall",
    "bibliotheque": "library",
    "theatre": "theater",
    "volkstheater": "volkstheater",
    "staatstheater": "staatstheater",
    "opera": "opera",
    "universite": "university",
}


def _extract_achievement_monument_query(item_text: str) -> str:
    """Extract a clean monument + city query from an achievement bullet for AI Lab prefill."""
    head = re.split(r"\s*:\s*", item_text.strip(), maxsplit=1)[0].strip()
    head = _ACH_ACTION_PREFIX_RE.sub("", head).strip()
    # Strip parenthetical year/date ranges like (1875), (1903-1907), (1883, agrandie en 1893)
    head = re.sub(r"\s*\(\s*\d{4}[^)]*\)", "", head).strip()
    head = head.rstrip(".,;–—- ").strip()
    return head[:120]


def _semantic_tokens(text: str, *, include_parens: bool = True) -> set[str]:
    source = text if include_parens else _strip_parens(text)
    out: set[str] = set()
    for w in _norm(source).split():
        if not w or w in _ACH_STOPWORDS:
            continue
        # Ignore 4-digit calendar years, but keep work/opus numbers (e.g. 3, 5, 9, 14, 55, 125, 232)
        if w.isdigit() and len(w) == 4 and (1000 <= int(w) <= 2100):
            continue
        out.add(_FR_EN_BUILDING_EQUIV.get(w, w))
    return out


_WORK_NUM_RE = re.compile(r"\b(?:n[°o]?|no\.?|#)\s*(\d{1,3})\b", re.IGNORECASE)
_OPUS_NUM_RE = re.compile(r"\b(?:op\.?|opus|bwv|kv\.?|k\.?|rv|hob\.?)\s*(\d{1,4})\b", re.IGNORECASE)


def _extract_work_signatures(text: str) -> tuple[set[str], set[str]]:
    """Extract numbered work indices (n° 3, No. 9) and catalog/opus numbers (op. 55, BWV 232)."""
    work_nums = {m.group(1).lstrip("0") or "0" for m in _WORK_NUM_RE.finditer(text or "")}
    opus_nums = {m.group(1).lstrip("0") or "0" for m in _OPUS_NUM_RE.finditer(text or "")}
    return work_nums, opus_nums


_GENERIC_BUILDING_TOKENS = {
    "house", "building", "palace", "justice", "courthouse", "court", "hall", "city",
    "hotel", "ville", "church", "cathedral", "basilica", "chapel", "temple",
    "theater", "opera", "museum", "library", "station", "gare", "bridge", "tower",
    "castle", "capitol", "state", "national", "nationale", "royal", "royale",
    "central", "centrale", "grand", "grande", "old", "new", "vieux", "vieil",
    "nouveau", "nouvelle", "saint", "sainte", "st", "ste", "monument", "memorial",
    "pavillon", "pavilion", "hopital", "hospital", "university", "college", "campus",
    "parc", "park", "square", "place", "bank", "banque", "exchange", "office",
    "center", "centre", "county", "comte", "municipal", "municipale", "public",
    "publique", "federal", "federale",
    # Generic musical / literary / artistic terms (must not match different works alone)
    "symphonie", "symphony", "sonate", "sonata", "concerto", "messe", "mass", "missa",
    "cantate", "cantata", "oratorio", "suite", "prelude", "fugue", "nocturne", "etude",
    "valse", "quatuor", "quartet", "trio", "duo", "op", "opus", "no", "n", "bwv", "kv", "k",
    "mineur", "majeur", "minor", "major", "do", "ut", "re", "mi", "fa", "sol", "si",
    "bemol", "diese", "flat", "sharp", "piano", "violon", "violin", "violoncelle", "cello",
    "orchestre", "orchestra", "choeur", "choir", "pour", "for", "roman", "livre", "book",
    "film", "album", "tome", "volume", "partie", "part", "acte", "act",
    "bande", "originale", "original", "soundtrack", "score", "musique", "music",
    "chanson", "song", "version", "edition", "peinture", "tableau", "sculpture",
}


def _match_monument_by_tokens(
    head_text: str,
    monuments: list[dict[str, Any]],
    *,
    item_years: set[int] | None = None,
) -> dict[str, Any] | None:
    """Flexible bilingual token match between an achievement title and DB monuments/creations."""
    cleaned_head = _ACH_ACTION_PREFIX_RE.sub("", head_text.strip())
    head_tokens = _semantic_tokens(cleaned_head, include_parens=True)
    short_title = re.split(r"[,(]", cleaned_head, maxsplit=1)[0]
    short_tokens = _semantic_tokens(short_title, include_parens=False) or head_tokens
    if len(head_tokens) < 2:
        return None
    head_work_nums, head_opus_nums = _extract_work_signatures(cleaned_head)

    best: tuple[float, dict[str, Any]] | None = None
    for m in monuments:
        mon_name = m.get("monument_name") or ""
        mon_tokens = _semantic_tokens(mon_name, include_parens=True)
        if len(mon_tokens) < 2:
            continue
        # Reject immediately if numbered works or opus/catalog numbers conflict (e.g. Symphonie n° 3 vs n° 9)
        mon_work_nums, mon_opus_nums = _extract_work_signatures(mon_name)
        if head_work_nums and mon_work_nums and not (head_work_nums & mon_work_nums):
            continue
        if head_opus_nums and mon_opus_nums and not (head_opus_nums & mon_opus_nums):
            continue
        common = head_tokens & mon_tokens
        if len(common) < 2:
            continue
        # Must share at least one distinctive proper/location/number token
        if not (common - _GENERIC_BUILDING_TOKENS):
            continue
        mon_recall = len(common) / len(mon_tokens)
        short_precision = len(short_tokens & mon_tokens) / max(len(short_tokens), 1)
        year_val = m.get("construction_year")
        year_match = bool(
            item_years and year_val is not None
            and any(abs(int(year_val) - y) <= 1 for y in item_years)
        )
        matched = (
            mon_recall >= 0.75
            or (len(common) >= 3 and mon_recall >= 0.55)
            or (len(common) >= 2 and short_precision >= 0.65)
            or (len(common) >= 2 and year_match)
        )
        if matched:
            score = mon_recall + short_precision + (len(common) * 0.15) + (0.5 if year_match else 0.0)
            if best is None or score > best[0]:
                best = (score, m)
    return best[1] if best else None


def parse_achievements_items(
    text: str,
    related_monuments: list[dict[str, Any]],
    all_monuments: list[dict[str, Any]],
    url_builder: Any,
) -> list[dict[str, Any]]:
    """Split achievements text into bullet items, linkifying DB monuments and preparing AI Lab queries for missing ones."""
    from markupsafe import Markup, escape

    if not text or not text.strip():
        return []

    raw_items: list[str] = []
    for block in text.splitlines():
        block = block.strip()
        if not block:
            continue
        # Split inline bullets like "... (1912). - Western Union..."
        chunks = re.split(r"(?:^|(?<=[.!?)]\s))[•\-–\*]\s+", block)
        for chunk in chunks:
            cleaned = re.sub(r"^(?:[•\-–\*]\s+|\d+\.\s+)", "", chunk).strip()
            if cleaned:
                raw_items.append(cleaned)

    # Combine related monuments first, then all DB monuments (deduped by slug)
    candidate_monuments: list[dict[str, Any]] = []
    seen_slugs: set[str] = set()
    for m in list(related_monuments or []) + list(all_monuments or []):
        slug = m.get("monument_slug")
        if slug and slug not in seen_slugs:
            seen_slugs.add(slug)
            candidate_monuments.append(m)

    items: list[dict[str, Any]] = []
    for item_text in raw_items:
        linked = linkify_monument_mentions(item_text, candidate_monuments, url_builder)
        in_db = "<a href=" in str(linked)
        if not in_db:
            head_part = re.split(r"\s*:\s*", item_text, maxsplit=1)[0]
            item_years = {int(y) for y in re.findall(r"\b(1\d{3}|20\d{2})\b", head_part)}
            # Prefer related monuments first, then all DB monuments
            matched_mon = (
                _match_monument_by_tokens(head_part, related_monuments or [], item_years=item_years)
                or _match_monument_by_tokens(head_part, candidate_monuments, item_years=item_years)
            )
            if matched_mon and matched_mon.get("monument_slug"):
                in_db = True
                # Keep any leading action prefix ("Conception du ", "Construction du ") as plain text
                prefix_match = _ACH_ACTION_PREFIX_RE.match(item_text)
                prefix = prefix_match.group(0) if prefix_match else ""
                body = item_text[len(prefix):]
                title_match = re.match(r"^([^,:]+?)(?=\s*(?:,|\(\s*\d{4}|:|$))", body)
                link_label = title_match.group(1).strip() if title_match else body.strip()
                rest = body[len(link_label):]
                href = url_builder(matched_mon["monument_slug"])
                linked = Markup(
                    '{prefix}<a href="{href}" target="_blank" rel="noopener" style="text-decoration:underline;font-weight:600;">{label} ↗</a>{rest}'
                ).format(prefix=prefix, href=href, label=link_label, rest=rest)

        ai_query = "" if in_db else _extract_achievement_monument_query(item_text)
        items.append({
            "text": item_text,
            "html": linked if in_db else escape(item_text),
            "in_db": in_db,
            "ai_monument_query": ai_query,
        })
    return items


def parse_discovered_monuments(
    raw_reply: str,
    related_monuments: list[dict[str, Any]],
    all_monuments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Parse AI pipe-separated monument suggestions and cross-check against existing DB monuments.

    Expected line format:
        Nom du monument | Ville, Pays | Année | Rôle | Courte description
    """
    if not raw_reply:
        return []

    related_ids = {m["monument_id"] for m in (related_monuments or []) if m.get("monument_id")}
    results: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for line in raw_reply.splitlines():
        line = re.sub(r"^\s*(?:[-•*]|\d+[.)])\s*", "", line).strip()
        if not line or "|" not in line:
            continue
        parts = [p.strip() for p in line.split("|")]
        name = parts[0].strip("*_ \"'")
        if not name or len(name) < 3 or name.casefold() in ("nom du monument", "monument", "nom"):
            continue
        key = _norm(name)
        if not key or key in seen_names:
            continue
        seen_names.add(key)

        location = parts[1] if len(parts) > 1 else ""
        year = parts[2] if len(parts) > 2 else ""
        role_raw = parts[3] if len(parts) > 3 else ""
        description = parts[4] if len(parts) > 4 else ""

        # Skip uncertain/placeholder AI rows where fields say AUCUN
        if location.upper() == "AUCUN":
            continue
        if year.upper() == "AUCUN":
            year = ""
        if role_raw.upper() == "AUCUN":
            role_raw = ""
        if description.upper() == "AUCUN":
            description = ""

        # Check if monument already exists in DB (exact normalized name or bilingual token match)
        matched = None
        for m in all_monuments or []:
            if _norm(m.get("monument_name")) == key:
                matched = m
                break
        if matched is None:
            matched = _match_monument_by_tokens(name, all_monuments or [])

        # Skip monuments already linked to this person
        if matched and matched.get("monument_id") in related_ids:
            continue

        role_type = _infer_relation_type(role_raw, "")
        query = f"{name}, {location}".strip(", ") if location else name
        results.append({
            "name": name,
            "location": location,
            "year": year,
            "role": role_raw or RELATION_LABELS_FR.get(role_type, "Architecte"),
            "relation_type": role_type,
            "description": description,
            "query": query[:140],
            "in_db": matched is not None,
            "monument_id": matched["monument_id"] if matched else None,
            "monument_slug": matched["monument_slug"] if matched else None,
            "monument_name": matched["monument_name"] if matched else None,
        })
    return results


def save_entity_suggestions(
    conn: Any,
    source_type: str,
    source_id: int,
    target_type: str,
    suggestions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Persist AI-discovered suggestions in entity_suggestion and attach suggestion_id."""
    saved_items: list[dict[str, Any]] = []
    for item in suggestions:
        name = (item.get("name") or "").strip()
        name_norm = _norm(name)
        if not name or not name_norm:
            continue
        cur = conn.execute(
            """INSERT INTO entity_suggestion
               (source_type, source_id, target_type, name, name_norm, location, year_text, role_label, relation_type, description)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (source_type, source_id, target_type, name_norm) DO NOTHING
               RETURNING suggestion_id""",
            (
                source_type, int(source_id), target_type, name, name_norm,
                item.get("location") or "", item.get("year") or "",
                item.get("role") or "", item.get("relation_type") or "architect",
                item.get("description") or "",
            ),
        )
        row = cur.fetchone()
        if row:
            sid = row[0]
        else:
            existing = conn.execute(
                """SELECT suggestion_id FROM entity_suggestion
                   WHERE source_type = ? AND source_id = ? AND target_type = ? AND name_norm = ?""",
                (source_type, int(source_id), target_type, name_norm),
            ).fetchone()
            sid = existing[0] if existing else None
        saved_items.append({**item, "suggestion_id": sid})
    conn.commit()
    return saved_items


def get_entity_suggestions(
    conn: Any,
    source_type: str,
    source_id: int,
    target_type: str,
    related_monuments: list[dict[str, Any]],
    all_monuments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Load persisted suggestions for an entity, automatically hiding ones already linked."""
    rows = conn.execute(
        """SELECT suggestion_id, name, name_norm, location, year_text, role_label, relation_type, description
           FROM entity_suggestion
           WHERE source_type = ? AND source_id = ? AND target_type = ?
           ORDER BY suggestion_id ASC""",
        (source_type, int(source_id), target_type),
    ).fetchall()
    if not rows:
        return []

    related_ids = {m["monument_id"] for m in (related_monuments or []) if m.get("monument_id")}
    items: list[dict[str, Any]] = []
    for r in rows:
        name = r["name"]
        key = r["name_norm"]
        matched = None
        for m in all_monuments or []:
            if _norm(m.get("monument_name")) == key:
                matched = m
                break
        if matched is None:
            matched = _match_monument_by_tokens(name, all_monuments or [])
        is_linked = bool(matched and matched.get("monument_id") in related_ids)
        location = r["location"] or ""
        query = f"{name}, {location}".strip(", ") if location else name
        items.append({
            "suggestion_id": r["suggestion_id"],
            "name": name,
            "location": location,
            "year": r["year_text"] or "",
            "role": r["role_label"] or "",
            "relation_type": r["relation_type"] or "architect",
            "description": r["description"] or "",
            "query": query[:140],
            "in_db": matched is not None,
            "linked": is_linked,
            "monument_id": matched["monument_id"] if matched else None,
            "monument_slug": matched["monument_slug"] if matched else None,
            "monument_name": matched["monument_name"] if matched else None,
        })
    return items


def delete_entity_suggestion(conn: Any, suggestion_id: int) -> bool:
    cur = conn.execute("DELETE FROM entity_suggestion WHERE suggestion_id = ?", (int(suggestion_id),))
    conn.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Monument <-> City / Region / Country automatic & manual associations
# ---------------------------------------------------------------------------

_COUNTRY_ALIASES: dict[str, str] = {
    "united states": "etats unis",
    "united states of america": "etats unis",
    "usa": "etats unis",
    "u s a": "etats unis",
    "us": "etats unis",
    "etats unis d amerique": "etats unis",
    "united kingdom": "royaume uni",
    "uk": "royaume uni",
    "great britain": "royaume uni",
    "england": "royaume uni",
    "scotland": "royaume uni",
    "germany": "allemagne",
    "switzerland": "suisse",
    "austria": "autriche",
    "belgium": "belgique",
    "netherlands": "pays bas",
    "the netherlands": "pays bas",
    "italy": "italie",
    "spain": "espagne",
    "russia": "russie",
    "japan": "japon",
    "china": "chine",
    "poland": "pologne",
    "czech republic": "republique tcheque",
    "czechia": "republique tcheque",
    "slovakia": "slovaquie",
    "croatia": "croatie",
    "hungary": "hongrie",
    "brazil": "bresil",
    "mexico": "mexique",
    "australia": "australie",
    "india": "inde",
    "egypt": "egypte",
    "greece": "grece",
    "sweden": "suede",
    "norway": "norvege",
    "denmark": "danemark",
    "ireland": "irlande",
    "turkey": "turquie",
    "south korea": "coree du sud",
    "argentina": "argentine",
    "colombia": "colombie",
    "peru": "perou",
    "morocco": "maroc",
    "algeria": "algerie",
    "tunisia": "tunisie",
    "romania": "roumanie",
    "bulgaria": "bulgarie",
    "finland": "finlande",
}

_CITY_ALIASES: dict[str, str] = {
    "new york city": "new york",
    "nyc": "new york",
    "quebec city": "quebec",
    "ville de quebec": "quebec",
    "vienna": "vienne",
    "london": "londres",
    "brussels": "bruxelles",
    "geneva": "geneve",
    "warsaw": "varsovie",
    "moscow": "moscou",
    "peking": "beijing",
    "pekin": "beijing",
    "koln": "cologne",
    "munchen": "munich",
    "firenze": "florence",
    "venezia": "venise",
    "venice": "venise",
    "napoli": "naples",
    "milano": "milan",
    "roma": "rome",
    "athens": "athenes",
    "lisbon": "lisbonne",
    "lisboa": "lisbonne",
    "seville": "seville",
    "sevilla": "seville",
    "antwerp": "anvers",
    "the hague": "la haye",
    "copenhagen": "copenhague",
    "philadelphia": "philadelphie",
    "new orleans": "la nouvelle orleans",
    "nouvelle orleans": "la nouvelle orleans",
    "st louis": "saint louis",
    "st paul": "saint paul",
    "washington d c": "washington",
    "washington dc": "washington",
    "st petersburg": "saint petersbourg",
    "saint petersburg": "saint petersbourg",
    "mexico city": "mexico",
    "zurich": "zurich",
}


def _norm_country(name: str | None) -> str:
    n = _norm(name)
    return _COUNTRY_ALIASES.get(n, n)


def _norm_city(name: str | None) -> str:
    n = _norm(_strip_parens(name or ""))
    return _CITY_ALIASES.get(n, n)


def _norm_region(name: str | None) -> str:
    if not name:
        return ""
    try:
        from .country_regions import normalize_region_name_fr
        name = normalize_region_name_fr(name) or name
    except Exception:
        pass
    return _norm(_strip_parens(name))


def _parse_source_locations(source_text: str | None) -> list[dict[str, str]]:
    """Extract (city_name, region, country) tuples from a monument's === LIEUX === section."""
    if not source_text:
        return []
    m = re.search(r"===\s*(?:LIEUX|LOCATIONS)\s*===\s*(.*?)(?:===|\Z)", source_text, re.IGNORECASE | re.DOTALL)
    if not m:
        return []
    locs: list[dict[str, str]] = []
    for raw in m.group(1).splitlines():
        line = raw.strip().lstrip("-•* ").strip()
        if not line or "," not in line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 3:
            locs.append({"city_name": parts[0], "region": parts[1], "country": parts[2]})
        elif len(parts) == 2:
            locs.append({"city_name": "", "region": parts[0], "country": parts[1]})
    return locs


def auto_link_monument_locations(
    conn: Any,
    *,
    monument_id: int | None = None,
    city_id: int | None = None,
    region_id: int | None = None,
    country_id: int | None = None,
) -> dict[str, int]:
    """Automatically link monuments to their cities, regions, and countries in entity_relation
    (and backfill NULL city_id values in dim_monument_location)."""
    cities = conn.execute("SELECT city_id, city_name, region, country FROM dim_city").fetchall()
    regions = conn.execute("SELECT region_id, region_name, country_name FROM dim_region").fetchall()
    countries = conn.execute("SELECT country_id, country_name FROM dim_country").fetchall()

    # Build normalized lookup indexes
    city_by_pair: dict[tuple[str, str], dict] = {}
    city_by_name: dict[str, list[dict]] = {}
    city_by_id: dict[int, dict] = {}
    for c in cities:
        cd = dict(c)
        city_by_id[cd["city_id"]] = cd
        cn = _norm_city(cd["city_name"])
        cc = _norm_country(cd["country"])
        if cn:
            city_by_pair[(cn, cc)] = cd
            city_by_name.setdefault(cn, []).append(cd)

    region_by_pair: dict[tuple[str, str], dict] = {}
    region_by_name: dict[str, list[dict]] = {}
    for r in regions:
        rd = dict(r)
        rn = _norm_region(rd["region_name"])
        rc = _norm_country(rd["country_name"])
        if rn:
            region_by_pair[(rn, rc)] = rd
            region_by_name.setdefault(rn, []).append(rd)

    country_by_norm: dict[str, dict] = {}
    for co in countries:
        cod = dict(co)
        cn = _norm_country(cod["country_name"])
        if cn:
            country_by_norm[cn] = cod

    if monument_id is not None:
        monuments = conn.execute(
            "SELECT monument_id, monument_name, source_text FROM dim_monument WHERE monument_id = ?",
            (int(monument_id),),
        ).fetchall()
    else:
        monuments = conn.execute(
            "SELECT monument_id, monument_name, source_text FROM dim_monument"
        ).fetchall()

    stats = {"city_links": 0, "region_links": 0, "country_links": 0, "backfilled_locations": 0}
    if not monuments:
        return stats

    def _find_city(name: str, country_hint: str) -> dict | None:
        cn = _norm_city(name)
        if not cn:
            return None
        cc = _norm_country(country_hint)
        if cc and (cn, cc) in city_by_pair:
            return city_by_pair[(cn, cc)]
        cands = city_by_name.get(cn) or []
        if len(cands) == 1:
            return cands[0]
        return None

    def _find_region(name: str, country_hint: str) -> dict | None:
        rn = _norm_region(name)
        if not rn:
            return None
        rc = _norm_country(country_hint)
        if rc and (rn, rc) in region_by_pair:
            return region_by_pair[(rn, rc)]
        cands = region_by_name.get(rn) or []
        if len(cands) == 1:
            return cands[0]
        return None

    for m in monuments:
        mid = m["monument_id"]
        loc_rows = conn.execute(
            "SELECT monument_location_id, city_id, region, country FROM dim_monument_location WHERE monument_id = ?",
            (mid,),
        ).fetchall()

        matched_city_ids: set[int] = set()
        region_hints: list[tuple[str, str]] = []
        country_hints: list[str] = []

        for lr in loc_rows:
            if lr["city_id"] and lr["city_id"] in city_by_id:
                matched_city_ids.add(lr["city_id"])
            if lr["region"]:
                region_hints.append((lr["region"], lr["country"] or ""))
            if lr["country"]:
                country_hints.append(lr["country"])

        # Also parse === LIEUX === from source_text to recover cities imported after the monument
        parsed_locs = _parse_source_locations(m["source_text"])
        for pl in parsed_locs:
            if pl["region"]:
                region_hints.append((pl["region"], pl["country"]))
            if pl["country"]:
                country_hints.append(pl["country"])
            found_c = _find_city(pl["city_name"], pl["country"])
            if found_c:
                matched_city_ids.add(found_c["city_id"])
                # Backfill dim_monument_location.city_id if a matching row had NULL city_id
                for lr in loc_rows:
                    if lr["city_id"] is None and (
                        _norm_region(lr["region"]) == _norm_region(pl["region"])
                        or _norm_country(lr["country"]) == _norm_country(pl["country"])
                    ):
                        conn.execute(
                            "UPDATE dim_monument_location SET city_id = ? WHERE monument_location_id = ?",
                            (found_c["city_id"], lr["monument_location_id"]),
                        )
                        stats["backfilled_locations"] += 1
                        break

        # Link monument -> city and cascade city's region & country
        for cid in matched_city_ids:
            if city_id is not None and cid != int(city_id):
                continue
            res = add_relation(conn, "monument", mid, "city", cid, "located_in", source="auto")
            if res["created"]:
                stats["city_links"] += 1
            cd = city_by_id.get(cid)
            if cd:
                if cd.get("region"):
                    region_hints.append((cd["region"], cd.get("country") or ""))
                if cd.get("country"):
                    country_hints.append(cd["country"])

        # Link monument -> region and cascade region's country
        matched_region_ids: set[int] = set()
        for rname, chint in region_hints:
            found_r = _find_region(rname, chint)
            if found_r:
                matched_region_ids.add(found_r["region_id"])
                if found_r.get("country_name"):
                    country_hints.append(found_r["country_name"])
        for rid in matched_region_ids:
            if region_id is not None and rid != int(region_id):
                continue
            res = add_relation(conn, "monument", mid, "region", rid, "located_in", source="auto")
            if res["created"]:
                stats["region_links"] += 1

        # Link monument -> country
        matched_country_ids: set[int] = set()
        for chint in country_hints:
            found_co = country_by_norm.get(_norm_country(chint))
            if found_co:
                matched_country_ids.add(found_co["country_id"])
        for coid in matched_country_ids:
            if country_id is not None and coid != int(country_id):
                continue
            res = add_relation(conn, "monument", mid, "country", coid, "located_in", source="auto")
            if res["created"]:
                stats["country_links"] += 1

    if any(stats.values()):
        conn.commit()
    return stats


def _hydrate_monument_rows(rows: list[Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["photo_path"] = (
            f"images/monuments/{item['monument_slug']}/{item['photo_filename']}"
            if item.get("photo_filename") else None
        )
        result.append(item)
    return result


def get_city_monuments(conn: Any, city_id: int) -> list[dict[str, Any]]:
    """Return all monuments linked to a city (via entity_relation OR dim_monument_location), with thumbnails."""
    rows = conn.execute(
        """SELECT DISTINCT ON (m.monument_id)
                  m.monument_id, m.monument_name, m.monument_slug,
                  m.construction_year, m.demolition_year,
                  m.monument_level, m.monument_category,
                  m.architect, m.architectural_style,
                  r.relation_id,
                  (SELECT mp.filename FROM dim_monument_photo mp
                   WHERE mp.monument_id = m.monument_id
                   ORDER BY mp.is_primary DESC, mp.photo_order ASC, mp.monument_photo_id ASC
                   LIMIT 1) AS photo_filename
           FROM dim_monument m
           LEFT JOIN entity_relation r
             ON r.source_type = 'monument' AND r.source_id = m.monument_id
            AND r.target_type = 'city' AND r.target_id = ?
           LEFT JOIN dim_monument_location ml
             ON ml.monument_id = m.monument_id AND ml.city_id = ?
           WHERE r.relation_id IS NOT NULL OR ml.monument_location_id IS NOT NULL
           ORDER BY m.monument_id""",
        (int(city_id), int(city_id)),
    ).fetchall()
    items = _hydrate_monument_rows(rows)
    items.sort(key=lambda x: (x.get("construction_year") is None, x.get("construction_year") or 0, x.get("monument_name") or ""))
    return items


def get_region_monuments(conn: Any, region_id: int) -> list[dict[str, Any]]:
    """Return all monuments linked to a region via entity_relation, with primary city and thumbnail."""
    rows = conn.execute(
        """SELECT DISTINCT ON (m.monument_id)
                  m.monument_id, m.monument_name, m.monument_slug,
                  m.construction_year, m.demolition_year,
                  m.monument_level, m.monument_category,
                  m.architect, m.architectural_style,
                  r.relation_id,
                  (SELECT dc.city_name FROM entity_relation rc
                   JOIN dim_city dc ON dc.city_id = rc.target_id
                   WHERE rc.source_type = 'monument' AND rc.source_id = m.monument_id
                     AND rc.target_type = 'city'
                   LIMIT 1) AS city_name,
                  (SELECT mp.filename FROM dim_monument_photo mp
                   WHERE mp.monument_id = m.monument_id
                   ORDER BY mp.is_primary DESC, mp.photo_order ASC, mp.monument_photo_id ASC
                   LIMIT 1) AS photo_filename
           FROM entity_relation r
           JOIN dim_monument m ON m.monument_id = r.source_id
           WHERE r.source_type = 'monument'
             AND r.target_type = 'region' AND r.target_id = ?
           ORDER BY m.monument_id""",
        (int(region_id),),
    ).fetchall()
    items = _hydrate_monument_rows(rows)
    items.sort(key=lambda x: (x.get("construction_year") is None, x.get("construction_year") or 0, x.get("monument_name") or ""))
    return items


def get_country_monuments(conn: Any, country_id: int) -> list[dict[str, Any]]:
    """Return all monuments linked to a country via entity_relation, with primary city/region and thumbnail."""
    rows = conn.execute(
        """SELECT DISTINCT ON (m.monument_id)
                  m.monument_id, m.monument_name, m.monument_slug,
                  m.construction_year, m.demolition_year,
                  m.monument_level, m.monument_category,
                  m.architect, m.architectural_style,
                  r.relation_id,
                  (SELECT dc.city_name FROM entity_relation rc
                   JOIN dim_city dc ON dc.city_id = rc.target_id
                   WHERE rc.source_type = 'monument' AND rc.source_id = m.monument_id
                     AND rc.target_type = 'city'
                   LIMIT 1) AS city_name,
                  (SELECT dr.region_name FROM entity_relation rr
                   JOIN dim_region dr ON dr.region_id = rr.target_id
                   WHERE rr.source_type = 'monument' AND rr.source_id = m.monument_id
                     AND rr.target_type = 'region'
                   LIMIT 1) AS region_name,
                  (SELECT mp.filename FROM dim_monument_photo mp
                   WHERE mp.monument_id = m.monument_id
                   ORDER BY mp.is_primary DESC, mp.photo_order ASC, mp.monument_photo_id ASC
                   LIMIT 1) AS photo_filename
           FROM entity_relation r
           JOIN dim_monument m ON m.monument_id = r.source_id
           WHERE r.source_type = 'monument'
             AND r.target_type = 'country' AND r.target_id = ?
           ORDER BY m.monument_id""",
        (int(country_id),),
    ).fetchall()
    items = _hydrate_monument_rows(rows)
    items.sort(key=lambda x: (x.get("construction_year") is None, x.get("construction_year") or 0, x.get("monument_name") or ""))
    return items


# ---------------------------------------------------------------------------
# City <-> Person queries & AI person discovery (persisted in entity_suggestion)
# ---------------------------------------------------------------------------

def get_city_persons(conn: Any, city_id: int) -> list[dict[str, Any]]:
    """Return all persons linked to a city (via entity_relation OR dim_person_location), with portrait thumbnails."""
    rows = conn.execute(
        """SELECT DISTINCT ON (p.person_id)
                  p.person_id, p.person_name, p.person_slug,
                  p.birth_year, p.death_year,
                  p.person_level, p.person_category,
                  COALESCE(pl.role, r.relation_type, 'associated') AS role,
                  r.relation_id,
                  (SELECT pp.filename FROM dim_person_photo pp
                   WHERE pp.person_id = p.person_id
                   ORDER BY pp.is_primary DESC, pp.photo_order ASC, pp.person_photo_id ASC
                   LIMIT 1) AS photo_filename
           FROM dim_person p
           LEFT JOIN entity_relation r
             ON r.source_type = 'person' AND r.source_id = p.person_id
            AND r.target_type = 'city' AND r.target_id = ?
           LEFT JOIN dim_person_location pl
             ON pl.person_id = p.person_id AND pl.city_id = ?
           WHERE r.relation_id IS NOT NULL OR pl.person_location_id IS NOT NULL
           ORDER BY p.person_id""",
        (int(city_id), int(city_id)),
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["photo_path"] = (
            f"images/persons/{item['person_slug']}/{item['photo_filename']}"
            if item.get("photo_filename") else None
        )
        result.append(item)
    result.sort(key=lambda x: (x.get("birth_year") is None, x.get("birth_year") or 0, x.get("person_name") or ""))
    return result


def _match_person_in_list(name: str, persons: list[dict[str, Any]]) -> dict[str, Any] | None:
    key = _norm(_strip_parens(name))
    if not key:
        return None
    for p in persons or []:
        pname = p.get("person_name") or ""
        if _norm(_strip_parens(pname)) == key:
            return p
    for p in persons or []:
        pname = p.get("person_name") or ""
        if _find_person_name_match(pname, key) or _find_person_name_match(name, _norm(_strip_parens(pname))):
            return p
    return None


def parse_discovered_persons(
    raw_reply: str,
    related_persons: list[dict[str, Any]],
    all_persons: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Parse AI pipe-separated person suggestions and cross-check against existing dim_person rows.

    Expected line format:
        Nom complet | Dates (ex: 1807-1864) | Domaine / Rôle | Lien avec la ville (1 phrase)
    """
    if not raw_reply:
        return []

    related_ids = {p["person_id"] for p in (related_persons or []) if p.get("person_id")}
    results: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for line in raw_reply.splitlines():
        line = re.sub(r"^\s*(?:[-•*]|\d+[.)])\s*", "", line).strip()
        if not line or "|" not in line:
            continue
        parts = [p.strip() for p in line.split("|")]
        name = parts[0].strip("*_ \"'")
        if not name or len(name) < 3 or name.casefold() in ("nom complet", "nom", "personnage"):
            continue
        key = _norm(name)
        if not key or key in seen_names:
            continue
        seen_names.add(key)

        years = parts[1] if len(parts) > 1 else ""
        role = parts[2] if len(parts) > 2 else ""
        description = parts[3] if len(parts) > 3 else ""

        if years.upper() == "AUCUN":
            years = ""
        if role.upper() == "AUCUN":
            role = ""
        if description.upper() == "AUCUN":
            description = ""

        matched = _match_person_in_list(name, all_persons or [])
        if matched and matched.get("person_id") in related_ids:
            continue

        results.append({
            "name": name,
            "location": "",
            "year": years,
            "role": role,
            "relation_type": "associated",
            "description": description,
            "query": name[:120],
            "in_db": matched is not None,
            "person_id": matched["person_id"] if matched else None,
            "person_slug": matched["person_slug"] if matched else None,
            "person_name": matched["person_name"] if matched else None,
        })
    return results


def get_entity_person_suggestions(
    conn: Any,
    source_type: str,
    source_id: int,
    related_persons: list[dict[str, Any]],
    all_persons: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Load persisted person suggestions for an entity, marking ones already in DB or linked."""
    rows = conn.execute(
        """SELECT suggestion_id, name, name_norm, location, year_text, role_label, relation_type, description
           FROM entity_suggestion
           WHERE source_type = ? AND source_id = ? AND target_type = 'person'
           ORDER BY suggestion_id ASC""",
        (source_type, int(source_id)),
    ).fetchall()
    if not rows:
        return []

    related_ids = {p["person_id"] for p in (related_persons or []) if p.get("person_id")}
    items: list[dict[str, Any]] = []
    for r in rows:
        name = r["name"]
        matched = _match_person_in_list(name, all_persons or [])
        is_linked = bool(matched and matched.get("person_id") in related_ids)
        items.append({
            "suggestion_id": r["suggestion_id"],
            "name": name,
            "year": r["year_text"] or "",
            "role": r["role_label"] or "",
            "relation_type": r["relation_type"] or "associated",
            "description": r["description"] or "",
            "query": name[:120],
            "in_db": matched is not None,
            "linked": is_linked,
            "person_id": matched["person_id"] if matched else None,
            "person_slug": matched["person_slug"] if matched else None,
            "person_name": matched["person_name"] if matched else None,
        })
    return items


# ---------------------------------------------------------------------------
# Person <-> Event (for non-architect historical figures like governors, etc.)
# ---------------------------------------------------------------------------

_ARCHITECT_PROFILE_KEYWORDS = (
    "architecte", "architect", "ingenieur", "engineer", "sculpteur", "sculptor",
    "urbaniste", "paysagiste", "maitre d oeuvre", "maitre doeuvre", "cabinet d architecture",
    "agence d architecture", "architectural",
)


def is_monument_creator(person: dict[str, Any], related_monuments: list[dict[str, Any]] | None = None) -> bool:
    """Return True if this person is an architect/engineer/sculptor whose achievements are monuments."""
    if related_monuments:
        return True
    profile = _norm(" ".join(filter(None, (person.get("summary"), person.get("biography")))))
    return any(kw in profile for kw in _ARCHITECT_PROFILE_KEYWORDS)


def get_person_events(conn: Any, person_id: int) -> list[dict[str, Any]]:
    """Return events linked to a person via entity_relation (person -> event), with primary photo."""
    rows = conn.execute(
        """SELECT r.relation_id, r.relation_type, r.role_detail, r.source,
                  e.event_id, e.event_name, e.event_slug,
                  e.event_year, e.event_category, e.event_level,
                  (SELECT ep.filename FROM dim_event_photo ep
                   WHERE ep.event_id = e.event_id
                   ORDER BY ep.is_primary DESC, ep.photo_order ASC, ep.event_photo_id ASC
                   LIMIT 1) AS photo_filename
           FROM entity_relation r
           JOIN dim_event e ON e.event_id = r.target_id
           WHERE r.source_type = 'person' AND r.source_id = ?
             AND r.target_type = 'event'
           ORDER BY e.event_year ASC NULLS LAST, e.event_name ASC""",
        (int(person_id),),
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["photo_path"] = (
            f"images/events/{item['event_slug']}/{item['photo_filename']}"
            if item.get("photo_filename") else None
        )
        result.append(item)
    return result


def _match_event_by_tokens(
    head_text: str,
    events: list[dict[str, Any]],
    *,
    item_years: set[int] | None = None,
) -> dict[str, Any] | None:
    """Match an achievement bullet against dim_event rows by semantic tokens + optional year."""
    head_tokens = _semantic_tokens(head_text, include_parens=True)
    if len(head_tokens) < 2:
        return None
    best: tuple[float, dict[str, Any]] | None = None
    for ev in events or []:
        ev_tokens = _semantic_tokens(ev.get("event_name") or "", include_parens=True)
        if len(ev_tokens) < 2:
            continue
        common = head_tokens & ev_tokens
        if len(common) < 2:
            continue
        if not (common - _GENERIC_BUILDING_TOKENS):
            continue
        ev_recall = len(common) / len(ev_tokens)
        head_prec = len(common) / len(head_tokens)
        year_val = ev.get("event_year")
        year_match = bool(
            item_years and year_val is not None
            and any(abs(int(year_val) - y) <= 1 for y in item_years)
        )
        if ev_recall >= 0.7 or (len(common) >= 2 and head_prec >= 0.65) or (len(common) >= 2 and year_match):
            score = ev_recall + head_prec + (len(common) * 0.15) + (0.5 if year_match else 0.0)
            if best is None or score > best[0]:
                best = (score, ev)
    return best[1] if best else None


def parse_achievements_event_items(
    text: str,
    related_events: list[dict[str, Any]],
    all_events: list[dict[str, Any]],
    url_builder: Any,
) -> list[dict[str, Any]]:
    """Split achievements text into bullet items, linking DB events and preparing AI Lab event queries."""
    from markupsafe import Markup, escape

    if not text or not text.strip():
        return []

    raw_items: list[str] = []
    for block in text.splitlines():
        block = block.strip()
        if not block:
            continue
        chunks = re.split(r"(?:^|(?<=[.!?)]\s))[•\-–\*]\s+", block)
        for chunk in chunks:
            cleaned = re.sub(r"^(?:[•\-–\*]\s+|\d+\.\s+)", "", chunk).strip()
            if cleaned:
                raw_items.append(cleaned)

    candidate_events: list[dict[str, Any]] = []
    seen_slugs: set[str] = set()
    for ev in list(related_events or []) + list(all_events or []):
        slug = ev.get("event_slug")
        if slug and slug not in seen_slugs:
            seen_slugs.add(slug)
            candidate_events.append(ev)

    items: list[dict[str, Any]] = []
    for item_text in raw_items:
        head_part = re.split(r"\s*:\s*", item_text, maxsplit=1)[0]
        item_years = {int(y) for y in re.findall(r"\b(1\d{3}|20\d{2})\b", head_part)}
        matched_ev = (
            _match_event_by_tokens(head_part, related_events or [], item_years=item_years)
            or _match_event_by_tokens(head_part, candidate_events, item_years=item_years)
        )
        if matched_ev and matched_ev.get("event_slug"):
            title_match = re.match(r"^([^,:]+?)(?=\s*(?:,|\(\s*\d{4}|:|$))", item_text)
            link_label = title_match.group(1).strip() if title_match else head_part.strip()
            rest = item_text[len(link_label):]
            href = url_builder(matched_ev["event_slug"])
            linked = Markup(
                '<a href="{href}" target="_blank" rel="noopener" style="text-decoration:underline;font-weight:600;">{label} ↗</a>{rest}'
            ).format(href=href, label=link_label, rest=rest)
            items.append({
                "text": item_text,
                "html": linked,
                "in_db": True,
                "ai_query": "",
            })
        else:
            # Keep year in event query so AI generates the exact historical event
            ai_query = head_part.strip().rstrip(".,;–—- ")[:140]
            items.append({
                "text": item_text,
                "html": escape(item_text),
                "in_db": False,
                "ai_query": ai_query,
            })
    return items


def parse_discovered_events(
    raw_reply: str,
    related_events: list[dict[str, Any]],
    all_events: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Parse AI pipe-separated event suggestions and cross-check against dim_event."""
    if not raw_reply:
        return []

    related_ids = {e["event_id"] for e in (related_events or []) if e.get("event_id")}
    results: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for line in raw_reply.splitlines():
        line = re.sub(r"^\s*(?:[-•*]|\d+[.)])\s*", "", line).strip()
        if not line or "|" not in line:
            continue
        parts = [p.strip() for p in line.split("|")]
        name = parts[0].strip("*_ \"'")
        if not name or len(name) < 3 or name.casefold() in ("nom de l'événement", "événement", "nom"):
            continue
        key = _norm(name)
        if not key or key in seen_names:
            continue
        seen_names.add(key)

        location = parts[1] if len(parts) > 1 else ""
        year = parts[2] if len(parts) > 2 else ""
        description = parts[3] if len(parts) > 3 else ""

        if location.upper() == "AUCUN":
            location = ""
        if year.upper() == "AUCUN":
            year = ""
        if description.upper() == "AUCUN":
            description = ""

        item_years = {int(y) for y in re.findall(r"\b(1\d{3}|20\d{2})\b", year)}
        matched = None
        for ev in all_events or []:
            if _norm(ev.get("event_name")) == key:
                matched = ev
                break
        if matched is None:
            matched = _match_event_by_tokens(name, all_events or [], item_years=item_years)

        if matched and matched.get("event_id") in related_ids:
            continue

        query = f"{name} ({year})" if year else name
        results.append({
            "name": name,
            "location": location,
            "year": year,
            "role": "Événement",
            "relation_type": "participant",
            "description": description,
            "query": query[:140],
            "in_db": matched is not None,
            "event_id": matched["event_id"] if matched else None,
            "event_slug": matched["event_slug"] if matched else None,
            "event_name": matched["event_name"] if matched else None,
        })
    return results


def get_entity_event_suggestions(
    conn: Any,
    source_type: str,
    source_id: int,
    related_events: list[dict[str, Any]],
    all_events: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Load persisted event suggestions for an entity, marking ones already in DB or linked."""
    rows = conn.execute(
        """SELECT suggestion_id, name, name_norm, location, year_text, role_label, relation_type, description
           FROM entity_suggestion
           WHERE source_type = ? AND source_id = ? AND target_type = 'event'
           ORDER BY suggestion_id ASC""",
        (source_type, int(source_id)),
    ).fetchall()
    if not rows:
        return []

    related_ids = {e["event_id"] for e in (related_events or []) if e.get("event_id")}
    items: list[dict[str, Any]] = []
    for r in rows:
        name = r["name"]
        year = r["year_text"] or ""
        item_years = {int(y) for y in re.findall(r"\b(1\d{3}|20\d{2})\b", year)}
        matched = None
        for ev in all_events or []:
            if _norm(ev.get("event_name")) == r["name_norm"]:
                matched = ev
                break
        if matched is None:
            matched = _match_event_by_tokens(name, all_events or [], item_years=item_years)
        is_linked = bool(matched and matched.get("event_id") in related_ids)
        query = f"{name} ({year})" if year else name
        items.append({
            "suggestion_id": r["suggestion_id"],
            "name": name,
            "location": r["location"] or "",
            "year": year,
            "role": r["role_label"] or "",
            "relation_type": r["relation_type"] or "participant",
            "description": r["description"] or "",
            "query": query[:140],
            "in_db": matched is not None,
            "linked": is_linked,
            "event_id": matched["event_id"] if matched else None,
            "event_slug": matched["event_slug"] if matched else None,
            "event_name": matched["event_name"] if matched else None,
        })
    return items


# ---------------------------------------------------------------------------
# Person <-> Invention & Person <-> Creation relations
# ---------------------------------------------------------------------------

def _infer_creation_role(category: str | None) -> str:
    return {
        "musique": "composer",
        "peinture": "painter",
        "sculpture": "sculptor",
        "livre": "author",
        "film": "director",
        "theatre": "author",
        "bande_dessinee": "author",
    }.get((category or "").lower(), "creator")


def get_person_inventions(conn: Any, person_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT r.relation_id, r.relation_type, r.role_detail, r.source,
                  i.invention_id, i.invention_name, i.invention_slug,
                  i.invention_year, i.period_label, i.invention_category,
                  (SELECT ip.filename FROM dim_invention_photo ip
                   WHERE ip.invention_id = i.invention_id
                   ORDER BY ip.is_primary DESC, ip.photo_order ASC, ip.invention_photo_id ASC
                   LIMIT 1) AS photo_filename
           FROM entity_relation r
           JOIN dim_invention i ON i.invention_id = r.target_id
           WHERE r.source_type = 'person' AND r.source_id = ?
             AND r.target_type = 'invention'
           ORDER BY i.invention_year ASC NULLS LAST, i.invention_name ASC""",
        (int(person_id),),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["photo_path"] = (
            f"images/inventions/{item['invention_slug']}/{item['photo_filename']}"
            if item.get("photo_filename") else None
        )
        item["relation_emoji"] = RELATION_EMOJIS.get(item["relation_type"], "💡")
        item["relation_label"] = RELATION_LABELS_FR.get(item["relation_type"], item["relation_type"])
        out.append(item)
    return out


def get_invention_persons(conn: Any, invention_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT r.relation_id, r.relation_type, r.role_detail, r.source,
                  p.person_id, p.person_name, p.person_slug,
                  p.birth_year, p.death_year, p.person_category,
                  (SELECT pp.filename FROM dim_person_photo pp
                   WHERE pp.person_id = p.person_id
                   ORDER BY pp.is_primary DESC, pp.photo_order ASC, pp.person_photo_id ASC
                   LIMIT 1) AS photo_filename
           FROM entity_relation r
           JOIN dim_person p ON p.person_id = r.source_id
           WHERE r.source_type = 'person'
             AND r.target_type = 'invention' AND r.target_id = ?
           ORDER BY p.person_name ASC""",
        (int(invention_id),),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["photo_path"] = (
            f"images/persons/{item['person_slug']}/{item['photo_filename']}"
            if item.get("photo_filename") else None
        )
        item["relation_emoji"] = RELATION_EMOJIS.get(item["relation_type"], "💡")
        item["relation_label"] = RELATION_LABELS_FR.get(item["relation_type"], item["relation_type"])
        out.append(item)
    return out


def get_person_creations(conn: Any, person_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT r.relation_id, r.relation_type, r.role_detail, r.source,
                  c.creation_id, c.creation_name, c.creation_slug,
                  c.creation_year, c.period_label, c.creation_category, c.creation_subcategory,
                  (SELECT cp.filename FROM dim_creation_photo cp
                   WHERE cp.creation_id = c.creation_id
                   ORDER BY cp.is_primary DESC, cp.photo_order ASC, cp.creation_photo_id ASC
                   LIMIT 1) AS photo_filename
           FROM entity_relation r
           JOIN dim_creation c ON c.creation_id = r.target_id
           WHERE r.source_type = 'person' AND r.source_id = ?
             AND r.target_type = 'creation'
           ORDER BY c.creation_year ASC NULLS LAST, c.creation_name ASC""",
        (int(person_id),),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["photo_path"] = (
            f"images/creations/{item['creation_slug']}/{item['photo_filename']}"
            if item.get("photo_filename") else None
        )
        item["relation_emoji"] = RELATION_EMOJIS.get(item["relation_type"], "🎨")
        item["relation_label"] = RELATION_LABELS_FR.get(item["relation_type"], item["relation_type"])
        out.append(item)
    return out


def get_creation_persons(conn: Any, creation_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT r.relation_id, r.relation_type, r.role_detail, r.source,
                  p.person_id, p.person_name, p.person_slug,
                  p.birth_year, p.death_year, p.person_category,
                  (SELECT pp.filename FROM dim_person_photo pp
                   WHERE pp.person_id = p.person_id
                   ORDER BY pp.is_primary DESC, pp.photo_order ASC, pp.person_photo_id ASC
                   LIMIT 1) AS photo_filename
           FROM entity_relation r
           JOIN dim_person p ON p.person_id = r.source_id
           WHERE r.source_type = 'person'
             AND r.target_type = 'creation' AND r.target_id = ?
           ORDER BY p.person_name ASC""",
        (int(creation_id),),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["photo_path"] = (
            f"images/persons/{item['person_slug']}/{item['photo_filename']}"
            if item.get("photo_filename") else None
        )
        item["relation_emoji"] = RELATION_EMOJIS.get(item["relation_type"], "🎨")
        item["relation_label"] = RELATION_LABELS_FR.get(item["relation_type"], item["relation_type"])
        out.append(item)
    return out


def auto_link_person_inventions(
    conn: Any,
    *,
    person_id: int | None = None,
    invention_id: int | None = None,
) -> dict[str, int]:
    """Automatically link persons in dim_person with inventions in dim_invention via inventor_text & summary."""
    persons = conn.execute(
        "SELECT person_id, person_name, summary, biography, achievements FROM dim_person"
        + (" WHERE person_id = ?" if person_id is not None else ""),
        (int(person_id),) if person_id is not None else (),
    ).fetchall()
    inventions = conn.execute(
        "SELECT invention_id, invention_name, inventor_text, summary FROM dim_invention"
        + (" WHERE invention_id = ?" if invention_id is not None else ""),
        (int(invention_id),) if invention_id is not None else (),
    ).fetchall()
    if not persons or not inventions:
        return {"created": 0, "matched": 0}

    created = 0
    matched = 0
    for inv in inventions:
        inv_id = inv["invention_id"]
        inv_text = _norm(inv["inventor_text"])
        inv_sum = _norm(inv["summary"])
        for p in persons:
            pname = p["person_name"] or ""
            is_hit = bool(
                (inv_text and _find_person_name_match(pname, inv_text))
                or (inv_sum and _find_person_name_match(pname, inv_sum))
            )
            if not is_hit:
                continue
            matched += 1
            res = add_relation(conn, "person", p["person_id"], "invention", inv_id, "inventor", source="auto")
            if res["created"]:
                created += 1
    if created:
        conn.commit()
    return {"created": created, "matched": matched}


def auto_link_person_creations(
    conn: Any,
    *,
    person_id: int | None = None,
    creation_id: int | None = None,
) -> dict[str, int]:
    """Automatically link persons in dim_person with creations in dim_creation via creator_text & summary."""
    persons = conn.execute(
        "SELECT person_id, person_name, summary, biography, achievements FROM dim_person"
        + (" WHERE person_id = ?" if person_id is not None else ""),
        (int(person_id),) if person_id is not None else (),
    ).fetchall()
    creations = conn.execute(
        "SELECT creation_id, creation_name, creator_text, creation_category, summary FROM dim_creation"
        + (" WHERE creation_id = ?" if creation_id is not None else ""),
        (int(creation_id),) if creation_id is not None else (),
    ).fetchall()
    if not persons or not creations:
        return {"created": 0, "matched": 0}

    created = 0
    matched = 0
    for cr in creations:
        cr_id = cr["creation_id"]
        cr_text = _norm(cr["creator_text"])
        cr_sum = _norm(cr["summary"])
        role = _infer_creation_role(cr["creation_category"])
        for p in persons:
            pname = p["person_name"] or ""
            is_hit = bool(
                (cr_text and _find_person_name_match(pname, cr_text))
                or (cr_sum and _find_person_name_match(pname, cr_sum))
            )
            if not is_hit:
                continue
            matched += 1
            res = add_relation(conn, "person", p["person_id"], "creation", cr_id, role, source="auto")
            if res["created"]:
                created += 1
    if created:
        conn.commit()
    return {"created": created, "matched": matched}


_INVENTOR_PROFILE_KEYWORDS = ("inventeur", "inventor", "brevet", "patent", "physicien", "chimiste", "scientifique")
_ARTIST_PROFILE_KEYWORDS = (
    "compositeur", "composer", "peintre", "painter", "ecrivain", "writer", "romancier", "poete",
    "realisateur", "cineaste", "musicien", "musician", "chanteur", "sculpteur", "sculptor", "artiste",
)


def detect_person_achievement_target(
    person: dict[str, Any],
    related_monuments: list[dict[str, Any]] | None = None,
    related_inventions: list[dict[str, Any]] | None = None,
    related_creations: list[dict[str, Any]] | None = None,
) -> str:
    """Choose the primary achievement target ('monument', 'invention', 'creation', or 'event')."""
    if related_monuments:
        return "monument"
    if related_inventions:
        return "invention"
    if related_creations:
        return "creation"
    cat = (person.get("person_category") or "").lower()
    profile = _norm(" ".join(filter(None, (person.get("summary"), person.get("biography")))))
    if any(kw in profile for kw in ("architecte", "architect", "urbaniste", "paysagiste", "cabinet d architecture", "agence d architecture")):
        return "monument"
    if cat in ("culture_musique", "culture_art", "culture_litterature", "culture_cinema") or any(
        kw in profile for kw in _ARTIST_PROFILE_KEYWORDS
    ):
        return "creation"
    if any(kw in profile for kw in _INVENTOR_PROFILE_KEYWORDS) or cat == "science":
        return "invention"
    if any(kw in profile for kw in _ARCHITECT_PROFILE_KEYWORDS):
        return "monument"
    return "event"


_ITEM_CREATION_KW = (
    "tableau", "peinture", "peint", "peinte", "fresque", "portrait", "retable", "huile sur",
    "aquarelle", "dessin", "gravure", "estampe", "sculpture", "statue", "marbre", "bronze",
    "symphonie", "sonate", "concerto", "opera", "messe", "missa", "oratorio", "cantate",
    "album", "chanson", "disque", "roman", "poeme", "recueil", "codex", "manuscrit",
    "livre", "essai", "tragedie", "comedie", "film", "cinema", "long metrage", "tapisserie",
    "vitrail", "composition", "chef d oeuvre", "musee du louvre", "national gallery",
)
_ITEM_INVENTION_KW = (
    "brevet", "patent", "invention", "invente", "appareil", "machine", "moteur", "turbine",
    "locomotive", "telegraphe", "telephone", "ampoule", "phonographe", "prototype",
    "dynamo", "generateur", "batterie", "pile", "microscope", "telescope", "imprimerie",
    "parachute", "helicoptere", "vis aerienne", "indicateur de pression", "condenseur",
    "regulateur", "vaccin", "penicilline", "avion", "automobile",
)
_ITEM_MONUMENT_KW = (
    "batiment", "edifice", "immeuble", "gratte ciel", "palais de justice", "courthouse",
    "cathedrale", "basilique", "eglise", "chateau", "palais", "hotel de ville", "capitole",
    "capitol", "theatre", "gare", "pont", "viaduc", "tour", "stade", "bourse", "residence",
    "campus", "bibliotheque", "musee", "building", "house", "mansion", "hall", "bridge",
)
_ITEM_EVENT_KW = (
    "bataille", "guerre", "siege", "traite", "accord", "mission diplomatique", "expedition",
    "revolution", "crise", "incendie", "exposition universelle", "fondation de", "defense de",
    "seigneurie", "reforme", "abolition", "election", "independance", "decouverte de",
    "prix nobel", "nobel", "medaille fields", "prix turing", "prix pulitzer", "prix goncourt",
    "palme d or", "oscar", "distinction", "recompense", "ceremonie", "couronnement",
    "congres", "conference", "sommet", "inauguration", "nomination",
)


def classify_achievement_item(item_text: str, default_target: str = "event") -> str:
    """Classify a single achievement bullet as 'creation', 'invention', 'monument', or 'event'."""
    norm = _norm(item_text)
    scores = {
        "creation": sum(1 for kw in _ITEM_CREATION_KW if kw in norm),
        "invention": sum(1 for kw in _ITEM_INVENTION_KW if kw in norm),
        "monument": sum(1 for kw in _ITEM_MONUMENT_KW if kw in norm),
        "event": sum(1 for kw in _ITEM_EVENT_KW if kw in norm),
    }
    best_kind, best_score = max(scores.items(), key=lambda pair: pair[1])
    if best_score > 0:
        # Tie-breaker: prefer creation over monument when artwork mentions a museum ("conservé au musée du Louvre")
        if scores["creation"] > 0 and best_kind == "monument" and scores["creation"] >= scores["monument"]:
            return "creation"
        return best_kind
    return default_target


def parse_person_achievements(
    text: str,
    *,
    default_target: str,
    monuments: list[dict[str, Any]],
    creations: list[dict[str, Any]],
    inventions: list[dict[str, Any]],
    events: list[dict[str, Any]],
    url_builders: dict[str, Any],
) -> list[dict[str, Any]]:
    """Split achievements into bullets, matching each item across ALL 4 entity tables and classifying missing ones per bullet."""
    from markupsafe import Markup, escape

    if not text or not text.strip():
        return []

    raw_items: list[str] = []
    for block in text.splitlines():
        block = block.strip()
        if not block:
            continue
        chunks = re.split(r"(?:^|(?<=[.!?)]\s))[•\-–\*]\s+", block)
        for chunk in chunks:
            cleaned = re.sub(r"^(?:[•\-–\*]\s+|\d+\.\s+)", "", chunk).strip()
            if cleaned:
                raw_items.append(cleaned)

    # Normalize all 4 catalogs into a uniform lookup shape for token/phrase matching
    catalogs: dict[str, list[dict[str, Any]]] = {
        "creation": [
            {
                "monument_name": c["creation_name"],
                "monument_slug": c["creation_slug"],
                "construction_year": c.get("creation_year"),
            }
            for c in (creations or [])
        ],
        "invention": [
            {
                "monument_name": i["invention_name"],
                "monument_slug": i["invention_slug"],
                "construction_year": i.get("invention_year"),
            }
            for i in (inventions or [])
        ],
        "monument": list(monuments or []),
        "event": [
            {
                "monument_name": e["event_name"],
                "monument_slug": e["event_slug"],
                "construction_year": e.get("event_year"),
            }
            for e in (events or [])
        ],
    }

    items: list[dict[str, Any]] = []
    for item_text in raw_items:
        item_target = classify_achievement_item(item_text, default_target)
        # Search the item's own classified table FIRST, then the other 3 tables
        order = [item_target] + [k for k in ("creation", "invention", "monument", "event") if k != item_target]
        head_part = re.split(r"\s*:\s*", item_text, maxsplit=1)[0]
        tail_part = item_text[len(head_part):]
        item_years = {int(y) for y in re.findall(r"\b(1\d{3}|20\d{2})\b", head_part)}

        linked_html = None
        matched_kind = None
        for kind in order:
            cat_rows = catalogs.get(kind) or []
            if not cat_rows:
                continue
            url_fn = url_builders[kind]
            # Only match against the achievement's own title (before ':'), never incidental mentions in the description
            exact = linkify_monument_mentions(head_part, cat_rows, url_fn)
            if "<a href=" in str(exact):
                linked_html = Markup("{head}{tail}").format(head=exact, tail=tail_part)
                matched_kind = kind
                break
            matched = _match_monument_by_tokens(head_part, cat_rows, item_years=item_years)
            if matched and matched.get("monument_slug"):
                prefix_match = _ACH_ACTION_PREFIX_RE.match(head_part)
                prefix = prefix_match.group(0) if prefix_match else ""
                body = head_part[len(prefix):]
                title_match = re.match(r"^([^,:]+?)(?=\s*(?:,|\(\s*\d{4}|:|$))", body)
                link_label = title_match.group(1).strip() if title_match else body.strip()
                rest = body[len(link_label):] + tail_part
                href = url_fn(matched["monument_slug"])
                linked_html = Markup(
                    '{prefix}<a href="{href}" target="_blank" rel="noopener" style="text-decoration:underline;font-weight:600;">{label} ↗</a>{rest}'
                ).format(prefix=prefix, href=href, label=link_label, rest=rest)
                matched_kind = kind
                break

        if linked_html is not None:
            items.append({
                "text": item_text,
                "html": linked_html,
                "in_db": True,
                "item_target": matched_kind or item_target,
                "ai_query": "",
            })
        else:
            ai_query = (
                head_part.strip().rstrip(".,;–—- ")[:140]
                if item_target == "event"
                else _extract_achievement_monument_query(item_text)
            )
            items.append({
                "text": item_text,
                "html": escape(item_text),
                "in_db": False,
                "item_target": item_target,
                "ai_query": ai_query,
            })
    return items
