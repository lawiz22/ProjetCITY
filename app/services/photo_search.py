"""Bounded, parallel photo searches for geographic profiles and their annotations."""
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
import logging
import math
import re
from urllib.parse import unquote, urlsplit

import requests

from .city_photos import USER_AGENT, _FR_EN_ANNOTATION_DICT, _extract_keywords


def monument_image(name: str, city: str, latitude: float | None, longitude: float | None) -> dict | None:
    """Only consider a matching landmark article's own free lead photograph."""
    from .monument_service import slugify

    place = slugify(city)
    words = set(slugify(name).split("-")) - {"de", "du", "des", "la", "le", "the", "of", "and", "l", "d", ""}
    words -= set(place.split("-"))
    located = latitude is not None and longitude is not None
    if not words or (not place and not located):
        return None
    for lang in ("en", "fr"):
        result = _get(f"https://{lang}.wikipedia.org/w/api.php", action="query", format="json",
                      generator="search", gsrsearch=f"{name} {city}".strip(), gsrlimit=5,
                      prop="pageimages|coordinates|extracts|pageprops", piprop="original|thumbnail",
                      pithumbsize=1024, exintro=1, explaintext=1, exchars=300, exlimit=5)
        matches = []
        for page in result.get("query", {}).get("pages", {}).values():
            props = page.get("pageprops", {})
            title = slugify(page["title"])
            if "disambiguation" in props or not words <= set(title.split("-")):
                continue
            if title.startswith(("list-of-", "liste-", "history-of-", "histoire-")):
                continue
            intro = slugify(page["title"] + " " + page.get("extract", ""))
            if place and f"-{place}-" not in f"-{intro}-":
                continue
            if latitude is not None and longitude is not None:
                coords = page.get("coordinates")
                if not coords:
                    continue
                # Local distance in km; reject namesakes outside the immediate vicinity.
                distance = 111.2 * math.hypot(coords[0]["lat"] - latitude,
                    (coords[0]["lon"] - longitude) * math.cos(math.radians(latitude)))
                if not distance <= 1.0:
                    continue
            image = page.get("original", {})
            url = image.get("source", "")
            filename = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
            if not url.startswith("https://upload.wikimedia.org/wikipedia/commons/"):
                continue
            if not filename.lower().endswith((".jpg", ".jpeg", ".webp")):
                continue
            tokens = set(slugify(filename).split("-"))
            if not words <= tokens or tokens & {"map", "carte", "plan", "logo", "drawing", "painting", "portrait", "gravure"}:
                continue
            matches.append(dict(url=url, thumb=page.get("thumbnail", {}).get("source"),
                                source_page="https://commons.wikimedia.org/wiki/File:" + requests.utils.quote(filename),
                                title=filename))
        if matches:
            return matches[0] if len(matches) == 1 else None
    return None


def _get(url: str, **params) -> dict:
    response = requests.get(url, params=params, headers={"User-Agent": USER_AGENT}, timeout=(3, 6))
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("Invalid photo search response")
    if "error" in data:
        raise ValueError(data["error"])
    return data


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
