#!/usr/bin/env python3
"""
build_site.py — Génère le site statique FO ICO à partir de catalogue/catalogue.json
et des résumés Markdown présents dans docs/.

USAGE (depuis la racine du dépôt fo-ico-documents, docs/ et catalogue/ doivent
être présents à côté de ce script) :
    python3 build_site.py

Nécessite le paquet "markdown" (pip install markdown --break-system-packages
si besoin).

Produit un dossier site/ contenant :
    site/index.html
    site/accords.html
    site/resumes.html
    site/depliants.html
    site/resumes/<id>.html      (une page par résumé, texte intégral)
    site/assets/style.css
    site/assets/logo.png

Les PDF (accords et dépliants) restent sur GitHub : les liens pointent vers
raw.githubusercontent.com, rien n'est dupliqué dans le site. Les résumés, en
revanche, sont lus directement dans docs/ et convertis en HTML à la
génération — ils ne renvoient plus vers GitHub.

Pour republier le site après une mise à jour du catalogue ou d'un résumé :
    python3 build_site.py
    git add site/
    git commit -m "Regeneration du site"
    git push
puis publication de site/ vers la branche gh-pages (site/ est dans .gitignore) :
    git worktree add /tmp/gh-pages-deploy gh-pages
    rm -rf /tmp/gh-pages-deploy/*
    cp -r site/* /tmp/gh-pages-deploy/
    cd /tmp/gh-pages-deploy && git add -A && git commit -m "Deploiement du site" && git push origin gh-pages
    cd -  &&  git worktree remove /tmp/gh-pages-deploy --force

Recherche (page accords.html) : plein texte sur la CCN ET sur tous les documents
du catalogue (accords locaux, NAO, DUE, élections), à partir de leur .md converti.
Chaque document a sa page de lecture site/textes/<id>.html (ancres #p<n>).
"""

import hashlib
import json
import os
import re
import shutil
import sys
from html.parser import HTMLParser
from urllib.parse import quote, unquote

try:
    import markdown as mdlib
except ImportError:
    sys.exit("Le paquet 'markdown' est requis : pip install markdown --break-system-packages")

try:
    from docx import Document
    from docx.shared import Inches, Pt, RGBColor
except ImportError:
    sys.exit("Le paquet 'python-docx' est requis : pip install python-docx --break-system-packages")

REPO = "focrgico/fo-ico-documents"
BRANCH = "main"
RAW_BASE = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/docs/"
BLOB_BASE = f"https://github.com/{REPO}/blob/{BRANCH}/docs/"

ROOT = os.path.dirname(os.path.abspath(__file__))
SEARCH_MARK = '/*@@SEARCH_JS@@*/'
with open(os.path.join(ROOT, 'assets_src', 'search.js'), encoding='utf-8') as _f:
    SEARCH_JS = _f.read()
CATALOGUE_PATH = os.path.join(ROOT, "catalogue", "catalogue.json")
DOCS_DIR = os.path.join(ROOT, "docs")
OUT_DIR = os.path.join(ROOT, "site")
ASSETS_SRC = os.path.join(ROOT, "assets_src")  # logo.png, style.css attendus ici


def _css_version():
    """Hash court du contenu de style.css, utilisé comme paramètre ?v= sur son
    lien <link> : GitHub Pages (CDN Fastly) a mis en cache l'URL assets/style.css
    pendant plus de 20 minutes lors de la mise à jour du 19/10/2026, et un
    rechargement forcé côté navigateur ne force pas le CDN à revalider. Changer
    l'URL (nouveau hash) à chaque modification du CSS force une requête fraîche,
    sans dépendre d'une purge de cache côté GitHub."""
    style_path = os.path.join(ASSETS_SRC, "style.css")
    if not os.path.exists(style_path):
        return "0"
    with open(style_path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:10]


CSS_VERSION = _css_version()


def url_for(rel_path, blob=False):
    """Construit une URL GitHub à partir d'un chemin relatif à docs/."""
    if not rel_path:
        return None
    base = BLOB_BASE if blob else RAW_BASE
    return base + quote(rel_path, safe="/")


def local_pdf_url(rel_path, subdir="pdf"):
    """URL locale (relative à la racine du site) d'un PDF déjà copié par
    copy_site_pdfs() dans site/<subdir>/ — à préfixer de '../' quand on l'utilise
    depuis une page située dans un sous-dossier (resumes/, textes/).

    Sert plutôt que url_for() (qui pointe vers raw.githubusercontent.com) pour tout
    lien PDF du site : GitHub sert les fichiers bruts avec
    Content-Type: application/octet-stream (+ X-Content-Type-Options: nosniff),
    quel que soit le type réel du fichier — ce qui force un téléchargement
    systématique dans le navigateur, même pour un lien censé juste ouvrir le PDF
    en consultation (vérifié par curl -I le 19/10/2026). Un fichier servi par le
    site lui-même (même origine) reçoit le bon Content-Type (application/pdf) :
    un lien simple l'ouvre dans l'onglet, et l'attribut HTML "download" (honoré
    uniquement en same-origin par les navigateurs) déclenche un vrai téléchargement
    quand on le souhaite explicitement."""
    if not rel_path:
        return None
    return subdir + "/" + quote(os.path.basename(rel_path))


# PDF servis par le site (même origine, ouverture directe) mais absents du catalogue :
# aucune page du site ne les liste ni ne les référence. Ils servent aux liens du
# tableau de suivi (Suivi accord ICO.xlsx). Chemins relatifs à docs/.
PDF_HORS_CATALOGUE = [
    "accords-locaux/Accord-Cheques syndicaux_v signee.pdf",
    "nao/Accord de méthode NAO au titre de 2026.pdf",
    "elections/Accord dialogue social 2026.pdf",
    "elections/ACCORD VOTE ELECTRONIQUE _ Elections professionnelles 2026.pdf",
]

def copy_site_pdfs(cat, out_dir):
    """Copie dans site/ tous les PDF référencés par le catalogue — chemin_pdf
    (accords signés, grilles CCN) dans pdf/, chemin_depliant dans depliants/ —
    pour qu'ils soient servis en même origine que le site (cf. local_pdf_url).
    Un même fichier (même nom de base) n'est copié qu'une fois ; aucune collision
    de nom entre chemins différents n'a été constatée dans le catalogue actuel
    (vérifié par script le 19/10/2026)."""
    def copy_unique(paths, subdir):
        dest_dir = os.path.join(out_dir, subdir)
        os.makedirs(dest_dir, exist_ok=True)
        seen = set()
        for p in paths:
            if not p:
                continue
            filename = os.path.basename(p)
            if filename in seen:
                continue
            seen.add(filename)
            src = os.path.join(DOCS_DIR, p)
            if os.path.exists(src):
                shutil.copy(src, os.path.join(dest_dir, filename))
            else:
                print(f"ATTENTION : PDF introuvable à {src} (référencé dans le catalogue)")

    pdf_paths, dep_paths = [], []
    for a in cat["accords"]:
        pdf_paths.extend(pdf_list(a))
        dep = a.get("chemin_depliant")
        if dep:
            dep_paths.extend(dep if isinstance(dep, list) else [dep])
    pdf_paths.extend(PDF_HORS_CATALOGUE)
    copy_unique(pdf_paths, "pdf")
    copy_unique(dep_paths, "depliants")


def pdf_list(a):
    """chemin_pdf peut être une chaîne (1 PDF) ou une liste (plusieurs accords
    signés séparément regroupés sous un même résumé, ex. compteur intermédiaire
    postés/non-postés). Retourne toujours une liste de chemins (peut être vide)."""
    v = a.get("chemin_pdf")
    if not v:
        return []
    return v if isinstance(v, list) else [v]


CATEGORY_COLORS = {
    "CCN": ("#AFC4EA", "#156082"),          # bleu encore plus soutenu
    "Accord local": ("#F5E1E3", "#7A1F2B"), # bordeaux — net écart avec le rouge vif des boutons/liens
    "NAO": ("#E3F1EF", "#0F6B62"),          # vert-bleu sobre
    "Élections": ("#F5EEE1", "#7A6540"),    # or
    "DUE": ("#EEF1F6", "#5B6578"),          # gris-bleu (texte secondaire du gabarit)
    "Prévoyance, mutuelle, retraite": ("#EBE3F3", "#5B3A87"),  # violet
    "Règlement intérieur": ("#FCE8D5", "#9A4A0B"),             # orange
}

PAGE_HEAD = """<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} — FO ICO</title>
<link rel="icon" href="{base}assets/favicon.png" type="image/png">
<link rel="stylesheet" href="{base}assets/style.css?v={css_version}">
</head>
<body class="{body_class}">
<header class="nav">
  <a href="{base}accueil.html" class="brand">
    <span class="brand-title">FO ICO</span>
    <span class="brand-sub">Base documentaire</span>
  </a>
  <nav>
    <a href="{base}accueil.html" class="{nav_home}">Accueil</a>
    <a href="{base}accords.html" class="{nav_accords}">Accords</a>
    <a href="{base}resumes.html" class="{nav_resumes}">Résumés</a>
    <a href="{base}depliants.html" class="{nav_depliants}">Dépliants</a>
  </nav>
</header>
"""

PAGE_FOOT = """
<footer class="site-footer">
  <div class="footer-left">
    <img src="{base}assets/logo.png" alt="Logo FO ICO" class="footer-logo">
    <span>FO ICO — Base documentaire</span>
  </div>
  <div class="footer-links">
    <a href="{base}mentions-legales.html">Mentions légales</a>
    <a href="{base}liens-foico.html">Liens du site</a>
  </div>
  <div class="footer-slogan"><span class="red">FO</span>, vos droits notre priorité</div>
</footer>
<script data-goatcounter="https://foico.goatcounter.com/count" async src="//gc.zgo.at/count.js"></script>
</body>
</html>
"""


def nav_classes(active):
    keys = ["nav_home", "nav_accords", "nav_resumes", "nav_depliants"]
    names = ["accueil.html", "accords.html", "resumes.html", "depliants.html"]
    return {k: ("active" if n == active else "") for k, n in zip(keys, names)}


def page_head(title, active, base="", body_class=""):
    return PAGE_HEAD.format(
        title=title, base=base, body_class=body_class, css_version=CSS_VERSION, **nav_classes(active)
    )


def _maj_site():
    """Date et heure (Paris) de la construction du site, affichées sur l'accueil
    et la page Liens pour vérifier que foico.fr sert bien la dernière version."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    d = datetime.now(ZoneInfo("Europe/Paris"))
    return d.strftime("%d/%m/%Y à %H:%M")


def page_foot(base="", stamp=False):
    html = PAGE_FOOT.format(base=base)
    if stamp:
        ligne = f'<p class="maj-site">Site mis à jour le {_maj_site()}</p>\n'
        html = html.replace("</body>", ligne + "</body>", 1)
    return html


def load_catalogue():
    with open(CATALOGUE_PATH, encoding="utf-8") as f:
        return json.load(f)


def esc(s):
    if s is None:
        return ""
    return (
        str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


LINK_ATTR_RE = re.compile(r'(href|src)="([^"]+)"')


RESUME_ID_BY_PATH = {}  # chemin du résumé .md (relatif à docs/) -> id de l'accord ; rempli par main()


def site_url_for(resolved):
    """Adresse foico.fr d'un fichier cité par un résumé (chemin relatif à docs/) :
    dépliant -> /depliants/, PDF -> /pdf/, autre résumé -> /resumes/<id>.html."""
    base = os.path.basename(resolved)
    if resolved.lower().endswith(".pdf"):
        sub = "depliants" if "/Depliants_FO/" in "/" + resolved else "pdf"
        return SITE_BASE + sub + "/" + quote(base)
    if resolved in RESUME_ID_BY_PATH:
        return SITE_BASE + "resumes/" + RESUME_ID_BY_PATH[resolved] + ".html"
    print(f"ATTENTION : lien de résumé sans équivalent sur le site : {resolved}")
    return SITE_BASE


def fix_relative_links(html_fragment, resume_rel_path):
    """Réécrit les liens relatifs d'un résumé (relatifs à son propre dossier
    dans docs/) en URL absolues vers GitHub, pour qu'ils fonctionnent une
    fois le résumé sorti de son contexte d'origine."""
    resume_dir = os.path.dirname(resume_rel_path)

    def repl(m):
        attr, target = m.group(1), m.group(2)
        if target.startswith(("http://", "https://", "mailto:", "#")):
            return m.group(0)
        # target vient d'un lien Markdown déjà encodé (%20, %C3%A9) : on le décode
        # avant de résoudre, car url_for() ré-encode (sinon double encodage %2520).
        resolved = os.path.normpath(os.path.join(resume_dir, unquote(target))).replace("\\", "/")
        return f'{attr}="{site_url_for(resolved)}"'

    return LINK_ATTR_RE.sub(repl, html_fragment)


DEPLIANT_LINK_RE = re.compile(
    re.escape("https://foico.fr/depliants/") + r"([^\"'\s)]+)"
)


def localize_depliant_links(html_fragment):
    """Dans un fragment de résumé déjà passé par fix_relative_links() (ex. le bloc
    « Dépliant à imprimer » en tête de résumé), réécrit les liens vers un dépliant
    du chemin GitHub absolu vers le chemin local site/depliants/ — même raison que
    local_pdf_url() : raw.githubusercontent.com sert tout fichier en
    Content-Type: application/octet-stream, ce qui force un téléchargement même
    pour un lien voulu comme simple consultation (vérifié par curl -I le
    19/10/2026). À appliquer seulement à la version HTML du fragment : le .docx
    exporté (fichier autonome, ouvert hors du site) doit garder l'URL GitHub
    absolue pour que le lien reste utilisable une fois téléchargé."""
    def repl(m):
        filename = unquote(m.group(1))
        return local_pdf_url(filename, subdir="../depliants")
    return DEPLIANT_LINK_RE.sub(repl, html_fragment)


PDF_ACCORD_LINK_RE = re.compile(
    re.escape("https://foico.fr/pdf/") + r"([^\"'\s)]+\.pdf)"
)


def site_pdf_basenames(cat):
    """Noms de base des PDF copiés dans site/pdf/ (catalogue + PDF_HORS_CATALOGUE)."""
    names = set()
    for a in cat["accords"]:
        names.update(os.path.basename(p) for p in pdf_list(a) if p)
    names.update(os.path.basename(p) for p in PDF_HORS_CATALOGUE)
    return names


def localize_accord_pdf_links(html_fragment, cat):
    """Version HTML d'un résumé : les liens « accord complet (PDF) » pointent vers le
    PDF servi par le site (site/pdf/) quand il y est, plutôt que vers GitHub (même
    raison que local_pdf_url()). Le .docx exporté garde l'URL GitHub absolue."""
    names = site_pdf_basenames(cat)

    def repl(m):
        filename = os.path.basename(unquote(m.group(1)))
        if filename in names:
            return local_pdf_url(filename, subdir="../pdf")
        return m.group(0)
    return PDF_ACCORD_LINK_RE.sub(repl, html_fragment)


COUVERTURE_RE = re.compile(
    r"\n-{3,}\s*\n##\s*COUVERTURE.*?(?=\n-{3,}\s*\n|\Z)",
    re.DOTALL | re.IGNORECASE,
)


def strip_couverture_section(text):
    """Retire le bloc technique 'COUVERTURE — éléments clés' (métadonnées de
    mise en page du dépliant), pas destiné aux lecteurs du résumé en ligne."""
    return COUVERTURE_RE.sub("", text)


def render_resume_fragment(resume_rel_path):
    """Lit le résumé en local (docs/<resume_rel_path>) et le convertit en HTML."""
    local_path = os.path.join(DOCS_DIR, resume_rel_path)
    if not os.path.exists(local_path):
        return None
    with open(local_path, encoding="utf-8") as f:
        text = f.read()
    text = strip_couverture_section(text)
    html_fragment = mdlib.markdown(text, extensions=["tables", "sane_lists", "nl2br"])
    return fix_relative_links(html_fragment, resume_rel_path)


MARINE = RGBColor(0x14, 0x20, 0x3A)
ROUGE = RGBColor(0xC1, 0x12, 0x1F)
SECONDARY = RGBColor(0x5B, 0x65, 0x78)


