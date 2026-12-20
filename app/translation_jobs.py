"""Browser-driven batches. Commit the claim before generate() opens its own transaction."""
from __future__ import annotations

import hashlib
import json
import uuid

from flask import Blueprint, abort, g, jsonify, render_template, request, url_for
from psycopg.errors import UniqueViolation

from .db import get_db
from .services import ai_service, translation_content, translations

jobs = Blueprint("jobs", __name__, url_prefix="/translation-jobs")
KINDS = dict(ui="Interface", city="Villes", region="Régions", country="Pays",
             event="Événements", person="Personnalités", monument="Monuments", legend="Légendes")
FAILURES = {"error", "uncertain"}


@jobs.before_request
def _access():
    if not g.get("user"):
        abort(401)
    g.job_languages = {
        row["code"]: row["name"] for row in translations.languages()
        if row["state"] in ("draft", "active") and row["code"] != "fr"
        and translations.can_edit(row["code"])
    }
    if not g.job_languages:
        abort(403)


@jobs.after_request
def _private(response):
    response.cache_control.no_store = True
    return response


def _load(job_id, lock=False):
    row = get_db().execute(
        "SELECT *, lease_until <= clock_timestamp() AS expired FROM translation_jobs "
        "WHERE id=? AND owner_id=?" + (" FOR UPDATE" if lock else ""),
        (job_id, g.user["user_id"]),
    ).fetchone()
    if not row:
        abort(404)
    if row["lang"] not in g.job_languages:
        abort(403)
    return dict(row)


def _save(job):
    db = get_db()
    busy = next((e for e in job["entries"] if e["state"] == "busy"), None)
    # Controls may change state during a call, but must never extend its lease.
    row = db.execute(
        """UPDATE translation_jobs SET state=?, entries=?::jsonb, revision=revision+1,
           updated_at=clock_timestamp(), operation=?, target=?,
           lease_until=CASE WHEN ?::uuid IS NULL THEN NULL
                            ELSE coalesce(lease_until, clock_timestamp()+interval '10 minutes') END
           WHERE id=? RETURNING revision""",
        (job["state"], json.dumps(job["entries"]), job["operation"],
         busy["ident"] if busy else None, job["operation"], job["id"]),
    ).fetchone()
    job["revision"] = row["revision"]
    db.commit()


@jobs.get("", strict_slashes=False)
def index():
    recent = get_db().execute(
        """SELECT id,lang,kind,state,created_at FROM translation_jobs
           WHERE owner_id=? AND lang=ANY(?) ORDER BY updated_at DESC LIMIT 50""",
        (g.user["user_id"], list(g.job_languages)),
    ).fetchall()
    job_id = request.args.get("job", type=int)
    return render_template("web/translation_jobs.html", page_title="Lots de traduction",
                           languages=g.job_languages, kinds=KINDS, recent=recent,
                           job=_load(job_id) if job_id else None)


def _settings(form):
    lang = form.get("lang")
    if lang not in g.job_languages:
        abort(403)
    kind = form.get("kind")
    status = form.get("status", "missing")
    priority = form.get("priority", "name")
    try:
        limit = int(form.get("limit", "25"))
    except ValueError:
        abort(400)
    if (kind not in KINDS or status not in ("missing", "stale")
            or priority not in ("name", "id", "volume") or not 1 <= limit <= 100):
        abort(400)
    provider = form.get("provider")
    model = form.get("model", "").strip()
    if provider not in ai_service.PROVIDERS or not model or len(model) > 200:
        abort(400)
    return dict(lang=lang, kind=kind, status=status, priority=priority, limit=limit,
                provider=provider, model=model, country=form.get("country", "").strip(),
                region=form.get("region", "").strip(),
                keys=[s.strip() for s in form.get("keys", "").split(",") if s.strip()],
                previous=[])


def _digest(source):
    return hashlib.sha256(source.encode()).hexdigest()


def _eligible(cfg, ident):
    return {s["key"]: s["source"] for s in translations.sections(cfg["lang"], cfg["kind"], ident)
            if s["status"] == cfg["status"] and (s["source"] or "").strip()
            and (not cfg["keys"] or s["key"] in cfg["keys"])}


def _selection(cfg):
    ui = cfg["kind"] == "ui"
    candidates = {0: "Interface"} if ui else {}
    if not ui:
        countries = {name.strip() for name in cfg["country"].split(";") if name.strip()}
        for country in sorted(countries or {""}):
            candidates.update(translation_content.candidates(
                cfg["kind"], country=country, region=cfg["region"]))
    excluded = 0
    previous = set(cfg["previous"])
    entries = []
    for ident, name in candidates.items():
        if not ui and ident in previous:
            excluded += 1
            continue
        sources = _eligible(cfg, ident)
        keys = sorted(k for k in sources if not ui or k not in previous)
        if not keys:
            excluded += 1
            continue
        size = 20 if ui else len(keys)
        for start in range(0, len(keys), size):
            group = keys[start:start + size]
            entries.append(dict(ident=ident, name=name, state="ready", tokens=0,
                                chars=sum(len(sources[k]) for k in group),
                                hashes={k: _digest(sources[k]) for k in group}))
    entries.sort(key=lambda e: (
        {"id": e["ident"], "name": e["name"].casefold(), "volume": -e["chars"]}[cfg["priority"]],
        e["ident"]))
    cfg.update(eligible=len(entries), excluded=excluded)
    return entries[:cfg["limit"]]


