"""Bounded, parallel photo searches for geographic profiles, entities, and annotations."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from itertools import zip_longest
import logging
import math
import re
import time
import unicodedata
from urllib.parse import unquote, urlsplit

import requests

from .city_photos import USER_AGENT, _FR_EN_ANNOTATION_DICT, _extract_keywords

_STOPWORDS = {
    "de", "du", "des", "la", "le", "les", "l", "d", "et", "en", "au", "aux", "un", "une",
    "the", "of", "and", "in", "on", "at", "to", "for", "a", "an", "by", "with", "",
}

_NON_PHOTO_TOKENS = {
    "flag", "drapeau", "coat", "armoiries", "blason", "emblem", "seal", "sceau",
    "logo", "icon", "map", "carte", "locator", "location", "blank", "diagram",
    "chart", "graph", "schema", "flagmap", "orthographic", "relief", "symbol",
    "wappen", "escudo", "bandera", "bandeira", "placeholder", "noimage",
    "signature", "autograph", "pictogram", "header", "banner", "button",
}

_PLACE_REJECT_TOKENS = _NON_PHOTO_TOKENS | {
    "plan", "floorplan", "drawing", "painting", "portrait", "gravure", "caricature",
}

_DISAMBIG_LIST_QIDS = {"Q4167410", "Q13406463", "Q11266439", "Q4167836"}

_EMOJI_RE = re.compile(r"[\U00010000-\U0010ffff\u2600-\u27bf]")
_LEGEND_PREFIX_RE = re.compile(
    r"^(la\s+légende\s+d[eu']\s*|le\s+mystère\s+d[eu']\s*|"
    r"l['']\s*histoire\s+d[eu']\s*|les?\s+|le\s+|la\s+)",
    re.IGNORECASE,
)


def _slugify(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", norm.lower()).strip("-")


def _tokens(text: str) -> set[str]:
    return {t for t in _slugify(text).split("-") if t and t not in _STOPWORDS}


def _name_variants(name: str) -> list[str]:
    """Return ordered clean search variants (stripping emojis, parentheticals, subtitles)."""
    cleaned = _EMOJI_RE.sub("", name or "").strip()
    if not cleaned:
        return []
    variants: list[str] = []

    # 1. Strip parenthetical subtitle: "Des Moines City Hall (Municipal Building)" -> "Des Moines City Hall"
    no_paren = re.sub(r"\s*\([^)]*\)\s*", " ", cleaned).strip()
    no_paren = re.sub(r"\s{2,}", " ", no_paren)
    if no_paren:
        variants.append(no_paren)

    # 2. Extract substantive parenthetical alternate name: "Municipal Building"
    for match in re.findall(r"\(([^)]+)\)", cleaned):
        alt = match.strip()
        if alt and not re.fullmatch(r"\d{3,4}(?:\s*[-–]\s*\d{3,4})?", alt) and len(alt) >= 4:
            variants.append(alt)

    # 3. Split on em-dash / slash if present
    for sep in (" — ", " – ", " / "):
        if sep in no_paren:
            for part in no_paren.split(sep):
                part = part.strip()
                if len(part) >= 4:
                    variants.append(part)

    # 4. Original without paren punctuation as fallback
    flat = re.sub(r"[()]", " ", cleaned)
    flat = re.sub(r"\s{2,}", " ", flat).strip()
    if flat:
        variants.append(flat)

    deduped: list[str] = []
    seen: set[str] = set()
    for v in variants:
        key = v.casefold()
        if key not in seen:
            seen.add(key)
            deduped.append(v)
    return deduped


def _is_valid_photo(
    url: str,
    filename: str,
    *,
    width: int | None = None,
    height: int | None = None,
    allow_portrait: bool = False,
) -> bool:
    if not url or not filename:
        return False
    low_name = filename.lower()
    if not low_name.endswith((".jpg", ".jpeg", ".webp", ".png")):
        return False
    if width is not None and width < 200:
        return False
    if height is not None and height < 150:
        return False
    file_tokens = set(_slugify(filename).split("-"))
    rejected = _NON_PHOTO_TOKENS if allow_portrait else _PLACE_REJECT_TOKENS
    if file_tokens & rejected:
        return False
    return True


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    return 111.2 * math.hypot(lat1 - lat2, (lon1 - lon2) * math.cos(math.radians(lat2)))


def _get(url: str, **params) -> dict:
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            response = requests.get(url, params=params, headers={"User-Agent": USER_AGENT}, timeout=(3, 8))
            if response.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(0.5 * (attempt + 1))
                continue
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError("Invalid photo search response")
            if "error" in data:
                code = data["error"].get("code") if isinstance(data["error"], dict) else ""
                if code == "cirrussearch-too-busy-error" and attempt < 2:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise ValueError(data["error"])
            return data
        except requests.RequestException as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(0.4 * (attempt + 1))
                continue
            raise
    if last_exc:
        raise last_exc
    raise ValueError("Photo search request failed")


def _commons_file_info(filenames: list[str], *, allow_portrait: bool = False) -> list[dict]:
    """Resolve Wikimedia Commons filenames (e.g. from Wikidata P18) to image dicts."""
    clean_names = [f"File:{fn.replace('File:', '').strip()}" for fn in filenames if fn and fn.strip()]
    if not clean_names:
        return []
    try:
        data = _get(
            "https://commons.wikimedia.org/w/api.php",
            action="query",
            format="json",
            titles="|".join(clean_names[:10]),
            prop="imageinfo",
            iiprop="url|size|mime",
            iiurlwidth=1280,
        )
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return []

    results: list[dict] = []
    for page in data.get("query", {}).get("pages", {}).values():
        info_list = page.get("imageinfo") or []
        if not info_list:
            continue
        info = info_list[0]
        url = info.get("url", "")
        filename = unquote(urlsplit(url).path.rsplit("/", 1)[-1]) if url else ""
        if not _is_valid_photo(url, filename, width=info.get("width"), height=info.get("height"),
                               allow_portrait=allow_portrait):
            continue
        results.append(dict(
            url=url,
            thumb=info.get("thumburl") or url,
            source_page=info.get("descriptionurl")
            or ("https://commons.wikimedia.org/wiki/File:" + requests.utils.quote(filename)),
            title=filename,
            width=info.get("width"),
            height=info.get("height"),
        ))
    return results


def _commons_category_images(category: str, *, allow_portrait: bool = False, limit: int = 12) -> list[dict]:
    """List valid photos directly from a Wikimedia Commons category (no CirrusSearch)."""
    cat = (category or "").replace("Category:", "").strip()
    if not cat:
        return []
    try:
        data = _get(
            "https://commons.wikimedia.org/w/api.php",
            action="query",
            format="json",
            generator="categorymembers",
            gcmtitle=f"Category:{cat}",
            gcmtype="file",
            gcmlimit=limit,
            prop="imageinfo",
            iiprop="url|size|mime",
            iiurlwidth=1280,
        )
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return []

    results: list[dict] = []
    for page in data.get("query", {}).get("pages", {}).values():
        info_list = page.get("imageinfo") or []
        if not info_list:
            continue
        info = info_list[0]
        url = info.get("url", "")
        filename = unquote(urlsplit(url).path.rsplit("/", 1)[-1]) if url else ""
        if not _is_valid_photo(url, filename, width=info.get("width"), height=info.get("height"),
                               allow_portrait=allow_portrait):
            continue
        results.append(dict(
            url=url,
            thumb=info.get("thumburl") or url,
            source_page=info.get("descriptionurl")
            or ("https://commons.wikimedia.org/wiki/File:" + requests.utils.quote(filename)),
            title=filename,
            width=info.get("width"),
            height=info.get("height"),
        ))
    return results


def _wikidata_image(
    queries: list[str],
    *,
    langs: tuple[str, ...] = ("en", "fr"),
    city: str = "",
    region: str = "",
    country: str = "",
    latitude: float | None = None,
    longitude: float | None = None,
    max_distance_km: float = 2.0,
    allow_portrait: bool = False,
) -> dict | None:
    """Resolve an entity via Wikidata wbsearchentities -> P18 image or P373 Commons category."""
    qids: list[str] = []
    seen_qids: set[str] = set()
    for q in queries[:4]:
        q = q.strip()
        if not q:
            continue
        for lang in langs:
            try:
                res = _get(
                    "https://www.wikidata.org/w/api.php",
                    action="wbsearchentities",
                    format="json",
                    search=q,
                    language=lang,
                    limit=4,
                )
            except (requests.RequestException, ValueError, KeyError, TypeError):
                continue
            for hit in res.get("search", []):
                qid = hit.get("id")
                if qid and qid not in seen_qids:
                    seen_qids.add(qid)
                    qids.append(qid)
            if qids:
                break
        if len(qids) >= 6:
            break

    if not qids:
        return None

    try:
        ent_data = _get(
            "https://www.wikidata.org/w/api.php",
            action="wbgetentities",
            format="json",
            ids="|".join(qids[:6]),
            props="claims|labels|descriptions",
        )
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return None

    entities = ent_data.get("entities", {})
    place_tokens = _tokens(f"{city} {region} {country}")
    scored: list[tuple[float, dict]] = []

    for rank, qid in enumerate(qids[:6]):
        ent = entities.get(qid) or {}
        claims = ent.get("claims", {})

        # Reject disambiguation / list / category Wikidata items
        p31_ids = {
            c.get("mainsnak", {}).get("datavalue", {}).get("value", {}).get("id")
            for c in claims.get("P31", [])
            if isinstance(c.get("mainsnak", {}).get("datavalue", {}).get("value"), dict)
        }
        if p31_ids & _DISAMBIG_LIST_QIDS:
            continue

        # Validate coordinates if both caller and Wikidata have them
        score = 10.0 - rank
        p625_vals = [
            c.get("mainsnak", {}).get("datavalue", {}).get("value")
            for c in claims.get("P625", [])
            if isinstance(c.get("mainsnak", {}).get("datavalue", {}).get("value"), dict)
        ]
        if latitude is not None and longitude is not None and p625_vals:
            coord = p625_vals[0]
            dist = _distance_km(coord["latitude"], coord["longitude"], latitude, longitude)
            if dist > max_distance_km:
                continue
            score += max(0.0, 5.0 - dist)

        # Boost if description or label mentions city/region/country
        desc_text = " ".join(
            v.get("value", "")
            for block in (ent.get("labels", {}), ent.get("descriptions", {}))
            for v in block.values()
            if isinstance(v, dict)
        )
        if place_tokens and (_tokens(desc_text) & place_tokens):
            score += 3.0

        p18 = [
            c["mainsnak"]["datavalue"]["value"]
            for c in claims.get("P18", [])
            if isinstance(c.get("mainsnak", {}).get("datavalue", {}).get("value"), str)
        ]
        p373 = [
            c["mainsnak"]["datavalue"]["value"]
            for c in claims.get("P373", [])
            if isinstance(c.get("mainsnak", {}).get("datavalue", {}).get("value"), str)
        ]
        if p18 or p373:
            scored.append((score, {"p18": p18, "p373": p373}))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    for _, payload in scored:
        if payload["p18"]:
            resolved = _commons_file_info(payload["p18"], allow_portrait=allow_portrait)
            if resolved:
                return resolved[0]
        for cat in payload["p373"][:1]:
            cat_imgs = _commons_category_images(cat, allow_portrait=allow_portrait)
            if cat_imgs:
                return cat_imgs[0]
    return None


def _wikipedia_lead_image(
    queries: list[str],
    *,
    langs: tuple[str, ...] = ("en", "fr"),
    city: str = "",
    region: str = "",
    country: str = "",
    latitude: float | None = None,
    longitude: float | None = None,
    max_distance_km: float = 2.0,
    allow_portrait: bool = False,
    require_location: bool = False,
    name_token_sets: list[set[str]] | None = None,
) -> dict | None:
    """Search Wikipedia articles across languages and return the best matching lead photo."""
    place_slugs = [_slugify(p) for p in (city, region, country) if p and _slugify(p)]
    city_slug = _slugify(city) if city else ""

    for lang in langs:
        for query in queries[:3]:
            q = query.strip()
            if not q:
                continue
            try:
                result = _get(
                    f"https://{lang}.wikipedia.org/w/api.php",
                    action="query",
                    format="json",
                    generator="search",
                    gsrsearch=q,
                    gsrlimit=6,
                    prop="pageimages|coordinates|extracts|pageprops",
                    piprop="original|thumbnail",
                    pithumbsize=1280,
                    exintro=1,
                    explaintext=1,
                    exchars=350,
                    exlimit=6,
                )
            except (requests.RequestException, ValueError, KeyError, TypeError):
                continue

            pages = result.get("query", {}).get("pages", {}).values()
            scored: list[tuple[float, dict]] = []
            for page in pages:
                props = page.get("pageprops", {})
                if "disambiguation" in props:
                    continue
                title_slug = _slugify(page.get("title", ""))
                if title_slug.startswith(("list-of-", "liste-", "history-of-", "histoire-de-", "timeline-of-", "chronologie-")):
                    continue

                title_tokens = _tokens(page.get("title", ""))
                # Check title relevance against any cleaned name variant
                best_overlap = 0.0
                best_precision = 0.0
                if name_token_sets:
                    for nset in name_token_sets:
                        if not nset:
                            continue
                        common = len(nset & title_tokens)
                        overlap = common / len(nset)
                        precision = common / max(len(title_tokens), 1)
                        if overlap > best_overlap or (overlap == best_overlap and precision > best_precision):
                            best_overlap = overlap
                            best_precision = precision
                    # Require at least half of the variant's significant tokens in the title,
                    # and reject loosely related articles whose title has many unrelated words.
                    if best_overlap < 0.5 or (len(title_tokens) > 3 and best_precision < 0.4):
                        continue

                intro_slug = _slugify(page.get("title", "") + " " + page.get("extract", ""))
                location_matched = False
                if city_slug and f"-{city_slug}-" in f"-{intro_slug}-":
                    location_matched = True
                elif place_slugs and any(f"-{ps}-" in f"-{intro_slug}-" for ps in place_slugs):
                    location_matched = True

                coords = page.get("coordinates")
                coord_matched = False
                if latitude is not None and longitude is not None and coords:
                    dist = _distance_km(coords[0]["lat"], coords[0]["lon"], latitude, longitude)
                    if dist > max_distance_km:
                        continue
                    coord_matched = True
                elif require_location and not location_matched:
                    continue

                if require_location and city_slug and not location_matched and not coord_matched:
                    continue

                image = page.get("original") or {}
                thumb = page.get("thumbnail") or {}
                url = image.get("source", "")
                thumb_url = thumb.get("source", "")
                if not url:
                    continue
                filename = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
                if not _is_valid_photo(url, filename, width=image.get("width"), height=image.get("height"),
                                       allow_portrait=allow_portrait):
                    continue

                score = best_overlap * 10.0 - (page.get("index", 5) * 0.5)
                if coord_matched:
                    score += 6.0
                if location_matched:
                    score += 4.0
                if name_token_sets and any(nset <= set(_slugify(filename).split("-")) for nset in name_token_sets if nset):
                    score += 2.0

                scored.append((score, dict(
                    url=url,
                    thumb=thumb_url or url,
                    source_page="https://commons.wikimedia.org/wiki/File:" + requests.utils.quote(filename),
                    title=filename,
                    width=image.get("width"),
                    height=image.get("height"),
                )))

            if scored:
                scored.sort(key=lambda pair: pair[0], reverse=True)
                return scored[0][1]
    return None


def _commons_search_image(
    queries: list[str],
    *,
    name_token_sets: list[set[str]] | None = None,
    allow_portrait: bool = False,
) -> dict | None:
    """Fallback search on Wikimedia Commons for a valid photo matching the entity."""
    for query in queries[:3]:
        q = query.strip()
        if not q:
            continue
        try:
            data = _get(
                "https://commons.wikimedia.org/w/api.php",
                action="query",
                format="json",
                generator="search",
                gsrsearch=q,
                gsrnamespace=6,
                gsrlimit=15,
                prop="imageinfo",
                iiprop="url|size|mime",
                iiurlwidth=1280,
            )
        except (requests.RequestException, ValueError, KeyError, TypeError):
            continue

        pages = sorted(data.get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
        for page in pages:
            info_list = page.get("imageinfo") or []
            if not info_list:
                continue
            info = info_list[0]
            url = info.get("url", "")
            filename = unquote(urlsplit(url).path.rsplit("/", 1)[-1]) if url else ""
            if not _is_valid_photo(url, filename, width=info.get("width"), height=info.get("height"),
                                   allow_portrait=allow_portrait):
                continue
            if name_token_sets:
                ftokens = _tokens(filename)
                if not any(nset & ftokens for nset in name_token_sets if nset):
                    continue
            return dict(
                url=url,
                thumb=info.get("thumburl") or url,
                source_page=info.get("descriptionurl")
                or ("https://commons.wikimedia.org/wiki/File:" + requests.utils.quote(filename)),
                title=filename,
                width=info.get("width"),
                height=info.get("height"),
            )
    return None


def download_validated_image(image: dict) -> tuple[bytes, str] | None:
    """Download and validate (JPEG/WEBP/PNG, >=150px) an image dict, trying thumb then original."""
    from PIL import Image
    from . import city_photos

    for url in dict.fromkeys((image.get("thumb"), image.get("url"))):
        if not url:
            continue
        result = city_photos.download_web_image(url)
        if not result:
            continue
        content, _ = result
        try:
            with Image.open(BytesIO(content), formats=["JPEG", "WEBP", "PNG"]) as decoded:
                if min(decoded.size) < 150:
                    continue
                fmt = (decoded.format or "JPEG").upper()
                ext = {"JPEG": ".jpg", "WEBP": ".webp", "PNG": ".png"}.get(fmt, ".jpg")
                decoded.load()
                return content, ext
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
    return None


# ---------------------------------------------------------------------------
# Auto-photo resolvers for all 7 entity types
# ---------------------------------------------------------------------------

def monument_image(
    name: str,
    city: str,
    latitude: float | None,
    longitude: float | None,
    *,
    region: str = "",
    country: str = "",
) -> dict | None:
    """Find a reliable photograph for a monument across Wikipedia, Wikidata, and Commons."""
    variants = _name_variants(name)
    place_tokens = _tokens(city)
    token_sets = [(_tokens(v) - place_tokens) or _tokens(v) for v in variants]
    token_sets = [ts for ts in token_sets if ts]
    located = latitude is not None and longitude is not None
    if not token_sets or (not city.strip() and not located):
        return None

    wiki_queries = []
    for v in variants[:2]:
        wiki_queries.append(f"{v} {city}".strip() if city and city.casefold() not in v.casefold() else v)
    if variants and variants[0] not in wiki_queries:
        wiki_queries.append(variants[0])

    # 1. Wikidata (P18 image or P373 Commons category — fast, multilingual, exact curated photo)
    wd_queries = list(variants[:2])
    if city:
        wd_queries.append(f"{variants[0]} {city}".strip())
    found = _wikidata_image(
        wd_queries,
        langs=("en", "fr"),
        city=city,
        region=region,
        country=country,
        latitude=latitude,
        longitude=longitude,
        max_distance_km=1.5,
        allow_portrait=False,
    )
    if found:
        return found

    # 2. Wikipedia (EN then FR)
    found = _wikipedia_lead_image(
        wiki_queries,
        langs=("en", "fr"),
        city=city,
        region=region,
        country=country,
        latitude=latitude,
        longitude=longitude,
        max_distance_km=1.5,
        allow_portrait=False,
        require_location=True,
        name_token_sets=token_sets,
    )
    if found:
        return found

    # 3. Wikimedia Commons search fallback
    commons_queries = [
        f"{variants[0]} {city}".strip() if city and city.casefold() not in variants[0].casefold() else variants[0],
    ]
    if len(variants) > 1 and city:
        commons_queries.append(f"{variants[1]} {city}".strip())
    return _commons_search_image(commons_queries, name_token_sets=token_sets, allow_portrait=False)


def country_image(name: str) -> dict | None:
    """Find a representative photograph for a country (avoiding flags/maps)."""
    variants = _name_variants(name)
    if not variants:
        return None
    token_sets = [_tokens(v) for v in variants if _tokens(v)]

    # 1. Wikidata P18 is specifically a photograph (flags are P41, maps are P242)
    found = _wikidata_image(variants, langs=("fr", "en"), allow_portrait=False)
    if found:
        return found

    # 2. Wikipedia lead image (filtered against flags/maps/SVGs)
    found = _wikipedia_lead_image(variants, langs=("en", "fr"), allow_portrait=False, name_token_sets=token_sets)
    if found:
        return found

    # 3. Wikimedia Commons fallback
    return _commons_search_image([f"{variants[0]} landscape", variants[0]], name_token_sets=token_sets)


def region_image(name: str, country: str = "") -> dict | None:
    """Find a representative photograph for a region/state/province (FR & EN, avoiding flags/maps)."""
    variants = _name_variants(name)
    if not variants:
        return None
    token_sets = [_tokens(v) for v in variants if _tokens(v)]
    queries = [f"{variants[0]}, {country}".strip(", "), variants[0]] if country else list(variants)

    # 1. Wikidata P18 / P373 (resolves French/English region names cleanly without flags/maps)
    found = _wikidata_image(variants + queries, langs=("fr", "en"), country=country, allow_portrait=False)
    if found:
        return found

    # 2. Wikipedia EN & FR
    found = _wikipedia_lead_image(
        queries,
        langs=("en", "fr"),
        country=country,
        allow_portrait=False,
        name_token_sets=token_sets,
    )
    if found:
        return found

    # 3. Wikimedia Commons fallback
    commons_queries = [f"{variants[0]} {country}".strip(), variants[0]]
    return _commons_search_image(commons_queries, name_token_sets=token_sets)


def city_image(name: str, region: str = "", country: str = "") -> dict | None:
    """Find a representative photograph for a city (EN & FR Wikipedia, Wikidata, Commons)."""
    variants = _name_variants(name)
    if not variants:
        return None
    token_sets = [_tokens(v) for v in variants if _tokens(v)]
    queries: list[str] = []
    if region:
        queries.append(f"{variants[0]}, {region}")
    if country:
        queries.append(f"{variants[0]}, {country}")
    queries.append(variants[0])

    # 1. Wikipedia EN & FR
    found = _wikipedia_lead_image(
        queries,
        langs=("en", "fr"),
        region=region,
        country=country,
        allow_portrait=False,
        name_token_sets=token_sets,
    )
    if found:
        return found

    # 2. Wikidata P18 / P373
    found = _wikidata_image(queries, langs=("en", "fr"), region=region, country=country, allow_portrait=False)
    if found:
        return found

    # 3. Wikimedia Commons fallback
    commons_queries = [
        f"{variants[0]} {region}".strip() if region else f"{variants[0]} skyline",
        variants[0],
    ]
    return _commons_search_image(commons_queries, name_token_sets=token_sets)


def event_image(
    name: str,
    *,
    year: int | None = None,
    city: str = "",
    region: str = "",
    country: str = "",
) -> dict | None:
    """Find a historical photograph or illustration for an event."""
    variants = _name_variants(name)
    if not variants:
        return None
    token_sets = [_tokens(v) for v in variants if _tokens(v)]
    queries = list(variants[:2])
    if year:
        queries.append(f"{variants[0]} {year}")

    # 1. Wikidata (FR then EN — events are often titled in French)
    found = _wikidata_image(queries, langs=("fr", "en"), city=city, region=region, country=country, allow_portrait=True)
    if found:
        return found

    # 2. Wikipedia (FR then EN)
    found = _wikipedia_lead_image(
        queries,
        langs=("fr", "en"),
        city=city,
        region=region,
        country=country,
        allow_portrait=True,
        name_token_sets=token_sets,
    )
    if found:
        return found

    # 3. Wikimedia Commons fallback
    commons_queries = [f"{variants[0]} {year}".strip() if year else variants[0]]
    if city or country:
        commons_queries.append(f"{variants[0]} {city or country}".strip())
    return _commons_search_image(commons_queries, name_token_sets=token_sets, allow_portrait=True)


def person_image(
    name: str,
    *,
    category: str = "",
    birth_year: int | None = None,
    country: str = "",
) -> dict | None:
    """Find a portrait photograph for a historical person."""
    variants = _name_variants(name)
    if not variants:
        return None
    token_sets = [_tokens(v) for v in variants if _tokens(v)]

    # 1. Wikidata P18 (nearly every notable person has a curated portrait on Wikidata)
    found = _wikidata_image(variants, langs=("en", "fr"), country=country, allow_portrait=True)
    if found:
        return found

    # 2. Wikipedia (EN then FR)
    found = _wikipedia_lead_image(
        variants,
        langs=("en", "fr"),
        country=country,
        allow_portrait=True,
        name_token_sets=token_sets,
    )
    if found:
        return found

    # 3. Wikimedia Commons fallback
    commons_queries = [f"{variants[0]} portrait", variants[0]]
    if birth_year:
        commons_queries.append(f"{variants[0]} {birth_year}")
    return _commons_search_image(commons_queries, name_token_sets=token_sets, allow_portrait=True)


def legend_image(
    name: str,
    *,
    category: str = "",
    summary: str = "",
    country: str = "",
    year: int | None = None,
) -> dict | None:
    """Find an illustration or photograph for a legend/folklore entry."""
    cleaned = _LEGEND_PREFIX_RE.sub("", _EMOJI_RE.sub("", name or "").strip()).strip()
    variants = _name_variants(cleaned or name)
    if not variants:
        return None
    token_sets = [_tokens(v) for v in variants if _tokens(v)]

    # 1. Wikidata (FR then EN)
    found = _wikidata_image(variants, langs=("fr", "en"), country=country, allow_portrait=True)
    if found:
        return found

    # 2. Wikipedia (FR then EN)
    found = _wikipedia_lead_image(
        variants,
        langs=("fr", "en"),
        country=country,
        allow_portrait=True,
        name_token_sets=token_sets,
    )
    if found:
        return found

    # 3. Existing specialized legend search (FR->EN dictionary + category hints + Commons)
    from .city_photos import search_legend_images
    candidates = search_legend_images(
        legend_name=name,
        legend_category=category or None,
        summary=summary or None,
        country=country or None,
        year_reported=year,
    )
    for item in candidates[:5]:
        url = item.get("url", "")
        filename = unquote(urlsplit(url).path.rsplit("/", 1)[-1]) if url else ""
        if _is_valid_photo(url, filename, width=item.get("width"), height=item.get("height"), allow_portrait=True):
            return dict(
                url=url,
                thumb=item.get("thumb_url") or url,
                source_page=item.get("source_page", ""),
                title=item.get("title") or filename,
                width=item.get("width"),
                height=item.get("height"),
            )
    return None


def invention_image(name: str, *, inventor: str = "", year: int | None = None) -> dict | None:
    """Find a photograph or historical diagram/illustration for an invention."""
    variants = _name_variants(name)
    if not variants:
        return None
    token_sets = [_tokens(v) for v in variants if _tokens(v)]
    first_inventor = inventor.split(",")[0].strip() if inventor else ""
    queries: list[str] = []
    if first_inventor:
        queries.append(f"{variants[0]} {first_inventor}")
    queries.extend(variants[:2])

    found = _wikidata_image(queries, langs=("en", "fr"), country=first_inventor, allow_portrait=True)
    if found:
        return found

    found = _wikipedia_lead_image(
        queries, langs=("en", "fr"), country=first_inventor,
        allow_portrait=True, name_token_sets=token_sets,
    )
    if found:
        return found

    commons_queries = [f"{variants[0]} {first_inventor}".strip() if first_inventor else variants[0], variants[0]]
    return _commons_search_image(commons_queries, name_token_sets=token_sets, allow_portrait=True)


def creation_image(name: str, *, creator: str = "", category: str = "", year: int | None = None) -> dict | None:
    """Find an accurate artwork/manuscript/album image for a creation, disambiguated by creator.

    Never grabs an unrelated homonym (e.g. 'Pizza quatre saisons' for Vivaldi's 'Les Quatre Saisons');
    falls back to the creator's portrait if the work itself has no dedicated free image.
    """
    variants = _name_variants(name)
    if not variants:
        return None
    token_sets = [_tokens(v) for v in variants if _tokens(v)]
    first_creator = creator.split(",")[0].strip() if creator else ""
    creator_surname = first_creator.split()[-1] if first_creator else ""

    queries: list[str] = []
    if first_creator:
        queries.append(f"{variants[0]} {first_creator}")
    if creator_surname and creator_surname != first_creator:
        queries.append(f"{variants[0]} {creator_surname}")
    queries.append(variants[0])

    # 1. Wikipedia (require creator surname in title/extract when creator is known to reject homonyms like pizza!)
    found = _wikipedia_lead_image(
        queries,
        langs=("en", "fr"),
        city=creator_surname,
        allow_portrait=True,
        require_location=bool(creator_surname),
        name_token_sets=token_sets,
    )
    if found:
        return found

    # 2. Wikidata with creator context (only when creator surname appears in query)
    wd_queries = [q for q in queries if creator_surname and creator_surname.casefold() in q.casefold()] or queries[:1]
    found = _wikidata_image(wd_queries, langs=("en", "fr"), country=creator_surname, allow_portrait=True)
    if found:
        return found

    # 3. Wikimedia Commons with creator disambiguation
    commons_queries = [f"{variants[0]} {creator_surname}".strip()] if creator_surname else [variants[0]]
    found = _commons_search_image(commons_queries, name_token_sets=token_sets, allow_portrait=True)
    if found:
        return found

    # 4. Graceful fallback: portrait of the creator (e.g. Vivaldi) rather than an unrelated homonym
    if first_creator:
        return person_image(first_creator)
    return None


def _wiki(query: str, *, commons: bool = False, article: bool = False, french: bool = False) -> list[dict]:
    host = "commons.wikimedia.org" if commons else ("fr.wikipedia.org" if french else "en.wikipedia.org")
    if article:
        params = dict(generator="images", titles=query, gimlimit=50, redirects=1)
    else:
        params = dict(generator="search", gsrsearch=query, gsrnamespace=6 if commons else 0,
                      gsrlimit=35 if commons else 12)
    if commons or article:
        params.update(prop="imageinfo", iiprop="url|size|mime", iiurlwidth=500)
    else:
        params.update(prop="pageimages|info", piprop="thumbnail|original", pithumbsize=500, inprop="url")
    data = _get(f"https://{host}/w/api.php", action="query", format="json", **params)
    pages = data.get("query", {}).get("pages", {}).values()
    images = []
    for page in sorted(pages, key=lambda p: p.get("index", 0)):
        info = (page.get("imageinfo") or [page.get("original") or {}])[0]
        url = info.get("url") or info.get("source", "")
        if not urlsplit(url).path.lower().endswith((".jpg", ".jpeg", ".webp", ".png")):
            continue
        if info.get("width", 0) < 200 or info.get("height", 0) < 150:
            continue
        images.append(dict(url=url, title=page["title"], width=info["width"], height=info["height"],
                           source_page=info.get("descriptionurl") or page.get("fullurl", ""),
                           thumb_url=info.get("thumburl") or page.get("thumbnail", {}).get("source") or url))
    return images


def _openverse(query: str) -> list[dict]:
    data = _get("https://api.openverse.org/v1/images/", q=query, license="cc0,pdm", page_size=20)
    images = []
    for item in data["results"]:
        license_code = item.get("license")
        if license_code not in ("cc0", "pdm") or item.get("mature"):
            continue
        url = item.get("url") or ""
        page = item.get("foreign_landing_url") or ""
        thumb = item.get("thumbnail") or url
        if not all(value.startswith("https://") for value in (url, page, thumb)):
            continue
        if urlsplit(url).path.lower().endswith((".gif", ".svg", ".tiff", ".tif", ".pdf")):
            continue
        credit = " · ".join(filter(None, ("Openverse", item.get("source"), item.get("creator"),
                                          license_code.upper())))
        images.append(dict(url=url, thumb_url=thumb, title=item.get("title") or item["source"],
                           width=item.get("width"), height=item.get("height"), source_page=page,
                           attribution=credit, license=license_code))
    return images


def _search(source: str, name: str, context: str, free: bool, fallback: str) -> list[dict]:
    query = f"{name} {context}".strip()
    if source == "wikipedia":
        if free:
            return _wiki(query) or (_wiki(fallback) if fallback and fallback != query else _wiki(name, french=True))
        title = f"{name}, {context}" if context else name
        return (_wiki(title, article=True) or _wiki(name, article=True, french=True)
                or _wiki(query))
    def lookup(term: str) -> list[dict]:
        return _openverse(term) if source == "openverse" else _wiki(term, commons=True)

    images = lookup(query)
    if not images and (fallback or name) != query:
        images = lookup(fallback or name)
    return images


def geographic_images(name: str, region: str | None = None, country: str | None = None,
                      *, query: str = "", label: str = "", source: str = "all") -> dict:
    context = region or country or ""
    fallback = ""
    if query.strip():
        name, context = query.strip()[:160], ""
    elif label:
        words = _extract_keywords(re.sub(r"[^\w\s]", " ", label.split("—")[0]))
        keywords = [w for w in words if w.casefold() not in name.casefold().split()]
        terms = [_FR_EN_ANNOTATION_DICT[w.lower()].split()[0] for w in keywords
                 if w.lower() in _FR_EN_ANNOTATION_DICT]
        terms.extend(w for w in keywords if w.lower() not in _FR_EN_ANNOTATION_DICT)
        subject = " ".join(terms[:3])
        year = re.search(r"\b(?:1[0-9]{3}|20[0-9]{2})\b", label)
        fallback = f"{name} {terms[0]}" if terms else name
        context = f"{subject} {year[0]}".strip() if year else subject
        if not year and subject:
            if len(terms) == 1:
                fallback = name

    sources = ("wikipedia", "commons", "openverse") if source == "all" else (source,)
    batches = []
    unavailable = []
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        jobs = {key: pool.submit(_search, key, name, context, bool(query or label), fallback)
                for key in sources}
        for key, job in jobs.items():
            try:
                batches.append([dict(item, provider=key) for item in job.result()])
            except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
                logging.getLogger(__name__).warning("Photo search %s: %s", key, exc)
                unavailable.append(key)
    images: dict[str, dict] = {}
    for group in zip_longest(*batches):
        for item in group:
            if item:
                parts = urlsplit(item["url"])
                key = item["url"]
                if parts.hostname == "upload.wikimedia.org":
                    key = unquote(parts.path).replace(" ", "_")
                entry = images.setdefault(key, dict(item, providers=[]))
                if item["provider"] not in entry["providers"]:
                    entry["providers"].append(item["provider"])
                if item.get("attribution"):
                    entry.update(attribution=item["attribution"], license=item["license"])
    results = list(images.values())
    if name and not query:
        results.sort(key=lambda item: name.casefold() not in item["title"].casefold())
    return {"images": results, "unavailable": unavailable}


def _wikidata_gallery(
    queries: list[str],
    *,
    langs: tuple[str, ...] = ("en", "fr"),
    allow_portrait: bool = False,
    limit: int = 25,
) -> list[dict]:
    """Fetch P18 lead images + P373 Commons category images + Wikipedia sitelink article images via Wikidata."""
    qids: list[str] = []
    seen_qids: set[str] = set()
    for q in queries[:3]:
        q = q.strip()
        if not q:
            continue
        for lang in langs:
            try:
                res = _get(
                    "https://www.wikidata.org/w/api.php",
                    action="wbsearchentities",
                    format="json",
                    search=q,
                    language=lang,
                    limit=3,
                )
            except (requests.RequestException, ValueError, KeyError, TypeError):
                continue
            for hit in res.get("search", []):
                qid = hit.get("id")
                if qid and qid not in seen_qids:
                    seen_qids.add(qid)
                    qids.append(qid)
            if qids:
                break
        if len(qids) >= 3:
            break

    if not qids:
        return []

    try:
        ent_data = _get(
            "https://www.wikidata.org/w/api.php",
            action="wbgetentities",
            format="json",
            ids="|".join(qids[:3]),
            props="claims|sitelinks",
        )
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return []

    entities = ent_data.get("entities", {})
    p18_files: list[str] = []
    categories: list[str] = []
    wiki_titles: list[tuple[str, bool]] = []

    for qid in qids[:3]:
        ent = entities.get(qid) or {}
        claims = ent.get("claims", {})
        p31_ids = {
            c.get("mainsnak", {}).get("datavalue", {}).get("value", {}).get("id")
            for c in claims.get("P31", [])
            if isinstance(c.get("mainsnak", {}).get("datavalue", {}).get("value"), dict)
        }
        if p31_ids & _DISAMBIG_LIST_QIDS:
            continue
        for c in claims.get("P18", []):
            val = c.get("mainsnak", {}).get("datavalue", {}).get("value")
            if isinstance(val, str) and val not in p18_files:
                p18_files.append(val)
        for c in claims.get("P373", []):
            val = c.get("mainsnak", {}).get("datavalue", {}).get("value")
            if isinstance(val, str) and val not in categories:
                categories.append(val)
        sitelinks = ent.get("sitelinks", {})
        for wlang in langs:
            skey = f"{wlang}wiki"
            if skey in sitelinks and isinstance(sitelinks[skey].get("title"), str):
                wiki_titles.append((sitelinks[skey]["title"], wlang == "fr"))

    gallery: list[dict] = []
    # 1. Curated P18 images first
    if p18_files:
        gallery.extend(_commons_file_info(p18_files[:6], allow_portrait=allow_portrait))
    # 2. Curated Commons category photos (immune to CirrusSearch overload!)
    for cat in categories[:2]:
        if len(gallery) >= limit:
            break
        gallery.extend(_commons_category_images(cat, allow_portrait=allow_portrait, limit=limit))
    # 3. Embedded images from linked Wikipedia articles (EN/FR)
    for title, is_fr in wiki_titles[:2]:
        if len(gallery) >= limit:
            break
        try:
            for item in _wiki(title, article=True, french=is_fr):
                fn = unquote(urlsplit(item["url"]).path.rsplit("/", 1)[-1])
                if _is_valid_photo(item["url"], fn, width=item.get("width"), height=item.get("height"),
                                   allow_portrait=allow_portrait):
                    gallery.append(item)
        except (requests.RequestException, ValueError, KeyError, TypeError):
            continue
    return gallery[:limit]


def search_entity_gallery(
    name: str,
    *,
    context: str = "",
    query: str = "",
    allow_portrait: bool = False,
    lang: str = "auto",
    limit: int = 40,
) -> list[dict]:
    """Fast parallel multi-source photo gallery search for monuments, events, persons, legends, and manual queries.

    ``lang`` can be ``'auto'`` (EN+FR, EN prioritized), ``'en'`` (English only), or ``'fr'`` (French only).
    """
    is_manual = bool((query or "").strip())
    search_term = (query or "").strip()[:160] if is_manual else (name or "").strip()
    if not search_term:
        return []

    lang_mode = (lang or "auto").strip().lower()
    if lang_mode not in ("auto", "en", "fr"):
        lang_mode = "auto"
    wd_langs: tuple[str, ...] = ("en",) if lang_mode == "en" else (("fr",) if lang_mode == "fr" else ("en", "fr"))

    variants = [search_term] if is_manual else (_name_variants(search_term) or [search_term])
    primary = variants[0]
    full_term = f"{primary} {context}".strip() if (context and not is_manual and context.casefold() not in primary.casefold()) else primary

    def _run_wikidata() -> list[dict]:
        wd_queries = list(variants[:2])
        if full_term not in wd_queries:
            wd_queries.append(full_term)
        return _wikidata_gallery(wd_queries, langs=wd_langs, allow_portrait=allow_portrait, limit=25)

    def _run_wiki(french: bool) -> list[dict]:
        out: list[dict] = []
        for term in dict.fromkeys((primary, full_term)):
            try:
                batch = _wiki(term, french=french)
            except (requests.RequestException, ValueError, KeyError, TypeError):
                batch = []
            for item in batch:
                fn = unquote(urlsplit(item["url"]).path.rsplit("/", 1)[-1])
                if _is_valid_photo(item["url"], fn, width=item.get("width"), height=item.get("height"),
                                   allow_portrait=allow_portrait):
                    out.append(item)
            if out:
                break
        return out

    def _run_commons() -> list[dict]:
        out: list[dict] = []
        for term in dict.fromkeys((full_term, primary)):
            try:
                batch = _wiki(term, commons=True)
            except (requests.RequestException, ValueError, KeyError, TypeError):
                batch = []
            for item in batch:
                fn = unquote(urlsplit(item["url"]).path.rsplit("/", 1)[-1])
                if _is_valid_photo(item["url"], fn, width=item.get("width"), height=item.get("height"),
                                   allow_portrait=allow_portrait):
                    out.append(item)
            if out:
                break
        return out

    def _run_openverse() -> list[dict]:
        try:
            return _openverse(primary)
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return []

    # Run selected sources in parallel with priority ordering: Wikidata -> Wiki -> Commons -> Openverse
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = [pool.submit(_run_wikidata)]
        if lang_mode in ("auto", "en"):
            futures.append(pool.submit(_run_wiki, False))
        if lang_mode in ("auto", "fr"):
            futures.append(pool.submit(_run_wiki, True))
        futures.append(pool.submit(_run_commons))
        futures.append(pool.submit(_run_openverse))
        ordered_batches = []
        for fut in futures:
            try:
                ordered_batches.append(fut.result())
            except Exception:
                ordered_batches.append([])

    deduped: list[dict] = []
    seen_keys: set[str] = set()
    for batch in ordered_batches:
        for item in batch:
            url = item.get("url") or ""
            if not url:
                continue
            parts = urlsplit(url)
            key = unquote(parts.path).replace(" ", "_") if parts.hostname == "upload.wikimedia.org" else url
            if key in seen_keys:
                continue
            seen_keys.add(key)
            thumb = item.get("thumb_url") or item.get("thumb") or url
            src_page = item.get("source_page") or ""
            src_host = (urlsplit(src_page).hostname or "").lower()
            if item.get("attribution"):
                source_label = item["attribution"]
            elif "commons.wikimedia.org" in src_host:
                source_label = "Wikimedia Commons"
            elif "fr.wikipedia.org" in src_host:
                source_label = "Wikipedia FR"
            elif "en.wikipedia.org" in src_host:
                source_label = "Wikipedia EN"
            elif src_host:
                source_label = src_host.replace("www.", "")
            else:
                source_label = "Wikimedia"
            clean_title = re.sub(r"^File:", "", item.get("title") or "").replace("_", " ").strip()
            clean_title = re.sub(r"\.(?:jpe?g|png|webp)$", "", clean_title, flags=re.IGNORECASE).strip()
            raw_desc = (item.get("description") or "").strip()
            if raw_desc and source_label not in raw_desc:
                full_desc = f"{raw_desc} · {source_label}"
            elif clean_title:
                full_desc = f"{clean_title} · {source_label}"
            else:
                full_desc = source_label
            deduped.append({
                "url": url,
                "thumb_url": thumb,
                "title": item.get("title") or "",
                "description": full_desc,
                "source_label": source_label,
                "width": item.get("width") or 0,
                "height": item.get("height") or 0,
                "source_page": src_page,
            })
            if len(deduped) >= limit:
                return deduped

    if len(deduped) < 3:
        # Automatic FR->EN & proper-noun relaxation for obscure/French-titled subjects (e.g. "Palais du Shehu de Bama")
        _fr_en_map = {
            "palais": "palace", "chateau": "castle", "eglise": "church", "cathedrale": "cathedral",
            "basilique": "basilica", "pont": "bridge", "gare": "station", "musee": "museum",
            "tour": "tower", "theatre": "theater", "mairie": "city hall", "capitole": "capitol",
            "forteresse": "fortress", "citadelle": "citadel", "monastere": "monastery", "abbaye": "abbey",
        }
        relaxed_tokens = [
            _fr_en_map.get(t, t)
            for t in _slugify(primary).split("-")
            if t and t not in _STOPWORDS
        ]
        fallback_terms: list[str] = []
        if relaxed_tokens:
            translated = " ".join(relaxed_tokens)
            if translated.casefold() != primary.casefold():
                fallback_terms.append(translated)
            proper_only = " ".join(t for t in relaxed_tokens if t not in _fr_en_map.values())
            if proper_only and proper_only.casefold() not in (primary.casefold(), translated.casefold()):
                fallback_terms.append(proper_only)
            if context and proper_only:
                fallback_terms.append(f"{proper_only} {context}")
        for fterm in fallback_terms[:3]:
            if len(deduped) >= limit:
                break
            extra_batches = []
            try:
                extra_batches.append(_wiki(fterm, french=False))
            except Exception:
                pass
            try:
                extra_batches.append(_wiki(fterm, commons=True))
            except Exception:
                pass
            for batch in extra_batches:
                for item in batch:
                    url = item.get("url") or ""
                    if not url:
                        continue
                    fn = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
                    if not _is_valid_photo(url, fn, width=item.get("width"), height=item.get("height"),
                                           allow_portrait=allow_portrait):
                        continue
                    parts = urlsplit(url)
                    key = unquote(parts.path).replace(" ", "_") if parts.hostname == "upload.wikimedia.org" else url
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    src_page = item.get("source_page") or ""
                    src_host = (urlsplit(src_page).hostname or "").lower()
                    source_label = "Wikimedia Commons" if "commons.wikimedia.org" in src_host else (
                        "Wikipedia EN" if "en.wikipedia.org" in src_host else "Wikimedia"
                    )
                    clean_title = re.sub(r"^File:", "", item.get("title") or "").replace("_", " ").strip()
                    clean_title = re.sub(r"\.(?:jpe?g|png|webp)$", "", clean_title, flags=re.IGNORECASE).strip()
                    deduped.append({
                        "url": url,
                        "thumb_url": item.get("thumb_url") or item.get("thumb") or url,
                        "title": item.get("title") or "",
                        "description": f"{clean_title} · {source_label}" if clean_title else source_label,
                        "source_label": source_label,
                        "width": item.get("width") or 0,
                        "height": item.get("height") or 0,
                        "source_page": src_page,
                    })
                    if len(deduped) >= limit:
                        return deduped
    return deduped