class HtmlToDocx(HTMLParser):
    """Convertit le même fragment HTML affiché sur la page résumé en document
    Word — pour que le .docx téléchargé reprenne fidèlement cette présentation,
    pas un export brut du Markdown source."""

    def __init__(self, doc):
        super().__init__()
        self.doc = doc
        self.para = None
        self.bold = False
        self.italic = False
        self.list_stack = []
        self.in_cell = False
        self.cell_buf = ""
        self.cell_bold = False
        self.table_rows = None
        self.row_cells = None
        self.skip_depth = 0  # pour ignorer le contenu d'un <a> si besoin plus tard

    def handle_starttag(self, tag, attrs):
        if tag == "blockquote":
            self.skip_depth += 1
            self.para = None
            return
        if self.skip_depth > 0:
            return
        if tag == "h1":
            self.para = self.doc.add_heading(level=1)
        elif tag == "h2":
            self.para = self.doc.add_heading(level=2)
        elif tag == "h3":
            self.para = self.doc.add_heading(level=3)
        elif tag == "p":
            self.para = self.doc.add_paragraph()
        elif tag == "strong":
            self.bold = True
        elif tag == "em":
            self.italic = True
        elif tag in ("ul", "ol"):
            self.list_stack.append(tag)
        elif tag == "li":
            style = "List Bullet" if (self.list_stack and self.list_stack[-1] == "ul") else "List Number"
            self.para = self.doc.add_paragraph(style=style)
        elif tag == "hr":
            p = self.doc.add_paragraph("─" * 40)
            for run in p.runs:
                run.font.color.rgb = SECONDARY
                run.font.size = Pt(8)
        elif tag == "table":
            self.table_rows = []
        elif tag == "tr":
            self.row_cells = []
        elif tag in ("td", "th"):
            self.in_cell = True
            self.cell_buf = ""
            self.cell_bold = tag == "th"

    def handle_endtag(self, tag):
        if tag == "blockquote":
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth > 0:
            return
        if tag in ("h1", "h2", "h3", "p", "li"):
            self.para = None
        elif tag == "strong":
            self.bold = False
        elif tag == "em":
            self.italic = False
        elif tag in ("ul", "ol"):
            if self.list_stack:
                self.list_stack.pop()
        elif tag in ("td", "th"):
            self.row_cells.append((self.cell_buf.strip(), self.cell_bold))
            self.in_cell = False
        elif tag == "tr":
            self.table_rows.append(self.row_cells)
            self.row_cells = None
        elif tag == "table":
            self._flush_table()
            self.table_rows = None

    def handle_data(self, data):
        if self.skip_depth > 0:
            return
        if self.in_cell:
            self.cell_buf += data
            return
        if self.para is None:
            return
        text = re.sub(r"\s+", " ", data)
        if not text or (text == " " and not self.para.runs):
            return
        run = self.para.add_run(text)
        run.bold = self.bold
        run.italic = self.italic
        if self.italic and not self.bold:
            run.font.color.rgb = SECONDARY

    def _flush_table(self):
        if not self.table_rows:
            return
        n_cols = max(len(r) for r in self.table_rows)
        t = self.doc.add_table(rows=len(self.table_rows), cols=n_cols)
        t.style = "Light Grid Accent 1"
        for i, row in enumerate(self.table_rows):
            for j, (text, is_bold) in enumerate(row):
                cell = t.cell(i, j)
                cell.text = ""
                run = cell.paragraphs[0].add_run(text)
                run.bold = is_bold
        self.doc.add_paragraph()


def html_fragment_to_docx(fragment_html, title, out_path):
    """Génère un .docx à partir du même fragment HTML que la page web,
    à la volée — aucun résumé Word pré-créé n'est nécessaire."""
    doc = Document()

    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    title_p = doc.add_heading(level=0)
    run = title_p.add_run(title)
    run.font.color.rgb = MARINE

    parser = HtmlToDocx(doc)
    parser.feed(fragment_html)

    doc.save(out_path)


FACET_OPTIONS = {
    "statut": [("non-cadre", "Non-cadre"), ("cadre", "Cadre"), ("praticien", "Cadre praticien")],
    "modalite_horaire": [("forfait-jours", "Forfait jours"), ("forfait-heures", "Forfait heures")],
    "temps_travail": [("temps-plein", "Temps plein"), ("temps-partiel", "Temps partiel")],
    "travail_nuit": [("nuit", "Oui")],
    "travail_poste": [("poste", "Posté"), ("non-poste", "Non posté")],
    "handicap": [("rqth", "Oui")],
    "situation_familiale": [
        ("grossesse", "Grossesse / maternité"), ("enfant", "Enfant malade ou handicapé"),
        ("proche-aidant", "Proche aidant"), ("parentalite", "Parentalité (naissance, adoption, congé parental)"),
    ],
}
FACET_LABELS = {
    "statut": "Statut",
    "modalite_horaire": "Modalité horaire", "temps_travail": "Temps de travail",
    "travail_nuit": "Travail de nuit",
    "travail_poste": "Poste", "handicap": "Situation de handicap",
    "situation_familiale": "Situation familiale",
}
# Libellés affichés pour chaque valeur de facette (ex. statut/non-cadre -> "Non-cadre") —
# dérivé de FACET_OPTIONS, utilisé côté JS pour titrer les blocs de résultats par critère.
FACET_VALUE_LABELS = {key: dict(opts) for key, opts in FACET_OPTIONS.items()}

# Accords retirés des résultats de "Décrivez votre situation" (validé avec David Di Peri
# le 2026-10-01) : spécifiques à une seule catégorie professionnelle (parcours pro, primes
# de pool de remplacement et reprise d'ancienneté réservées à certaines professions), ou
# relevant du fonctionnement syndical/institutionnel plutôt que des droits individuels du
# salarié (NAO, chèques syndicaux) — hors-sujet pour cet outil centré sur "qu'est-ce qui
# s'applique à MA situation personnelle". Restent consultables normalement sur les pages
# Accords / Résumés. (Élections et Dialogue social retirés du catalogue le 19/10/2026,
# donc plus besoin de les exclure ici.)
SITUATION_EXCLUDED_IDS = {
    "parcours-am-2025", "parcours-ide-mer-2025", "parcours-physiciens-2022",
    "due-parcours-macroscopie", "due-prime-pool-remplacement-am",
    "due-prime-pool-remplacement-soignants", "reprise-anciennete-mer-as-ide-2022",
    "cheques-syndicaux", "cdd-objet-defini-2021",
}
SITUATION_EXCLUDED_CATEGORIES = {"NAO"}
# Facettes à 1 seule valeur possible : rendues en Oui/Non plutôt qu'en
# Tous/[valeur unique], plus lisible pour une caractéristique personnelle
# binaire. "Non" reste techniquement équivalent à "Tous" (case vide, pas de
# filtre) — l'absence du tag ne veut pas dire "accord non applicable", donc
# on ne filtre pas non plus activement sur une exclusion.
BOOLEAN_FACETS = {"travail_nuit", "handicap"}


METIERS_PATH = os.path.join(ROOT, "catalogue", "metiers.json")


def load_metiers():
    with open(METIERS_PATH, encoding="utf-8") as f:
        return json.load(f)["metiers"]


def metiers_datalist_html():
    """Suggestions du champ « Votre métier » : intitulés CCN et premiers synonymes
    (sigles). Ce ne sont que des suggestions : la saisie reste libre."""
    seen, opts = set(), []
    for m in load_metiers():
        for s in [m["libelle"]] + m["synonymes"][:1]:
            k = s.lower()
            if k not in seen:
                seen.add(k)
                opts.append(s)
    return '<datalist id="metiers-list">' + "".join(f'<option value="{esc(o)}">' for o in sorted(opts, key=str.lower)) + "</datalist>"


def metiers_light_json():
    """Synonymes seuls (sans avenants), pour reconnaître « je suis IDE » dans les barres
    de recherche de l'accueil et de la page Accords."""
    return json.dumps([{"libelle": m["libelle"], "synonymes": m["synonymes"],
                        "profession": m.get("profession", []), "statut": m.get("statut", "")}
                       for m in load_metiers()], ensure_ascii=False)


def build_metiers_data(search_data):
    """Données du champ « Votre métier » : pour chaque métier, ses synonymes, son
    étiquette de profession dans le catalogue, sa position CCN et les avenants ou
    articles de la CCN qui le visent, avec l'ancre (#p<idx>) du passage dans
    ccn-texte.html (trouvée par motif dans le texte de la CCN ; sans passage
    trouvé, l'avenant n'est pas affiché plutôt que de renvoyer vers un faux endroit)."""
    out = []
    for m in load_metiers():
        avs = []
        for a in m.get("avenants", []):
            hits = [r for r in search_data if re.search(a["motif"], r["text"], re.I)]
            if not hits:
                continue
            h = hits[-1] if a.get("dernier") else hits[0]
            avs.append({"t": a["t"], "p": h["idx"]})
        out.append({
            "libelle": m["libelle"], "position": m.get("position"), "groupe": m.get("groupe"),
            "cotation": m.get("cotation"), "statut": m.get("statut", ""),
            "profession": m.get("profession", []), "synonymes": m["synonymes"], "avenants": avs,
        })
    return out


def situation_href(a):
    """Lien d'un accord dans les résultats de recherche : son résumé (celui de l'accord
    de base quand le résumé est partagé), sinon le PDF signé, sinon le texte converti."""
    r = a.get("chemin_resume_md")
    if r:
        return "resumes/" + RESUME_ID_BY_PATH.get(r, a["id"]) + ".html"
    return (local_pdf_url(a.get("chemin_pdf"))
            or (f"textes/{a['id']}.html" if a.get("chemin_source_md") else "accords.html"))


def build_metier_accords_data(cat):
    """Accords du catalogue étiquetés avec au moins un métier (champ profession),
    y compris ceux retirés de « Décrivez votre situation » parce que réservés à un
    métier (SITUATION_EXCLUDED_IDS) : ce sont justement ceux que le salarié veut voir."""
    data = []
    for a in cat["accords"]:
        if a.get("categorie") in ("CCN", "NAO") or not a.get("profession"):
            continue
        data.append({
            "id": a["id"], "titre": a["titre"],
            "href": situation_href(a),
            "profession": a["profession"], "statut": a.get("statut", []),
        })
    return data


def situation_fields_html(avec_metier=True):
    """Génère les <label class="select-field">...</select></label> du formulaire
    'Décrivez votre situation' — factorisé car réutilisé sur la page d'accueil
    (qui redirige vers situation.html) et sur situation.html elle-même (qui permet
    de relancer la recherche avec d'autres critères sans repasser par l'accueil)."""
    html = """        <label class="select-field" id="field-metier">
          <span class="select-label">Votre métier</span>
          <input type="text" name="metier" class="metier-input" list="metiers-list" placeholder="ex. : je suis IDE" autocomplete="off">
        </label>
""" if avec_metier else ""
    for key, label in FACET_LABELS.items():
        wrapper_id = ""
        if key == "modalite_horaire":
            wrapper_id = ' id="field-modalite_horaire"'
        elif key == "travail_poste":
            wrapper_id = ' id="field-travail_poste"'
        elif key == "travail_nuit":
            wrapper_id = ' id="field-travail_nuit"'
        default_label = "Non" if key in BOOLEAN_FACETS else "Tous"
        html += f"""        <label class="select-field"{wrapper_id}>
          <span class="select-label">{esc(label)}</span>
          <select name="{key}" class="real-select">
            <option value="">{default_label}</option>
"""
        for value, opt_label in FACET_OPTIONS[key]:
            html += f'            <option value="{value}">{esc(opt_label)}</option>\n'
        html += "          </select>\n        </label>\n"
    return html


# Bascule Modalité horaire / Poste / Travail de nuit selon le Statut — identique
# sur l'accueil et sur situation.html. Suppose que `situationForm` est déjà défini.
# - Modalité horaire (forfait jours/heures) : concerne uniquement les cadres
#   et cadres praticiens, donc affichée seulement pour ces deux statuts.
# - Poste (posté/non posté) : notion réservée aux non-cadres (accords "postés"
#   / "non postés"), donc masquée dès qu'on choisit cadre ou praticien.
# - Travail de nuit : à l'ICO, le statut de "travailleur de nuit" n'est défini
#   (accords ATT non-cadres art. 4.4.2 et accord "Travail de nuit" 2026) que
#   pour le personnel non cadre (IDE/AS/ASH) ; les praticiens relèvent d'un
#   régime distinct de gardes/astreintes (art. 2.6.3.2 et s. de la CCN), pas du
#   statut de travailleur de nuit. Masquée dès qu'on choisit cadre ou praticien,
#   pour les mêmes raisons que Poste.
SITUATION_TOGGLE_JS = """
const statutSelect = situationForm.querySelector('select[name="statut"]');
const modaliteField = document.getElementById('field-modalite_horaire');
const modaliteSelect = modaliteField.querySelector('select[name="modalite_horaire"]');
const posteField = document.getElementById('field-travail_poste');
const posteSelect = posteField.querySelector('select[name="travail_poste"]');
const nuitField = document.getElementById('field-travail_nuit');
const nuitSelect = nuitField.querySelector('select[name="travail_nuit"]');

function toggleModaliteField() {
  const isCadreOuPraticien = statutSelect.value === 'cadre' || statutSelect.value === 'praticien';
  modaliteField.style.display = isCadreOuPraticien ? '' : 'none';
  if (!isCadreOuPraticien) { modaliteSelect.value = ''; }
  posteField.style.display = isCadreOuPraticien ? 'none' : '';
  if (isCadreOuPraticien) { posteSelect.value = ''; }
  nuitField.style.display = isCadreOuPraticien ? 'none' : '';
  if (isCadreOuPraticien) { nuitSelect.value = ''; }
}
statutSelect.addEventListener('change', toggleModaliteField);
toggleModaliteField();
"""

# Bloc CCN (texte intégral + citations d'articles pertinentes + grille de
# rémunération concernée) affiché après chaque recherche. Suppose que `ccnData`
# et `ccnJustificatifs` sont déjà définis (ccnData : liste {id, titre, href,
# kind} avec kind parmi 'texte' | 'non-praticien' | 'praticien' ; ccnJustificatifs :
# {critere: {valeur: [{t, q, loc:'ccn', p}, ...]}}, porté par l'entrée catalogue
# ccn-clcc). Les citations d'articles vérifiées ne concernent QUE la CCN ici :
# les accords locaux ne listent qu'un lien vers l'accord cité (cf. renderMatch),
# jamais de citation d'article détaillée.
SITUATION_CCN_JS = """
// Lien vers le passage repéré du texte intégral de la CCN : surlignage du
// terme recherché (?q=...) + ancre #p<idx> sur le paragraphe concerné.
function ccnCitationLink(j) {
  return 'ccn-texte.html?q=' + encodeURIComponent(j.q) + (j.p != null ? '#p' + j.p : '');
}

function renderCcnBlock(filters) {
  filters = filters || {};
  const statut = filters.statut || '';
  const texte = ccnData.find(c => c.kind === 'texte');
  const grilles = ccnData.filter(c => c.kind !== 'texte');
  // Praticien = médecin (au sens de la CCN des CLCC) ; cadre et non-cadre relèvent
  // tous deux de la grille "non-praticien". Sans statut choisi, les deux grilles
  // sont proposées avec la grille non-praticien active par défaut (profil le plus courant).
  const defaultKind = statut === 'praticien' ? 'praticien' : 'non-praticien';
  let html = '<h3>Convention collective (CCN)</h3><div class="situation-list">';
  if (texte) html += `<a class="situation-item" href="${texte.href}">${texte.titre} →</a>`;
  html += '</div>';

  // Citations d'articles CCN pour les critères sélectionnés (ex. statut : cadre
  // -> classification des personnels cadres). Un critère sans citation enregistrée
  // n'affiche simplement rien ici — jamais de référence inventée.
  let citations = [];
  Object.entries(filters).forEach(([k, v]) => {
    const j = ccnJustificatifs[k] && ccnJustificatifs[k][v];
    if (!j) return;
    citations = citations.concat(Array.isArray(j) ? j : [j]);
  });
  if (citations.length > 0) {
    html += '<ul class="situation-citations">' +
      citations.map(it => '<li><a href="' + ccnCitationLink(it) + '">' + it.t + ' →</a></li>').join('') +
      '</ul>';
  }

  // Statut connu : une seule grille (praticien, ou non-praticien pour cadre et non-cadre).
  const grillesAffichees = statut ? grilles.filter(g => g.kind === defaultKind) : grilles;
  if (grillesAffichees.length > 0) {
    html += '<div class="chips ccn-grille-chips">';
    grillesAffichees.forEach(g => {
      const label = g.kind === 'praticien' ? 'Grille de rémunération — praticiens' : 'Grille de rémunération — non-praticiens';
      const active = g.kind === defaultKind ? ' active' : '';
      html += `<a class="chip${active}" href="${g.href}" target="_blank" rel="noopener">${label}</a>`;
    });
    html += '</div>';
  }
  return html;
}
"""