@jobs.post("/preview")
def preview():
    if request.form.get("previous"):
        old = _load(request.form.get("previous", type=int))
        if old["state"] != "done":
            abort(409)
        cfg = old["settings"]
        for entry in old["entries"]:
            cfg["previous"].extend(entry["hashes"] if old["kind"] == "ui" else [entry["ident"]])
    else:
        cfg = _settings(request.form)
    entries = _selection(cfg)
    if not entries:
        return jsonify(error=f"Aucun élément admissible ({cfg['excluded']} exclus)."), 422
    db = get_db()
    row = db.execute(
        """INSERT INTO translation_jobs(owner_id,lang,kind,state,settings,entries)
           VALUES(?,?,?,'preview',?::jsonb,?::jsonb) RETURNING id""",
        (g.user["user_id"], cfg["lang"], cfg["kind"], json.dumps(cfg), json.dumps(entries)),
    ).fetchone()
    db.commit()
    return jsonify(url=url_for("jobs.index", job=row["id"]))


def _settle(job):
    if job["state"] != "cancelled" and not any(
            e["state"] in ("ready", "busy") for e in job["entries"]):
        job["state"] = "done"


def _control(job, action):
    state = job["state"]
    if action == "cancel" and state in ("preview", "running", "paused"):
        job["state"] = "cancelled"
        for entry in job["entries"]:
            if entry["state"] == "ready":
                entry["state"] = "cancelled"
    elif action == "pause" and state == "running":
        job["state"] = "paused"
    elif action == "start" and state in ("preview", "paused", "running") and not job["operation"]:
        job["state"] = "running"
    elif action == "retry" and state == "done":
        failed = [e for e in job["entries"] if e["state"] in FAILURES]
        if not failed or (any(e["state"] == "uncertain" for e in failed)
                          and request.form.get("ack") != "1"):
            abort(409)
        for entry in failed:
            entry.update(state="ready", error="")
        job["state"] = "running"
    else:
        abort(409)


def _generate(job, entry):
    cfg = job["settings"]
    try:
        sources = _eligible(cfg, entry["ident"])
        if any(k not in sources or _digest(sources[k]) != digest
               for k, digest in entry["hashes"].items()):
            return "skipped", 0, "Source ou statut modifié : refaire un aperçu."
        tokens = translations.generate(job["lang"], job["kind"], entry["ident"],
                                       list(entry["hashes"]), cfg["provider"], cfg["model"],
                                       batch_id=job["id"])
        return "success", tokens, ""
    except PermissionError:
        return "ready", 0, "Vérifiez les droits, la clé et le quota avant de reprendre."
    except ValueError as exc:
        return "error", 0, str(exc)
    except Exception:
        # A timeout or an interrupted commit cannot safely be retried automatically.
        return "uncertain", 0, "Résultat inconnu. Vérifiez les propositions avant relance."
    finally:
        get_db().rollback()


def _step(job):
    if job["state"] != "running" or job["operation"]:
        abort(409)
    entry = next(e for e in job["entries"] if e["state"] == "ready")
    # Release abandoned cross-batch reservations even if that owner never returns.
    # The original batch retains its operation and must still reconcile the result.
    get_db().execute(
        """UPDATE translation_jobs SET target=NULL WHERE lang=? AND kind=? AND target=?
           AND operation IS NOT NULL AND lease_until <= clock_timestamp()""",
        (job["lang"], job["kind"], entry["ident"]),
    )
    entry["state"] = "busy"
    operation = job["operation"] = uuid.uuid4()
    try:
        _save(job)
    except UniqueViolation:
        get_db().rollback()
        return jsonify(error="Cette fiche est déjà en traitement dans un autre lot."), 409
    result, tokens, error = _generate(job, entry)
    job = _load(job["id"], lock=True)
    if job["operation"] != operation:
        abort(409)
    entry = next(e for e in job["entries"] if e["state"] == "busy")
    job["operation"] = None
    if result == "ready":
        if job["state"] == "cancelled":
            result = "cancelled"
        else:
            job["state"] = "paused"
    entry.update(state=result, tokens=tokens, error=error)
    _settle(job)
    _save(job)
    return _progress(job)


def _progress(job):
    return jsonify(state=job["state"], revision=job["revision"],
                   completed=sum(e["state"] not in ("ready", "busy") for e in job["entries"]),
                   tokens=sum(e["tokens"] for e in job["entries"]))


@jobs.post("/<int:job_id>")
def act(job_id):
    job = _load(job_id, lock=True)
    action = request.form.get("action")
    if request.form.get("revision", type=int) != job["revision"]:
        abort(409)
    if job["expired"]:
        entry = next(e for e in job["entries"] if e["state"] == "busy")
        entry.update(state="uncertain", error="Délai dépassé : résultat inconnu.")
        job["operation"] = None
        if job["state"] == "running":
            job["state"] = "paused"
        _settle(job)
    elif action == "step":
        return _step(job)
    else:
        _control(job, action)
    _save(job)
    return _progress(job)
