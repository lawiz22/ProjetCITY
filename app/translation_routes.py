from collections import Counter
import hashlib
import json
import re
import secrets
from urllib.parse import quote, urlencode

from flask import (Blueprint, abort, before_render_template, flash, g, redirect,
                   render_template, request, session, url_for)
from werkzeug.routing import BaseConverter

from .db import get_db
from .services import english_starter, translation_catalog, translation_content, translations as tx
from .services.audit import log_action
from .translation_jobs import jobs

translations = Blueprint("translations", __name__, url_prefix="/translations")


class Locale(BaseConverter):
    regex = r"[a-z]{2,3}(?:-[a-z0-9]{2,8})*"


def csrf():
    return session.setdefault("translation_token", secrets.token_urlsafe(32))


def _switch(code, remember=True):
    path = request.path
    if g.locale != "fr":
        path = path[len(g.locale) + 1:]
    args = request.args.copy()
    args.pop("choose_locale", None)
    if remember:
        args["choose_locale"] = "1"
    prefix = "" if code == "fr" else "/" + code
    return request.script_root + prefix + quote("/" + path.lstrip("/")) + ("?" + urlencode(args, doseq=True) if args else "")


def install(app):
    app.register_blueprint(translations)
    app.register_blueprint(jobs)
    app.url_map.converters["language"] = Locale
    for rule in list(app.url_map.iter_rules()):
        if rule.endpoint != "web.healthz" and rule.endpoint.startswith(("web.", "translations.", "jobs.")):
            app.add_url_rule("/<language:_locale>" + rule.rule, endpoint=rule.endpoint,
                             methods=rule.methods, defaults=rule.defaults)
    translation_catalog.install(app)
    app.jinja_env.globals.update(tr=tx.tr, translation_csrf=csrf, locale_link=_switch)

    @app.url_defaults
    def localize_url(endpoint, values):
        if endpoint.startswith(("web.", "translations.", "jobs.")) and g.get("locale", "fr") != "fr":
            values.setdefault("_locale", g.locale)

    @app.before_request
    def init_language():
        g.locale = (request.view_args or {}).pop("_locale", "fr")
        g.translation_warnings = []
        if not request.endpoint or request.endpoint in ("static", "web.healthz"):
            return
        if request.blueprint in ("jobs", "translations") and request.method == "POST":
            token = session.get("translation_token")
            if not token or not secrets.compare_digest(token.encode(), request.form.get("csrf", "").encode()):
                abort(403)
        item = tx.language(g.locale)
        if not item:
            abort(404)
        g.preview = item["state"] == "draft" and tx.can_edit(g.locale)
        if item["state"] != "active" and not g.preview:
            if request.method != "GET":
                abort(404)
            return redirect(_switch("fr"))
        if request.method == "GET":
            if request.args.get("choose_locale") == "1":
                if not g.preview:
                    session["preferred_locale"] = g.locale
                return redirect(_switch(g.locale, False))
            if request.path == "/" and not request.args:
                preferred = session.get("preferred_locale", "fr")
                if preferred != "fr" and tx.language(preferred).get("state") == "active":
                    return redirect(_switch(preferred, False))

    @app.after_request
    def headers(response):
        if request.blueprint in ("web", "translations", "jobs"):
            response.headers["Content-Language"] = g.get("locale", "fr")
            if g.get("preview") or request.blueprint != "web" or g.get("translation_unpublished"):
                response.headers["X-Robots-Tag"] = "noindex"
                response.headers["Cache-Control"] = "private, no-store"
        return response

    def prepare(sender, template, context, **kwargs):
        if not template.name or not template.name.startswith("web/"):
            return
        context["locale_options"] = [l for l in tx.languages() if l["state"] == "active" or tx.can_edit(l["code"])]
        context["locale_options"].sort(key=lambda item: item["code"] != g.locale)
        draft_locales = {item["code"] for item in context["locale_options"] if item["state"] == "draft"}
        context["preview_locales"] = draft_locales.copy()
        context["locale_direction"] = tx.language(g.locale).get("direction", "ltr")
        context["translation_access"] = tx.role() == "admin" or any(tx.can_edit(l["code"]) for l in tx.languages())
        if request.blueprint in ("translations", "jobs"):
            context["kinds"] = {key: tx.tr("kind." + key, title) for key, title in tx.KINDS.items()}
        if request.blueprint == "web":
            translation_content.localize(context)
            target = context.get("translation_target")
            if target and len(context["locale_options"]) > 1:
                rows = get_db().execute("""
                    SELECT DISTINCT lang FROM (
                        SELECT DISTINCT ON (lang,section) lang,action FROM translation_revision
                        WHERE kind=? AND ident=? AND action IN ('approve','withdraw')
                        ORDER BY lang,section,id DESC
                    ) pub WHERE action='approve'
                """, target)
                available = {"fr", *(row["lang"] for row in rows)}
                for code in draft_locales | ({"en"} if tx.can_edit("en") else set()):
                    sections = tx.sections(code, *target)
                    if code == "en":
                        context["english_sections"] = sections
                    if sections and all(row["live_status"] == "current" for row in sections):
                        context["preview_locales"].discard(code)
                g.translation_unpublished = g.locale not in available
                if not g.preview and not g.translation_unpublished:
                    context["published_locales"] = [l["code"] for l in tx.languages()
                        if l["code"] in available and l["state"] == "active"]
        if not context.get("translation_target"):
            for key, title in tx.PAGE_TITLES.items():
                if context.get("page_title") == title:
                    context["page_title"] = tx.tr("page." + key, title)
                    break
    before_render_template.connect(prepare, app, weak=False)