# Recherche par métier (« je suis IDE ») : reconnaît le métier dans le texte saisi à
# partir des synonymes de catalogue/metiers.json, puis alimente trois blocs de résultats
# (accords du métier, accords généraux, CCN et ses avenants). Suppose que `metiersData`
# est défini. Un accord étiqueté pour d'autres métiers que le vôtre n'est pas affiché ;
# un accord sans étiquette de métier est traité comme général.
SITUATION_METIER_JS = """
function mNorm(s) {
  return String(s).toLowerCase().replace(/[’‘`]/g, "'").normalize('NFD').replace(/[\\u0300-\\u036f]/g, '');
}
// Racine très simple : ignore pluriel et féminin (infirmières = infirmier, soignante = soignant).
function mStem(w) {
  if (w.length <= 3) return w;
  w = w.replace(/trices?$/, 'teur').replace(/ieres?$/, 'ier').replace(/euses?$/, 'eur')
       .replace(/ives?$/, 'if').replace(/iennes?$/, 'ien');
  if (w.length > 4) w = w.replace(/[sx]$/, '');
  if (w.length > 4) w = w.replace(/e$/, '');
  return w;
}
function mTokens(s) {
  return mNorm(s).split(/[^a-z0-9]+/).filter(Boolean).map(mStem);
}
function mCleanQuery(s) {
  let n = mNorm(s).replace(/^\\s*(bonjour|salut)\\s+/, '');
  n = n.replace(/^\\s*(moi\\s+)?(je suis|j'suis|je travaille (comme|en tant que|au poste de|en)|en tant que|mon metier( est)?|metier|poste de|profession)\\s+/, '');
  let toks = n.split(/[^a-z0-9]+/).filter(Boolean);
  while (toks.length > 1 && ['un', 'une', 'le', 'la', 'les', 'l', 'ma', 'mon'].includes(toks[0])) toks.shift();
  return toks.map(mStem);
}
function containsSeq(hay, needle) {
  if (!needle.length) return false;
  for (let i = 0; i + needle.length <= hay.length; i++) {
    let ok = true;
    for (let j = 0; j < needle.length; j++) { if (hay[i + j] !== needle[j]) { ok = false; break; } }
    if (ok) return true;
  }
  return false;
}
// Retourne {texte, rows, tags:Set, statut}. Garde les métiers dont le synonyme reconnu
// est le plus long : « cadre supérieur 2 » ne renvoie pas aux cadres 1 à 3.
function matchMetiers(text) {
  const res = { texte: (text || '').trim(), rows: [], tags: new Set(), statut: '' };
  if (!res.texte) return res;
  const q = mCleanQuery(res.texte);
  if (!q.length) return res;
  let best = 0; const scored = [];
  metiersData.forEach(m => {
    let b = 0;
    m.synonymes.forEach(s => {
      const st = mTokens(s);
      if (st.length && containsSeq(q, st)) b = Math.max(b, st.join('').length);
    });
    if (b > 0) { scored.push([m, b]); best = Math.max(best, b); }
  });
  res.rows = scored.filter(x => x[1] === best).map(x => x[0]);
  res.rows.forEach(m => (m.profession || []).forEach(p => res.tags.add(p)));
  const statuts = [...new Set(res.rows.map(m => m.statut))];
  res.statut = statuts.length === 1 ? statuts[0] : '';
  return res;
}
function escHtml(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
function renderMetierNote(m) {
  if (!m.texte) return '';
  if (m.rows.length === 0) {
    return '<p class="note">Métier non reconnu : « ' + escHtml(m.texte) + ' ». Essayez l\\'intitulé ou le sigle (IDE, aide-soignant, brancardier, cadre, praticien…). Les résultats ci-dessous ne tiennent pas compte du métier.</p>';
  }
  const noms = m.rows.map(r => r.libelle);
  let h = '<p class="note">Métier reconnu : ' + noms.map(escHtml).join(' · ') + '.';
  if (noms.length > 1) h += ' Plusieurs intitulés correspondent à votre saisie : les résultats couvrent tous ces métiers.';
  h += ' Si ce n\\'est pas le vôtre, précisez la saisie.</p>';
  return h;
}
function renderCcnMetierBlock(m) {
  if (!m.rows.length) return '';
  let html = '<h3>Votre emploi dans la CCN</h3><div class="situation-list">';
  m.rows.forEach(r => {
    let c;
    if (r.position) c = r.libelle + ' : position ' + r.position + ', groupe ' + r.groupe;
    else if (r.cotation) c = r.libelle + ' : cotation ' + r.cotation;
    else c = r.libelle + ' : emploi absent de la classification des emplois de la CCN';
    html += '<span class="situation-item situation-item-static">' + escHtml(c) + '</span>';
  });
  html += '</div>';
  const vus = new Set(); const avs = [];
  m.rows.forEach(r => (r.avenants || []).forEach(a => { if (!vus.has(a.t)) { vus.add(a.t); avs.push(a); } }));
  if (avs.length) {
    html += '<h3>Avenants et articles de la CCN qui visent ce métier</h3><div class="situation-list">' +
      avs.map(a => '<a class="situation-item" href="ccn-texte.html#p' + a.p + '">' + escHtml(a.t) + ' →</a>').join('') + '</div>' +
      '<p class="note">Relevé à partir des titres des avenants et de l\\'article A-4.1.2.3 de la CCN : la liste peut être incomplète. Les avenants généraux sur la classification et la rémunération concernent tous les métiers non praticiens.</p>';
  }
  return html;
}
"""

# Redirige vers situation.html quand la saisie commence par « je suis… » et nomme un
# métier connu ; sinon la recherche par mots clés se déroule normalement.
METIER_REDIRECT_JS = SITUATION_METIER_JS + """
function metierRedirect(v) {
  if (!/^\\s*(bonjour\\s+|salut\\s+)?(moi\\s+)?(je suis|j'suis|je travaille|en tant que|mon metier)/.test(mNorm(v))) return false;
  if (!matchMetiers(v).rows.length) return false;
  location.href = 'situation.html?metier=' + encodeURIComponent(v);
  return true;
}
"""

# Calcule et affiche les accords du métier, les accords spécifiques puis généraux dans
# #situation-results. Suppose que `situationData`, `metierAccordsData` et
# `situationResults` sont déjà définis.
SITUATION_RENDER_JS = """
function renderSituationResults(filters, metierText) {
  const metier = matchMetiers(metierText);
  const metierActif = metier.rows.length > 0;
  // Sans statut choisi, le statut déduit de la position CCN du métier (positions 1 à 5
  // non cadre, 6 et 7 cadre ; praticien) sert à écarter les accords d'un autre statut.
  const statutEff = filters.statut || metier.statut || '';
  const ccnFilters = Object.assign({}, filters);
  if (!ccnFilters.statut && metier.statut) ccnFilters.statut = metier.statut;
  const ccnBlock = renderCcnBlock(ccnFilters) + renderCcnMetierBlock(metier);
  const filterEntries = Object.entries(filters);
  const matchedIds = new Set();
  const renderList = a => `<a class="situation-item" href="${a.href}">${a.titre} →</a>`;

  const statutCompatible = a =>
    !statutEff || (a.statut || []).length === 0 || (a.statut || []).includes(statutEff);
  // Un accord étiqueté pour des métiers précis ne s'affiche que si le vôtre en fait partie.
  const metierCompatible = a =>
    !metierActif || (a.profession || []).length === 0 || a.profession.some(p => metier.tags.has(p));

  // Prévoyance et mutuelle : bloc « Protection sociale » à part, hors des autres blocs.
  const estPs = a => !!a.protection;
  let html = renderMetierNote(metier);

  // Bloc 1 : accords qui visent nommément votre métier.
  if (metierActif) {
    const duMetier = metierAccordsData.filter(a => a.profession.some(p => metier.tags.has(p)) && statutCompatible(a) && !estPs(a));
    duMetier.forEach(a => matchedIds.add(a.id));
    if (duMetier.length > 0) {
      html += '<h3>' + duMetier.length + ' accord(s) qui visent votre métier</h3>' +
        '<div class="situation-list">' + duMetier.map(renderList).join('') + '</div>';
    } else {
      html += '<h3>Accords qui visent votre métier</h3><p class="note">Aucun accord du catalogue n\\'est étiqueté pour ce métier. Ce n\\'est pas la preuve qu\\'aucun accord ne s\\'applique à vous : voir les accords généraux et la CCN ci-dessous.</p>';
    }
  }

  // Un bloc de résultats par critère coché, chacun traité indépendamment (OR).
  filterEntries.forEach(([k, v]) => {
    const matches = situationData.filter(a => (a[k] || []).includes(v) && statutCompatible(a) && metierCompatible(a) && !matchedIds.has(a.id) && !estPs(a));
    matches.forEach(a => matchedIds.add(a.id));
    if (matches.length === 0) return;
    const label = (facetValueLabels[k] && facetValueLabels[k][v]) || v;
    html += '<h3>' + matches.length + ' accord(s) — ' + (facetLabels[k] || k) + ' : ' + label + '</h3>' +
      '<div class="situation-list">' + matches.map(renderList).join('') + '</div>';
  });

  const generaux = situationData.filter(a => !matchedIds.has(a.id) && statutCompatible(a) && metierCompatible(a) && !estPs(a));
  const protection = situationData.filter(a => estPs(a) && statutCompatible(a) && metierCompatible(a));
  const blocPs = protection.length === 0 ? '' :
    '<h3>' + protection.length + ' document(s) — Protection sociale (prévoyance, mutuelle)</h3><div class="situation-list">' +
    protection.map(renderList).join('') + '</div>';
  if (matchedIds.size === 0 && generaux.length === 0 && protection.length === 0) {
    situationResults.innerHTML = html + '<p class="note">Aucun accord tagué avec ces critères pour le moment — le classement est en cours. Essayez la <a href="accords.html">liste complète des accords</a>.</p>' + ccnBlock;
    return;
  }
  if (generaux.length > 0) {
    const generauxHeading = (filterEntries.length === 0 && !metierActif)
      ? generaux.length + ' accord(s) — aucun critère sélectionné'
      : generaux.length + ' accord(s) général(aux), applicable(s) à tous les salariés';
    html += '<h3>' + generauxHeading + '</h3><div class="situation-list">' +
      generaux.map(renderList).join('') + '</div>';
  }
  situationResults.innerHTML = html + blocPs + ccnBlock;
}
"""


def build_situation_data(cat):
    # La CCN est traitée à part (bloc dédié, cf. build_situation_ccn_data) : elle n'a
    # pas de résumé propre et son lien générique vers accords.html n'apportait rien ici.
    non_ccn = [
        a for a in cat["accords"]
        if a.get("categorie") != "CCN"
        and a.get("categorie") not in SITUATION_EXCLUDED_CATEGORIES
        and a["id"] not in SITUATION_EXCLUDED_IDS
    ]
    data = []
    for a in dedup_by_resume(non_ccn) + [
        a for a in non_ccn if not a.get("chemin_resume_md")
    ]:
        entry = {
            "id": a["id"],
            "titre": a["titre"],
            "href": situation_href(a),
            "resumeHref": f"resumes/{a['id']}.html" if a.get("chemin_resume_md") else None,
            "texteHref": f"textes/{a['id']}.html" if a.get("chemin_source_md") else None,
        }
        if a.get("justificatifs"):
            entry["justificatifs"] = a["justificatifs"]
        for key in FACET_LABELS:
            entry[key] = a.get(key, [])
        entry["profession"] = a.get("profession", [])
        if a.get("categorie") == "Prévoyance, mutuelle, retraite":
            entry["protection"] = True
        data.append(entry)
    return data


# CCN CLCC : "praticien" = médecin ; cadre et non-cadre relèvent tous deux de la
# grille "non praticien" (terminologie de la CCN elle-même, cf. titres des documents
# sources dans catalogue.json).
CCN_ID_TO_KIND = {
    "ccn-clcc": "texte",
    "ccn-grille-non-praticiens": "non-praticien",
    "ccn-grille-praticiens": "praticien",
}


def build_situation_ccn_data(cat):
    data = []
    for a in cat["accords"]:
        kind = CCN_ID_TO_KIND.get(a["id"])
        if not kind:
            continue
        href = "ccn-texte.html" if kind == "texte" else (local_pdf_url(a.get("chemin_pdf")) or "ccn.html")
        data.append({"id": a["id"], "titre": a["titre"], "href": href, "kind": kind})
    return data


def build_situation_ccn_justificatifs(cat):
    """Citations d'articles CCN (texte intégral) pertinentes pour un critère de
    'Décrivez votre situation' (ex. statut/cadre -> classification des cadres),
    portées par l'entrée catalogue ccn-clcc elle-même (même format que les
    justificatifs d'accord : {critere: {valeur: [{t, q, loc: "ccn", p}, ...]}}).
    Affichées sous le bloc CCN des résultats, jamais sous un accord local —
    les accords locaux ne citent que leur propre texte, pas celui de la CCN."""
    ccn = next((a for a in cat["accords"] if a["id"] == "ccn-clcc"), None)
    return (ccn or {}).get("justificatifs", {})


def build_index(cat, out_dir):
    html = page_head("Accueil", "accueil.html", body_class="home")
    html += """
<section class="hero">
  <div class="hero-top">
    <div class="hero-logo-wrap">
      <img src="assets/logo.png" alt="Logo FO ICO" class="hero-logo">
    </div>
    <div class="hero-text">
      <div class="eyebrow">Base documentaire FO ICO</div>
      <h1>Vos droits, à portée de main</h1>
      <p class="hero-sub">Vous y trouverez :<br>Accords ICO, DUE et NAO, résumés en langage clair et dépliants imprimables.<br>La CCN à jour, le règlement intérieur de l'ICO, prévoyance et mutuelle.</p>
      <div class="search-bar">
        <input type="text" id="site-search" placeholder="Un mot, ou « je suis IDE »" onkeydown="if(event.key==='Enter'){event.preventDefault();goSearch();}">
        <button type="button" onclick="goSearch()">Rechercher</button>
      </div>
    </div>
    <script>
      const metiersData = """ + metiers_light_json() + """;
""" + METIER_REDIRECT_JS + """
    </script>
    <script>
      function goSearch() {
        const v = document.getElementById('site-search').value.trim();
        if (!v) return;
        if (metierRedirect(v)) return;
        location.href = 'accords.html?q=' + encodeURIComponent(v);
      }
      function norm(s) {
        return s.toLowerCase().replace(/[’‘`]/g, "'").normalize('NFD').replace(/[\\u0300-\\u036f]/g, '');
      }
    </script>
    <script>/*@@SEARCH_JS@@*/
      initKeywords();
    </script>
    <div class="hero-spacer" aria-hidden="true"></div>
  </div>
  <div class="hero-cards">
    <a class="card hero-card" href="accords.html">
      <h3>Accords</h3>
      <p>Les textes signés : CCN, accords locaux, NAO, élections, DUE — au format PDF.</p>
      <span class="link">Consulter →</span>
    </a>
    <a class="card hero-card" href="resumes.html">
      <h3>Résumés</h3>
      <p>L'essentiel de chaque accord, en langage clair, rédigé par vos élus FO.</p>
      <span class="link">Consulter →</span>
    </a>
    <a class="card hero-card" href="depliants.html">
      <h3>Dépliants</h3>
      <p>Le format triptyque, prêt à imprimer ou à consulter en ligne.</p>
      <span class="link">Consulter →</span>
    </a>
  </div>
</section>

<section class="situation" id="situation">
  <div class="situation-box">
    <div class="situation-grid">
      <div class="situation-text">
        <h2>Décrivez votre situation</h2>
        <p>Cadre au forfait jours, non-cadre à temps partiel... choisissez ce
        qui vous concerne. Pour votre métier, tapez « je suis IDE » dans la barre de recherche.</p>
        <p class="note">Un critère sans résultat ne veut pas dire qu'aucun accord ne s'applique à vous.
        Voir aussi les <a href="accords.html">accords</a>.</p>
      </div>
      <form class="situation-form" id="situation-form">
""" + situation_fields_html(False) + """        <button type="submit" class="situation-btn">Voir les accords qui s'appliquent</button>
        <p class="note situation-empty-note" id="situation-empty-note" style="display:none;">Choisissez au moins un critère.</p>
      </form>
    </div>
  </div>
</section>

<script>
const situationForm = document.getElementById('situation-form');
""" + SITUATION_TOGGLE_JS + """
situationForm.addEventListener('submit', (e) => {
  e.preventDefault();
  const fd = new FormData(situationForm);
  const params = new URLSearchParams();
  for (const [k, v] of fd.entries()) { if (v) params.set(k, v); }
  const emptyNote = document.getElementById('situation-empty-note');
  if ([...params.keys()].length === 0) {
    emptyNote.style.display = '';
    return;
  }
  emptyNote.style.display = 'none';
  // Les résultats s'affichent sur une page dédiée, avec le même formulaire, pour
  // permettre de relancer la recherche avec d'autres critères sans revenir ici.
  location.href = 'situation.html?' + params.toString();
});
</script>
"""
    html += page_foot(stamp=True)
    with open(os.path.join(out_dir, "accueil.html"), "w", encoding="utf-8") as f:
        f.write(html.replace(SEARCH_MARK, SEARCH_JS))


