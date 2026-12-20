"""Web interface sources. Install before loading templates; call catalog in app context.

Use tr("stable.key", "Français") for dynamic Jinja labels and cityTr("Français")
for text-only JS sinks in static/js. Never pass cityTr output to innerHTML.
"""
from __future__ import annotations

import hashlib
import re
from functools import lru_cache
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

from flask import current_app
from jinja2 import nodes
from jinja2.ext import Extension


_MASK = "\ue000"
_SKIP = {"script", "style", "textarea", "pre", "code", "svg", "math", "kbd", "samp", "data"}
_VOID = set("area base br col embed hr img input link meta param source track wbr".split())
_LABELS = {"title", "alt", "placeholder", "aria-label", "aria-description", "aria-placeholder"}
# Consume *all* attributes, including quoted values containing apparent attributes.
_ATTR = re.compile(r"""([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|[^\s>]+))?""")
_JS_CALL = re.compile(r'\bcityTr\("([^"\\\r\n]+)"')
_JS_FILE = re.compile(r"""\bjs/([\w.-]+\.js)\b""")


def _key(context, french):
    digest = hashlib.sha256(french.encode()).hexdigest()[:16]
    return f"{context}.{digest}"


@lru_cache(maxsize=64)
def _js_sources(path, modified):
    return {
        _key(f"js.{path.stem}", text): text
        for text in _JS_CALL.findall(path.read_text(encoding="utf-8"))
    }


def _javascript(filename):
    if not current_app.static_folder or filename == "leaflet.js":
        return {}
    path = Path(current_app.static_folder, "js", filename)
    return _js_sources(path, path.stat().st_mtime_ns) if path.is_file() else {}


def _dictionary(filename, translate):
    return {text: translate(key, text) for key, text in _javascript(filename).items()}


def _mask(env, source):
    """Keep offsets and newlines; hide Jinja (including quotes and comparisons)."""
    result = []
    offset = 0
    raw = False
    technical = False
    for _, kind, value in env.lex(source):
        start = source.index(value, offset)
        end = start + len(value)
        if kind == "block_begin":
            technical = bool(re.match(r"\s*block\s+body_class\b", source[end:])) or (
                technical and not re.match(r"\s*endblock\b", source[end:])
            )
        if kind == "raw_begin":
            raw = True
        if kind == "data" and not raw and not technical:
            result.append(source[offset:end])
        else:
            result.append(re.sub(r"[^\n]", _MASK, source[offset:end]))
        if kind == "raw_end":
            raw = False
        offset = end
    return "".join(result) + source[offset:]


class _Interface(HTMLParser):
    def __init__(self, env, name, source):
        super().__init__()
        self.source = source
        self.context = name.removesuffix(".html").replace("/", ".")
        self.lines = [0] + [m.end() for m in re.finditer("\n", source)]
        self.entries = {}
        self.edits = []
        self.skip = []
        self.masked = _mask(env, source)
        self.feed(self.masked)
        self.close()

    def source_offset(self):
        line, col = self.getpos()
        return self.lines[line - 1] + col

    def label(self, start, raw, role):
        text = raw.strip()
        french = unescape(text)
        if not any(c.isalpha() for c in french) or _MASK in french:
            return
        if french in {"Central City", "Scrutinizer", "| Central City Scrutinizer", "ProjetCITY"}:
            return
        if re.match(r"(?:https?://|www\.|/|[\w.+-]+@)", french):
            return
        start += len(raw) - len(raw.lstrip())
        key = _key(f"{self.context}.{role}", french)
        self.entries[key] = french
        self.edits.append((start, start + len(text), "{{ tr(%r, %r)|e }}" % (key, french)))

    def handle_starttag(self, tag, attrs):
        raw = self.get_starttag_text()
        start = self.source_offset()
        fields = dict(attrs)
        if not self.skip and fields.get("translate") != "no":
            if tag == "script" and "src" in fields:
                ref = _JS_FILE.search(self.source[start:start + len(raw)])
                if ref and _javascript(ref[1]):
                    # Serialize only the messages of assets loaded by this page.
                    self.edits.append((start, start, (
                        "<script>window.cityMessages = Object.assign(window.cityMessages || "
                        "Object.create(null), {{ _city_dictionary(%r, tr)|tojson }});"
                        "window.cityTr = function(text, values) {"
                        "return (window.cityMessages[text] || text).replace(/\\{(\\w+)\\}/g,"
                        "(token, name) => values && Object.hasOwn(values, name) ? values[name] : token);"
                        "};</script>" % ref[1]
                    )))
            if tag not in {"script", "style"}:
                for match in _ATTR.finditer(raw, 1 + len(tag)):
                    attr = match[1].lower()
                    group = match.lastindex
                    if group in (2, 3) and (attr in _LABELS or (
                        attr == "label" and tag in {"option", "optgroup", "track"}
                    ) or (tag == "meta" and attr == "content" and
                          fields.get("name") == "description")):
                        self.label(start + match.start(group), match[group], attr)
        if tag not in _VOID and (
            tag in _SKIP or fields.get("translate") == "no" or tag in self.skip
            or (tag == "option" and "value" not in fields)
        ):
            self.skip.append(tag)

    def handle_endtag(self, tag):
        if self.skip and self.skip[-1] == tag:
            self.skip.pop()

    def handle_data(self, data):
        if self.skip:
            return
        # HTMLParser decodes entities before this callback. Slice the original
        # masked span so offsets still match and the wrapper escapes exactly once.
        start = self.source_offset()
        end = self.masked.find("<", start)
        raw = self.masked[start:end if end >= 0 else None]
        if unescape(raw) != data:
            return
        for part in re.finditer(f"[^{_MASK}]+", raw):
            self.label(start + part.start(), part[0], "text")

    def rewrite(self):
        result = []
        cursor = 0
        for start, end, replacement in self.edits:
            result.extend((self.source[cursor:start], replacement))
            cursor = end
        result.append(self.source[cursor:])
        return "".join(result)


def _web(name):
    return name and name.startswith("web/") and name.endswith(".html")


class _Localize(Extension):
    def preprocess(self, source, name, filename=None):
        if not _web(name):
            return source
        return _Interface(self.environment, name, source.replace("\r\n", "\n")).rewrite()


def install(app):
    env = app.jinja_env
    env.globals["_city_dictionary"] = _dictionary
    env.add_extension(_Localize)


@lru_cache(maxsize=128)
def _extract(env, name, source):
    # Parse the preprocessed source to include explicit literal calls too.
    entries = {}
    for call in env.parse(source, name=name).find_all(nodes.Call):
        if (isinstance(call.node, nodes.Name) and call.node.name == "tr"
                and len(call.args) == 2 and all(
                    isinstance(arg, nodes.Const) and isinstance(arg.value, str) for arg in call.args
                )):
            entries[call.args[0].value] = call.args[1].value
    return entries


def catalog() -> dict[str, str]:
    """Include new admin templates without keeping translated values in caches."""
    env = current_app.jinja_env
    result = {}
    for name in sorted(env.list_templates(filter_func=_web)):
        source, _, _ = env.loader.get_source(env, name)
        result.update(_extract(env, name, source))
    if current_app.static_folder:
        for path in sorted(Path(current_app.static_folder, "js").glob("*.js")):
            result.update(_javascript(path.name))
    return result