def _configure(lang, action):
    db, form = get_db(), request.form
    if tx.role() != "admin":
        abort(403)
    if action == "create":
        lang = form["code"].strip().lower()
        name = form["name"].strip()
        if (not re.fullmatch(Locale.regex, lang) or not name or tx.language(lang)
                or lang in {"ai", "map", "api", "sql"} or form["direction"] not in ("ltr", "rtl")):
            raise ValueError("Code de langue réservé, déjà utilisé ou invalide.")
        db.execute("INSERT INTO translation_language (code,name,direction) VALUES (?,?,?)",
                   (lang, name, form["direction"]))
    elif lang == "fr" or not tx.language(lang):
        abort(400)
    elif action == "state":
        state = form["state"]
        if state not in ("active", "disabled", "draft"):
            abort(400)
        if state == "active" and any(r["live_status"] != "current" for r in tx.sections(lang, "ui", 0)):
            raise ValueError("Validez d’abord toutes les traductions de l’interface et des PDF.")
        db.execute("UPDATE translation_language SET state=? WHERE code=?", (state, lang))
    elif action == "reviewer":
        uid = form.get("uid", type=int)
        if form["mode"] == "add":
            db.execute("""INSERT INTO translation_reviewer SELECT ?,user_id FROM app_user
                       WHERE user_id=? AND is_active AND is_approved ON CONFLICT DO NOTHING""", (lang, uid))
        else:
            db.execute("DELETE FROM translation_reviewer WHERE lang=? AND user_id=?", (lang, uid))
    elif action == "term":
        term, target = form["term"].strip(), form["target"].strip()
        if not term:
            abort(400)
        if target:
            db.execute("""INSERT INTO translation_term VALUES (?,?,?)
                        ON CONFLICT(lang,term) DO UPDATE SET target=excluded.target""", (lang, term, target))
        else:
            db.execute("DELETE FROM translation_term WHERE lang=? AND term=?", (lang, term))
    else:
        abort(400)
    db.commit()
    log_action("translation_" + action, "language", lang, details={
        k: form[k] for k in ("state", "uid", "mode", "term", "target") if k in form})
    return lang


def _review_snapshot(lang: str, items: list[dict]) -> str:
    versions = {r["key"]: r["version"] for r in items}
    return hashlib.sha256(json.dumps([lang, versions], sort_keys=True).encode()).hexdigest()


def _reviewable(items: list[dict]) -> list[dict]:
    return [row for row in items if row["status"] == "pending" and row["source"] == row["last"]["source"]]


