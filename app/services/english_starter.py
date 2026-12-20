"""Offline English suggestions for shared interface labels, never for entity data."""
from __future__ import annotations

import hashlib
import json

from . import english_admin, english_interface, english_public, translations as tx


LABELS = {
    "Réduire/Agrandir le menu": "Collapse or expand the menu",
    "Dashboard": "Dashboard", "Pays": "Countries", "Régions": "Regions", "Villes": "Cities",
    "Événements": "Events", "Personnages": "People", "Personnalités": "People",
    "Monuments": "Monuments", "Légendes": "Legends", "Carte": "Map", "Galerie": "Gallery",
    "Derniers ajouts": "Recently added", "Géo-couverture": "Geographic coverage",
    "Réf. pop.": "Population data", "SQL Lab": "SQL Lab", "AI Lab": "AI Lab",
    "Options": "Settings", "Admin": "Admin", "Déconnexion": "Sign out", "Connexion": "Sign in",
    "Changer le thème": "Switch theme", "Mode sombre": "Dark mode", "Mode clair": "Light mode",
    "Langues": "Languages", "· aperçu": "· preview", "Langues et traductions": "Languages and translations",
    "Voir l’original": "View original", "Ouvrir ou fermer toutes les sections": "Expand or collapse all sections",
    "▾ Tout fermer": "▾ Collapse all", "Tout fermer": "Collapse all", "Tout ouvrir": "Expand all",
    "Central City Scrutinizer": "Central City Scrutinizer",
    "Nom d'utilisateur ou email": "Username or email", "Mot de passe": "Password",
    "Se connecter": "Sign in", "Créer un compte": "Create an account", "Retour au site": "Back to site",
    "Inscription": "Sign up", "Nom d'utilisateur": "Username", "Adresse email": "Email address",
    "Nom affiché (optionnel)": "Display name (optional)", "Confirmer le mot de passe": "Confirm password",
    "Créer mon compte": "Create my account", "Déjà un compte ? Se connecter": "Already have an account? Sign in",
    "City Directory": "City directory", "Annuaire des pays": "Country directory",
    "Annuaire des régions": "Region directory", "Couverture géographique": "Geographic coverage",
    "Population de référence": "Reference population", "Événements historiques": "Historical events",
    "Personnages historiques": "Historical figures", "Monuments et bâtiments": "Monuments and buildings",
    "Légendes et événements inexpliqués": "Legends and unexplained events",
    "Administration": "Administration", "Gestion des utilisateurs": "User management",
    "Journal d'audit": "Audit log", "Lots de traduction": "Translation batches",
    "Page {page} de {total}": "Page {page} of {total}", "Première page": "First page",
    "Page précédente": "Previous page", "Page suivante": "Next page", "Dernière page": "Last page",
    "Vue gros bloc": "Large cards", "Vue moyen bloc": "Medium cards", "Vue petit bloc": "Small cards",
    "Vue liste": "List view", "Vue compacte": "Compact view", "Mode d'affichage": "Display mode",
    "Trier par": "Sort by", "Nom A → Z": "Name A → Z", "Nom Z → A": "Name Z → A",
    "Ajout ↓ (récent)": "Newest first", "Ajout ↑ (ancien)": "Oldest first",
    "Ajouté par": "Added by", "Tous les pays": "All countries", "Toutes les régions": "All regions",
    "Toutes catégories": "All categories", "Tous niveaux": "All levels", "Tous": "All",
    "Toutes": "All", "Tout": "All", "Tout cocher": "Select all", "Tout décocher": "Deselect all",
    "Réinitialiser": "Reset", "Fermer": "Close", "Annuler": "Cancel", "Supprimer": "Delete",
    "🗑️ Supprimer": "🗑️ Delete", "💾 Enregistrer": "💾 Save", "Retour en haut": "Back to top",
    "← Retour": "← Back", "Précédent": "Previous", "Suivant →": "Next →", "Filtrer": "Filter",
    "Rechercher": "Search", "Enregistrer": "Save", "Modifier": "Edit", "Ajouter": "Add",
    "Année": "Year", "Source": "Source", "Type": "Type", "Utilisateur": "User",
    "Région": "Region", "Ville": "City", "Événement": "Event", "Annotations": "Annotations",
    "Courbe": "Chart", "Fiche": "Profile", "Tendance": "Trend", "Population": "Population",
    "Population récente": "Latest population", "Pic historique": "Historical peak",
    "Première population": "First recorded population", "Population validée": "Verified population",
    "Population ↓": "Population ↓", "Population ↑": "Population ↑", "Timeline": "Timeline",
    "Définir comme principale": "Set as primary", "📤 Upload manuel": "📤 Manual upload",
    "URL source": "Source URL", "Attribution": "Attribution", "Principale": "Primary",
    "📤 Uploader": "📤 Upload", "🔍 Chercher": "🔍 Search", "📥 Importer la sélection": "📥 Import selected",
    "📍 Lieux liés": "📍 Related places", "📷 Photos": "📷 Photos", "Photos": "Photos",
    "🔍 Rechercher sur le web": "🔍 Search the web", "Exporter les photos en ZIP": "Export photos as ZIP",
    "📦 Export ZIP": "📦 Export ZIP", "📥 Import ZIP": "📥 Import ZIP",
    "🔍 Recherche de photos —": "🔍 Photo search —", "0 sélectionnée(s)": "0 selected",
    "🌐 Recherche auto": "🌐 Automatic search", "🔎 Recherche manuelle": "🔎 Manual search",
    "Cliquer pour afficher/masquer": "Click to show or hide", "Interface et PDF": "Interface and PDF",
    "Préparation": "Draft", "Publique": "Public", "Désactivée": "Disabled",
    "Manquantes": "Missing", "À réviser": "Pending review", "À jour": "Up to date",
    "À actualiser": "Outdated", "{model} (indisponible)": "{model} (unavailable)",
    "Accès interrompu. Reconnectez-vous et vérifiez vos droits avant de reprendre.":
        "Access interrupted. Sign in again and check your permissions before resuming.",
    "Traitement interrompu. Actualisez la page pour vérifier le lot.":
        "Processing interrupted. Refresh the page to check the batch.",
    "Calcul de la sélection…": "Preparing selection…",
    "Annuler les éléments non traités ?": "Cancel unprocessed items?",
    "Arrêt après la demande en cours…": "Stopping after the current request…",
    "Résultat incertain : une relance peut entraîner une double facturation. Continuer ?":
        "Result unknown. Retrying may incur a second charge. Continue?",
    "{completed} / {total} traités · {tokens} jetons connus":
        "{completed} / {total} processed · {tokens} reported tokens",
    "Actualisez avant toute nouvelle demande.": "Refresh before submitting another request.",
    "Certaines sections ne sont pas encore traduites et sont affichées en français.":
        "Some sections are not yet translated and appear in French.",
    "Certaines traductions sont antérieures aux dernières modifications du texte français.":
        "Some translations predate the latest changes to the French text.",
}


