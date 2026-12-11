"""Un test par problème rencontré (date et livre en commentaire), pour ne pas le réintroduire."""
import json

from lxml import etree as ET

from chemins import OUTPUT
from tei_segments import segment_tree, T, plain, MARK
from qwen_norm import orig_text

TEI_NS = "http://www.tei-c.org/ns/1.0"
XID = "{http://www.w3.org/XML/1998/namespace}id"


def tei(body: str):
    return ET.fromstring(f'<TEI xmlns="{TEI_NS}"><text><body><div>{body}</div></body></text></TEI>')


def segs(body: str, doc="d"):
    root = tei(body)
    segment_tree(root, doc, None)
    return root, [orig_text(s) for s in root.iter(T("seg"))]


# ---------------------------------------------------------------- découpage en segments

def test_saut_de_page_ne_coupe_pas_la_phrase():
    # 2026-12-10, Brief discours (ustc-4022) : « …pour autre <pb/> païs que pour Irlande. » coupé en deux,
    # décision perdue et « Irlandais » faux
    _, s = segs('<p><lb/>ce fuſt pour autre<pb n="3"/><lb/>païs que pour Irlande. Or ledit Capitaine</p>')
    assert s[0] == "ce fuſt pour autre païs que pour Irlande."


def test_titre_courant_et_reclame_dans_le_paragraphe():
    # 2026-12-10 : LADAS2TEI pose fw et pb dans le paragraphe qui continue ; il doit rester segmenté,
    # et le texte du fw rester hors de la phrase
    root, s = segs('<p><lb/>il ſe fortifie¬<fw type="quiremarks"><lb/>A ij</fw><pb n="4"/>'
                   '<fw type="runningTitle"><lb/>DE L’AN LXXXVII.</fw><lb/>roit en la ville.</p>')
    assert s == ["il ſe fortifieroit en la ville."]
    assert root.find(f".//{{{TEI_NS}}}fw").getparent().tag == T("orig")  # gardé, pas jeté


def test_tampon_dans_le_paragraphe():
    # 2026-12-10, Brief discours : tampon « 6 » au bas de la page 2, au milieu du paragraphe
    _, s = segs('<p><lb/>pour autre<stamp><lb/>6</stamp><pb n="3"/><lb/>païs.</p>')
    assert s == ["pour autre païs."]


def test_pb_en_fin_de_paragraphe_conserve():
    root, _ = segs('<p><lb/>Fin du texte.<pb n="2"/></p>')
    assert root.find(f".//{{{TEI_NS}}}pb") is not None


def test_point_suivi_de_minuscule_ou_initiale_ne_coupe_pas():
    _, s = segs('<p><lb/>Par M. de Guise, il dit. et puis. Ensuite vint S. Denis. Fin.</p>')
    assert s == ["Par M. de Guise, il dit. et puis.", "Ensuite vint S. Denis.", "Fin."]


def test_cesure_recollee():
    m = ET.Element("lb")
    assert plain(f"fortifie¬{MARK}roit", [m]) == "fortifieroit"
    assert plain(f"ville{MARK}de Rome", [m]) == "ville de Rome"
    # 2026-12-10 : césure au saut de page (¬ <pb/> <lb/>) : « pau ure », « Re ligion » envoyés à Qwen
    assert plain(f"pau¬{MARK}{MARK} {MARK}ure", [m, m, m]) == "pauure"


# ---------------------------------------------------------------- rattachement des décisions

def _ecrire(doc, name, rows):
    p = OUTPUT / doc / "norm" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return p


def test_rattacher_apres_correction_ocr():
    # 2026-12-09 : une correction de transcription (« ayat » → « ayãt ») ne doit pas perdre la décision ;
    # phrase longue : difflib sans autojunk
    from apply_norm import rattacher
    doc = "ratt"
    long = "Et ledit ſieur " + "a dit qu'il " * 30
    old = tei(f'<p><seg xml:id="{doc}_s1"><orig>{long}ayat fait.</orig></seg></p>')
    new = tei(f'<p><seg xml:id="{doc}_s1"><orig>{long}ayãt fait.</orig></seg></p>')
    p = _ecrire(doc, "decisions.jsonl", [{"key": f"{long}ayat fait.", "decision": "accept", "text": "x"}])
    assert rattacher(old, new, doc) == 1
    assert json.loads(p.read_text())["key"] == f"{long}ayãt fait."