def build_situation_page(cat, out_dir):
    """Page dédiée aux résultats du filtre 'Ma situation' : reprend le même
    formulaire que l'accueil (pré-rempli depuis l'URL si on y arrive via l'accueil)
    pour que le salarié puisse relancer la recherche avec d'autres critères sans
    revenir en arrière."""
    html = page_head("Ma situation", "accueil.html")
    html += """
<section class="page-header">
  <img src="assets/logo.png" alt="Logo FO ICO" class="page-logo">
  <div>
    <div class="eyebrow-small">ACCUEIL / MA SITUATION</div>
    <h1>Décrivez votre situation</h1>
    <p>Écrivez votre métier (« je suis IDE ») ou choisissez ce qui vous concerne (cadre au forfait jours,
    non-cadre à temps partiel...) pour voir les accords qui s'appliquent. Vous pouvez changer vos critères et relancer la recherche autant de
    fois que nécessaire, directement depuis cette page.</p>
  </div>
</section>
<section class="list-page situation-page">
  <form class="situation-form situation-form-page" id="situation-form">
""" + situation_fields_html() + metiers_datalist_html() + """        <button type="submit" class="situation-btn">Voir les accords qui s'appliquent</button>
  </form>
  <p class="note">Un critère sans résultat ne veut pas dire qu'aucun accord ne s'applique à vous.
  Voir aussi les <a href="accords.html">accords</a>.</p>
  <div id="situation-results" class="situation-results situation-results-page"></div>
</section>

<script id="situation-data" type="application/json">""" + json.dumps(build_situation_data(cat), ensure_ascii=False) + """</script>
<script id="situation-ccn-data" type="application/json">""" + json.dumps(build_situation_ccn_data(cat), ensure_ascii=False) + """</script>
<script id="situation-ccn-justificatifs-data" type="application/json">""" + json.dumps(build_situation_ccn_justificatifs(cat), ensure_ascii=False) + """</script>
<script id="metiers-data" type="application/json">""" + json.dumps(build_metiers_data(build_ccn_search_data("ccn/ccn-clcc.md")), ensure_ascii=False) + """</script>
<script id="metier-accords-data" type="application/json">""" + json.dumps(build_metier_accords_data(cat), ensure_ascii=False) + """</script>
<script id="facet-labels-data" type="application/json">""" + json.dumps(FACET_LABELS, ensure_ascii=False) + """</script>
<script id="facet-value-labels-data" type="application/json">""" + json.dumps(FACET_VALUE_LABELS, ensure_ascii=False) + """</script>
<script>
const situationData = JSON.parse(document.getElementById('situation-data').textContent);
const ccnData = JSON.parse(document.getElementById('situation-ccn-data').textContent);
const ccnJustificatifs = JSON.parse(document.getElementById('situation-ccn-justificatifs-data').textContent);
const metiersData = JSON.parse(document.getElementById('metiers-data').textContent);
const metierAccordsData = JSON.parse(document.getElementById('metier-accords-data').textContent);
const facetLabels = JSON.parse(document.getElementById('facet-labels-data').textContent);
const facetValueLabels = JSON.parse(document.getElementById('facet-value-labels-data').textContent);
const situationForm = document.getElementById('situation-form');
const situationResults = document.getElementById('situation-results');
""" + SITUATION_TOGGLE_JS + SITUATION_CCN_JS + SITUATION_METIER_JS + SITUATION_RENDER_JS + """
function runSituationSearch() {
  const fd = new FormData(situationForm);
  const filters = {};
  let metierText = '';
  for (const [k, v] of fd.entries()) {
    if (!v) continue;
    if (k === 'metier') { metierText = String(v).trim(); } else { filters[k] = v; }
  }
  // Sans aucun critère coché, on affiche quand même la liste complète des accords
  // (plutôt que de bloquer sur "Choisissez au moins un critère") : renderSituationResults
  // gère déjà ce cas, un filtre vide ne restreignant aucun accord.
  renderSituationResults(filters, metierText);
  // Met à jour l'URL (sans recharger la page) pour que le lien reste partageable
  // et que la recherche survive à un rafraîchissement de la page.
  const urlParams = new URLSearchParams(filters);
  if (metierText) urlParams.set('metier', metierText);
  const qs = urlParams.toString();
  history.replaceState(null, '', 'situation.html' + (qs ? '?' + qs : ''));
}
situationForm.addEventListener('submit', (e) => { e.preventDefault(); runSituationSearch(); });

// Arrivée depuis l'accueil (ou lien partagé) : pré-remplit le formulaire depuis
// l'URL. La recherche se lance systématiquement, avec ou sans critère dans l'URL.
const initialParams = new URLSearchParams(location.search);
for (const [key, value] of initialParams.entries()) {
  const field = situationForm.querySelector(`[name="${key}"]`);
  if (field) { field.value = value; }
}
toggleModaliteField();
runSituationSearch();
</script>
"""
    html += page_foot()
    with open(os.path.join(out_dir, "situation.html"), "w", encoding="utf-8") as f:
        f.write(html.replace(SEARCH_MARK, SEARCH_JS))


def build_accords(cat, out_dir, acc_docs=None, acc_passages=None):
    ccn = next((a for a in cat["accords"] if a["id"] == "ccn-clcc"), None)
    ccn_search_data = build_ccn_search_data(ccn.get("chemin_source_md")) if ccn else []
    acc_docs = acc_docs or {}
    acc_passages = acc_passages or []

    html = page_head("Accords", "accords.html")
    html += """
<section class="page-header">
  <img src="assets/logo.png" alt="Logo FO ICO" class="page-logo">
  <div>
    <div class="eyebrow-small" id="page-eyebrow">ACCUEIL / ACCORDS</div>
    <h1 id="page-title">Accords</h1>
    <p id="page-desc">Documents officiels au format PDF : CCN, accords locaux, NAO, DUE, prévoyance et mutuelle</p>
  </div>
</section>

<section class="list-page">
  <div class="search-bar small">
    <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="#5B6578" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"></circle><path d="M21 21l-4.3-4.3"></path></svg>
    <input type="text" id="filter-search" placeholder="Un mot, ou « je suis IDE »">
    <button type="button" onclick="applyFilters()">Rechercher</button>
  </div>
  <div class="chips" id="category-chips">
    <span class="chip active" data-cat="all">Tous</span>
"""
    categories = sorted(set(a["categorie"] for a in cat["accords"]))
    for c in categories:
        _, fg = CATEGORY_COLORS.get(c, ("#F4F6F9", "#5B6578"))
        html += f'    <span class="chip" data-cat="{esc(c)}" style="--chip-color:{fg}">{esc(c)}</span>\n'
    html += """  </div>
  <div id="ccn-section" style="display:none; margin-top: 0; margin-bottom: 32px;">
    <div class="sec-head"><span class="bar"></span><h2>Dans la CCN</h2></div>
    <div id="ccn-count" class="ccn-count"></div>
    <div id="ccn-results" class="ccn-results"></div>
  </div>

  <div id="accords-empty" class="ccn-empty" style="display:none;"></div>
  <div class="doc-list" id="doc-list">
"""
    def doc_action(a):
        pdfs = pdf_list(a)
        if not pdfs:
            return '<span class="muted">PDF non disponible</span>'
        elif len(pdfs) == 1:
            p = pdfs[0]
            return (
                f'<a class="doc-btn" href="{esc(local_pdf_url(p))}" target="_blank" rel="noopener">Voir →</a>'
                f'<a class="doc-btn primary" href="{esc(local_pdf_url(p))}" download="{esc(os.path.basename(p))}" rel="noopener">Télécharger →</a>'
            )
        else:
            return "".join(
                f'<a class="doc-btn" href="{esc(local_pdf_url(p))}" target="_blank" rel="noopener">Voir {i + 1}/{len(pdfs)} →</a>'
                f'<a class="doc-btn primary" href="{esc(local_pdf_url(p))}" download="{esc(os.path.basename(p))}" rel="noopener">Télécharger {i + 1}/{len(pdfs)} →</a>'
                for i, p in enumerate(pdfs)
            )

    # Un accord qui modifie un accord de base (champ "avenant_de") n'est pas
    # trié dans la liste principale : il est rattaché, en sous-ligne indentée
    # et taguée "Avenant", juste sous la ligne de son accord de base — plutôt
    # que mélangé dans l'ordre alphabétique général ou fusionné en plusieurs
    # boutons sur la ligne de l'accord de base (ancien comportement, abandonné
    # le 19/10/2026 à la demande de David : une ligne par accord).
    avenants_by_base = {}
    for a in cat["accords"]:
        if a.get("avenant_de"):
            avenants_by_base.setdefault(a["avenant_de"], []).append(a)
    for lst in avenants_by_base.values():
        lst.sort(key=lambda a: (a.get("annee") or "", a["titre"]))

    category_order = ["CCN", "Accord local", "NAO", "DUE", "Élections", "Prévoyance, mutuelle, retraite", "Règlement intérieur"]
    base_accords = [a for a in cat["accords"] if not a.get("avenant_de")]
    sorted_accords = sorted(
        base_accords,
        key=lambda a: (category_order.index(a["categorie"]) if a["categorie"] in category_order else len(category_order), a["titre"])
    )
    current_cat = None
    for a in sorted_accords:
        bg, fg = CATEGORY_COLORS.get(a["categorie"], ("#F4F6F9", "#5B6578"))
        if a["categorie"] != current_cat:
            current_cat = a["categorie"]
            html += f'    <div class="doc-group-label" data-cat="{esc(current_cat)}" style="color:{fg};background:{bg};">{esc(current_cat)}</div>\n'
        html += f"""    <div class="doc-row" data-id="{esc(a['id'])}" data-cat="{esc(a['categorie'])}" data-title="{esc(a['titre'].lower())}">
      <span class="tag" style="background:{bg};color:{fg}">{esc(a['categorie'])}</span>
      <span class="doc-title">{esc(a['titre'])}</span>
      <span class="doc-action">{doc_action(a)}</span>
    </div>
"""
        for av in avenants_by_base.get(a["id"], []):
            html += f"""    <div class="doc-row doc-row-avenant" data-id="{esc(av['id'])}" data-cat="{esc(av['categorie'])}" data-title="{esc(av['titre'].lower())}">
      <span class="tag tag-avenant">Avenant</span>
      <span class="doc-title">{esc(av['titre'])}</span>
      <span class="doc-action">{doc_action(av)}</span>
    </div>
"""
    html += "  </div>\n"
    html += """
  <div id="acc-section" style="display:none; margin-top: 32px;">
    <div id="acc-count" class="ccn-count"></div>
    <div id="acc-results" class="ccn-results"></div>
  </div>
</section>

<script id="ccn-data" type="application/json">""" + json.dumps(ccn_search_data, ensure_ascii=False) + """</script>
<script id="acc-docs" type="application/json">""" + json.dumps(acc_docs, ensure_ascii=False).replace("</", "<\\/") + """</script>
<script id="acc-data" type="application/json">""" + json.dumps(acc_passages, ensure_ascii=False).replace("</", "<\\/") + """</script>
<script>
const ccnData = JSON.parse(document.getElementById('ccn-data').textContent);
const accDocs = JSON.parse(document.getElementById('acc-docs').textContent);
const accData = JSON.parse(document.getElementById('acc-data').textContent);
const accSection = document.getElementById('acc-section');
const accResults = document.getElementById('acc-results');
const accCount = document.getElementById('acc-count');
const catColors = """ + json.dumps(CATEGORY_COLORS, ensure_ascii=False) + """;
const chips = document.querySelectorAll('.chip');
const rows = document.querySelectorAll('.doc-row');
const groupLabels = document.querySelectorAll('.doc-group-label');
const docList = document.getElementById('doc-list');
const search = document.getElementById('filter-search');
const accordsEmpty = document.getElementById('accords-empty');
const ccnSection = document.getElementById('ccn-section');
const ccnResults = document.getElementById('ccn-results');
const ccnCount = document.getElementById('ccn-count');
const pageEyebrow = document.getElementById('page-eyebrow');
const pageTitle = document.getElementById('page-title');
const pageDesc = document.getElementById('page-desc');
const params = new URLSearchParams(location.search);
const metiersData = """ + metiers_light_json() + """;
""" + METIER_REDIRECT_JS + """
if (params.get('q') && metierRedirect(params.get('q'))) { /* redirigé vers situation.html */ }
if (params.get('q')) search.value = params.get('q');

function norm(s) {
  return s.toLowerCase().replace(/[’‘`]/g, "'").normalize('NFD').replace(/[\\u0300-\\u036f]/g, '');
}
function escapeHtml(s) {
  return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}
// Recherche « à la Google » : les petits mots (de, la, du, et, à…) sont ignorés, le pluriel
// est toléré (formation / formations), les apostrophes typographiques sont normalisées.
/*@@SEARCH_JS@@*/
// Passages contenant au moins un des mots, classés par nombre de mots trouvés.
function rankAny(pool, get, words, has) {
  const h = has || hasTerm;
  return pool.map(p => [p, words.filter(w => h(get(p), w)).length]).filter(x => x[1] > 0).sort((a, b) => b[1] - a[1]).map(x => x[0]);
}
function titleMatch(title, nq) {
  const nt = norm(title);
  if (nt.includes(nq)) return true;
  const w = queryWords(nq);
  return w.length > 0 && w.every(x => hasTerm(nt, x));
}
function highlightAll(text, terms) {
  const nt = norm(text);
  let marks = [];
  terms.forEach(t => {
    let idx = 0;
    while (true) {
      const found = nt.indexOf(t, idx);
      if (found === -1) break;
      if (atWordStart(nt, found)) marks.push([found, found + t.length]);
      idx = found + t.length;
    }
  });
  if (marks.length === 0) return escapeHtml(text);
  marks.sort((a, b) => a[0] - b[0]);
  const merged = [];
  for (const m of marks) {
    if (merged.length && m[0] <= merged[merged.length - 1][1]) {
      merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], m[1]);
    } else {
      merged.push(m.slice());
    }
  }
  let out = '';
  let pos = 0;
  merged.forEach(([s, e]) => {
    out += escapeHtml(text.slice(pos, s)) + '<mark>' + escapeHtml(text.slice(s, e)) + '</mark>';
    pos = e;
  });
  out += escapeHtml(text.slice(pos));
  return out;
}

function runCcnSearch(raw) {
  if (raw.trim().length < 3) {
    ccnSection.style.display = 'none';
    ccnResults.innerHTML = '';
    ccnCount.innerHTML = '';
    return;
  }
  ccnSection.style.display = 'block';
  const q = norm(raw.trim());
  const words = queryWords(q);
  const R = rankSearch(ccnData, ccnN, words, q);
  const matches = R.matches, mode = R.mode;
  if (matches.length === 0) {
    ccnCount.innerHTML = '<div class="ccn-empty">Aucun résultat dans la CCN pour « ' + escapeHtml(raw.trim()) + ' ».</div>';
    ccnResults.innerHTML = '';
    return;
  }
  const shown = matches.slice(0, 40);
  let countMsg = shown.length + (shown.length > 1 ? ' passages trouvés' : ' passage trouvé');
  if (mode === 'any') countMsg += ' — aucun passage ne contient tous les mots : résultats classés par pertinence, les mots rares en premier';
  if (matches.length > 40) countMsg += ' (limité aux 40 premiers sur ' + matches.length + ')';
  ccnCount.innerHTML = '<span class="note">' + countMsg + '</span>';
  const terms = altTerms(words);
  const ccnCard = p => `
    <div class="ccn-result">
      ${p.label ? '<span class="ccn-label">' + escapeHtml(p.label) + '</span>' : ''}
      ${p.before ? '<p class="ccn-context">…' + escapeHtml(p.before) + '</p>' : ''}
      <p>${highlightAll(p.text, terms)}</p>
      ${p.after ? '<p class="ccn-context">' + escapeHtml(p.after) + '…</p>' : ''}
      <a class="ccn-jump" href="ccn-texte.html#p${p.idx}">Voir dans la CCN →</a>
    </div>`;
  const CCN_OPEN = 3;
  ccnResults.innerHTML = shown.slice(0, CCN_OPEN).map(ccnCard).join('') +
    (shown.length > CCN_OPEN
      ? '<details><summary class="ccn-jump" style="cursor:pointer">Voir les ' + (shown.length - CCN_OPEN) + ' autres passages de la CCN</summary><div class="ccn-results" style="margin-top:10px">' + shown.slice(CCN_OPEN).map(ccnCard).join('') + '</div></details>'
      : '');
}


// Recherche plein texte dans les accords hors CCN. Renvoie l'ensemble des id
// d'accords contenant le terme (pour afficher aussi leur ligne dans la liste).
accData.forEach(p => { p.n = norm(p.t); });
setVocabSource(() => accData.map(p => p.n).concat(ccnData.map(p => norm(p.text))));
initKeywords();
function runAccSearch(raw, cat) {
  const hits = new Set();
  if (raw.trim().length < 3) {
    accSection.style.display = 'none'; accResults.innerHTML = ''; accCount.innerHTML = '';
    return hits;
  }
  accSection.style.display = 'block';
  const q = norm(raw.trim());
  const words = queryWords(q);
  const pool = accData.filter(p => cat === 'all' || accDocs[p.a].categorie === cat);
  const R = rankSearch(pool, p => p.n, words, q);
  const matches = R.matches, mode = R.mode;
  if (matches.length === 0) {
    accCount.innerHTML = '<div class="ccn-empty">Le mot « ' + escapeHtml(raw.trim()) + ' » n\\'apparaît dans le texte d\\'aucun accord' + (cat === 'all' ? '' : ' « ' + escapeHtml(cat) + ' »') + '.</div>';
    accResults.innerHTML = '';
    return hits;
  }
  const groups = {};
  matches.forEach(p => { (groups[p.a] = groups[p.a] || []).push(p); hits.add(p.a); });
  const ids = rankGroups(groups, R, id => accDocs[id].titre);
  let msg = matches.length + (matches.length > 1 ? ' passages' : ' passage') + ' dans ' + ids.length + (ids.length > 1 ? ' documents' : ' document');
  if (mode === 'any') msg += ' — aucun passage ne contient tous les mots : résultats classés par pertinence, les mots rares en premier';
  accCount.innerHTML = '<span class="note">' + msg + '</span>';
  const terms = altTerms(words);
  const qs = encodeURIComponent(raw.trim());
  const card = (d, p) => `
      <div class="ccn-result">
        ${p.l && !(p.t.length <= 95 && p.t.startsWith(p.l.slice(0, 80))) ? '<span class="ccn-label">' + escapeHtml(p.l) + '</span>' : ''}
        <p>${highlightAll(p.t.length > 600 ? p.t.slice(0, 600) + '…' : p.t, terms)}</p>
        <a class="ccn-jump" href="textes/${p.a}.html?q=${qs}#p${p.i}">Voir dans le texte →</a>
      </div>`;
  const NORM_LEVELS = { 'CCN': 0, 'Accord local': 1, 'Élections': 1, 'Règlement intérieur': 2, 'DUE': 3, 'Prévoyance, mutuelle, retraite': 4, 'NAO': 5 };
  const NORM_LABELS = ["Dans la CCN (grilles)", "Dans les accords locaux", "Dans le règlement intérieur", "Dans les DUE (décisions unilatérales de l'employeur)", "Dans la prévoyance, mutuelle, retraite", "Dans les PV de désaccord NAO"];
  const lvl = id => (NORM_LEVELS[accDocs[id].categorie] !== undefined ? NORM_LEVELS[accDocs[id].categorie] : 6);
  ids.sort((x, y) => lvl(x) - lvl(y));
  let lastLvl = -1;
  accResults.innerHTML = ids.map(id => {
    const d = accDocs[id], list = groups[id];
    const head = lvl(id) !== lastLvl ? '<div class="sec-head"><span class="bar"></span><h2>' + (NORM_LABELS[lvl(id)] || 'Autres') + '</h2></div>' : '';
    lastLvl = lvl(id);
    const first = list.slice(0, 3).map(p => card(d, p)).join('');
    const rest = list.length > 3
      ? '<details><summary class="ccn-jump" style="cursor:pointer">Voir les ' + (list.length - 3) + ' autres passages</summary><div class="ccn-results" style="margin-top:10px">' + list.slice(3).map(p => card(d, p)).join('') + '</div></details>'
      : '';
    return head + `
    <div class="acc-group" style="display:flex;flex-direction:column;gap:10px;">
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
        <span class="tag" style="background:${(catColors[d.categorie]||['#F4F6F9','#5B6578'])[0]};color:${(catColors[d.categorie]||['#F4F6F9','#5B6578'])[1]}">${escapeHtml(d.categorie)}</span>
        <strong style="color:var(--marine)">${escapeHtml(d.titre)}</strong>
        <span class="note">${list.length} ${list.length > 1 ? 'passages' : 'passage'}</span>
        ${d.ocr ? '<span class="note">⚠️ texte OCR, à vérifier sur le PDF</span>' : ''}
        ${d.pdf ? '<a class="ccn-jump" style="margin-top:0" href="' + d.pdf + '" target="_blank" rel="noopener">PDF signé →</a>' : ''}
      </div>
      ${first}${rest}
    </div>`;
  }).join('');
  return hits;
}

function applyFilters() {
  const activeChip = document.querySelector('.chip.active').dataset.cat;
  const raw = search.value.trim();
  const q = raw.toLowerCase();

  if (activeChip === 'CCN') {
    const catRows = Array.from(rows).filter(r => r.dataset.cat === 'CCN');
    rows.forEach(r => { r.style.display = 'none'; });
    if (q) {
      docList.style.display = 'none';
    } else {
      docList.style.display = '';
      catRows.forEach(r => { r.style.display = 'flex'; });
    }
    accordsEmpty.style.display = 'none';
    runAccSearch('', 'CCN');
    runCcnSearch(raw);
  } else if (activeChip === 'all') {
    docList.style.display = '';
    const hits = runAccSearch(raw, 'all');
    const nq = norm(raw);
    const rowsToShow = q ? Array.from(rows).filter(r => titleMatch(r.dataset.title, nq)) : Array.from(rows);
    rows.forEach(r => { r.style.display = 'none'; });
    rowsToShow.forEach(r => { r.style.display = 'flex'; });
    runCcnSearch(raw);
    if (q && (hits.size > 0 || ccnResults.children.length > 0)) docList.style.display = 'none';
    if (q && rowsToShow.length === 0 && hits.size === 0) {
      accordsEmpty.style.display = 'block';
      accordsEmpty.textContent = 'Aucun accord ne correspond à « ' + raw + ' », ni dans son titre ni dans son texte.';
    } else {
      accordsEmpty.style.display = 'none';
      accordsEmpty.textContent = '';
    }
  } else {
    docList.style.display = '';
    const catRows = Array.from(rows).filter(r => r.dataset.cat === activeChip);
    const hits = runAccSearch(raw, activeChip);
    const nq = norm(raw);
    const rowsToShow = q ? catRows.filter(r => titleMatch(r.dataset.title, nq)) : catRows;
    rows.forEach(r => { r.style.display = 'none'; });
    rowsToShow.forEach(r => { r.style.display = 'flex'; });
    ccnSection.style.display = 'none';
    ccnResults.innerHTML = '';
    ccnCount.innerHTML = '';
    if (q && hits.size > 0) docList.style.display = 'none';
    if (q && rowsToShow.length === 0 && hits.size === 0) {
      accordsEmpty.style.display = 'block';
      accordsEmpty.textContent = 'Aucun accord « ' + activeChip + ' » ne correspond à « ' + raw + ' », ni dans son titre ni dans son texte.';
    } else {
      accordsEmpty.style.display = 'none';
      accordsEmpty.textContent = '';
    }
  }

  groupLabels.forEach(label => {
    const hasVisible = Array.from(rows).some(r => r.dataset.cat === label.dataset.cat && r.style.display !== 'none');
    label.style.display = hasVisible ? 'block' : 'none';
  });

  if (raw) {
    pageEyebrow.textContent = 'ACCUEIL / ACCORDS / RÉSULTATS';
    pageTitle.textContent = 'Résultats de recherche';
    pageDesc.textContent = 'Pour « ' + raw + ' » — dans les titres et le texte des accords, et dans le texte de la CCN.';
  } else {
    pageEyebrow.textContent = 'ACCUEIL / ACCORDS';
    pageTitle.textContent = 'Accords';
    pageDesc.textContent = "Documents officiels au format PDF : CCN, accords locaux, NAO, DUE, prévoyance et mutuelle";
  }
}
chips.forEach(c => c.addEventListener('click', () => {
  chips.forEach(x => x.classList.remove('active'));
  c.classList.add('active');
  applyFilters();
}));
search.addEventListener('input', applyFilters);
search.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); applyFilters(); } });
applyFilters();
</script>
"""
    html += page_foot()
    with open(os.path.join(out_dir, "accords.html"), "w", encoding="utf-8") as f:
        f.write(html.replace(SEARCH_MARK, SEARCH_JS))


