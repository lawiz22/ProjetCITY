# Central City Scrutinizer

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Flask](https://img.shields.io/badge/Flask-3.x-000000?logo=flask&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![PostGIS](https://img.shields.io/badge/PostGIS-3.4-5CAE58)
![Leaflet](https://img.shields.io/badge/Leaflet-1.9-199900?logo=leaflet&logoColor=white)
![Chart.js](https://img.shields.io/badge/Chart.js-4.x-FF6384?logo=chartdotjs&logoColor=white)
![Railway](https://img.shields.io/badge/Deploy-Railway-0B0D0E?logo=railway&logoColor=white)
![License](https://img.shields.io/badge/License-Private-red)

**Urban Intelligence Platform** — analyse démographique, cartographique et historique de 310+ villes nord-américaines, avec IA générative intégrée.

---

## Fonctionnalités

| Module | Description |
|--------|-------------|
| **Dashboard** | KPIs, palmarès croissance/déclin, pics historiques, export PDF |
| **Annuaire** | Vues blocs/liste, filtres pays/région/population, photos HD |
| **Fiches ville** | Courbe interactive, annotations, timeline, périodes narratives, galerie photo, export PDF/PNG |
| **Carte** | Bulles proportionnelles, 7 fonds de carte, couches thématiques, voyage dans le temps |
| **Comparaison** | Courbes multi-villes superposées avec zoom/pan |
| **Événements** | Catalogue historique (10 catégories, 2 niveaux), fiches détaillées, galerie photo |
| **Pays & Régions** | Fiches détaillées avec populations, annotations, périodes, galerie photo |
| **SQL Lab** | Requêtes SQL directes, snippets, historique, vues sauvegardées, export CSV |
| **AI Lab** | Génération IA (Mammouth AI ou OpenRouter, sélectionnable par page), raffinement, validation des sources, diff côte à côte |
| **Géo-couverture** | Progression par province/état, villes de référence manquantes |
| **Population ref.** | Couverture nationale/régionale, drapeaux, lien carte temps réel |

---

## Stack technique

| Composant | Technologie |
|-----------|-------------|
| Backend | Flask (Python 3.12) |
| Base de données | PostgreSQL 16 + PostGIS 3.4 |
| ORM / DB | psycopg 3 (wrapper custom, schéma étoile) |
| Templates | Jinja2 |
| Graphiques | Chart.js |
| Carte | Leaflet.js 1.9 |
| PDF | ReportLab |
| Images | Pillow, Wikipedia/Wikimedia Commons |
| IA | Mammouth AI ou OpenRouter (API compatibles OpenAI) — fournisseur par défaut dans Options |
| Déploiement | Railway (Railpack, Gunicorn 2 workers gthread) |

---

## Démarrage rapide

```powershell
# Cloner et installer
git clone https://github.com/lawiz22/ProjetCITY.git
cd ProjetCITY
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# Lancer (PostgreSQL requis via Docker ou Railway)
docker compose --env-file .env.postgres up -d
python run_web.py
# → http://127.0.0.1:5000
```

### Migration depuis SQLite

```powershell
Get-Content .env.postgres | ForEach-Object {
  if ($_ -match '^\s*([^#][^=]*)=(.*)$') {
    [System.Environment]::SetEnvironmentVariable($matches[1], $matches[2], 'Process')
  }
}
python scripts\migrate_sqlite_to_postgres.py --pg-dsn "$env:PROJETCITY_DATABASE_URL" --truncate-target
```

---

## Recherche de photos

À l’import d’un monument sans photo, AI Lab cherche la photo principale d’un article
Wikipédia correspondant au nom et au lieu. Le nom du fichier doit aussi correspondre.
Si les coordonnées sont connues, celles de l’article doivent être à moins d’un kilomètre.
Sans correspondance fiable, la fiche reste sans photo. Un nouvel import conserve
les images existantes. La recherche manuelle reste disponible sur la fiche.

Les fiches de villes, régions et pays réunissent Wikipédia, Wikimedia Commons et
Openverse. Les onglets filtrent les résultats sans relancer la recherche.
Saisir des mots-clés libres ou vider le champ pour revenir au lieu de la fiche.
Les recherches automatiques et manuelles des annotations utilisent aussi les trois sources.
Openverse est interrogé sans clé et limité aux mentions CC0 et domaine public (PDM).
Ouvrir le lien sur la miniature pour vérifier la source et ses conditions avant import,
notamment pour les résultats Wikipédia et Commons, qui gardent leurs propres licences.

## Tableau de bord — Mes contributions

Une fois connecté, ouvrir l’encadré du compte pour voir les totaux par catégorie,
tous pays confondus. Une action correspond à une entrée du journal de contenu,
même quand elle porte sur plusieurs sections. Les ajouts sont inclus dans les actions :
créations et imports (hors raffinements identifiés), et non fiches uniques.
Les traductions en attente comptent uniquement les dernières propositions du compte
par langue, fiche et section, sans inclure les propositions remplacées ou révisées.

Dans **Options → Photo de profil**, chaque compte peut ajouter, remplacer ou
retirer sa propre photo (JPG, PNG ou WebP, 5 Mo et 25 mégapixels maximum).
Seule la miniature carrée de 192 × 192 px est conservée en base. Les options
générales restent réservées aux administrateurs et collaborateurs.

## AI Lab — villes, régions et pays

Avec OpenRouter, AI Lab demande un effort de raisonnement réduit. Les plafonds de
sortie sont de 8 000 jetons par étape pour les villes, régions et pays, y compris
la régénération depuis la fiche et la création de régions depuis un pays.
Le total déclaré inclut aussi la demande. Mammouth conserve ses propres plafonds.
Les sept boutons « Suggérer » utilisent un plafond OpenRouter distinct de
1 024 jetons, raisonnement réduit compris, sans réessai automatique.
Une réponse vide ou tronquée ne valide pas l’étape.
Dans AI Lab, le lancement des trois étapes s’arrête au premier échec sans réessai automatique.
Les jetons déclarés par le fournisseur restent comptés même en cas d’échec.
Utiliser le bouton de l’étape concernée pour ne pas repayer les autres.

Dans **AI Lab → Ville**, **Coller mes résultats sans appel IA** ouvre les trois
zones modifiables. Coller les résultats déjà obtenus, puis **Ajouter la ville**.
Pour la population, conserver seulement les années documentées, en ordre croissant,
avec une valeur par année. Aucun nombre fixe de décennies ni projection n’est requis.
Une différence de longueur bloque l’import sans tronquer ni compléter les données.

## Langues et traductions

En haut de page, la langue affichée apparaît en premier, en gros avec une coche.
Sur une fiche, la mention « aperçu » disparaît pour chaque langue en préparation
dès que toutes les sections sont validées et à jour. Cela ne rend pas la langue publique.

Au démarrage, les migrations PostgreSQL chargent `sql/translations.sql` et
`sql/translation_jobs.sql`. Le français reste public aux adresses existantes.
L’anglais (`/en/`) est initialement en préparation. Aucune traduction payante
n'est lancée au démarrage ni pendant la consultation.

1. Dans **Langues et traductions** (`/translations/`), un administrateur peut
   créer une langue, choisir le sens de lecture, attribuer les réviseurs et
   saisir le glossaire. Les éditeurs et collaborateurs peuvent proposer des textes.
   Pour tester l’espagnol : **Ajouter une langue → Español (es) → Créer la langue**.
   Le raccourci préremplit les champs ; la création ouvre le catalogue en préparation.
   Déplier **Traduire par lots → Interface et PDF**, choisir un seul groupe
   (20 clés maximum) et prévisualiser sans appel IA. **Consulter et traduire**
   regroupe les sections par page, avec **Tout déplier** et **Tout replier**.
2. Pour l’anglais, un administrateur peut ouvrir **Interface et PDF → Première
   passe anglaise**, vérifier l’aperçu puis **Importer les propositions anglaises**.
   Ce catalogue local ne coûte aucun jeton et ne touche qu’aux clés sans historique.
   Une fois les clés de la première passe traitées, **Deuxième passe anglaise**
   propose les libellés du tableau de bord, des commandes communes et des PDF.
   Utiliser **Importer la deuxième passe** après avoir vérifié l’aperçu.
   La **Troisième passe anglaise** couvre les libellés des annuaires, de la carte,
   de la galerie, des écrans de couverture et des fiches, sans traduire les
   contenus métier. La quatrième passe **④ Administration** complète AI Lab,
   SQL Lab, les options et les écrans d’administration. Cliquer sur **Importer
   les propositions anglaises**, puis relire avant de valider.
   Chaque passe ignore les clés avec historique et nécessite
   une validation humaine. Pour le reste, choisir **Traduire par lots** →
   **Interface et PDF**, puis un fournisseur et
   son modèle, vérifier l'aperçu avant de lancer. Garder la page ouverte.
   Les propositions sont enregistrées par groupe de clés. Fermer la page
   interrompt les nouvelles demandes, sans annuler celle déjà envoyée.
3. Dans la file de révision, enregistrer les corrections **avant** de valider.
   Dans **Interface et PDF**, déplier l’aperçu complet puis cliquer sur **Tout valider**
   pour approuver toutes les propositions en attente de la langue choisie,
   toutes pages et tous filtres confondus. Les fiches ne sont pas concernées.
   La validation publie la version enregistrée, pas le contenu non sauvegardé
   des champs. Seuls les administrateurs et réviseurs de la langue valident.
   L'activation publique exige un catalogue d'interface et PDF à jour.
4. Sur une fiche, **Gérer la traduction** ouvre le suivi anglais. **Voir la requête IA**
   affiche les textes et le glossaire sans appel payant. **Traduire la fiche avec l’IA**
   traite les sections manquantes ou périmées sans recharger la page. Garder l’onglet
   ouvert : le suivi affiche la requête active, le modèle, la durée et les résultats.
   Jaune : proposition à réviser. Rouge : erreur. Vert : traduction validée et à jour.
   Les sections non conformes sont signalées sans annuler les autres. Relancer la fiche
   ignore les propositions déjà en attente. Déplier les propositions avant validation.
   **Tout déplier** et **Tout replier** agissent sur les sections affichées.
   **Valider** et **Reprendre avec l’IA** restent accessibles sur chaque ligne concernée.
   La reprise cible une seule section, conserve l’historique et ne publie rien.
   Sa progression, la requête et les erreurs s’affichent dans la section ouverte.
   Les réponses JSON entourées de balises Markdown sont acceptées ; les réponses
   incomplètes ou ambiguës ne sont pas validées automatiquement.
   Dans les fiches et périodes en anglais, le contrôle des nombres accepte la répétition
   de l’année initiale dans un nom comme « 1812–1814: War of 1812 » si le même
   intervalle figure sur la ligne française. Le texte enregistré reste inchangé.
   **Tout valider** confirme les propositions de la fiche et de la langue choisies,
   même hors filtre, sauf si le français a changé depuis la proposition.
   Pour plusieurs fiches, filtrer les lots
   par pays et région (25 fiches par défaut, maximum 100). Les lots
   ne publient rien. Reprendre depuis l'historique avec le même compte et
   une clé configurée. En cas de réponse incertaine, vérifier la consommation
   chez le fournisseur avant de relancer.
5. Si la source change, réviser la section périmée. Pour revenir en arrière,
   restaurer une ancienne version en proposition puis la valider, ou désactiver
   la langue. Une désactivation ne supprime pas l'historique.

Les libellés statiques des modèles sont inventoriés au chargement du catalogue.
Pour un libellé dynamique, employer `{{ tr('section.cle', 'Libellé français') }}`.
Dans les scripts statiques inclus par les modèles, utiliser `cityTr("Page {page} de {total}", {page, total})` avec une chaîne française littérale entre guillemets doubles et afficher le résultat via `textContent`.
Ne pas traduire les identifiants, les valeurs des formulaires ou les données
privées. Pour une nouvelle section métier, compléter les champs autorisés dans
`app/services/translation_content.py`. Pour une sauvegarde fidèle des droits,
lots et décisions, sauvegarder et restaurer la base PostgreSQL complète,
y compris les comptes, et non uniquement les exports de contenu.

## Structure du projet

```
run_web.py                     Point d'entrée Flask
app/
  __init__.py                  Factory + auto-migrations
  config.py                   Configuration (env vars)
  db.py                       Connexion DB + migrations
  routes.py                   Routes web + API
  services/
    analytics.py               Métriques, dashboard, SQL
    city_import.py             Import population, périodes, fiches
    city_photos.py             Photos Wikipedia/Commons, EXIF
    event_service.py           Événements historiques CRUD
    ai_service.py              Client IA multi-fournisseur (Mammouth AI, OpenRouter)
    pdf_reports.py             Génération PDF
sql/
  schema_postgres.sql          Schéma PostgreSQL/PostGIS
scripts/                       Scripts de migration, import, validation
data/
  prompts/                     Prompts IA
  city_details/                Fiches texte par ville
templates/web/                 Templates Jinja2
static/
  css/                         Styles
  js/                          Modules JS
  images/                      Photos, drapeaux, événements
```

---

## Modèle de données

Schéma en étoile avec tables de faits et dimensions :

| Table | Rôle |
|-------|------|
| `fact_city_population` | Faits : ville × année × population |
| `fact_region_population` | Faits : région × année × population |
| `fact_country_population` | Faits : pays × année × population |
| `dim_city` | Villes (nom, coordonnées, superficie, densité) |
| `dim_region` | Régions / provinces / états |
| `dim_country` | Pays |
| `dim_time` | Temps (année, décennie, siècle, période) |
| `dim_annotation` | Annotations (label, couleur, photo) |
| `dim_event` | Événements historiques |

14 vues analytiques pré-calculées (croissance, pics, déclins, rebonds, couverture).

---

## Variables d'environnement

| Variable | Description |
|----------|-------------|
| `PROJETCITY_DATABASE_URL` | DSN PostgreSQL |
| `PROJETCITY_SQL_ENABLE_WRITE` | `1` pour activer l'écriture SQL Lab |
| `PROJETCITY_SQL_QUERY_LIMIT` | Lignes max par requête (défaut: 500) |
| `PROJETCITY_SQL_EXPORT_LIMIT` | Lignes max export CSV (défaut: 5000) |
| `PROJETCITY_SECRET_KEY` | Clé de session Flask (à définir sur Railway, sinon les sessions expirent à chaque redéploiement) |
| `PROJETCITY_REQUIRE_USER_KEY` | `1` = chaque utilisateur fournit ses clés IA (stockées dans sa session). Activé par défaut sur Railway |
| `PROJETCITY_ADMIN_PASSWORD` | Crée le compte admin initial s'il n'existe pas |
| `DATABASE_URL` | Injecté par Railway (prioritaire sur `PROJETCITY_DATABASE_URL`) |
| `RAILWAY_VOLUME_MOUNT_PATH` | Volume persistant pour `static/images` (photos) |
| `PROJETCITY_CARTO_API_KEY` | Clé CARTO Basemaps (gratuite : https://carto.com/basemaps/apikey). Peut aussi être saisie dans Options ; sans clé, la carte utilise OpenStreetMap |

---

## Déploiement Railway

Déploiement automatique à chaque push sur GitHub. Le démarrage est centralisé dans `scripts/start.sh` : sync du volume d'images → schéma PostgreSQL → Gunicorn (les miniatures sont générées en arrière-plan).

- `railway.json` : builder Railpack, `sh scripts/start.sh`, healthcheck `/healthz`.
- `Procfile` : même commande — repris automatiquement par Railpack si `railway.json` n'est plus lu (Railway cesse de lire *Config as Code* le 2027-01-01).
- Version Python : `runtime.txt`.

---

## Scripts utilitaires

```powershell
python scripts\build_city_database.py           # Construire la base initiale
python scripts\migrate_sqlite_to_postgres.py     # Migrer SQLite → PostgreSQL
python scripts\import_city_period_details.py     # Recharger les périodes
python scripts\fetch_city_photos.py              # Télécharger photos Wikipedia
python scripts\download_flags.py                 # Télécharger les drapeaux
```
