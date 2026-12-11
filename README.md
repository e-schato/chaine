# Apocalypse — XVIe siècle : OCR → ALTO (eScriptorium) → TEI normalisée

Les données de travail (livres en cours, décisions de relecture, Excel, journal des échanges et des décisions) sont dans le dossier voisin `../travail/` et ne sont pas publiées : voir « Organisation des dossiers ».

## Chaîne de traitement

0. **Sources** (`scripts/fetch_manifests.py`) : manifestes IIIF des notices Internet Archive et BSB → `data/manifests/` (+ `index.tsv`). Gallica (protection anti-robot) et Google Books (pas d'IIIF) à part.
1. **OCR** (`scripts/ocr_pipeline.py`) : pages IIIF en pleine résolution (`--iiif`, JPEG tel quel ; `output/<id>/iiif.json` garde l'identifiant et l'URL de chaque page) ou PDF → PNG 300 dpi → D-FINE (zones LADaS) + blla (lignes) + CATMuS (texte) → ALTO v4 + `METS.xml` dans `output/<id>/escriptorium/` (seul exemplaire des images). Le zip importable dans eScriptorium se fabrique à la demande : `scripts/make_zip.py`.
2. **Lettrines** (`scripts/fix_dropcaps.py`) : lecture de chaque lettrine par Qwen3.5 et correction de l'ALTO (ALTO bruts dans `output/<id>/alto_raw/`).
3. **Relecture des lignes** (`scripts/qwen_check.py`) : propositions de correction par Qwen3.5-9B (VLM local, MLX) ; les changements de pure graphie sont ignorés. Interface de décision (`scripts/decide.py`, ouverte depuis le tableau de bord) : toutes les lignes où Qwen3.5 corrige la lecture (~5 par page), celles où CATMuS est le moins sûr d'abord ; une ligne non tranchée garde l'OCR. Touches A accepter, O garder l'OCR, E éditer, ←/→ naviguer ; décisions dans `output/<id>/qwen/decisions.jsonl`, reportées dans l'ALTO par le bouton « Appliquer » (ALTO bruts dans `alto_raw/`). Une mémoire commune à tous les livres (`scripts/memory.py`, copie lisible dans `memoire/ocr.tsv`) écarte les corrections déjà refusées et applique d'office celles acceptées au moins deux fois et jamais refusées (sauf mots de 3 lettres ou moins) ; ces décisions automatiques restent visibles et modifiables.
4. **TEI** (`scripts/make_tei.py`) : structure par LADAS2TEI (branche `corrections-structure`), en-tête rempli depuis l'Excel, texte découpé en `<seg><orig/><reg/></seg>` (`scripts/tei_segments.py`) et normalisé par FreEMnorm (`scripts/normalize.py` : M2M100 en `<reg>`, `@cert="low"` si Marian diverge). Certaines zones (titres courants, réclames, page de titre, notes manuscrites, figures…) ne sont pas normalisées.

## Organisation des dossiers

Ce dépôt (`chaine/`) ne contient que le code et la méthode. Il vit dans un dossier de projet à côté des autres dépôts et d'un dossier de travail jamais publié :

```text
e-schato/             dossier du projet (son nom importe peu)
├── chaine/          ce dépôt : scripts, tableau de bord, .venv
├── corpus-libelles/ dépôt du corpus : TEI publiées et catalogue
├── site/            dépôt du site (GitHub Pages) : TEI → HTML, pour tous les corpus
├── entrainement/    données d'entraînement (dataset Hugging Face) : ocr/, norm/
└── travail/         documents et données de travail, jamais publiés
```

Tous les chemins sont définis dans `scripts/chemins.py`. Les variables `CHAINE_TRAVAIL`, `CHAINE_ENTRAINEMENT`, `CHAINE_CORPUS_LIBELLES` et `CHAINE_ONEDRIVE` permettent de placer ces dossiers ailleurs. **Dans la suite de ce README, `output/`, `data/`, `models/`, `logs/`, `memoire/` et `essais/` désignent les sous-dossiers de `../travail/`.** Les commandes se lancent depuis `chaine/`.

### Ce dépôt (`chaine/`)

| Chemin | Rôle |
| --- | --- |
| `scripts/` | Chaîne de traitement (voir ci-dessus) ; `chemins.py` dit où sont les données |
| `vendor/LADAS2TEI` | Sous-module git : fork de LADAS2TEI, branche `corrections-structure` (le dépôt de la chaîne en fixe la version) |
| `.venv/` | Environnement Python (non versionné) |

### Dossier de travail (`../travail/`, jamais publié)

| Chemin | Rôle |
| --- | --- |
| `journal.md` | Journal des échanges et des décisions de méthode (document de travail) |
| `excel/USTC_libelli_link_accessibili_29nov.xlsx` | Catalogue de travail : 762 documents (titre, année, n° USTC, liens PDF) |
| `data/notices_choisies.tsv` | Notice de l'Excel retenue (identifiant, n° USTC, raison) quand le lien d'un scan figure sur plusieurs lignes ; sans elle, `make_tei.py` s'arrête et liste les notices candidates |
| `data/ecartes.tsv`, `data/liens_rejetes.tsv`, `data/passes_claude.tsv` | Livres écartés, liens refusés, passes Claude demandées |
| `data/ustc_ajoutes.tsv` | N° USTC trouvés à la main pour des livres qui n'en ont pas dans l'Excel (saisis au moment de publier) |
| `data/manifests/` | Manifestes IIIF (Internet Archive, BSB) et `index.tsv` (pages, dimensions, statut par notice) |
| `data/pdf/` | PDF téléchargés |
| `data/freemnorm/` | Corpus FreEMnorm (`corpus/`, 90 TSV ancien → normalisé, 34 430 paires ; `TableOfContent.tsv`), téléchargé à un commit fixé (`SOURCE.txt`) : exemples montrés à Qwen (essai) |
| `output/<id>/` | `escriptorium/` (images + ALTO + METS), `iiif.json`, `etapes.json` (étapes faites par les lots), `alto_raw/`, `qwen/`, `norm/`, `<id>.tei.xml` |
| `models/dfine_ladas.safetensors` | D-FINE, analyse de mise en page (classes LADaS/SegmOnto) |
| `models/catmus_s_long.mlmodel` | kraken CATMuS, OCR |
| `models/norm/` | FreEMnorm : Marian (`marian_ct2/`, converti pour CTranslate2), M2M100, mT5 |
| `memoire/` | Mémoire des décisions prises dans les interfaces (paires avant → après, acceptations, refus) |
| `essais/exemples_norm/` | Essai des exemples pour Qwen : segments choisis (`plan.jsonl`), résultats, page de comparaison |
| `logs/` | Journaux d'exécution |
| `documents/` | Documents de travail |
| `references/` | `exemple_escriptorium.zip` (modèle de sortie), clone de `scripta/escriptorium` (intégration de D-FINE), cas de test de LADAS2TEI (*Le faux visage* : `ladas_corr/`, `faux_visage_src/`) |

### Données d'entraînement (`../entrainement/`)

| Chemin | Rôle |
| --- | --- |
| `ocr/` | `lignes.jsonl` : une ligne par ligne tranchée à la main, avec son image (source, même cadrage que celui vu par Qwen) et la dernière transcription retenue (cible) |
| `norm/` | `segments.jsonl` : une ligne par segment tranché à la main, avec le texte d'origine (source) et la dernière version retenue (cible) |

## Installation

```bash
git clone --recurse-submodules https://github.com/e-schato/chaine.git   # LADAS2TEI vient avec (sous-module)
cd chaine
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
```

Dans un dépôt déjà cloné sans `--recurse-submodules` : `git submodule update --init`. Le dossier de travail `../travail/` (Excel, modèles, livres) n'est pas dans le dépôt : il se crée à côté.

Modèles téléchargés automatiquement depuis Hugging Face au premier usage : backbone `timm/hgnetv2_b4` (D-FINE), tokenizers `facebook/m2m100_418M` et `google/mt5-small`, `mlx-community/Qwen3.5-9B-MLX-4bit` et `mlx-community/Qwen3-VL-8B-Instruct-4bit`.
Le modèle Marian est converti une fois (depuis `../travail/`) : `ct2-marian-converter --model_path models/norm/baseline_updated_FreEMnorm_202503/models/marian/model.npz.best-chrf.npz --vocab_paths <vocab.yml> <vocab.yml> --output_dir models/norm/marian_ct2`.

## Tableau de bord

```
.venv/bin/python scripts/tableau.py        # puis ouvrir http://localhost:8760
```

Une page web locale (sans Internet) liste tous les livres du tableur USTC avec l'état de chaque étape (voir « Corpus » ci-dessous) et sert aussi les interfaces de relecture. Elle montre aussi l'espace disque, le réseau et les lots en cours, et se met à jour toutes les 10 s. Ordre par défaut : du livre le plus avancé (nombre d'étapes faites) au moins avancé, et à avancement égal du plus court au plus long ; un clic sur un en-tête change le tri. Recherche par titre, cote ou année ; filtres « OCR à trancher », « normalisation à trancher », « en cours », « erreur », etc.

En haut de la page, deux zones :
- **À vous** : toutes les relectures en attente (OCR, normalisation, propositions de Claude), les commencées d'abord, puis les plus courtes ; pour chacune, l'avancement (cas tranchés par vous / cas à trancher, hors décisions d'office de la mémoire) et un bouton Commencer / Reprendre / Finir. L'avancement OCR est recalculé toutes les 20 s en tâche de fond (`decide.etat`).
- **La machine** : le calcul en cours (barre, fin estimée), la file d'attente avec une durée estimée par livre et au total (médiane des secondes par page de chaque étape, d'après les `etapes.json` déjà faits), les lots en continu s'il y en a, et **Ajouter à la file les n plus courts des livres prêts** (images là, OCR pas fait, ni en erreur ni écartés : faisable hors ligne). « Tout arrêter » et « lancer les lots en continu » y sont en petits liens.

Dessous, le **Corpus** : recherche, filtres et tableau de toutes les notices (la barre de recherche reste visible en défilant). Chaque livre y montre **cinq étapes** : trois calculs (barres : images, OCR — avec lettrines et relecture par Qwen —, normalisation — TEI et relecture par Qwen) et vos deux relectures (ronds : OCR, normalisation). Vert fait, bleu en cours, violet à vous, jaune commencé, rouge erreur, gris à faire ; le survol donne le détail. Dessous, une ligne dit en clair où en est le livre (« à vous : relecture de l'OCR (0 / 46) », « en file d'attente, n° 3 », « prêt à calculer (hors ligne) », « terminé »…), avec « Claude » et « OneDrive » quand c'est le cas. La colonne Actions n'a plus qu'un bouton, la prochaine chose à faire, et un lien **fiche**.

**Fiche du livre** (clic sur le titre ou sur « fiche » ; adresse `http://localhost:8760/#livre=<id>`, qu'on peut garder en favori) : notice USTC, numérisation (Internet Archive ou BSB), TEI (ouverte dans le navigateur), avancement des relectures, détail des étapes avec leurs dates, et toutes les actions : relectures OCR et normalisation, propositions ou demande de passe Claude, refaire la TEI, publier, envoyer sur OneDrive, journal, écarter ou réintégrer.

**Traiter** fait tout ce qui reste pour un livre (téléchargement, OCR, lettrines, Qwen ; TEI et normalisation si le livre est tranché) ; **Refaire la TEI**, **Envoyer sur OneDrive** et **Journal** sont dans la fiche.

**Publier** (une fois le livre entièrement relu) : copie la TEI nettoyée dans le dépôt du corpus (`../corpus-libelles/tei/`) et refait `catalogue.csv` (`scripts/publier.py`). Ça ne prend qu'un instant, sans passer par la file d'attente. Le tableau de bord reste l'outil de travail ; le site e-schato (dépôt `site/`) ne fait que lire le corpus publié.
- **Nettoyage** : la TEI publiée perd la note et le lien de secours de l'Excel, ainsi que la mention « document de travail ». Elle reçoit le nom du projet, la licence CC BY 4.0, un identifiant public, l'identifiant de la numérisation (`<idno type="scan">`) et une ligne dans `revisionDesc`. Le texte est inchangé.
- **Identifiant public** : `ustc-<n°>` si le livre a une notice USTC. Sans n° dans l'Excel, le bouton demande de le chercher sur ustc.ac.uk : le n° saisi est noté dans `data/ustc_ajoutes.tsv`. Si le livre est absent de l'USTC, il reçoit `eschato-<NNNN>`, après confirmation. **Un identifiant publié ne change plus** : « Republier » garde le même.
- **Blocage** : un livre ne se publie (ni ne se republie) que si rien ne reste à faire (`scripts/blocages.py` : OCR tranché, mise en page relue, TEI à jour, aucune demande à Claude en attente, normalisation entièrement relue). La fiche donne la liste.
- **GitHub** : rien n'est committé ni envoyé ; c'est à faire à la main dans `../corpus-libelles`.

En ligne de commande : `.venv/bin/python scripts/publier.py --id <id> [--ustc N | --hors-ustc]`, `--liste`, `--catalogue`.

**Relectures** : les interfaces de décision (`decide.py` pour l'OCR, `decide_norm.py` pour la normalisation et les propositions de Claude) sont servies par le tableau lui-même, dans le même onglet, aux adresses `/livre/<id>/ocr/`, `/livre/<id>/norm/` et `/livre/<id>/claude/` : plus de serveur à part (ports 8765 et 8766), donc plus de page restée ouverte qui écrirait dans un autre livre. Une barre en haut ramène au tableau, ouvre la fiche du livre ou passe à la **relecture suivante** (la première de la pile « À vous », hors celle qu'on quitte). Deux livres peuvent être relus dans deux onglets. Si le tableau ne répond plus, la page prévient que rien n'a été enregistré. Les interfaces se lancent encore seules, sans le tableau : `decide.py --id <id>` (http://localhost:8765), `decide_norm.py --id <id> [--passe claude]` (http://localhost:8766).

**Avancement** : sous les pastilles d'un livre en cours, une petite barre montre l'étape en cours, son pourcentage et le temps restant estimé (survol : détail). Elle compte les images téléchargées, les pages OCRisées (journal), les pages relues par Qwen, les segments de normalisation relus ; pour la TEI, qui n'écrit rien en route, c'est une estimation (~7,5 s par page).

**Lien erroné du tableur** : quand un lien (souvent de réserve) donne un autre livre que la notice, le noter dans `data/liens_rejetes.tsv` (n° USTC, identifiant du scan, raison) ; la notice passe alors en « sans source IIIF ». Retirer aussi sa ligne de `data/manifests/index.tsv`, ou relancer `fetch_manifests.py`.

**Mise en page** (fiche du livre, bouton « Mise en page », adresse `/livre/<id>/page/`) : corrige les zones de l'OCR page par page, avec l'image à côté (`scripts/mise_en_page.py` et `mise_en_page.html`). On peut changer l'étiquette d'une zone (étiquettes du guide LADaS : `travail/biblio/fiche_zones.md`), couper une zone à une ligne (nouvelle strophe, nouveau paragraphe), isoler une ligne dans une nouvelle zone (note manuscrite, signature), déplacer une ligne vers une autre zone, fusionner une zone avec la précédente, ou la faire lire avant la précédente (lettrine, signature mal placée). La liste « Pages à vérifier » signale les lignes hors zone et les vers en retrait au milieu d'un bloc de vers. Chaque correction est inscrite dans `output/<id>/mise_en_page/decisions.jsonl` et rejouée si l'ALTO est régénéré ; « Annuler la dernière correction » rétablit la page d'avant. Ensuite, « Refaire la TEI » (le tableau le propose aussi dans la fiche).

**Demander à Claude** : bouton « Claude » sur la ligne d'un livre (passe complète, ou le point que vous précisez), « Demander à Claude (cette page) » dans la mise en page, « Doute : demander à Claude » sur un cas de la normalisation. Les demandes s'accumulent (pastille « Claude demandé ») ; dites ensuite à Claude « fais les demandes Claude ». Ses propositions de normalisation se tranchent comme celles de Qwen ; pour la mise en page, il corrige et vous vérifiez. Claude passe avant vous : le bouton en bout de ligne propose « Relecture par Claude » avant votre relecture de l'OCR, puis avant celle de la normalisation (« Relire », à côté, permet de s'en passer). Ses doutes sont des cas à trancher dans les interfaces, jamais seulement dans le chat.

**Envoyer le corpus** : après « Publier », une fenêtre propose d'envoyer le dépôt du corpus sur GitHub (commit des TEI et du catalogue, puis push ; tout autre fichier fait refuser l'envoi). Sinon, la pastille jaune « Corpus : à envoyer sur GitHub » de l'en-tête fait la même chose. Le site se relance ensuite à part (Actions → « Publier le site »).

**Ordre des relectures** : Qwen puis Claude → relecture de l'OCR (« Livre terminé ») → **mise en page** (« Mise en page terminée », qui envoie la TEI et la normalisation dans la file) → Qwen puis Claude → relecture de la normalisation → publication. Après une correction (transcription, zones), « Refaire la TEI » : seules les phrases changées reviennent à relire, et un livre déjà publié n'est republiable qu'ensuite. Relire les zones avant la TEI évite d'avoir à reprendre des segments déjà normalisés. Les livres passés en TEI avant cette étape sont notés « mise en page : avant cette étape ».

**Report des décisions de normalisation** : quand un passage est redécoupé (prose mise en vers, vers remis en prose, haut de page recollé au paragraphe précédent), ses segments changent et vos décisions ne retrouveraient plus leur texte. À chaque TEI refaite, `apply_norm.reporter` recompose, mot à mot, la normalisation de chaque nouveau segment dont tous les mots viennent d'anciens segments tranchés par vous (césures de fin de ligne recollées), et l'inscrit comme décision (`src: report`). Un nouveau segment qui touche un passage non tranché garde la normalisation automatique et repasse par la relecture.

**Écarter un livre** : le lien « écarter » d'un livre (raison facultative) le retire du corpus : il disparaît du tableau et `batch.py` ne le traite plus. La liste est dans `data/ecartes.tsv` ; le filtre « Écartés du corpus » les montre, avec un lien « réintégrer ». Rien n'est effacé du disque.

**File d'attente** : les calculs demandés depuis le tableau (« Traiter », « Refaire TEI », « Livre terminé » de `decide.py`) passent un par un, jamais deux OCR ou deux Qwen en même temps. Un calcul ne démarre que si aucun autre ne tourne, y compris ceux des lots de `lancer_lots.sh` ; les téléchargements ne comptent pas. La file s'affiche en haut de la page, chaque livre en attente peut en être retiré ou passer en tête (il démarre après le calcul en cours, sans l’interrompre), et un livre en cours de calcul a un lien « arrêter » (il reprendra où il en était). La file est gardée dans `logs/batch/file_attente.json` : arrêter le tableau la met en pause, le relancer la reprend.

Boutons généraux : **Lancer la chaîne** (= `lancer_lots.sh`, les lots déjà en route ne sont pas doublés) et **Tout arrêter** (vide la file ; les étapes interrompues reprendront au lancement suivant). Le tableau n'est qu'une façade : fermer la page ou arrêter `tableau.py` n'arrête aucun calcul.

## Traiter tout le corpus (par lots)

`scripts/batch.py` enchaîne, livre par livre, d'après `data/manifests/index.tsv` : `images` (téléchargement IIIF), `ocr`, `lettrines`, `qwen` (Qwen3.5), `archive` (OneDrive). Chaque étape faite est notée dans `output/<id>/etapes.json` : on peut arrêter et relancer à tout moment. Journaux par livre dans `logs/batch/`. Arrêt automatique sous 5 Go libres (15 Go pour les téléchargements).

Une seule commande lance toute la chaîne en tâche de fond (on peut fermer le terminal) :

```bash
zsh scripts/lancer_lots.sh
```

Elle lance quatre lots, les livres les plus courts d'abord :
- deux lots `images` (Internet Archive et BSB en parallèle) ;
- un lot `ocr,lettrines` ;
- un lot `qwen`.

Le lot `qwen` fait aussi la TEI normalisée (`tei`) et sa relecture par Qwen (`qwen_norm`), mais seulement pour les livres notés terminés par le bouton « Livre terminé » de `decide.py`. Sinon, ce bouton met la TEI et la relecture de la normalisation dans la file du tableau de bord (ou les lance lui-même si le tableau est fermé). Une nouvelle décision sur un livre terminé le rouvre : TEI et relecture de la normalisation seront refaites, Qwen ne relisant que les segments changés. Chaque lot prend les livres au fur et à mesure que le précédent les prépare. Tous s'arrêtent quand il n'y a plus rien à faire. Un lot déjà en cours n'est pas relancé. `zsh scripts/lancer_lots.sh ocr qwen` ne lance que ces lots.

```bash
.venv/bin/python scripts/batch.py --etat   # avancement, erreurs, disque, livres prêts à trancher
tail -f ../travail/logs/batch_ocr.log                 # suivre un lot (aussi batch_qwen.log, batch_images_IA.log…)
pkill -f scripts/batch.py                  # tout arrêter proprement ; l'étape en cours sera reprise
```

**Pages blanches** : on peut supprimer à la main l'image d'une page blanche (fichier `.jpg` dans `output/<id>/escriptorium/`), avant ou après l'OCR, pour gagner de la place. Penser à vider la Corbeille. La page n'est pas retéléchargée : `iiif.json` garde son lien IIIF, il ne faut pas y toucher. L'OCR lui donne un ALTO vide, la TEI garde son `<pb>` (numéro et lien IIIF), et l'export vers eScriptorium la laisse de côté.

Options de `batch.py` : `--steps`, `--ids a,b`, `--source IA|BSB`, `--ordre pages`, `--boucle`, `--limit N`, `--dry-run`. Les décisions (`decide.py`, `apply_decisions.py`) et la TEI (`make_tei.py`) se font ensuite livre par livre.

## Sauvegarde

Le tableau de bord sauvegarde chaque jour ce qui est irremplaçable vers OneDrive (`scripts/sauvegarder.py`), dans `<OneDrive>/github/e-schato_sauvegarde/`. Le dossier OneDrive se règle avec la variable `CHAINE_ONEDRIVE`, comme pour `archive_onedrive.sh`.
- `miroir/` : copie à jour où rien n'est jamais effacé. Elle contient les décisions de relecture, les propositions de Qwen et de Claude, les ALTO corrigés, les TEI, la mémoire, les listes de travail, les Excel, les documents, les essais, les données d'entraînement (images de lignes comprises) et le code de la chaîne et du site. Environ 150 Mo ; ensuite, seuls les fichiers modifiés sont recopiés.
- `instantanes/AAAA-MM-JJ.tar.gz` : une archive par jour du travail humain et du code, sans images (environ 0,5 Mo). Les 30 dernières sont gardées, pour revenir en arrière si un fichier est abîmé.

Les images des livres et les modèles ne sont pas sauvegardés : ils se retéléchargent. La pastille « Sauvegarde » du tableau donne l'heure de la dernière sauvegarde (rouge au-delà d'un jour ou en cas d'erreur) ; un clic la relance. La sauvegarde marche hors ligne : OneDrive envoie les fichiers quand le réseau revient. En ligne de commande : `.venv/bin/python scripts/sauvegarder.py [--forcer | --etat]`.

## Travailler sans Internet

Tout fonctionne sans réseau, sauf trois choses : le téléchargement des images, l'archivage sur OneDrive et la récolte des manifestes. Les modèles sont lus dans le cache local : `scripts/hors_ligne.py` coupe les appels à Hugging Face, et `.venv/bin/python scripts/hors_ligne.py` affiche l'état.

- **Avant de partir** (en ligne) : laisser tourner les lots `images` pour avoir le plus de livres possible sur le disque. `batch.py --etat` indique combien sont déjà là (ligne `images`).
- **Hors ligne** : la même commande, `zsh scripts/lancer_lots.sh`.
  - Les lots `ocr,lettrines` et `qwen` traitent les livres déjà téléchargés.
  - Les lots `images` attendent sans noter d'erreur. Ils reprennent seuls au retour du réseau tant que les autres lots tournent.
- **Mac branché sur secteur, capot ouvert.** `caffeinate` empêche la veille, sauf quand on ferme le capot. Capot fermé, tout est suspendu ; tout reprend à la réouverture.
- **Utilisables hors ligne** :
  - les interfaces `decide.py` et `decide_norm.py` ;
  - `apply_decisions.py`, `make_tei.py` (normalisation comprise), `qwen_norm.py`, `apply_norm.py`.

  Les `<pb>` de la TEI pointent vers les images IIIF en ligne : les liens ne s'ouvrent qu'avec Internet, mais la TEI se génère sans réseau.
- **De retour en ligne** :
  - relancer `zsh scripts/lancer_lots.sh` si les lots se sont arrêtés ;
  - archiver les livres finis sur OneDrive pour libérer le disque : `zsh scripts/archive_onedrive.sh <id>`.

## Traiter un document

Depuis IIIF (Internet Archive, BSB) — à préférer :

```bash
.venv/bin/python scripts/ocr_pipeline.py --iiif --id contrelesfausses00unse
```

Depuis un PDF :

```bash
curl -L -o data/pdf/histoireampleett00lach.pdf https://archive.org/download/histoireampleett00lach/histoireampleett00lach.pdf
.venv/bin/python scripts/ocr_pipeline.py data/pdf/histoireampleett00lach.pdf --id histoireampleett00lach
.venv/bin/python scripts/fix_dropcaps.py --id histoireampleett00lach
.venv/bin/python scripts/qwen_check.py --id histoireampleett00lach --model qwen3.5 --pages 1-114
.venv/bin/python scripts/decide.py --id histoireampleett00lach          # trancher ; bouton « Appliquer » = report dans l'ALTO
.venv/bin/python scripts/make_tei.py --id histoireampleett00lach
.venv/bin/python scripts/make_zip.py --id histoireampleett00lach   # au moment d'importer dans eScriptorium
```

Après la TEI, correction de la normalisation :

```bash
.venv/bin/python scripts/qwen_norm.py --id histoireampleett00lach     # relecture des <reg> par Qwen3.5 (texte seul)
.venv/bin/python scripts/decide_norm.py --id histoireampleett00lach   # sans le tableau : http://localhost:8766, mêmes touches (O = garder M2M100)
.venv/bin/python scripts/apply_norm.py --id histoireampleett00lach    # report dans les <reg> (refait à chaque make_tei.py)
```

Dans `decide_norm.py`, le bouton « Livre terminé » reporte les décisions dans la TEI et note la normalisation comme tranchée (`tranche_norm` dans `etapes.json`). Tant qu'il n'a pas été cliqué, le tableau de bord laisse le livre « à vous » et sa pastille montre l'avancement : cas tranchés par vous / cas à trancher par vous (les cas tranchés d'office par la mémoire ne comptent pas). Une nouvelle décision rouvre le livre ; une nouvelle décision OCR aussi.