# Titre affiché pour un résumé qui couvre plusieurs accords : sans cela, c'est le titre
# du premier accord rencontré qui s'affiche (ex. « personnel non posté » seul, alors que
# le résumé traite aussi les postés). Clé = id du premier accord concerné.
RESUME_TITLE_OVERRIDES = {
    "compteur-intermediaire": "Compteur intermédiaire — postés et non postés",
    "prevoyance-axa-non-cadre": "Prévoyance AXA (décès, incapacité, invalidité) — cadres et non cadres",
    "travail-nuit-2026": "Maintien des compétences du personnel de nuit — Stages de jour",
    "interessement-2026": "Intéressement 2026",
    "forfait-mobilite-durable-2025": "Forfait Mobilité Durable (2025)",
}


def dedup_by_resume(accords):
    """Plusieurs accords (ex. Acquisition CP maladie cadres/non-cadres) pointent
    vers le même résumé source (ex. ATT cadres/non-cadres) : on ne liste/génère
    qu'une seule fois par fichier résumé source, sous le premier titre rencontré
    (sauf titre imposé dans RESUME_TITLE_OVERRIDES)."""
    seen = set()
    result = []
    for a in accords:
        path = a.get("chemin_resume_md")
        if not path or path in seen:
            continue
        seen.add(path)
        if a["id"] in RESUME_TITLE_OVERRIDES:
            a = dict(a, titre=RESUME_TITLE_OVERRIDES[a["id"]])
        result.append(a)
    return result


# Intitulé exact de chaque document source, relevé le 21/10/2026 sur la première page
# du PDF signé (lu visuellement). Seules la casse et les accents sont rétablis (les
# PDF signés sont en capitales sans accents) ; les mots sont ceux du document, y compris
# une faute de frappe d'origine (« Bonicication »). Sert à afficher, sous le titre de
# chaque résumé, d'où il vient. Clé = id du catalogue.
TITRES_EXACTS = {
    "teletravail-2021": "Accord d'entreprise relatif à l'organisation du télétravail",
    "att-cadres-2021": "Accord d'entreprise relatif à la durée et à l'aménagement du temps de travail des personnels cadres",
    "acquisition-cp-maladie-cadres-2025": "Avenant à l'accord ATT des cadres relatif aux incidences des absences sur les congés payés",
    "att-non-cadres-2020": "Accord d'entreprise relatif à la durée et à l'aménagement du temps de travail des personnels non cadres",
    "avenant-att-non-cadres-2022": "Avenant modificatif n°1 à l'accord d'entreprise relatif à la durée et à l'aménagement du temps de travail des personnels non cadres",
    "acquisition-cp-maladie-non-cadres-2025": "Avenant à l'accord ATT relatif aux incidences des absences sur les congés payés",
    "compteur-intermediaire": "Avenant à l'accord ATT relatif à la mise en place d'un compteur intermédiaire destiné aux salariés non-postés de l'ICO",
    "compteur-intermediaire-postes": "Avenant à l'accord ATT relatif à la mise en place d'un compteur intermédiaire destiné aux salariés postés de l'ICO",
    "cet-2021": "Accord d'entreprise relatif à la mise en place d'un compte épargne temps",
    "avenant-cet-2022": "Avenant modificatif n°1 à l'accord d'entreprise relatif à la mise en place d'un compte épargne temps",
    "cdd-objet-defini-2021": "Accord d'entreprise relatif au contrat à durée déterminée à objet défini au sein de l'ICO",
    "percol-2021": "Plan d'épargne retraite collectif",
    "conge-humanitaire-2026": "Accord sur le congé humanitaire",
    "egalite-fh-2026": "Accord d'entreprise relatif à l'égalité entre les femmes et les hommes",
    "travail-nuit-2026": "Accord d'entreprise relatif au travail de nuit",
    "vap-2025": "Accord d'entreprise relatif à la validation des acquis professionnels",
    "avenant-vap-2025": "Avenant à l'accord d'entreprise relatif à la validation des acquis professionnels",
    "bic-2025": "Accord d'entreprise relatif à la répartition de la bonification individuelle de carrière",
    "interessement-2026": "Accord d'entreprise relatif à l'intéressement",
    "forfait-mobilite-durable-2025": "Accord d'entreprise relatif au forfait de mobilité durable",
    "prime-chaussures-2023": "Accord d'entreprise relatif à la mise en place d'une prime « chaussures »",
    "prime-usc-2023": "Accord d'entreprise relatif à la prime USC",
    "avenant-prime-usc-2023": "Avenant à l'accord d'entreprise relatif à la prime USC",
    "pva-2022": "Accord d'entreprise relatif au versement de la part variable additionnelle (PVA) pour les praticiens",
    "prime-retour-inopine": "Décision unilatérale employeur : prime de retour inopiné",
    "parcours-am-2025": "Accord d'entreprise relatif au parcours des assistantes médicales",
    "parcours-ide-mer-2025": "Accord d'entreprise relatif au parcours des infirmiers diplômés d'État et des manipulateurs en électroradiologie médicale",
    "parcours-physiciens-2022": "Accord d'entreprise relatif au parcours des physiciens médicaux",
    "reprise-anciennete-mer-as-ide-2022": "Accord d'entreprise relatif à la reprise d'expérience professionnelle des manipulateurs en électroradiologie, des infirmiers de et des aides-soignants",
    "due-parcours-macroscopie": "Décision unilatérale de l'employeur : parcours des techniciens de laboratoire d'anatomie et cytologie pathologique affectés à la macroscopie",
    "due-complementaire-frais-sante": "Décision unilatérale de l'employeur relative au régime de remboursement des frais de santé",
    "due-prime-pool-remplacement-am": "Décision unilatérale de l'employeur : prime de pool de remplacement, secrétariats médicaux",
    "due-prime-pool-remplacement-soignants": "Décision unilatérale de l'employeur : prime de pool de remplacement, aides-soignants / infirmiers(ères) diplômés(ées) d'État",
    "pv-desaccord-nao-2023": "NAO au titre de 2023 : procès verbal de désaccord",
    "pv-desaccord-nao-2024": "Procès verbal de désaccord : négociations annuelles obligatoires au titre de 2024",
    "pv-desaccord-nao-2025": "Procès verbal de désaccord : négociations annuelles obligatoires au titre de 2025",
    "pv-desaccord-nao-2026": "Procès verbal de désaccord : négociations annuelles obligatoires au titre de 2026",
    "intergenerationnel": "Accord d'entreprise intergénérationnel",
    "avenant-intergenerationnel-2021": "Avenant modificatif n°1 à l'accord d'entreprise intergénérationnel",
    "avenant-intergenerationnel-2023": "Avenant à l'accord d'entreprise intergénérationnel",
    "prevoyance-axa-non-cadre": "Notice d'information Prévoyance n° 2257604120000Q en date du 23 novembre 2015 (non cadres)",
    "prevoyance-axa-cadre": "Notice d'information Prévoyance n° 2257604110000Q en date du 23 novembre 2015 (cadres)",
    "clause-beneficiaire-prevoyance-axa": "Désignation des bénéficiaires en cas de décès : formulaire Prévoyance (AXA, référence 480299 04 2017)",
    "ico-information-assistance-axa": "Prestations d'assistance AXA : comment contacter les services d'assistance, description des services",
}


def titres_du_resume(cat, resume_path):
    """Intitulés exacts des documents sources d'un résumé (liste, dans l'ordre du catalogue)."""
    return [TITRES_EXACTS[a["id"]] for a in cat["accords"]
            if a.get("chemin_resume_md") == resume_path and a["id"] in TITRES_EXACTS]


def source_html(cat, resume_path):
    t = titres_du_resume(cat, resume_path)
    if not t:
        return ""
    label = "Document source" if len(t) == 1 else "Documents sources"
    items = "".join(f"<li>{esc(x)}</li>" for x in t)
    return f'<div class="doc-source"><span class="doc-source-label">{label}</span><ul>{items}</ul></div>'


THEME_COLORS = {
    "Temps de travail / organisation": ("#C7D5F0", "#156082"),
    "Rémunération / épargne": ("#F5EEE1", "#7A6540"),
    "Carrière": ("#E3F1EF", "#0F6B62"),
    "Carrière / égalité": ("#E3F1EF", "#0F6B62"),
    "Congés": ("#F5E1E3", "#7A1F2B"),
    "Contrats de travail": ("#EEF1F6", "#5B6578"),
    "Instances / dialogue social": ("#F3E3EC", "#8A2A5E"),
    "Protection sociale": ("#E9F1E7", "#4A6B3E"),
    "Vie syndicale": ("#F5EEE1", "#7A6540"),
    "Convention collective": ("#C7D5F0", "#156082"),
    "NAO": ("#F6E9DD", "#9C5B1F"),  # distinct des autres thèmes (roux/ambre), pas la même teinte que "Carrière"
}