@translations.post("/")
def update():
    form = request.form
    lang, kind, ident = form["lang"], form.get("kind", "ui"), form.get("ident", 0, type=int)
    action = form["action"]
    try:
        if action in ("create", "state", "reviewer", "term"):
            lang = _configure(lang, action)
            if action == "create":
                return redirect(url_for(".index", lang=lang, kind="ui"))
        elif not tx.can_edit(lang):
            abort(403)
        elif action in english_starter.PASSES:
            if not (tx.role() == "admin" and lang == "en" and kind == "ui" and ident == 0):
                abort(403)
            _, importer = english_starter.PASSES[action]
            count = importer(form["preview"])
            flash(f"{count} propositions importées. Aucune publication automatique.", "success")
            return redirect(url_for(".index", lang="en", kind="ui", status="pending"))
        elif action == "generate" or (action in ("generate_fiche", "retry_section") and kind != "ui"):
            if action == "retry_section":
                key = form["key"]
                selected = {r["key"]: r for r in tx.sections(lang, kind, ident)
                            if r["key"] == key and r["version"] == form["version"]}
                if not selected:
                    raise ValueError("La section a changé. Actualisez la fiche avant de reprendre.")
            else:
                keys = [form["key"]] if action == "generate" else None
                selected = tx.select_sections(lang, kind, ident, keys)
            asynchronous = form.get("phase") == "send"
            if asynchronous and "section" in form:
                subset = form.getlist("section")
                if not set(subset) <= selected.keys():
                    raise ValueError("La fiche a changé. Actualisez la page.")
                selected = {k: selected[k] for k in subset}
            if form.get("phase") == "preview":
                _, prompts = tx.translation_prompts(lang, kind, selected)
                return {"prompts": [text for _, text in prompts], "digest": tx.prompt_digest(prompts),
                        "groups": [{"keys": list(group), "digest": tx.prompt_digest([(group, text)])}
                                   for group, text in prompts],
                        "labels": {key: row["source"][:65] for key, row in selected.items()}}
            failures = {}
            tx.generate_selected(lang, kind, ident, selected, form.get("provider", ""), form.get("model", ""),
                                 preview=form["digest"] if asynchronous else None,
                                 failures=failures if asynchronous and kind != "ui" else None)
            if asynchronous:
                return {"count": len(selected) - len(failures), "failures": failures}
        elif action in ("edit", "reject", "approve", "withdraw", "restore"):
            key = form["key"]
            tx.record(lang, kind, ident, action, {key: form["version"]},
                      {key: form.get("target", "")}, form.get("note", ""),
                      restore_id=form.get("restore_id", type=int))
        elif action == "approve_profile":
            if kind == "ui" or ident <= 0 or not tx.can_review(lang):
                abort(403)
            pending = _reviewable(tx.sections(lang, kind, ident))
            if not pending or form.get("snapshot") != _review_snapshot(lang, pending):
                raise ValueError("Les propositions ont changé. Actualisez la fiche avant de valider.")
            tx.record(lang, kind, ident, "approve", {r["key"]: r["version"] for r in pending},
                      note="Validation globale de la fiche")
        elif action == "approve_all_ui":
            if kind != "ui" or ident != 0 or not tx.can_review(lang):
                abort(403)
            pending = [r for r in tx.sections(lang, "ui", 0) if r["status"] == "pending"]
            if not pending or form.get("snapshot") != _review_snapshot(lang, pending):
                raise ValueError("La liste a changé. Vérifiez le nouvel aperçu avant de tout valider.")
            tx.record(lang, "ui", 0, "approve", {r["key"]: r["version"] for r in pending},
                      note="Validation globale de l’interface et des PDF")
            flash(f"{len(pending)} propositions validées · {tx.language(lang)['name']}.", "success")
            return redirect(url_for(".index", lang=lang, kind="ui"))
        elif action == "approve_page":
            keys, versions = form.getlist("key"), form.getlist("version")
            if len(keys) != len(versions) or (kind == "ui" and len(keys) > 25):
                abort(400)
            tx.record(lang, kind, ident, "approve", dict(zip(keys, versions)))
        else:
            abort(400)
        if form.get("phase") == "review" and action in ("approve", "approve_profile"):
            return {"saved": True}
        flash("Modifications enregistrées.", "success")
    except (ValueError, PermissionError, TimeoutError) as exc:
        get_db().rollback()
        if form.get("phase") in ("preview", "send", "review"):
            return {"error": str(exc)}, 400
        flash(str(exc), "error")
    return redirect(url_for(".index", lang=lang, kind=kind, ident=ident,
                            status=request.args.get("status"), q=request.args.get("q"),
                            page=request.args.get("page")))