def test_rattacher_ne_touche_pas_un_texte_tres_different():
    from apply_norm import rattacher
    doc = "ratt2"
    old = tei(f'<p><seg xml:id="{doc}_s1"><orig>Le Roy eſt mort.</orig></seg></p>')
    new = tei(f'<p><seg xml:id="{doc}_s1"><orig>Vne autre phraſe.</orig></seg></p>')
    _ecrire(doc, "decisions.jsonl", [{"key": "Le Roy eſt mort.", "decision": "accept", "text": "x"}])
    assert rattacher(old, new, doc) == 0


# ---------------------------------------------------------------- lignes d'une phrase (images)

ALTO = "http://www.loc.gov/standards/alto/ns-v4#"


def _livre(doc, lignes, tei_body):
    d = OUTPUT / doc
    (d / "escriptorium").mkdir(parents=True, exist_ok=True)
    tl = "".join(f'<TextLine ID="l{i}" HPOS="0" VPOS="{i*40}" WIDTH="500" HEIGHT="30">'
                 f'<String CONTENT="{t}"/></TextLine>' for i, t in enumerate(lignes))
    (d / "escriptorium" / f"{doc}_page_001.xml").write_text(
        f'<alto xmlns="{ALTO}"><Layout><Page><PrintSpace><TextBlock>{tl}</TextBlock>'
        f'</PrintSpace></Page></Layout></alto>', encoding="utf-8")
    root = tei(tei_body)
    segment_tree(root, doc, None)
    ET.ElementTree(root).write(str(d / f"{doc}.tei.xml"), encoding="utf-8")


def test_mot_rejete_seul_a_la_ligne():
    # 2026-12-09, Mélusine : « membre » seul à la ligne était retrouvé dans la ligne du dessus
    from transcription import segment_lines
    doc = "membre"
    _livre(doc, ["N'eſt ce pas grand fureur quand membre contre", "membre"],
           "<p><lb/>N'eſt ce pas grand fureur quand membre contre<lb/>membre</p>")
    (lignes,) = segment_lines(doc).values()
    assert [l["id"] for l in lignes] == ["l0", "l1"]


def test_lignes_retrouvees_avec_accents_decomposes():
    # 2026-12-09 : « é » décomposé dans l'OCR, précomposé ailleurs
    from transcription import _n
    assert _n("été") == _n("été")


def test_fragments_sans_titre_courant():
    from transcription import _fragments
    root, _ = segs('<p><lb/>il ſe fortifieroit et<fw type="runningTitle"><lb/>DE L’AN LXXXVII.</fw>'
                   '<lb/>auſſi en la ville.</p>')
    frs = _fragments(next(root.iter(T("seg"))))
    assert not any("LXXXVII" in f for f in frs)


# ---------------------------------------------------------------- exemples d'entraînement OCR

def test_ligne_incomplete_hors_des_exemples():
    # 2026-12-10, Nouvelle de la venue p. 5 : ligne coupée par la numérisation, transcrite en partie
    from decide import ecrire_exemples, TRAIN
    doc = "exemples"
    p = OUTPUT / doc / "qwen" / "decisions.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"line_id": "l1", "page": 1, "decision": "edit", "ocr": "x", "text": "beau frere commença",
                             "exemple": False}) + "\n", encoding="utf-8")
    (TRAIN / doc).mkdir(parents=True, exist_ok=True)
    (TRAIN / doc / "l1.jpg").write_bytes(b"x")
    assert ecrire_exemples(doc, p) == 0
    assert not (TRAIN / doc / "l1.jpg").exists()


# ---------------------------------------------------------------- publication

def test_identifiant_hors_ustc():
    # 2026-12-10 : projet renommé e-schato, préfixe eschato- (8 caractères, plus 7)
    from publier import prochain_hors_ustc
    assert prochain_hors_ustc(["ustc-3853"]) == "eschato-0001"
    assert prochain_hors_ustc(["ustc-3853", "eschato-0009", "eschato-0012"]) == "eschato-0013"


# ---------------------------------------------------------------- contrôle du corpus