def build_resumes(cat, out_dir, res_docs=None, res_passages=None):
    """Page de liste des résumés — chaque carte renvoie vers sa page locale
    site/resumes/<id>.html plutôt que vers GitHub."""
    entries = dedup_by_resume(cat["accords"])
    entries_sorted = sorted(entries, key=lambda a: (a["theme"], a["titre"]))
    themes = sorted(set(a["theme"] for a in entries_sorted))
    res_docs = res_docs or {}
    res_passages = res_passages or []

    html = page_head("Résumés", "resumes.html")
    html += """
<section class="page-header">
  <img src="assets/logo.png" alt="Logo FO ICO" class="page-logo">
  <div>
    <div class="eyebrow-small">ACCUEIL / RÉSUMÉS</div>
    <h1>Résumés</h1>
    <p>L'essentiel de chaque accord, rédigé en langage clair par vos élus FO.</p>
  </div>
</section>
""" + avis_html(AVIS_RESUMES) + """
<section class="list-page">
  <div class="search-bar small">
    <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="#5B6578" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"></circle><path d="M21 21l-4.3-4.3"></path></svg>
    <input type="text" id="filter-search" placeholder="Rechercher un résumé ou un mot dans son texte...">
    <button type="button" onclick="applyFilters()">Rechercher</button>
  </div>
  <div class="chips" id="theme-chips">
    <span class="chip active" data-theme="all">Tous</span>
"""
    for t in themes:
        _, t_fg = THEME_COLORS.get(t, ("#F4F6F9", "#5B6578"))
        html += f'    <span class="chip" data-theme="{esc(t)}" style="--chip-color:{t_fg}">{esc(t)}</span>\n'
    html += """  </div>
  <div id="res-empty" class="ccn-empty" style="display:none;"></div>
  <div class="cards-grid" id="doc-list">
"""
    current_theme = None
    for a in entries_sorted:
        bg, fg = THEME_COLORS.get(a["theme"], ("#F4F6F9", "#5B6578"))
        if a["theme"] != current_theme:
            current_theme = a["theme"]
            html += f'    <div class="doc-group-label full-row" data-theme="{esc(current_theme)}" style="color:{fg};background:{bg};">{esc(current_theme)}</div>\n'
        html += f"""    <div class="doc-card" data-id="{esc(a['id'])}" data-title="{esc(a['titre'].lower())}" data-theme="{esc(a['theme'])}">
      <span class="tag" style="background:{bg};color:{fg}">{esc(a['theme'])}</span>
      <h3>{esc(a['titre'])}</h3>
      {source_html(cat, a['chemin_resume_md'])}
      <a href="resumes/{esc(a['id'])}.html" class="link" target="_blank" rel="noopener">Lire le résumé →</a>
    </div>
"""
    html += "  </div>\n</section>\n"
    html += """
<div id="res-section" style="display:none; margin-top: 32px; max-width: 1100px;">
  <div style="display:flex; align-items:center; gap:14px; margin-bottom:14px;">
    <span class="bar"></span>
    <h2 style="margin:0; font-size:18px; font-weight:700; color:var(--marine);">Dans le texte des résumés</h2>
  </div>
  <div id="res-count" class="ccn-count"></div>
  <div id="res-results" class="ccn-results"></div>
</div>
</section>
<script id="res-docs" type="application/json">""" + json.dumps(res_docs, ensure_ascii=False).replace("</", "<\\/") + """</script>
<script id="res-data" type="application/json">""" + json.dumps(res_passages, ensure_ascii=False).replace("</", "<\\/") + """</script>
<script>
const resDocs = JSON.parse(document.getElementById('res-docs').textContent);
const resData = JSON.parse(document.getElementById('res-data').textContent);
const themeColors = """ + json.dumps(THEME_COLORS, ensure_ascii=False) + """;
const resSection = document.getElementById('res-section');
const resResults = document.getElementById('res-results');
const resCount = document.getElementById('res-count');
const resEmpty = document.getElementById('res-empty');
const search = document.getElementById('filter-search');
const cards = document.querySelectorAll('.doc-card');
const themeLabels = document.querySelectorAll('.doc-group-label');
const themeChips = document.querySelectorAll('#theme-chips .chip');
let activeTheme = 'all';

function norm(s) { return s.toLowerCase().replace(/[’‘`]/g, "'").normalize('NFD').replace(/[\u0300-\u036f]/g, ''); }
function escapeHtml(s) { return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
function highlightAll(text, terms) {
  const nt = norm(text);
  let marks = [];
  terms.forEach(t => { let i = 0; while ((i = nt.indexOf(t, i)) !== -1) { if (atWordStart(nt, i)) marks.push([i, i + t.length]); i += t.length; } });
  if (!marks.length) return escapeHtml(text);
  marks.sort((a, b) => a[0] - b[0]);
  const merged = [];
  marks.forEach(m => { if (merged.length && m[0] <= merged[merged.length - 1][1]) merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], m[1]); else merged.push(m.slice()); });
  let out = '', pos = 0;
  merged.forEach(([a, b]) => { out += escapeHtml(text.slice(pos, a)) + '<mark>' + escapeHtml(text.slice(a, b)) + '</mark>'; pos = b; });
  return out + escapeHtml(text.slice(pos));
}
// Recherche « à la Google » : les petits mots (de, la, du, et, à…) sont ignorés, le pluriel
// est toléré (formation / formations), les apostrophes typographiques sont normalisées.
/*@@SEARCH_JS@@*/
// Passages contenant au moins un des mots, classés par nombre de mots trouvés.
function rankAny(pool, get, words, has) {
  const h = has || hasTerm;
  return pool.map(p => [p, words.filter(w => h(get(p), w)).length]).filter(x => x[1] > 0).sort((a, b) => b[1] - a[1]).map(x => x[0]);
}
function titleMatch(title, nq) {
  const nt = norm(title);
  if (nt.includes(nq)) return true;
  const w = queryWords(nq);
  return w.length > 0 && w.every(x => hasTerm(nt, x));
}
resData.forEach(p => { p.n = norm(p.t); });
setVocabSource(() => resData.map(p => p.n));
initKeywords();

function runResSearch(raw, theme) {
  const hits = new Set();
  if (raw.trim().length < 3) { resSection.style.display = 'none'; resResults.innerHTML = ''; resCount.innerHTML = ''; return hits; }
  resSection.style.display = 'block';
  const q = norm(raw.trim());
  const words = queryWords(q);
  const pool = resData.filter(p => theme === 'all' || resDocs[p.a].categorie === theme);
  const R = rankSearch(pool, p => p.n, words, q);
  const matches = R.matches, mode = R.mode;
  if (matches.length === 0) {
    resCount.innerHTML = '<div class="ccn-empty">Le mot « ' + escapeHtml(raw.trim()) + ' » n\\'apparaît dans le texte d\\'aucun résumé' + (theme === 'all' ? '' : ' « ' + escapeHtml(theme) + ' »') + '.</div>';
    resResults.innerHTML = '';
    return hits;
  }
  const groups = {};
  matches.forEach(p => { (groups[p.a] = groups[p.a] || []).push(p); hits.add(p.a); });
  const ids = rankGroups(groups, R, id => resDocs[id].titre);
  let msg = matches.length + (matches.length > 1 ? ' passages' : ' passage') + ' dans ' + ids.length + (ids.length > 1 ? ' résumés' : ' résumé');
  if (mode === 'any') msg += ' — aucun passage ne contient tous les mots : résultats classés par pertinence, les mots rares en premier';
  resCount.innerHTML = '<span class="note">' + msg + '</span>';
  const terms = altTerms(words);
  const qs = encodeURIComponent(raw.trim());
  const card = (p) => `
      <div class="ccn-result">
        ${p.l && !(p.t.length <= 95 && p.t.startsWith(p.l.slice(0, 80))) ? '<span class="ccn-label">' + escapeHtml(p.l) + '</span>' : ''}
        <p>${highlightAll(p.t.length > 600 ? p.t.slice(0, 600) + '…' : p.t, terms)}</p>
      </div>`;
  resResults.innerHTML = ids.map(id => {
    const d = resDocs[id], list = groups[id];
    const tc = themeColors[d.categorie] || ['#F4F6F9', '#5B6578'];
    const first = list.slice(0, 2).map(card).join('');
    const rest = list.length > 2 ? '<details><summary class="ccn-jump" style="cursor:pointer">Voir les ' + (list.length - 2) + ' autres passages</summary><div class="ccn-results" style="margin-top:10px">' + list.slice(2).map(card).join('') + '</div></details>' : '';
    return `
    <div style="display:flex;flex-direction:column;gap:10px;">
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
        <span class="tag" style="background:${tc[0]};color:${tc[1]}">${escapeHtml(d.categorie)}</span>
        <strong style="color:var(--marine)">${escapeHtml(d.titre)}</strong>
        <span class="note">${list.length} ${list.length > 1 ? 'passages' : 'passage'}</span>
        <a class="ccn-jump" style="margin-top:0" href="resumes/${id}.html?q=${qs}" target="_blank" rel="noopener">Lire le résumé →</a>
      </div>
      ${first}${rest}
    </div>`;
  }).join('');
  return hits;
}

function applyFilters() {
  const raw = search.value.trim();
  const q = raw.trim().toLowerCase();
  const nq = norm(raw);
  const hits = runResSearch(raw, activeTheme);
  cards.forEach(c => {
    const themeOk = activeTheme === 'all' || c.dataset.theme === activeTheme;
    const qOk = !q || titleMatch(c.dataset.title, nq);
    c.style.display = (themeOk && qOk) ? 'flex' : 'none';
  });
  themeLabels.forEach(label => {
    const hasVisible = Array.from(cards).some(c => c.dataset.theme === label.dataset.theme && c.style.display !== 'none');
    label.style.display = hasVisible ? 'block' : 'none';
  });
  const anyVisible = Array.from(cards).some(c => c.style.display !== 'none');
  const noText = hits.size === 0;
  resEmpty.style.display = (q && !anyVisible && noText) ? 'block' : 'none';
  resEmpty.textContent = (q && !anyVisible && noText) ? 'Aucun résumé ne correspond à « ' + raw + ' », ni dans son titre ni dans son texte.' : '';
}
search.addEventListener('input', applyFilters);
search.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); applyFilters(); } });
themeChips.forEach(c => c.addEventListener('click', () => {
  themeChips.forEach(x => x.classList.remove('active'));
  c.classList.add('active');
  activeTheme = c.dataset.theme;
  applyFilters();
}));
</script>
"""
    html += page_foot()
    with open(os.path.join(out_dir, "resumes.html"), "w", encoding="utf-8") as f:
        f.write(html.replace(SEARCH_MARK, SEARCH_JS))


def avis_html(texte):
    """Bandeau « Attention, important » : un résumé ou un dépliant n'a pas de valeur
    contractuelle, seul l'accord original fait foi."""
    return ('<div class="avis-important" role="note"><svg viewBox="0 0 24 24" width="26" height="26" fill="none" '
            'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
            '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/>'
            '<path d="M12 9v4"/><path d="M12 17h.01"/></svg>'
            '<p><strong>Attention, important.</strong> ' + texte + '</p></div>')


AVIS_RESUME = "Ce résumé n'a pas de valeur contractuelle : seul l'accord original fait foi."
AVIS_RESUMES = "Les résumés n'ont pas de valeur contractuelle : seul l'accord original fait foi."
AVIS_DEPLIANTS = "Les dépliants n'ont pas de valeur contractuelle : seul l'accord original fait foi."


def build_resume_pages(cat, out_dir):
    """Une page HTML par résumé : texte intégral + téléchargements en bas
    (résumé Markdown source + dépliant(s) correspondant(s))."""
    resumes_dir = os.path.join(out_dir, "resumes")
    os.makedirs(resumes_dir, exist_ok=True)

    entries = dedup_by_resume(cat["accords"])
    skipped = []
    for a in entries:
        fragment = render_resume_fragment(a["chemin_resume_md"])
        if fragment is None:
            skipped.append(a["id"])
            continue
        # fragment garde ses URL GitHub absolues pour le .docx exporté plus bas
        # (fichier autonome, doit rester cliquable hors du site) ; fragment_html
        # est la version affichée sur la page, avec les liens dépliant localisés.
        fragment_html = localize_accord_pdf_links(localize_depliant_links(fragment), cat)

        html = page_head(a["titre"], "resumes.html", base="../")
        html += f"""
<section class="page-header">
  <img src="../assets/logo.png" alt="Logo FO ICO" class="page-logo">
  <div>
    <div class="eyebrow-small">ACCUEIL / RÉSUMÉS / {esc(a['titre'].upper())}</div>
    <h1>{esc(a['titre'])}</h1>
    {source_html(cat, a['chemin_resume_md'])}
  </div>
</section>
""" + avis_html(AVIS_RESUME) + f"""
<article class="resume-content" id="resume-article">
{fragment_html}
</article>
<script>
(function () {{
  const q = new URLSearchParams(location.search).get('q');
  if (!q || q.trim().length < 3) return;
  const norm = s => s.toLowerCase().replace(/[’‘`]/g, "'").normalize('NFD').replace(/[\u0300-\u036f]/g, '');
  const STOP = new Set(['de','du','des','la','le','les','un','une','au','aux','a','et','ou','en','dans','par','pour','sur','sous','avec','sans','ce','ces','cet','cette','se','sa','son','ses','leur','leurs','que','qui','quoi','est','sont','il','elle','ils','elles','ne','pas','ni','mais','donc','car','y','l','d','s','n','c','j','qu','m','t']);
  const ws = norm(q.trim()).split(/[^a-z0-9]+/).filter(w => w.length >= 2);
  let terms = ws.filter(w => !STOP.has(w)); if (!terms.length) terms = ws;
  terms = [...new Set(terms.map(w => (w.length > 4 && /[sx]$/.test(w)) ? w.slice(0, -1) : w))];
  let first = null;
  document.querySelectorAll('#resume-article p, #resume-article li, #resume-article td, #resume-article h2, #resume-article h3').forEach(el => {{
    const txt = el.textContent, nt = norm(txt);
    let marks = [];
    terms.forEach(t => {{ let i = 0; while ((i = nt.indexOf(t, i)) !== -1) {{ if (i === 0 || !/[a-z0-9]/.test(nt[i - 1])) marks.push([i, i + t.length]); i += 1; }} }});
    if (!marks.length) return;
    marks.sort((a, b) => a[0] - b[0]);
    const merged = [];
    marks.forEach(m => {{ if (merged.length && m[0] <= merged[merged.length - 1][1]) merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], m[1]); else merged.push(m.slice()); }});
    let out = '', pos = 0;
    const esc = s => s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
    merged.forEach(([a, b]) => {{ out += esc(txt.slice(pos, a)) + '<mark>' + esc(txt.slice(a, b)) + '</mark>'; pos = b; }});
    el.innerHTML = out + esc(txt.slice(pos));
    if (!first) first = el;
  }});
  if (first) first.scrollIntoView({{ block: 'center' }});
}})();
</script>

<section class="download-box">
  <h2>Téléchargements</h2>
  <div class="download-links">
"""
        try:
            html_fragment_to_docx(fragment, a["titre"], os.path.join(resumes_dir, f"{a['id']}.docx"))
            html += f'    <a class="download-btn primary" href="{esc(a["id"])}.docx">Télécharger le résumé (.docx) →</a>\n'
        except Exception as e:
            print(f"ATTENTION : conversion .docx échouée pour {a['id']} ({e}).")

        dep = a.get("chemin_depliant")
        dep_list = dep if isinstance(dep, list) else ([dep] if dep else [])
        for i, d in enumerate(dep_list):
            label = "Télécharger le dépliant (PDF) →" if len(dep_list) == 1 else f"Télécharger le dépliant {i + 1}/{len(dep_list)} (PDF) →"
            dep_filename = os.path.basename(d)
            html += f'    <a class="download-btn primary" href="../{esc(local_pdf_url(d, subdir="depliants"))}" download="{esc(dep_filename)}" rel="noopener">{label}</a>\n'
        if not dep_list:
            html += '    <span class="muted">Pas encore de dépliant pour cet accord.</span>\n'

        pdfs = pdf_list(a)
        for i, p in enumerate(pdfs):
            label = "Voir l'accord signé (PDF) →" if len(pdfs) == 1 else f"Voir l'accord signé {i + 1}/{len(pdfs)} (PDF) →"
            html += f'    <a class="download-btn primary" href="../{esc(local_pdf_url(p))}" target="_blank" rel="noopener">{label}</a>\n'

        html += "  </div>\n</section>\n"
        html += page_foot(base="../")

        with open(os.path.join(resumes_dir, f"{a['id']}.html"), "w", encoding="utf-8") as f:
            f.write(html.replace(SEARCH_MARK, SEARCH_JS))

    if skipped:
        print(f"ATTENTION : résumé introuvable en local pour {skipped} — page(s) non générée(s).")


TOC_LINE_RE = re.compile(r"\.{3,}\s*\d+\s*$")
ARTICLE_LABEL_RE = re.compile(r"^(ARTICLE\s+\d+[\.\d]*|Article\s+\d+\.\d+\.?)\b(.*)$")


def build_ccn_search_data(md_relpath):
    """Découpe le texte intégral de la CCN en paragraphes cherchables, avec le
    dernier intitulé d'article rencontré comme repère (best-effort : le fichier
    source est une conversion automatique du PDF, cf. note en tête du document —
    les numéros d'article affichés ici ne remplacent pas une vérification sur le PDF).
    Chaque passage reçoit un idx stable, utilisé comme ancre (#p<idx>) vers la page
    ccn-texte.html, plus un peu de contexte (paragraphe précédent/suivant)."""
    local_path = os.path.join(DOCS_DIR, md_relpath)
    if not os.path.exists(local_path):
        return []
    with open(local_path, encoding="utf-8") as f:
        text = f.read()

    lines = [l for l in text.split("\n") if not TOC_LINE_RE.search(l)]
    text = "\n".join(lines)
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]

    results = []
    current_label = ""
    idx = 0
    for p in paras:
        useful = re.sub(r"[\d\s\x0c]", "", p)
        if len(useful) <= 3:
            continue
        m = ARTICLE_LABEL_RE.match(p.split("\n")[0].strip())
        if m:
            current_label = re.sub(r"\s+", " ", p.split("\n")[0].strip())[:90]
        snippet = re.sub(r"\s+", " ", p).strip()
        results.append({"idx": idx, "label": current_label, "text": snippet})
        idx += 1

    for i, r in enumerate(results):
        r["before"] = results[i - 1]["text"][-160:] if i > 0 else ""
        r["after"] = results[i + 1]["text"][:160] if i < len(results) - 1 else ""
    return results


LABEL_LINE_RE = re.compile(r"^(#{1,6}\s+\S|(?:\*\*)?\s*(ARTICLE|Article|TITRE|Titre|CHAPITRE|Chapitre|PREAMBULE|Préambule|PRÉAMBULE)\b)")


def clean_md_inline(s):
    """Retire la syntaxe Markdown/Pandoc la plus courante pour l'affichage en
    texte brut dans les résultats de recherche (le texte lui-même n'est pas modifié)."""
    s = re.sub(r"\{\.[a-z]+\}", "", s)            # {.underline}
    s = re.sub(r"\^([^^\s]+)\^", r"\1", s)        # 1^er^ -> 1er
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)  # liens [texte](url)
    s = re.sub(r"[\[\]]", "", s)
    s = s.replace("**", "").replace("__", "")
    s = re.sub(r"(^|\s)[*_]([^*_]+)[*_](?=\s|$|[.,;:])", r"\1\2", s)
    s = re.sub(r"^\s*#{1,6}\s*", "", s)
    s = re.sub(r"^\s*>\s?", "", s, flags=re.M)
    s = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", s, flags=re.M)
    s = re.sub(r"\s*\|\s*", " | ", s)
    s = re.sub(r"(?:\s*\|\s*[-:]{3,}\s*)+\|?", " ", s)
    s = re.sub(r"\\([^\w\s])", r"\1", s)       # d\'organisation -> d'organisation
    s = s.replace("--", "–")
    return re.sub(r"\s+", " ", s).strip(" |")