**Propagation de vos corrections (contrôlée).** Quand vous avez corrigé un mot (accepté ou édité) et ne l'avez jamais refusé, l'interface le propose aussi dans les segments que vous n'avez pas encore vus : segments où Qwen n'a rien proposé, ou écartés d'office. Ces cas sont libellés « Proposition (vos corrections, propagées) » et ne sont jamais tranchés d'office : vous les validez un par un. Pour éviter les faux amis, la propagation laisse de côté les mots de 3 lettres ou moins (« à » → « a » vaut pour le latin, pas pour le français), les simples changements de casse, les retours à la graphie d'origine, et toute correction que le texte d'origine du segment n'appuie pas (« devant » → « dûment » ne se propage pas là où l'original a « deuant »). Si de nouvelles propositions apparaissent pour un livre déjà terminé, sa pastille passe au jaune (« +n ») et « Trancher norm. » redevient le bouton principal.

**Exemples pour Qwen (essai, pas encore dans la chaîne).** `scripts/exemples_norm.py` choisit, pour chaque segment, au plus 4 normalisations déjà validées qui contiennent ses mots rares (vos décisions d'abord, puis le corpus FreEMnorm, textes d'avant 1630 favorisés) et un glossaire de 8 mots au plus (normalisations attestées, alignées mot à mot) ; `qwen_norm.py --exemples` les insère dans la consigne. M2M100 a déjà appris sur FreEMnorm, mais Qwen jamais : les exemples doivent lui apprendre la norme (ce qu'on modernise, ce qu'on garde), pas la langue. L'essai `scripts/essai_exemples_norm.py` fait relire avec exemples 50 segments que vous avez tranchés et 10 segments de livres terminés où Qwen recopiait M2M100, sans rien modifier dans les livres ; les exemples ne viennent jamais du livre du segment. Il passe par la file du tableau de bord (« La machine » : « mettre dans la file », ≈ 10 à 15 min) ; comparaison sur http://localhost:8760/essai/exemples-norm (Qwen sans exemples, avec exemples, votre texte ; un exemple presque identique au segment, venu d'un livre jumeau, est signalé). Test de la sélection, sans Qwen : `.venv/bin/python scripts/exemples_norm.py "<texte ancien>"`.