def test_phrase_redecoupee_en_vers_couverte():
    # 2026-12-10, Mélusine : passage reclassé en vers, la décision de la phrase reportée vers par vers
    from controle_corpus import textes_decides
    dec = {"Apres que Raymondin": {"decision": "edit"}, "De Geoffroy": {"decision": "edit"},
           "Autre vers": {"decision": "auto_accept"}}
    couvert = textes_decides(["Apres que Raymondin", "De Geoffroy", "Autre vers"], dec)
    assert couvert == ["Apres que Raymondin De Geoffroy"]
    assert any("Apres que Raymondin De Geoffroy" in c for c in couvert)
    assert not any("De Geoffroy Autre vers" in c for c in couvert)


def test_vers_en_retrait_signales():
    # 2026-12-10, Mélusine : « Il ne m'eut ſi toſt fait… » en retrait = nouvelle strophe non découpée
    from controle_corpus import retraits
    lignes = [(87, 56, "Le meffait de Geoffroy"), (86, 106, "Il m'appelle Serpente"), (86, 157, "Par vn fatal"),
              (125, 203, "Il ne m'eut ſi toſt fait"), (90, 257, "Que ie ne tombe"), (87, 309, "Sans mouuement"),
              (130, 355, "membre"), (92, 400, "Ha, dis-ie")]
    assert retraits(lignes) == [3]          # « membre » : fin de vers reportée, minuscule
    assert retraits(lignes, [(190, 215)]) == []  # à côté d'une lettrine
    assert retraits([(130, 0, "Premier"), (90, 50, "Deux"), (91, 100, "Trois")]) == []  # première ligne


def test_ligne_a_cesure_couverte_par_la_phrase():
    # 2026-12-10, Brief discours p. 4 : vers → prose, « faire proſpe¬ » recollé en « proſperer »
    from controle_corpus import sans_cesure
    assert sans_cesure("auancer & faire proſpe¬") in sans_cesure("ils puiſſent auancer & faire proſperer les")


def test_passage_deplace_depuis_la_publication():
    # 2026-12-10, Montalte p. 3 : zone sans cadre lue en haut de page, « ſono paſſati… vita. » ne se recollait
    # plus à la fin de la page 2 et passait plus loin ; la TEI de travail refaite ne permettait plus de le voir
    from controle_corpus import comparer, mots
    publie = mots(["Francia, & ſono paſſati con eterna laude à miglior vita.", "Ma perche S. S^tà deſidera in e¬ ſtremo"])
    nouveau = mots(["Francia, &", "Ma perche S. S^tà deſidera in eſtremo ſono paſſati con eterna laude à miglior vita."])
    dep, autres = comparer(publie, nouveau)
    # deux passages qui échangent leur place : l'un ou l'autre est dit « déplacé »
    assert len(dep) == 1 and dep[0] in ("ſono paſſati con eterna laude à miglior vita.",
                                        "Ma perche S. S^tà deſidera in eſtremo")
    assert autres == []
    dep, autres = comparer(mots(["Il ſtaua qui vn gran"]), mots(["Si ſtaua qui vn gran"]))  # correction d'OCR
    assert dep == [] and autres == ["« Il » → « Si »"]


def test_passe_claude_seg_id_en_double(tmp_path, monkeypatch):
    # 2026-12-10, ordonnanceduroyp00fran_0 : texte redécoupé, s21 désignait « SCAVOIR FAISONS… » et « SI DONNONS… » ;
    # la proposition pour l'un serait allée à l'autre. La colonne origine départage.
    import claude_norm
    segs = [{"seg_id": "x_s21", "orig": "SCAVOIR FAISONS", "actuel": "SCAVOIR FAISONS"},
            {"seg_id": "x_s21", "orig": "SI DONNONS", "actuel": "SI DONNONS"}]
    monkeypatch.setattr(claude_norm, "current_text", lambda d: segs)
    monkeypatch.setattr(claude_norm, "OUTPUT", tmp_path)
    monkeypatch.setattr(claude_norm, "set_request", lambda d, on: None)
    import decide_norm
    monkeypatch.setattr(decide_norm, "write_etat", lambda *a, **k: None)
    n = tmp_path / "x" / "norm"
    n.mkdir(parents=True)
    (n / "claude_propositions.tsv").write_text("seg_id\torigine\tproposition\tremarque\nx_s21\tSCAVOIR FAISONS\tSAVOIR FAISONS\t\n"
                                               "x_s21\t\tSI DONNONS !\t\n", encoding="utf-8")
    nb, problemes = claude_norm.import_("x")
    assert nb == 1 and problemes == ["x_s21 : segment ambigu (ajouter la colonne origine)"]
    import json
    r = json.loads((n / "claude.jsonl").read_text(encoding="utf-8"))
    assert r["orig"] == "SCAVOIR FAISONS" and r["proposal"] == "SAVOIR FAISONS"