def build_doc_search_data(entries, path_key, group_key="categorie"):
    """Texte intégral cherchable d'une liste d'entrées du catalogue, découpé en
    paragraphes. path_key est le champ du chemin .md à indexer (chemin_source_md
    pour le texte intégral d'un accord, chemin_resume_md pour un résumé).

    Le bloc de métadonnées en tête de fichier (date, 'converti depuis...') est
    ignoré jusqu'au premier '---'. Retourne (docs, passages) :
      docs     = {id: {titre, categorie/theme, pdf, ocr, n}}
      passages = liste de {a: id, i: idx, l: repère, t: texte}
    Les entrées sans fichier trouvé sont silencieusement ignorées (juste un
    avertissement en console) plutôt que de faire échouer la génération."""
    docs = {}
    passages = []
    for a in entries:
        if group_key == "categorie" and a["categorie"] == "CCN":
            continue
        rel = a.get(path_key)
        if not rel:
            continue
        local_path = os.path.join(DOCS_DIR, rel)
        if not os.path.exists(local_path):
            print(f"ATTENTION : texte introuvable pour la recherche : docs/{rel}")
            continue
        with open(local_path, encoding="utf-8") as f:
            text = f.read()
        lines = text.split("\n")
        head = "\n".join(lines[:15])
        ocr = "OCR" in head
        # saute l'en-tête de métadonnées (titre + liste) jusqu'au premier ---
        for k, l in enumerate(lines[:20]):
            if l.strip() == "---":
                lines = lines[k + 1:]
                break
        body = "\n".join(l for l in lines if not TOC_LINE_RE.search(l))
        paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
        label = ""
        idx = 0
        for p in paras:
            first = p.split("\n")[0].strip()
            cleaned = clean_md_inline(p)
            if len(re.sub(r"[\W\d_]", "", cleaned)) <= 3:
                continue
            if LABEL_LINE_RE.match(first):
                label = clean_md_inline(first)[:90]
            passages.append({"a": a["id"], "i": idx, "l": label, "t": cleaned})
            idx += 1
        docs[a["id"]] = {
            "titre": a["titre"],
            "categorie": a.get(group_key, a["categorie"]),
            "pdf": local_pdf_url(pdf_list(a)[0]) if pdf_list(a) else None,
            "ocr": ocr,
            "n": idx,
        }
    return docs, passages


def build_accords_search_data(cat):
    """Texte intégral cherchable de tous les documents du catalogue HORS CCN
    (accords locaux, NAO, DUE, élections). Voir build_doc_search_data."""
    return build_doc_search_data(cat["accords"], "chemin_source_md")


def build_resumes_search_data(entries):
    """Texte intégral cherchable des résumés salariés (un par accord, après
    dédoublonnage). Voir build_doc_search_data."""
    return build_doc_search_data(entries, "chemin_resume_md", group_key="theme")


def build_accord_textes(docs, passages, out_dir):
    """Une page de lecture par document (site/textes/<id>.html), ancre #p<idx>
    sur chaque paragraphe : cible des liens 'Voir dans le texte' des résultats."""
    os.makedirs(os.path.join(out_dir, "textes"), exist_ok=True)
    by_doc = {}
    for p in passages:
        by_doc.setdefault(p["a"], []).append(p)
    for doc_id, d in docs.items():
        html = page_head(d["titre"], "accords.html", base="../")
        pdf = (f'<a href="../{esc(d["pdf"])}" target="_blank" rel="noopener">le PDF signé</a>'
               if d["pdf"] else "le PDF signé")
        warn = ""
        if d["ocr"]:
            warn = ('<p class="ccn-empty">⚠️ Texte issu d\'une reconnaissance de caractères (OCR) '
                    'sur un PDF scanné : des mots peuvent être mal transcrits.</p>')
        html += f"""
<section class="page-header">
  <img src="../assets/logo.png" alt="Logo FO ICO" class="page-logo">
  <div>
    <div class="eyebrow-small">ACCUEIL / ACCORDS / {esc(d['categorie'].upper())} / TEXTE</div>
    <h1>{esc(d['titre'])}</h1>
    <p>Texte converti, pour la lecture et la recherche. Pour une citation officielle,
    référez-vous toujours à {pdf}.</p>
  </div>
</section>
<article class="resume-content ccn-texte">
{warn}
"""
        for p in by_doc.get(doc_id, []):
            if p["l"] and p["t"] == p["l"]:
                html += f'<h3 id="p{p["i"]}">{esc(p["t"])}</h3>\n'
            else:
                html += f'<p id="p{p["i"]}">{esc(p["t"])}</p>\n'
        html += """</article>
<script>
// Surligne le terme recherché (?q=...) dans le texte
(function () {
  const q = new URLSearchParams(location.search).get('q');
  if (!q || q.trim().length < 3) return;
  const norm = s => s.toLowerCase().replace(/[’‘`]/g, "'").normalize('NFD').replace(/[\\u0300-\\u036f]/g, '');
  const STOP = new Set(['de','du','des','la','le','les','un','une','au','aux','a','et','ou','en','dans','par','pour','sur','sous','avec','sans','ce','ces','cet','cette','se','sa','son','ses','leur','leurs','que','qui','quoi','est','sont','il','elle','ils','elles','ne','pas','ni','mais','donc','car','y','l','d','s','n','c','j','qu','m','t']);
  const ws = norm(q.trim()).split(/[^a-z0-9]+/).filter(w => w.length >= 2);
  let terms = ws.filter(w => !STOP.has(w)); if (!terms.length) terms = ws;
  terms = [...new Set(terms.map(w => (w.length > 4 && /[sx]$/.test(w)) ? w.slice(0, -1) : w))];
  document.querySelectorAll('.ccn-texte p, .ccn-texte h3').forEach(el => {
    const txt = el.textContent, nt = norm(txt);
    let marks = [];
    terms.forEach(t => { let i = 0; while ((i = nt.indexOf(t, i)) !== -1) { if (i === 0 || !/[a-z0-9]/.test(nt[i - 1])) marks.push([i, i + t.length]); i += t.length; } });
    if (!marks.length) return;
    marks.sort((a, b) => a[0] - b[0]);
    let out = '', pos = 0;
    const esc = s => s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
    marks.forEach(([a, b]) => { if (a < pos) return; out += esc(txt.slice(pos, a)) + '<mark>' + esc(txt.slice(a, b)) + '</mark>'; pos = b; });
    el.innerHTML = out + esc(txt.slice(pos));
  });
  if (location.hash) { const t = document.querySelector(location.hash); if (t) t.scrollIntoView(); }
})();
</script>
"""
        html += page_foot(base="../")
        with open(os.path.join(out_dir, "textes", f"{doc_id}.html"), "w", encoding="utf-8") as f:
            f.write(html.replace(SEARCH_MARK, SEARCH_JS))


def build_ccn_texte(md_relpath, search_data, out_dir, pdf_path=None):
    """Page de lecture du texte intégral de la CCN, avec une ancre #p<idx> sur
    chaque passage — cible des liens 'Voir dans la CCN' depuis les résultats de
    recherche. Un seul long fichier, volontairement : la CCN n'a pas de découpage
    fiable en chapitres dans le texte source (cf. note du dépôt)."""
    pdf_link = (f'<a href="{esc(local_pdf_url(pdf_path))}" target="_blank" rel="noopener">PDF signé</a>'
                if pdf_path else "PDF signé")
    html = page_head("Texte intégral CCN", "accords.html", base="")
    html += f"""
<section class="page-header">
  <img src="assets/logo.png" alt="Logo FO ICO" class="page-logo">
  <div>
    <div class="eyebrow-small">ACCUEIL / ACCORDS / CCN / TEXTE</div>
    <h1>CCN — texte intégral</h1>
    <p>Défilement du texte converti, avec repères d'articles indicatifs. Pour une citation officielle,
    référez-vous toujours au {pdf_link}.</p>
  </div>
</section>
<article class="resume-content ccn-texte">
"""
    for r in search_data:
        html += f'<p id="p{r["idx"]}">{esc(r["text"])}</p>\n'
    html += "</article>\n"
    html += page_foot()
    with open(os.path.join(out_dir, "ccn-texte.html"), "w", encoding="utf-8") as f:
        f.write(html.replace(SEARCH_MARK, SEARCH_JS))


def build_ccn(cat, out_dir):
    ccn = next((a for a in cat["accords"] if a["id"] == "ccn-clcc"), None)
    if not ccn:
        return
    search_data = build_ccn_search_data(ccn.get("chemin_source_md") or "ccn/ccn-clcc.md")
    build_ccn_texte(ccn.get("chemin_source_md") or "ccn/ccn-clcc.md", search_data, out_dir,
                     pdf_path=ccn.get("chemin_pdf"))

    html = page_head("Recherche CCN", "accords.html")
    html += f"""
<section class="page-header">
  <img src="assets/logo.png" alt="Logo FO ICO" class="page-logo">
  <div>
    <div class="eyebrow-small">ACCUEIL / ACCORDS / CCN</div>
    <h1>Rechercher dans la CCN</h1>
    <p>Convention collective nationale des CLCC — texte intégral (à jour au 1er juillet 2026).
    Recherche dans le texte narratif ; pour les grilles de rémunération, utilisez le PDF ou la page dédiée.</p>
  </div>
</section>

<section class="list-page">
  <div class="search-bar small" style="max-width: 640px;">
    <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="#5B6578" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"></circle><path d="M21 21l-4.3-4.3"></path></svg>
    <input type="text" id="ccn-search" placeholder="Rechercher un mot, une expression (ex. préavis, congés payés, forfait jours)...">
  </div>
  <p class="note" style="margin: -10px 0 20px;">Découpage automatique en passages à partir du texte converti — les numéros
  d'article affichés sont indicatifs (conversion automatique du PDF, cf. dépôt) ; vérifiez toujours sur le
  <a href="{esc(local_pdf_url(ccn.get('chemin_pdf')))}" target="_blank" rel="noopener">PDF signé</a> pour une citation officielle.</p>
  <div id="ccn-count" class="ccn-count"></div>
  <div id="ccn-results" class="ccn-results"></div>
</section>

<script id="ccn-data" type="application/json">{json.dumps(search_data, ensure_ascii=False)}</script>
<script>
const ccnData = JSON.parse(document.getElementById('ccn-data').textContent);
const ccnSearch = document.getElementById('ccn-search');
const ccnResults = document.getElementById('ccn-results');
const ccnCount = document.getElementById('ccn-count');

function norm(s) {{
  return s.toLowerCase().replace(/[’‘`]/g, "'").normalize('NFD').replace(/[\\u0300-\\u036f]/g, '');
}}
function escapeHtml(s) {{
  return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}}
function highlightAll(text, terms) {{
  const nt = norm(text);
  let marks = [];
  terms.forEach(t => {{
    let idx = 0;
    while (true) {{
      const found = nt.indexOf(t, idx);
      if (found === -1) break;
      marks.push([found, found + t.length]);
      idx = found + t.length;
    }}
  }});
  if (marks.length === 0) return escapeHtml(text);
  marks.sort((a, b) => a[0] - b[0]);
  const merged = [];
  for (const m of marks) {{
    if (merged.length && m[0] <= merged[merged.length - 1][1]) {{
      merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], m[1]);
    }} else {{
      merged.push(m.slice());
    }}
  }}
  let out = '';
  let pos = 0;
  merged.forEach(([s, e]) => {{
    out += escapeHtml(text.slice(pos, s)) + '<mark>' + escapeHtml(text.slice(s, e)) + '</mark>';
    pos = e;
  }});
  out += escapeHtml(text.slice(pos));
  return out;
}}

// Recherche « à la Google » : les petits mots (de, la, du, et, à…) sont ignorés, le pluriel
// est toléré (formation / formations), les apostrophes typographiques sont normalisées.
/*@@SEARCH_JS@@*/
// Passages contenant au moins un des mots, classés par nombre de mots trouvés.
function rankAny(pool, get, words, has) {{
  const h = has || hasTerm;
  return pool.map(p => [p, words.filter(w => h(get(p), w)).length]).filter(x => x[1] > 0).sort((a, b) => b[1] - a[1]).map(x => x[0]);
}}
function titleMatch(title, nq) {{
  const nt = norm(title);
  if (nt.includes(nq)) return true;
  const w = queryWords(nq);
  return w.length > 0 && w.every(x => hasTerm(nt, x));
}}

setVocabSource(() => ccnData.map(p => norm(p.text)));
initKeywords();
function runCcnSearch() {{
  const raw = ccnSearch.value.trim();
  if (raw.length < 3) {{
    ccnResults.innerHTML = '';
    ccnCount.innerHTML = raw.length > 0 ? '<span class="note">Tapez au moins 3 caractères.</span>' : '';
    return;
  }}
  const q = norm(raw);
  const words = queryWords(q);

  const R = rankSearch(ccnData, ccnN, words, q);
  const matches = R.matches, mode = R.mode;
  if (matches.length === 0) {{
    ccnCount.innerHTML = '<div class="ccn-empty">Aucun résultat pour « ' + escapeHtml(raw) + ' ». Essayez avec moins de mots, un seul mot-clé, ou une autre formulation (singulier/pluriel, synonyme).</div>';
    ccnResults.innerHTML = '';
    return;
  }}

  const shown = matches.slice(0, 80);
  let countMsg = shown.length + (shown.length > 1 ? ' passages trouvés' : ' passage trouvé');
  if (mode === 'any') countMsg += ' — aucun passage ne contient tous les mots : résultats classés par pertinence, les mots rares en premier';
  if (matches.length > 80) countMsg += ' (affichage limité aux 80 premiers sur ' + matches.length + ')';
  ccnCount.innerHTML = '<span class="note">' + countMsg + '</span>';

  const terms = altTerms(words);
  ccnResults.innerHTML = shown.map(p => `
    <div class="ccn-result">
      ${{p.label ? '<span class="ccn-label">' + escapeHtml(p.label) + '</span>' : ''}}
      ${{p.before ? '<p class="ccn-context">…' + escapeHtml(p.before) + '</p>' : ''}}
      <p>${{highlightAll(p.text, terms)}}</p>
      ${{p.after ? '<p class="ccn-context">' + escapeHtml(p.after) + '…</p>' : ''}}
      <a class="ccn-jump" href="ccn-texte.html#p${{p.idx}}">Voir dans la CCN →</a>
    </div>
  `).join('');
}}

ccnSearch.addEventListener('input', runCcnSearch);
ccnSearch.addEventListener('keydown', (e) => {{ if (e.key === 'Enter') {{ e.preventDefault(); runCcnSearch(); }} }});
window.addEventListener('DOMContentLoaded', () => {{ if (ccnSearch.value.trim().length >= 3) runCcnSearch(); }});
</script>
"""
    html += page_foot()
    with open(os.path.join(out_dir, "ccn.html"), "w", encoding="utf-8") as f:
        f.write(html.replace(SEARCH_MARK, SEARCH_JS))


def load_depliant_labels():
    """Lit docs/accords-locaux/Depliants_FO/index.md et retourne {nom_fichier: libellé
    réel de la colonne 'Accord'} — pour afficher le vrai intitulé de chaque dépliant
    (ex. 'Non-cadres — travail de nuit') plutôt qu'un numéro générique 1/4, 2/4..."""
    index_path = os.path.join(DOCS_DIR, "accords-locaux", "Depliants_FO", "index.md")
    labels = {}
    if not os.path.exists(index_path):
        return labels
    with open(index_path, encoding="utf-8") as f:
        for line in f:
            if not line.strip().startswith("|") or "---" in line:
                continue
            cols = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cols) < 2:
                continue
            m_file = re.search(r"\]\(([^)]+\.pdf)\)", cols[1])
            if m_file:
                labels[m_file.group(1)] = cols[0]
    return labels


PRINCIPAL_OVERRIDES = {
    "att-cadres-2021": "Aménagement du temps de travail des cadres",
    "att-non-cadres-2020": "Aménagement du temps de travail des non-cadres",
}


