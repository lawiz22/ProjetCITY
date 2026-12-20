"""Translatable labels shared by dashboard and city exports."""
from flask import g, has_request_context

from .translations import tr

_LABELS = {
    "report": "DOSSIER URBAIN · EXPORT ANALYST", "dashboard": "Central City Scrutinizer - Dashboard",
    "none": "aucun filtre", "filters": "Filtres actifs", "metrics": "Indicateurs clés",
    "indicator": "Indicateur", "value": "Valeur", "cities": "Villes", "country": "Pays",
    "population": "Population agrégée", "year": "Année la plus récente",
    "leaders": "Top croissances", "growth": "Croissance", "since": "En croissance depuis",
    "peaks": "Villes au pic", "peak": "Pic", "declines": "Périodes de déclin",
    "window": "Fenêtre", "summary": "Synthèse ville", "city": "Ville", "region": "Région / pays",
    "trend": "Tendance", "foundation": "Fondation", "first": "Première population",
    "recent": "Population récente", "record": "Pic historique", "periods": "Périodes détaillées",
    "annotations": "Annotations", "marker": "Repère", "reading": "Lecture",
    "empty": "Aucune annotation disponible", "in": "en", "period_count": "période(s)",
    "note_count": "annotation(s)", "peak_year": "Pic en",
    "callout": "se lit ici comme une évolution urbaine complète",
    "narrative": "{city} est présenté ici comme une évolution urbaine complète: {periods} période(s) détaillée(s) et {notes} annotation(s) historique(s) reliée(s) à la lecture démographique.",
}


def catalog() -> dict[str, str]:
    return {"pdf." + key: text for key, text in _LABELS.items()}


def label(key: str) -> str:
    return tr("pdf." + key, _LABELS[key])


def city_context(city, periods, annotations):
    context = dict(city=city, periods=periods, annotations=annotations, warnings=[])
    if has_request_context() and g.get("locale", "fr") != "fr":
        from .translation_content import localize
        localize(context)
        context["warnings"] = g.translation_warnings
    return context