def test_demandes_claude_avec_precisions(tmp_path, monkeypatch):
    # 2026-12-10 : demander à Claude depuis une page, un segment ou le tableau (passe complète)
    import claude_norm
    monkeypatch.setattr(claude_norm, "REQUESTS", tmp_path / "passes_claude.tsv")
    claude_norm.set_request("x", True)
    assert claude_norm.precisions() == {"x": []}  # passe complète
    claude_norm.set_request("x", True, "mise en page p. 3 : lettrine | ordre ?")
    claude_norm.set_request("x", True, "mise en page p. 3 : lettrine / ordre ?")  # déjà noté
    claude_norm.set_request("y", True, "normalisation s21 : Roi ou Reine ?")
    assert claude_norm.precisions() == {"x": ["mise en page p. 3 : lettrine / ordre ?"], "y": ["normalisation s21 : Roi ou Reine ?"]}
    claude_norm.set_request("x", False)
    assert list(claude_norm.requests()) == ["y"]


def test_script_des_pages_sans_chaine_coupee():
    # 2026-12-10 : un « \n » mal échappé dans PAGE (chaîne Python non brute) coupait une chaîne JS en deux
    # lignes : SyntaxError, relecture de la normalisation et propositions de Claude affichées vides
    import re
    import decide_norm
    js = re.search(r"<script>(.*)</script>", decide_norm.PAGE, re.S).group(1)
    for n, ligne in enumerate(js.splitlines(), 1):
        sans = re.sub(r"\\.", "", ligne)  # caractères échappés
        sans = re.sub(r"`[^`]*`", "", sans)  # gabarits sur une ligne
        sans = re.sub(r'"[^"]*"', "", sans)
        assert sans.count("'") % 2 == 0, f"ligne {n} du script : apostrophe non refermée : {ligne[:80]}"


def test_envoi_du_corpus(tmp_path):
    # 2026-12-10 : bouton « envoyer sur GitHub » après « Publier » ; seuls les TEI et le catalogue partent
    import subprocess
    import pytest
    import publier
    g = lambda *a, cwd=None: subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, check=True)
    g("init", "-q", "--bare", str(tmp_path / "distant.git"))
    g("clone", "-q", str(tmp_path / "distant.git"), str(tmp_path / "corpus"))
    c = tmp_path / "corpus"
    g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "départ", cwd=c)
    g("push", "-q", "-u", "origin", "HEAD", cwd=c)
    g("config", "user.name", "t", cwd=c); g("config", "user.email", "t@t", cwd=c)
    (c / "tei").mkdir()
    (c / "tei" / "eschato-0009.xml").write_text("<TEI/>", encoding="utf-8")
    (c / "catalogue.csv").write_text("id\n", encoding="utf-8")
    assert len(publier.a_envoyer(c)["fichiers"]) == 2
    publier.envoyer(c)
    assert publier.a_envoyer(c) == {"fichiers": [], "commits": 0}
    log = g("--git-dir", str(tmp_path / "distant.git"), "log", "--oneline").stdout
    assert "Publication : eschato-0009" in log
    (c / "notices_choisies.tsv").write_text("x", encoding="utf-8")  # fichier interne : jamais envoyé
    with pytest.raises(publier.Refus):
        publier.envoyer(c)


def test_page_de_titre_normalisee_ligne_par_ligne():
    # 2026-12-10 (décision S. Gabay) : la page de titre est normalisée, un segment par ligne imprimée ;
    # un mot coupé en fin de ligne reste en un segment
    from lxml import etree
    from tei_segments import segment_tree, T
    from qwen_norm import orig_text
    tei = "http://www.tei-c.org/ns/1.0"
    root = etree.fromstring(f'''<TEI xmlns="{tei}"><text><body><div type="titlePage"><ab><lb/>DECLARA-<lb/>TION DV ROY<lb/>A PARIS,<lb/>M. D. LXIIII.</ab></div>
<div><p><lb/>Le Roy veut. Et ordonne.</p></div></body></text></TEI>''')
    segment_tree(root, "x", None)
    titre = [orig_text(s) for s in root.find(f".//{{{tei}}}ab").iter(T("seg"))]
    assert titre == ["DECLARATION DV ROY", "A PARIS,", "M. D. LXIIII."]
    assert [orig_text(s) for s in root.find(f".//{{{tei}}}p").iter(T("seg"))] == ["Le Roy veut.", "Et ordonne."]