@translations.get("/")
def index():
    admin = tx.role() == "admin"
    options = [l for l in tx.languages() if l["code"] != "fr" and (admin or tx.can_edit(l["code"]))]
    if not options:
        abort(403)
    lang = request.args.get("lang", options[0]["code"])
    if lang not in {l["code"] for l in options}:
        abort(403)
    kind = request.args.get("kind", "ui")
    ident = request.args.get("ident", 0, type=int)
    if kind not in tx.KINDS or ident < 0 or (kind == "ui" and ident):
        abort(400)
    choices = translation_content.candidates(kind, request.args.get("country", ""),
                                              request.args.get("region", "")) if kind != "ui" else []
    items = tx.sections(lang, kind, ident) if ident or kind == "ui" else []
    starter, digest, starter_action = [], "", ""
    if admin and lang == "en" and kind == "ui" and tx.can_edit(lang):
        for starter_action, (preview, _) in english_starter.PASSES.items():
            starter, digest = preview(items)
            if starter:
                break
    counts = Counter(r["status"] for r in items)
    review_all = []
    if kind == "ui" and tx.can_review(lang):
        review_all = [r for r in items if r["status"] == "pending"]
    status, query = request.args.get("status", ""), request.args.get("q", "").casefold()
    filtered = [r for r in items if (not status or r["status"] == status)
                and query in (r["key"] + " " + r["source"]).casefold()]
    profile_pending = _reviewable(items) if ident and tx.can_review(lang) else []
    page = 1 if ident else max(1, request.args.get("page", 1, type=int))
    visible = filtered if ident else filtered[(page-1)*25:page*25]
    db = get_db()
    history = {}
    for row in db.execute("""SELECT * FROM translation_revision WHERE lang=? AND kind=?
              AND ident=? AND section=ANY(?) ORDER BY id DESC""",
              (lang, kind, ident, [r["key"] for r in visible])):
        history.setdefault(row["section"], []).append(dict(row))
    users = db.execute("""SELECT u.username,u.user_id,r.user_id IS NOT NULL AS reviewer
            FROM app_user u LEFT JOIN translation_reviewer r ON u.user_id=r.user_id AND r.lang=?
            WHERE u.is_active AND u.is_approved AND u.role!='admin' ORDER BY username""", (lang,)).fetchall() if admin else []
    queue = db.execute("""SELECT kind,ident,count(*) AS total FROM (
        SELECT DISTINCT ON(kind,ident,section) kind,ident,section,action FROM translation_revision
        WHERE lang=? ORDER BY kind,ident,section,id DESC) q
        WHERE action IN ('ai','edit','restore') GROUP BY kind,ident ORDER BY kind,ident""", (lang,)).fetchall()
    return render_template("web/translations.html", page_title="Langues et traductions", admin=admin,
        options=options, language=tx.language(lang), lang=lang, kind=kind, ident=ident, kinds=tx.KINDS,
        users=users, terms=tx.glossary(lang), choices=choices, queue=queue, items=visible,
        counts=counts, total=len(items), sections=items, profile_name=dict(choices).get(ident),
        status=status, q=query, page=page, more=not ident and len(filtered)>page*25,
        profile_pending=profile_pending, profile_snapshot=_review_snapshot(lang, profile_pending),
        history=history, reviewer=tx.can_review(lang), editable=tx.can_edit(lang),
        starter=starter, starter_digest=digest, starter_action=starter_action, review_all=review_all,
        review_snapshot=_review_snapshot(lang, review_all))