def preview(items: list[dict]) -> tuple[list[dict], str]:
    return _preview(items, LABELS)


def second_preview(items: list[dict]) -> tuple[list[dict], str]:
    return _preview(items, english_interface.LABELS)


def third_preview(items: list[dict]) -> tuple[list[dict], str]:
    return _preview(items, english_public.LABELS)


def fourth_preview(items: list[dict]) -> tuple[list[dict], str]:
    return _preview(items, english_admin.LABELS)


def _preview(items: list[dict], labels: dict[str, str]) -> tuple[list[dict], str]:
    rows = []
    for item in items:
        source = item["source"]
        if item["last"] or source not in labels:
            continue
        target = labels[source]
        if item["key"] == "directory.country":
            target = "country"
        if source == "Légende" and item["key"].startswith("web.ai_lab."):
            target = "Legend"
        if source == "Pays" and not item["key"].startswith(("web.base.", "kind.", "pdf.")):
            target = "Country"
        rows.append(dict(key=item["key"], source=source, target=target, version=item["version"]))
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
    return rows, digest


def import_proposals(digest: str) -> int:
    return _import(digest, LABELS, "Copilot · pack anglais v1")


def import_second_pass(digest: str) -> int:
    return _import(digest, english_interface.LABELS, "Copilot · pack anglais v2")


def import_third_pass(digest: str) -> int:
    return _import(digest, english_public.LABELS, "Copilot · pack anglais v3")


def import_fourth_pass(digest: str) -> int:
    return _import(digest, english_admin.LABELS, "Copilot · pack anglais v4")


PASSES = {
    "english_starter": (preview, import_proposals),
    "english_second": (second_preview, import_second_pass),
    "english_third": (third_preview, import_third_pass),
    "english_fourth": (fourth_preview, import_fourth_pass),
}


def _import(digest: str, labels: dict[str, str], agent: str) -> int:
    rows, current = _preview(tx.sections("en", "ui", 0), labels)
    if not rows or digest != current:
        raise ValueError("La sélection a changé. Consultez le nouvel aperçu avant l’import.")
    tx.record("en", "ui", 0, "ai", {r["key"]: r["version"] for r in rows},
              {r["key"]: r["target"] for r in rows}, note="Import manuel hors ligne",
              origin={"agent": agent, "provider": "hors ligne"})
    return len(rows)