def test_images_des_lignes_lues_dans_un_autre_ordre():
    # 2026-12-10, Complaincte : l'ordre de lecture (colonnes corrigées) n'est plus celui des lignes de l'ALTO ;
    # la moitié des segments n'avait plus d'image de ligne
    from transcription import segment_lines
    doc = "ordre_change"
    pieds = [f"Vers numero {i} du bas de la page." for i in range(70)]
    _livre(doc, pieds + ["PAIX EN TETE DE PAGE."],
           "<head><lb/>PAIX EN TETE DE PAGE.</head><p>" + "".join(f"<lb/>{v}" for v in pieds) + "</p>")
    lignes = segment_lines(doc)
    assert all(lignes.values()), [k for k, v in lignes.items() if not v]


def test_exemples_refaits_apres_correction():
    """Image redécoupée si le cadre de la ligne change ; plus d'exemple sur un texte d'origine remplacé."""
    import json
    from PIL import Image
    import decide, decide_norm, exemples
    from chemins import OUTPUT
    doc = "essai-exemples-refaits"
    esc, q, norm_ = OUTPUT / doc / "escriptorium", OUTPUT / doc / "qwen", OUTPUT / doc / "norm"
    for p in (esc, q, norm_):
        p.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (600, 300), "white").save(esc / f"{doc}_page_001.jpg")
    xml = esc / f"{doc}_page_001.xml"

    def alto(w):
        xml.write_text(f'''<alto xmlns="http://www.loc.gov/standards/alto/ns-v4#"><Description><sourceImageInformation>
<fileName>{doc}_page_001.jpg</fileName></sourceImageInformation></Description><Layout><Page WIDTH="600" HEIGHT="300"><PrintSpace>
<TextBlock ID="b"><TextLine ID="l1" HPOS="50" VPOS="50" WIDTH="{w}" HEIGHT="60"><String CONTENT="toutes" HPOS="50" VPOS="50" WIDTH="{w}" HEIGHT="60" WC="1"/></TextLine></TextBlock>
</PrintSpace></Page></Layout></alto>''', encoding="utf-8")

    def tei(orig):
        (OUTPUT / doc / f"{doc}.tei.xml").write_text(f'<TEI xmlns="http://www.tei-c.org/ns/1.0"><text><body><p><seg>'
                                                     f'<orig>{orig}</orig><reg>toutes</reg></seg></p></body></text></TEI>', encoding="utf-8")
    (q / "decisions.jsonl").write_text(json.dumps({"line_id": "l1", "page": 1, "decision": "edit", "ocr": "toures",
                                                   "text": "toutes", "pairs": []}) + "\n", encoding="utf-8")
    (norm_ / "decisions.jsonl").write_text("".join(json.dumps({"key": k, "seg_id": "s1", "decision": "edit", "base": k,
                                                   "text": "toutes", "pairs": []}) + "\n" for k in ("toures", "toutes")), encoding="utf-8")
    sources = lambda: [r["source"] for r in map(json.loads, (decide_norm.TRAIN / "segments.jsonl").open(encoding="utf-8")) if r["doc_id"] == doc]
    img = decide.TRAIN / doc / "l1.jpg"

    alto(100), tei("toures")
    assert exemples.rafraichir(doc) == (1, 1) and sources() == ["toures"]
    avant = Image.open(img).size
    alto(300), tei("toutes")  # cadre agrandi, transcription corrigée
    assert exemples.rafraichir(doc) == (1, 1) and sources() == ["toutes"]
    assert Image.open(img).size[0] == avant[0] + 200
    (esc / f"{doc}_page_001.jpg").unlink()  # page archivée : l'image de la ligne reste
    alto(100)
    assert exemples.rafraichir(doc)[0] == 1 and Image.open(img).size[0] == avant[0] + 200