**Passe Claude, à la demande seulement.** Rien d'automatique : quand vous le souhaitez, pour un livre donné :

```bash
.venv/bin/python scripts/claude_norm.py export --id <id>    # écrit output/<id>/norm/pour_claude.tsv
```

puis demander à Claude, dans une session Claude Code : « fais une passe de normalisation sur <id> ». Plus simple : depuis le tableau de bord, lien « demander une passe Claude » (fait l'export et note le livre dans `data/passes_claude.tsv`, pastille orange « Cl ? »), puis dire à Claude « fais les passes Claude demandées ». Pastille « Cl » : en pointillés = pas demandée ; orange « Cl ? » = demandée, en attente de Claude ; violet « Cl n » = n propositions à trancher ; vert = toutes tranchées. Filtre « Passe Claude demandée ou à trancher ». Claude écrit ses propositions dans `output/<id>/norm/claude_propositions.tsv` (seg_id, proposition, remarque) et les importe (`claude_norm.py import --id <id>`, qui produit `norm/claude.jsonl`). Le tableau de bord montre alors une pastille « Cl n » et un bouton « Passe Claude » qui ouvre la même interface (`decide_norm.py --passe claude`) : texte actuel au-dessus, proposition de Claude en dessous, avec sa remarque. Rien n'entre dans la TEI sans votre décision ; « Livre terminé » reporte. Les décisions de cette passe portent `"passe": "claude"`. Cette passe demande Internet et coûte des jetons : à réserver à quelques livres (contrôle de qualité), ce qui doit être signalé dans la description de la méthode.

**Fausse ligne (erreur de détection)** : dans `decide.py`, touche **S** ou bouton « Supprimer la ligne » pour une ligne qui n'est pas du texte (ornement, tache, texte de la page d'en face…). Au report (« Appliquer à l'ALTO » ou « Livre terminé »), la ligne est retirée de l'ALTO, donc de la TEI. C'est réversible : une autre décision sur la même ligne la rétablit (la page est reprise depuis `alto_raw/`). Ces décisions n'alimentent ni la mémoire ni les exemples d'entraînement.

Dans `decide.py`, recharger la page fait apparaître les lignes relues par Qwen depuis le lancement, et le bouton « Appliquer à l'ALTO ce qui est tranché » remplace `apply_decisions.py`. On peut appuyer autant de fois qu'on veut.

Dans la TEI, `<pb>` porte `@n` (n° de page), `@facs` (image IIIF en ligne, sinon fichier local) et `@corresp` (identifiant IIIF de la page). Options utiles : `--pages 1-10` et `--device cpu` (OCR), `--norm none|marian|m2m|both` (TEI).

## Tests et contrôle avant de committer

Chaque problème rencontré sur le corpus devient un test (date et livre en commentaire) :

- `tests/test_regressions.py` : découpage en segments, rattachement des décisions, lignes d'une phrase ;
- `vendor/LADAS2TEI/tests/test_structure.py` : structure produite par LADAS2TEI (sauts de page, zones) ;
- `../site/tests/test_rendu.py` : ce que chaque vue du site affiche ou masque.

```
.venv/bin/python -m pytest -q tests vendor/LADAS2TEI/tests
(cd ../site && ../chaine/.venv/bin/python -m pytest -q tests)
```

Les tests de la chaîne travaillent dans un dossier temporaire : ils ne touchent jamais `travail/`.
Avant de committer un changement de LADAS2TEI ou de `tei_segments.py`, lancer aussi
`.venv/bin/python scripts/controle_corpus.py` : il reconstruit chaque TEI en mémoire, sans rien écrire, et
signale les pages dans le désordre, les décisions de normalisation qui perdraient leur segment, les blocs
non segmentés et les césures mal recollées.
