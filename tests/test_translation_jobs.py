"""Run independently: python -m unittest tests.test_translation_jobs (no database)."""
import sys
import unittest
from copy import deepcopy
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask, g
from jinja2 import ChoiceLoader, DictLoader


ROOT = Path(__file__).resolve().parents[1]


class JobTests(unittest.TestCase):
    def setUp(self):
        self.services = Mock()
        self.services.ai_service.PROVIDERS = {"test": {}}
        self.tr = self.services.translations
        self.tr.languages.return_value = [dict(code="en", name="English", state="draft")]
        self.tr.can_edit.return_value = True
        self.tr.sections.return_value = [
            dict(key=status, source="Bonjour", status=status)
            for status in ("missing", "current", "pending", "stale")
        ]
        self.candidates = self.services.translation_content.candidates
        self.candidates.return_value = [(i, f"Ville {i:02}") for i in range(26)] + [(1, "Ville 01")]
        spec = spec_from_file_location("isolated.translation_jobs", ROOT / "app/translation_jobs.py")
        self.mod = module_from_spec(spec)
        with patch.dict(sys.modules, {"isolated.db": Mock(), "isolated.services": self.services}):
            spec.loader.exec_module(self.mod)

        self.app = Flask(__name__, template_folder=str(ROOT / "templates"))
        self.app.testing = True
        self.app.register_blueprint(self.mod.jobs)
        self.app.add_url_rule("/center", "translations.index", lambda: "")
        self.app.jinja_loader = ChoiceLoader([
            DictLoader({"web/base.html": "{% block content %}{% endblock %}"}),
            self.app.jinja_loader,
        ])
        self.app.jinja_env.globals["translation_csrf"] = lambda: "csrf-token"

        @self.app.before_request
        def login():
            g.user = {"user_id": 7}

        self.client = self.app.test_client()
        self.form = dict(kind="city", lang="en", country="Canada", region="Québec",
                         provider="test", model="fixed")

    def prepare(self, count=2):
        with self.app.test_request_context():
            g.user = {"user_id": 7}
            self.mod._access()
            cfg = self.mod._settings(self.form)
            entries = self.mod._selection(cfg)
        self.job = dict(id=5, kind=cfg["kind"], lang="en", settings=cfg, entries=entries[:count],
                        revision=0, operation=None, expired=False, state="preview")

        def save(job):
            job["revision"] += 1
            self.job = deepcopy(job)

        self.mod._save = save
        self.mod._load = lambda *args, **kwargs: deepcopy(self.job)
        self.mod.get_db().execute().fetchall.return_value = []
        return cfg

    def act(self, action, **kwargs):
        kwargs.setdefault("revision", self.job["revision"])
        return self.client.post("/translation-jobs/5", data=dict(action=action, **kwargs))

    def test_selection_and_limits(self):
        cfg = self.prepare(100)
        self.candidates.assert_called_once_with("city", country="Canada", region="Québec")
        self.assertEqual(cfg["eligible"], 26)
        self.assertEqual(len(self.job["entries"]), 25)
        cfg["previous"] = [e["ident"] for e in self.job["entries"]]
        remaining, = self.mod._selection(cfg)
        self.assertEqual(remaining["ident"], 25)
        self.assertEqual(list(remaining["hashes"]), ["missing"])
        self.assertEqual(self.client.post("/translation-jobs/preview",
                                         data=dict(self.form, limit=101)).status_code, 400)
        self.form["limit"] = "100"
        self.assertEqual(self.prepare()["limit"], 100)

    def test_interface_groups(self):
        self.form["kind"] = "ui"
        self.tr.sections.return_value = [dict(key=str(i), source="Texte", status="missing")
                                         for i in range(41)]
        self.prepare(100)
        self.candidates.assert_not_called()
        self.tr.sections.assert_called_once_with("en", "ui", 0)
        self.assertEqual([len(e["hashes"]) for e in self.job["entries"]], [20, 20, 1])

    def test_regions_in_multiple_countries(self):
        self.form.update(kind="region", region="", country="Canada ; France")
        self.candidates.side_effect = [[(4, "Québec")], [(9, "Bretagne")]]
        self.prepare()
        self.assertEqual([e["ident"] for e in self.job["entries"]], [9, 4])
        self.candidates.assert_called_with("region", country="France", region="")

    def test_expired_claim_is_not_sent_again(self):
        self.prepare(1)
        self.job.update(state="running", operation="lost", expired=True)
        self.job["entries"][0]["state"] = "busy"
        self.assertEqual(self.act("recover").json["state"], "done")
        self.assertEqual(self.job["entries"][0]["state"], "uncertain")
        self.tr.generate.assert_not_called()

    def test_pause_resume_and_revision(self):
        self.prepare()
        self.assertIn(b"csrf-token", self.client.get("/translation-jobs?job=5").data)
        self.tr.generate.assert_not_called()
        self.tr.generate.return_value = 9
        self.act("start")
        self.assertEqual(self.act("step").json["completed"], 1)
        self.assertEqual(self.act("step", revision=1).status_code, 409)
        self.act("pause")
        self.assertEqual(self.act("step").status_code, 409)
        self.act("start")
        self.assertEqual(self.act("step").json["tokens"], 18)
        self.assertEqual([c.args[2] for c in self.tr.generate.call_args_list], [0, 1])
        self.tr.generate.assert_called_with("en", "city", 1, ["missing"], "test", "fixed", batch_id=5)

    def test_uncertainty_requires_confirmation_and_retries_only_failure(self):
        self.prepare()
        self.tr.generate.side_effect = [TimeoutError(), 8, 4]
        self.act("start")
        self.act("step")
        self.assertEqual(self.act("step").json["state"], "done")
        self.assertEqual(self.act("retry").status_code, 409)
        self.act("retry", ack="1")
        self.assertEqual(self.act("step").json["tokens"], 12)
        self.assertEqual([c.args[2] for c in self.tr.generate.call_args_list], [0, 1, 0])

    def test_permissions_quota_and_changed_source(self):
        self.prepare()
        self.act("start")
        self.tr.can_edit.return_value = False
        self.assertEqual(self.act("step").status_code, 403)
        self.tr.can_edit.return_value = True
        self.tr.generate.side_effect = PermissionError()
        self.assertEqual(self.act("step").json["state"], "paused")
        self.tr.sections.return_value[0]["source"] = "Nouveau"
        self.act("start")
        self.act("step")
        self.assertEqual(self.job["entries"][0]["state"], "skipped")
        self.act("cancel")
        self.assertEqual(self.job["entries"][1]["state"], "cancelled")
        self.tr.generate.assert_called_once()