def build_depliants(cat, out_dir, res_docs=None, res_passages=None):
    res_docs = res_docs or {}
    res_passages = res_passages or []
    depliant_labels = load_depliant_labels()
    entries = dedup_by_resume(cat["accords"]) + [a for a in cat["accords"] if not a.get("chemin_resume_md")]
    entries = [a for a in entries if a.get("chemin_depliant")]
    entries_sorted = sorted(entries, key=lambda a: (a["theme"], a["titre"]))
    # Un même dépliant peut couvrir deux accords (ex. pool de remplacement AS/IDE et
    # Assistantes Médicales) : une seule carte par fichier. Les identifiants des autres
    # accords restent dans data-alt-ids pour que la recherche dans leur résumé trouve la carte.
    _vus = {}
    _alt_ids = {}
    _uniques = []
    for a in entries_sorted:
        _dep = a["chemin_depliant"]
        _noms = tuple(os.path.basename(x) for x in (_dep if isinstance(_dep, list) else [_dep]))
        if _noms in _vus:
            _alt_ids.setdefault(_vus[_noms], []).append(a["id"])
            continue
        _vus[_noms] = a["id"]
        _uniques.append(a)
    entries_sorted = _uniques
    themes = sorted(set(a["theme"] for a in entries_sorted))

    html = page_head("Dépliants", "depliants.html")
    html += """
<section class="page-header">
  <img src="assets/logo.png" alt="Logo FO ICO" class="page-logo">
  <div>
    <div class="eyebrow-small">ACCUEIL / DÉPLIANTS</div>
    <h1>Dépliants</h1>
    <p>Le format triptyque, prêt à imprimer ou à consulter en ligne — un dépliant par accord.</p>
  </div>
</section>
""" + avis_html(AVIS_DEPLIANTS) + """
<section class="list-page">
  <div class="search-bar small">
    <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="#5B6578" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"></circle><path d="M21 21l-4.3-4.3"></path></svg>
    <input type="text" id="filter-search" placeholder="Rechercher un dépliant ou un mot dans son texte...">
    <button type="button" onclick="applyFilters()">Rechercher</button>
  </div>
  <div class="chips" id="theme-chips">
    <span class="chip active" data-theme="all">Tous</span>
"""
    for t in themes:
        _, t_fg = THEME_COLORS.get(t, ("#F4F6F9", "#5B6578"))
        html += f'    <span class="chip" data-theme="{esc(t)}" style="--chip-color:{t_fg}">{esc(t)}</span>\n'
    html += """  </div>
  <div id="leaflet-empty" class="ccn-empty" style="display:none;"></div>
  <div id="leaflet-text-section" style="display:none; margin-bottom: 18px;">
    <div style="display:flex; align-items:center; gap:14px; margin-bottom:8px;">
      <span class="bar"></span>
      <h2 style="margin:0; font-size:16px; font-weight:700; color:var(--marine);">Dans le texte des dépliants</h2>
    </div>
    <div id="leaflet-hits" class="ccn-count"></div>
  </div>
  <div class="leaflet-grid" id="leaflet-grid">
"""
    current_theme = None
    for a in entries_sorted:
        if a["theme"] != current_theme:
            current_theme = a["theme"]
            t_bg, t_fg = THEME_COLORS.get(current_theme, ("#F4F6F9", "#5B6578"))
            html += f'    <div class="doc-group-label full-row" data-theme="{esc(current_theme)}" style="color:{t_fg};background:{t_bg};">{esc(current_theme)}</div>\n'

        dep = a["chemin_depliant"]
        dep_list = dep if isinstance(dep, list) else [dep]
        theme_bg, theme_fg = THEME_COLORS.get(a["theme"], ("#F4F6F9", "#5B6578"))

        for i, d in enumerate(dep_list):
            filename = os.path.basename(d)
            real_label = depliant_labels.get(filename, a["titre"])
            if " — " in real_label:
                prefix, secondaire = real_label.split(" — ", 1)
            else:
                prefix, secondaire = real_label, ""
            principal = PRINCIPAL_OVERRIDES.get(a["id"], prefix)
            secondaire = secondaire[:1].upper() + secondaire[1:] if secondaire else ""

            counter = f'<span class="leaflet-counter">{i + 1}/{len(dep_list)}</span>' if len(dep_list) > 1 else ""
            # Copié dans site/depliants/ par copy_site_pdfs() (même origine que le
            # site, requis pour que "download" fonctionne — cf. local_pdf_url).
            dep_url = local_pdf_url(d, subdir="depliants")
            alt_ids = " ".join(_alt_ids.get(a["id"], []))
            html += f"""    <div class="leaflet-card" data-id="{esc(a['id'])}" data-alt-ids="{esc(alt_ids)}" data-title="{esc(real_label.lower())}" data-theme="{esc(a['theme'])}">
      <a class="leaflet-cover-link" href="{esc(dep_url)}" target="_blank" rel="noopener" aria-label="Consulter {esc(real_label)}">
        <div class="leaflet-cover">
          <div class="leaflet-top">
            <div class="leaflet-top-left">
              <span class="leaflet-eyebrow">Accord local ICO</span>
              <span class="leaflet-theme-tag" style="background:{theme_bg};color:{theme_fg}">{esc(a['theme'])}</span>
            </div>
            {counter}
          </div>
          <div class="leaflet-title-block">
            <span class="leaflet-title-main">{esc(principal)}</span>
            {f'<span class="leaflet-title-sub">{esc(secondaire)}</span>' if secondaire else ''}
          </div>
          <span class="leaflet-view-btn">Afficher ce dépliant →</span>
          <span class="leaflet-slogan"><span class="red">FO</span>, vos droits notre priorité</span>
        </div>
      </a>
      <a class="leaflet-dl-btn" href="{esc(dep_url)}" download="{esc(filename)}" rel="noopener">Télécharger →</a>
    </div>
"""
    html += "  </div>\n"
    html += """
</section>
<script id="dep-res-data" type="application/json">""" + json.dumps(res_passages, ensure_ascii=False).replace("</", "<\\/") + """</script>
<script>
const depResData = JSON.parse(document.getElementById('dep-res-data').textContent);
const themeChips = document.querySelectorAll('#theme-chips .chip');
const leafletCards = document.querySelectorAll('.leaflet-card');
const leafletLabels = document.querySelectorAll('#leaflet-grid .doc-group-label');
const search = document.getElementById('filter-search');
const leafletEmpty = document.getElementById('leaflet-empty');
const leafletHits = document.getElementById('leaflet-hits');
let activeTheme = 'all';

function norm(s) { return s.toLowerCase().replace(/[’‘`]/g, "'").normalize('NFD').replace(/[\u0300-\u036f]/g, ''); }
// Recherche « à la Google » : les petits mots (de, la, du, et, à…) sont ignorés, le pluriel
// est toléré (formation / formations), les apostrophes typographiques sont normalisées.
/*@@SEARCH_JS@@*/
// Passages contenant au moins un des mots, classés par nombre de mots trouvés.
function rankAny(pool, get, words, has) {
  const h = has || hasTerm;
  return pool.map(p => [p, words.filter(w => h(get(p), w)).length]).filter(x => x[1] > 0).sort((a, b) => b[1] - a[1]).map(x => x[0]);
}
function titleMatch(title, nq) {
  const nt = norm(title);
  if (nt.includes(nq)) return true;
  const w = queryWords(nq);
  return w.length > 0 && w.every(x => hasTerm(nt, x));
}
depResData.forEach(p => { p.n = norm(p.t); });
setVocabSource(() => depResData.map(p => p.n));
initKeywords();

let lastAccMsg = '';
function textHits(raw) {
  const hits = new Set();
  lastAccMsg = '';
  if (raw.trim().length < 3) return hits;
  const q = norm(raw.trim());
  const words = queryWords(q);
  const matches = rankSearch(depResData, p => p.n, words, q).matches;
  matches.forEach(p => hits.add(p.a));
  if (matches.length) lastAccMsg = matches.length + (matches.length > 1 ? ' passages' : ' passage') + ' dans ' + hits.size + (hits.size > 1 ? ' documents' : ' document');
  return hits;
}

function applyFilters() {
  const raw = search.value.trim();
  const nq = norm(raw);
  const hits = textHits(raw);
  leafletCards.forEach(card => {
    const themeOk = activeTheme === 'all' || card.dataset.theme === activeTheme;
    const qOk = !raw || titleMatch(card.dataset.title, nq) || hits.has(card.dataset.id) || (card.dataset.altIds || '').split(' ').some(x => x && hits.has(x));
    card.style.display = (themeOk && qOk) ? 'inline-flex' : 'none';
  });
  leafletLabels.forEach(label => {
    const hasVisible = Array.from(leafletCards).some(card => card.dataset.theme === label.dataset.theme && card.style.display !== 'none');
    label.style.display = hasVisible ? 'block' : 'none';
  });
  const anyVisible = Array.from(leafletCards).some(c => c.style.display !== 'none');
  leafletEmpty.style.display = (raw && !anyVisible) ? 'block' : 'none';
  leafletEmpty.textContent = (raw && !anyVisible) ? 'Aucun dépliant ne contient « ' + raw + ' », ni dans son titre ni dans le texte du résumé associé.' : '';
  document.getElementById('leaflet-text-section').style.display = (raw && lastAccMsg) ? 'block' : 'none';
  leafletHits.innerHTML = lastAccMsg ? '<span class="note">' + lastAccMsg + '</span>' : '';
}
search.addEventListener('input', applyFilters);
search.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); applyFilters(); } });
themeChips.forEach(c => c.addEventListener('click', () => {
  themeChips.forEach(x => x.classList.remove('active'));
  c.classList.add('active');
  activeTheme = c.dataset.theme;
  applyFilters();
}));
</script>
"""
    html += page_foot()
    with open(os.path.join(out_dir, "depliants.html"), "w", encoding="utf-8") as f:
        f.write(html.replace(SEARCH_MARK, SEARCH_JS))


SITE_BASE = "https://foico.fr/"  # adresse prévue du site ; à confirmer une fois le dépôt FTP fait (OVH)


def _liens_documents(cat):
    """Liste des documents publiés, sous la forme (groupe, libellé, [(type, chemin_dans_docs, page_site)]).
    Un même fichier (même chemin) n'apparaît qu'une fois."""
    vus = set()
    lignes = []
    def ajoute(groupe, libelle, typ, chemin, site_rel):
        if not chemin or (typ, chemin) in vus:
            return
        vus.add((typ, chemin))
        lignes.append((groupe, libelle, typ, chemin, site_rel))
    for a in sorted(cat["accords"], key=lambda a: (a["categorie"], a.get("annee") or "", a["titre"])):
        g = a["categorie"]
        for pdf in pdf_list(a):
            ajoute(g, a["titre"], "PDF signé", pdf, "pdf/" + quote(os.path.basename(pdf)))
        dep = a.get("chemin_depliant")
        for d in (dep if isinstance(dep, list) else [dep] if dep else []):
            ajoute(g, a["titre"], "Dépliant", d, "depliants/" + quote(os.path.basename(d)))
    for a in dedup_by_resume(cat["accords"]):
        ajoute("Résumés", a["titre"], "Résumé", a["chemin_resume_md"], "resumes/" + a["id"] + ".html")
    for pdf in PDF_HORS_CATALOGUE:
        ajoute("Autres PDF", os.path.splitext(os.path.basename(pdf))[0], "PDF signé", pdf, "pdf/" + quote(os.path.basename(pdf)))
    return lignes


def build_liens(cat, out_dir):
    """Page liens-foico.html : adresses de tous les documents sur foico.fr."""
    lignes = _liens_documents(cat)
    for nom, titre, intro in [
        ("liens-foico.html", "Liens foico.fr",
         "Adresses des mêmes documents sur foico.fr. Ces adresses ne sont valables que si le contenu du dossier site/ est déposé à la racine de foico.fr."),
    ]:
        html = page_head(titre, "")
        html += f"""
<section class="page-header">
  <img src="assets/logo.png" alt="Logo FO ICO" class="page-logo">
  <div>
    <div class="eyebrow-small">ACCUEIL / {esc(titre.upper())}</div>
    <h1>{esc(titre)}</h1>
    <p>{esc(intro)}</p>
  </div>
</section>
<section class="list-page liens-page">
"""
        groupe = None
        for g, lib, typ, chemin, site_rel in lignes:
            if g != groupe:
                if groupe is not None:
                    html += "  </table>\n"
                groupe = g
                html += f'  <h2 class="liens-groupe">{esc(g)}</h2>\n  <table class="liens-table">\n'
            url = SITE_BASE + site_rel
            html += f'    <tr><td class="liens-doc">{esc(lib)}</td><td class="liens-type">{esc(typ)}</td><td class="liens-url"><a href="{esc(url)}">{esc(url)}</a></td></tr>\n'
        html += "  </table>\n</section>\n"
        html += page_foot(stamp=True)
        with open(os.path.join(out_dir, nom), "w", encoding="utf-8") as f:
            f.write(html.replace(SEARCH_MARK, SEARCH_JS))


def build_mentions(out_dir):
    """Page de mentions légales (art. 6 III de la loi n° 2004-575 du 21 juin 2004, LCEN).
    Les champs à compléter sont signalés par la classe 'a-completer' : aucune donnée
    n'est inventée."""
    def tbc(txt):
        return f'<span class="a-completer">[{esc(txt)}]</span>'
    html = page_head("Mentions légales", "")
    html += f"""
<section class="page-header">
  <img src="assets/logo.png" alt="Logo FO ICO" class="page-logo">
  <div>
    <div class="eyebrow-small">ACCUEIL / MENTIONS LÉGALES</div>
    <h1>Mentions légales</h1>
  </div>
</section>
<article class="resume-content">
<h2>Éditeur du site</h2>
<p>Organisation syndicale FO de l'Institut de Cancérologie de l'Ouest (ICO), Saint-Herblain et Angers.</p>
<p>Adresse : Bd Jacques Monod, 44800 Saint-Herblain<br>
Téléphone : 02 40 67 99 00, poste 9188<br>
Courriel : <a href="mailto:fo.nantes@ico.unicancer.fr">fo.nantes@ico.unicancer.fr</a></p>
<p>Directeur de la publication : M. David Di Peri</p>

<h2>Hébergeur</h2>
<p>OVH SAS, 2 rue Kellermann, 59100 Roubaix.<br>
Téléphone : +33 9 72 10 10 07</p>

<h2>Contenu du site</h2>
<p>Les accords, avenants, décisions unilatérales et procès verbaux reproduits ici sont des documents de l'ICO ou de la branche. Le PDF signé est le seul document qui fait foi : les textes convertis, les résumés et les dépliants sont des aides à la lecture rédigées par les élus FO et n'ont pas de valeur juridique. En cas de doute, c'est le PDF signé qui s'applique.</p>
<p>Ce site ne remplace pas un conseil individuel : pour votre situation personnelle, contactez un élu FO.</p>

<h2>Données personnelles et cookies</h2>
<p>Le site ne comporte ni compte, ni formulaire envoyé à un serveur. Il ne dépose pas de cookie.</p>
<p>Le nombre de visites est mesuré avec l'outil GoatCounter (goatcounter.com), qui compte les pages consultées et les visiteurs sans cookie. La mesure sert uniquement à connaître la fréquentation du site par l'éditeur : aucune donnée n'est croisée avec d'autres traitements. Les noms de signataires qui figurent dans les accords sont ceux des documents signés.</p>

<h2>Droit de réponse et signalement</h2>
<p>Pour signaler une erreur ou exercer un droit de réponse, écrivez à l'éditeur à l'adresse indiquée ci-dessus : <a href="mailto:fo.nantes@ico.unicancer.fr">fo.nantes@ico.unicancer.fr</a>.</p>
</article>
"""
    html += page_foot()
    with open(os.path.join(out_dir, "mentions-legales.html"), "w", encoding="utf-8") as f:
        f.write(html.replace(SEARCH_MARK, SEARCH_JS))


def main():
    if not os.path.exists(CATALOGUE_PATH):
        sys.exit(f"Catalogue introuvable : {CATALOGUE_PATH}")
    if not os.path.isdir(DOCS_DIR):
        sys.exit(f"Dossier docs/ introuvable à {DOCS_DIR} — lancez ce script depuis la racine du dépôt.")

    cat = load_catalogue()
    for _a in cat["accords"]:
        if _a.get("chemin_resume_md"):
            RESUME_ID_BY_PATH.setdefault(_a["chemin_resume_md"], _a["id"])

    if os.path.exists(OUT_DIR):
        shutil.rmtree(OUT_DIR)
    os.makedirs(os.path.join(OUT_DIR, "assets"))

    logo_src = os.path.join(ASSETS_SRC, "logo.png")
    if os.path.exists(logo_src):
        shutil.copy(logo_src, os.path.join(OUT_DIR, "assets", "logo.png"))
    else:
        print(f"ATTENTION : logo introuvable à {logo_src} — copiez-le manuellement dans site/assets/logo.png")

    favicon_src = os.path.join(ASSETS_SRC, "favicon.png")
    if os.path.exists(favicon_src):
        shutil.copy(favicon_src, os.path.join(OUT_DIR, "assets", "favicon.png"))
    else:
        print(f"ATTENTION : favicon introuvable à {favicon_src} — copiez-le manuellement dans site/assets/favicon.png")

    for _nom in ("logomail.png", "logomailblanc.png", "accueilsite.jpg", "depliantexemple.jpg"):
        _src = os.path.join(ASSETS_SRC, _nom)
        if os.path.exists(_src):
            shutil.copy(_src, os.path.join(OUT_DIR, "assets", _nom))

    style_src = os.path.join(ASSETS_SRC, "style.css")
    shutil.copy(style_src, os.path.join(OUT_DIR, "assets", "style.css"))

    copy_site_pdfs(cat, OUT_DIR)

    build_index(cat, OUT_DIR)
    shutil.copy(os.path.join(ROOT, "index_ferme.html"), os.path.join(OUT_DIR, "index.html"))  # page d'entrée : site réservé aux adhérents
    build_situation_page(cat, OUT_DIR)
    acc_docs, acc_passages = build_accords_search_data(cat)
    build_accords(cat, OUT_DIR, acc_docs, acc_passages)
    build_accord_textes(acc_docs, acc_passages, OUT_DIR)
    build_ccn(cat, OUT_DIR)
    res_docs, res_passages = build_resumes_search_data(dedup_by_resume(cat["accords"]))
    build_resumes(cat, OUT_DIR, res_docs, res_passages)
    build_resume_pages(cat, OUT_DIR)
    build_depliants(cat, OUT_DIR, res_docs, res_passages)
    build_liens(cat, OUT_DIR)
    build_mentions(OUT_DIR)

    print(f"Site généré dans {OUT_DIR} ({len(cat['accords'])} accords).")


if __name__ == "__main__":
    main()
