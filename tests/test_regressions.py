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


def test_relecture_ocr_toute_tranchee_ne_rouvre_pas_la_premiere_ligne():
    """Tout tranché sans « Livre terminé » : l'interface se rouvrait sur la première ligne, comme si rien
    n'était fait (2026-12-11). Elle montre un écran de fin, et le tableau dit « Terminer l'OCR »."""
    import decide
    import tableau
    assert 'id="fini"' in decide.PAGE and 'id="finir"' in decide.PAGE
    assert "$('cas').hidden=true;$('fini').hidden=false" in decide.PAGE
    assert "Terminer l'OCR" in tableau.PAGE
    # les raccourcis ne doivent pas écraser l'action de « Livre terminé » (bouton sans data-k)
    assert "querySelectorAll('.btns button')" not in decide.PAGE


def test_aucune_fenetre_du_navigateur():
    """« Livre terminé » ne faisait rien dans le navigateur intégré : confirm() n'y est pas affiché et répond
    « Annuler » (2026-12-11). Les interfaces passent par les fenêtres de dialogues.py."""
    import re
    from pathlib import Path
    import decide
    import decide_norm
    import mise_en_page
    import tableau
    scripts = Path(decide.__file__).parent
    for f in list(scripts.glob("*.py")) + list(scripts.rglob("*.html")) + list(scripts.rglob("*.js")):
        if f.name != "dialogues.py":
            assert not re.search(r"\b(confirm|prompt|alert)\(", f.read_text(encoding="utf-8")), f.name
    for page in (decide.PAGE, decide_norm.PAGE, mise_en_page.PAGE, tableau.PAGE):
        assert page.index("const confirmer=") < page.index("await confirmer(")


def test_cadre_de_zone_corrige_et_rejoue(tmp_path, monkeypatch):
    """Zones qui se chevauchent (Histoire ample, 2026-12-11) : le cadre corrigé survit à une page régénérée,
    mais ne revient pas s'il a été refait depuis par une autre correction."""
    import mise_en_page as M
    monkeypatch.setattr(M, "OUTPUT", tmp_path)
    monkeypatch.setattr(M, "_a_refaire", lambda d: None)
    brut = ('<alto xmlns="http://www.loc.gov/standards/alto/ns-v4#"><Tags/><Layout><Page WIDTH="900" HEIGHT="900">'
            '<PrintSpace><TextBlock ID="a" HPOS="0" VPOS="0" WIDTH="100" HEIGHT="500">'
            '<Shape><Polygon POINTS="0 0 0 500 100 500 100 0"/></Shape>'
            '<TextLine ID="l1" HPOS="0" VPOS="10" WIDTH="100" HEIGHT="50"/></TextBlock>'
            '<TextBlock ID="b" HPOS="0" VPOS="200" WIDTH="100" HEIGHT="300">'
            '<TextLine ID="l2" HPOS="0" VPOS="200" WIDTH="100" HEIGHT="50"/>'
            '<TextLine ID="l3" HPOS="0" VPOS="300" WIDTH="100" HEIGHT="50"/></TextBlock>'
            '</PrintSpace></Page></Layout></alto>')
    p = M.page_path("d", 1)
    p.parent.mkdir(parents=True)
    p.write_text(brut, encoding="utf-8")

    def cadre_de(i):
        b = M._blocs(M.etree.parse(str(p)))[i]
        assert b.find(f"{M.ALTO}Shape") is None
        return [int(b.get(k)) for k in ("HPOS", "VPOS", "WIDTH", "HEIGHT")]

    assert M.faire("d", {"op": "cadre", "bloc": "a", "box": [0, 0, 100, 190], "page": 1})
    assert not M.faire("d", {"op": "cadre", "bloc": "a", "box": [0, 0, 100, 190], "page": 1})
    assert cadre_de("a") == [0, 0, 100, 190]
    p.write_text(brut, encoding="utf-8")
    M.rejouer("d")
    assert cadre_de("a") == [0, 0, 100, 190]
    M.faire("d", {"op": "deplacer", "ligne": "l2", "vers": "a", "page": 1})
    attendu = cadre_de("a")
    assert attendu == [0, 10, 100, 240]
    M.rejouer("d")
    assert cadre_de("a") == attendu


def test_decision_rattachee_meme_si_les_numeros_ont_change():
    """2026-12-11 : mise en page et OCR corrigés ensemble ; le xml:id décalé ne doit pas faire perdre la décision."""
    from apply_norm import correspondances
    a, b = "qui ont fort fatigué les Reiftres: pour ce", "Et toute autre choſe que cela"
    old = {"s1": a, "s2": b}
    new = {"s1": "THE NEWBERRY", "s2": a.replace("Reiftres", "Reiſtres"), "s3": b}
    assert correspondances(old, new, {a, b}) == {a: new["s2"]}
    assert correspondances(old, {"s1": "tout à fait autre", "s3": b}, {a, b}) == {}


def test_lignes_cote_a_cote_rangees_de_gauche_a_droite():
    """2026-12-11 : « Signé, » (VPOS 1498) et « TARDIEV. » (VPOS 1497) : le pixel d'écart inversait les deux."""
    from lxml import etree
    from mise_en_page import ALTO, _ranger
    def ligne(i, x, y):
        return etree.Element(f"{ALTO}TextLine", ID=i, HPOS=str(x), VPOS=str(y), WIDTH="220", HEIGHT="100")
    a, b = etree.Element(f"{ALTO}TextBlock"), etree.Element(f"{ALTO}TextBlock")
    a.append(ligne("signe", 275, 1498)), b.append(ligne("nom", 694, 1497))
    _ranger(a, b[0])
    assert [l.get("ID") for l in a] == ["signe", "nom"]


def test_note_manuscrite_dans_un_paragraphe_hors_du_texte_a_normaliser():
    """2026-12-11 : le folio manuscrit « 338 », au saut de page, coupait la phrase ; il la suit, hors du texte."""
    from lxml import etree
    from tei_segments import T, segment_tree
    from transcription import _fragments
    r = etree.fromstring('<TEI xmlns="http://www.tei-c.org/ns/1.0"><text><body><p><lb/>noſtredicte ville de Char¬'
                         '<pb/><note type="handwritten"><lb/>338</note><lb/>tres, en icelle</p></body></text></TEI>')
    lus = []
    segment_tree(r, "x", lambda ts: lus.extend(ts) or [(t, None) for t in ts])
    assert lus == ["noſtredicte ville de Chartres, en icelle"]
    assert _fragments(r.find(f".//{T('seg')}")) == ["noſtredicte ville de Char¬", "tres, en icelle"]


# --- ordre de la chaîne : rien ne se publie sans avoir été relu (2026-12-11) ---

def _livre_relu(tmp_path, monkeypatch, segs, qwen, decisions=(), fait=("tranche", "mise_en_page", "tei", "qwen_norm", "tranche_norm")):
    import blocages, batch, claude_norm, decide_norm, qwen_norm
    for m in (blocages, batch, claude_norm, decide_norm):
        monkeypatch.setattr(m, "OUTPUT", tmp_path)
    monkeypatch.setattr(claude_norm, "REQUESTS", tmp_path / "passes_claude.tsv")
    monkeypatch.setattr(decide_norm, "_memory", lambda: None)
    (tmp_path / "x" / "norm").mkdir(parents=True)
    corps = "".join(f'<p><s><seg xml:id="x_s{i}"><orig>{o}</orig><reg>{r}</reg></seg></s></p>' for i, (o, r) in enumerate(segs))
    (tmp_path / "x" / "x.tei.xml").write_text(
        f'<TEI xmlns="http://www.tei-c.org/ns/1.0"><text><body>{corps}</body></text></TEI>', encoding="utf-8")
    ecrire = lambda f, rows: (tmp_path / "x" / "norm" / f).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    ecrire("qwen.jsonl", qwen)
    ecrire("decisions.jsonl", decisions)
    batch.save_state("x", {"fait": {k: "2026-12-11 10:00 (0 s)" for k in fait}})
    return tmp_path / "x" / "norm"


_relu = lambda o, r: {"seg_id": "x_s0", "orig": o, "reg": r, "qwen": r, "cert": "high"}


def test_phrase_changee_apres_relecture_revient_a_relire(tmp_path, monkeypatch):
    """declarationdvro00henr : « & meſmes aux gens de guerre », corrigée après coup, n'apparaissait nulle part."""
    import blocages, claude_norm, decide_norm
    norm = _livre_relu(tmp_path, monkeypatch, [("le roy", "le roi"), ("&amp; meſmes", "et mêmes")], [_relu("le roy", "le roi")])
    assert [(c["key"], c["src"]) for c in decide_norm.build_cases("x", None)] == [("& meſmes", "changé")]
    assert [s["orig"] for s in claude_norm.current_text("x")] == ["le roy", "& meſmes"]
    assert blocages.blocages("x") == ["1 cas à trancher dans la relecture de la normalisation"]
    d = {"key": "& meſmes", "decision": "accept", "base": "et mêmes", "text": "et mêmes", "pairs": [], "passe": "qwen", "src": "changé"}
    (norm / "decisions.jsonl").write_text(json.dumps(d) + "\n", encoding="utf-8")
    assert blocages.blocages("x") == []


def test_phrase_de_reprise_montree_meme_si_qwen_est_d_accord(tmp_path, monkeypatch):
    import decide_norm
    _livre_relu(tmp_path, monkeypatch, [("le roy", "le roi")], [dict(_relu("le roy", "le roi"), reprise=True)])
    assert [c["src"] for c in decide_norm.build_cases("x", None)] == ["changé"]


def test_publication_refusee_tant_qu_il_reste_a_faire(tmp_path, monkeypatch):
    import pytest
    import batch, blocages, claude_norm, publier, transcription
    _livre_relu(tmp_path, monkeypatch, [("le roy", "le roi")], [_relu("le roy", "le roi")])
    assert blocages.blocages("x") == []
    claude_norm.set_request("x", True)
    batch.save_state("x", {"fait": {"tranche": "1", "tei": "1", "qwen_norm": "1"}, transcription.FLAG: "2026-12-11 11:00"})
    reste = " ; ".join(blocages.blocages("x"))
    for mot in ("mise en page", "TEI à refaire", "demande à Claude", "notée terminée"):
        assert mot in reste
    monkeypatch.setattr(publier, "OUTPUT", tmp_path)
    monkeypatch.setattr(publier.batch, "ecartes", lambda: {})
    with pytest.raises(publier.Refus, match="il reste à faire"):
        publier.publier("x", ustc=1, corpus=tmp_path / "corpus")


def test_doute_et_nouvelle_proposition_de_claude_sont_des_cas(tmp_path, monkeypatch):
    """Un doute (sans autre texte) et une nouvelle proposition sur une phrase déjà tranchée restent à trancher."""
    import claude_norm, decide_norm
    d = {"key": "le roy", "decision": "kept", "base": "le roi", "text": "le roi", "pairs": [], "passe": "claude"}
    norm = _livre_relu(tmp_path, monkeypatch, [("le roy", "le roi")], [_relu("le roy", "le roi")], [d])
    (norm / "claude_propositions.tsv").write_text(
        "seg_id\torigine\tproposition\tremarque\tpage\nx_s0\tle roy\tle roi\tdoute : « roy » ou « loy » ?\t3\n", encoding="utf-8")
    assert claude_norm.import_("x") == (1, [])
    cas = decide_norm.claude_cases("x")
    assert cas[0]["page"] == 3 and decide_norm.interface_decisions(cas, norm / "decisions.jsonl", "claude") == {}
    assert json.loads((norm / "etat.json").read_text())["claude"] == 1
    with (norm / "decisions.jsonl").open("a") as fh:
        fh.write(json.dumps(dict(d, lot=cas[0]["lot"])) + "\n")
    assert list(decide_norm.interface_decisions(cas, norm / "decisions.jsonl", "claude")) == ["le roy"]


def test_doute_de_claude_sur_l_ocr_a_trancher_meme_si_la_ligne_l_etait():
    import decide
    cas = [{"line_id": "a", "lot": "L2"}, {"line_id": "b"}]
    done = {"a": {"decision": "accept"}, "b": {"decision": "accept"}}
    assert list(decide.tranchees(cas, done)) == ["b"]
    assert list(decide.tranchees(cas, dict(done, a={"decision": "edit", "lot": "L2"}))) == ["a", "b"]


def test_phrase_tranchee_lors_d_une_passe_claude_precedente_ne_revient_pas_chez_qwen(tmp_path, monkeypatch):
    # 2026-12-11, Lettre de Montalte : une deuxième passe Claude remplaçait claude.jsonl, et 7 phrases déjà
    # tranchées lors de la première redevenaient des « cas à trancher » de la relecture de Qwen
    import decide_norm
    d = tmp_path / "livre" / "norm"
    d.mkdir(parents=True)
    (d / "claude.jsonl").write_text("", encoding="utf-8")
    (d / "decisions.jsonl").write_text(json.dumps({"key": "vn", "decision": "accept", "passe": "claude", "text": "un"}) + "\n", encoding="utf-8")
    monkeypatch.setattr(decide_norm, "OUTPUT", tmp_path)
    monkeypatch.setattr(decide_norm, "build_cases", lambda *a: [{"key": "vn"}, {"key": "iour"}])
    monkeypatch.setattr(decide_norm, "claude_cases", lambda *a: [])
    assert [c["key"] for c in decide_norm.qwen_cases("livre", None)] == ["iour"]


def test_relecture_de_la_normalisation_en_une_seule_liste(tmp_path, monkeypatch):
    # 2026-12-11, Arrêt de Rouen : les phrases changées et les propositions de Claude étaient dans deux listes ;
    # la seconde apparaissait quand on croyait avoir fini, après une offre de redemander la passe déjà faite
    import blocages, decide_norm
    norm = _livre_relu(tmp_path, monkeypatch, [("le roy", "le roi"), ("la loy", "la loi")],
                       [_relu("le roy", "le roi")], [])
    (norm / "claude.jsonl").write_text(json.dumps(
        {"seg_id": "x_s0", "orig": "le roy", "base": "le roi", "proposal": "le Roi", "note": "", "lot": "L1"}) + "\n", encoding="utf-8")
    class Mem:
        counts = {}
        def write_tsv(self): pass
        def status(self, *a): return "new"
        def hint(self, *a): return ""
    monkeypatch.setattr(decide_norm, "_memory", Mem)
    monkeypatch.setattr(decide_norm, "ecrire_exemples", lambda d: 0)
    monkeypatch.setattr(decide_norm, "_books", {})
    monkeypatch.setattr(decide_norm.transcription, "segment_lines", lambda d: {})
    h = {"X-Livre": "x"}
    j = json.loads(decide_norm.serve("x", "qwen", "GET", "/cases", h)[2])
    assert [(c["key"], c["passe"]) for c in j["cases"]] == [("la loy", "qwen"), ("le roy", "claude")]
    assert j["claude_fait"] and j["decisions"] == {}
    assert json.loads(decide_norm.serve("x", "claude", "GET", "/cases", h)[2])["cases"] == j["cases"]
    assert "2 cas à trancher dans la relecture de la normalisation, dont 1 proposition de Claude" in blocages.blocages("x")
    for c in j["cases"]:
        decide_norm.serve("x", "qwen", "POST", "/decide", h, json.dumps(
            {"key": c["key"], "decision": "accept", "base": c["base"], "text": c["proposal"], "pairs": [],
             "passe": c["passe"], "src": c["src"], "lot": c.get("lot")}).encode())
    j = json.loads(decide_norm.serve("x", "qwen", "GET", "/cases", h)[2])
    assert len(j["cases"]) == 2 and len(j["decisions"]) == 2  # rien de nouveau après la dernière décision
    assert not any("cas à trancher" in b for b in blocages.blocages("x"))


def test_proposition_de_claude_sur_une_phrase_deja_tranchee_reste_a_trancher(tmp_path, monkeypatch):
    # 2026-12-11, Déclaration de 1589 : annoncée « 1 cas à trancher », mais affichée comme déjà tranchée
    import decide_norm
    d = {"key": "le roy", "decision": "accept", "base": "le roi", "text": "le roi", "pairs": [], "passe": "qwen"}
    norm = _livre_relu(tmp_path, monkeypatch, [("le roy", "le roi")], [_relu("le roy", "le roi")], [d])
    (norm / "claude.jsonl").write_text(json.dumps(
        {"seg_id": "x_s0", "orig": "le roy", "base": "le roi", "proposal": "le Roi", "note": "", "lot": "L1"}) + "\n", encoding="utf-8")
    cas, faites = decide_norm.liste_unique("x", [])
    assert [c["key"] for c in cas] == ["le roy"] and faites == {}
    cas, faites = decide_norm.liste_unique("x", [{"key": "le roy", "src": "qwen"}])
    assert len(cas) == 1 and faites == {}


def test_relecture_de_qwen_sautee(tmp_path, monkeypatch):
    # 2026-12-11 : livre relu directement par Claude, sans trancher les cas de Qwen
    import blocages, decide_norm
    norm = _livre_relu(tmp_path, monkeypatch, [("le roy", "le roi"), ("la loy", "la loi")], [_relu("le roy", "le roi")])
    assert blocages.blocages("x") == ["1 cas à trancher dans la relecture de la normalisation"]
    (norm / decide_norm.SANS_QWEN).touch()
    assert decide_norm.qwen_cases("x", None) == [] and blocages.blocages("x") == []


def test_arquebusiers_forme_moderne():
    from normalize import postprocess
    assert postprocess("quatre mille harquebuziers et deux harquebuzades") == "quatre mille arquebusiers et deux arquebusades"
    assert postprocess("Harquebusiers, l'harquebuserie, arquebuziers") == "Arquebusiers, l'arquebuserie, arquebusiers"


def test_tei_refaite_une_seule_fois_au_livre_termine(tmp_path, monkeypatch):
    """Audit du 2026-12-12, point 2 : pendant la relecture de la normalisation, les zones et la transcription
    corrigées ne relancent pas la TEI ; elles passent dans la TEI au « Livre terminé », en une fois."""
    import types
    import batch, decide_norm, tableau, transcription
    _livre_relu(tmp_path, monkeypatch, [("le roy", "le roi")], [_relu("le roy", "le roi")])
    monkeypatch.setattr(tableau, "catalogue", lambda: [{"doc_id": "x"}])
    files = []
    monkeypatch.setattr(tableau, "enqueue", lambda d, steps, label: files.append(steps) or "file")
    batch.save_state("x", {"fait": {"tranche": "1", batch.PAGE_HUMAN: "1", "tei": "1", "qwen_norm": "1"},
                           transcription.FLAG: "2026-12-12 10:00"})
    assert "Livre terminé" in tableau.act("page_terminee", "x")["message"]
    assert files == [] and transcription.FLAG in batch.load_state("x")
    monkeypatch.setattr(decide_norm, "refresh_etats", lambda mem: None)
    monkeypatch.setattr(decide_norm, "_memory", lambda: None)
    monkeypatch.setattr(decide_norm.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(returncode=0, stdout="{'modifiés': 2}"))
    suite = lambda d: tableau.act("tei_transcription", d)["message"]
    code, _, out = decide_norm.serve("x", "qwen", "POST", "/finish", {"X-Livre": "x"}, b"", suite=suite)
    assert code == 200 and json.loads(out)["tei"] == "file" and files == ["tei"]
    st = batch.load_state("x")
    assert transcription.FLAG not in st and batch.NORM_HUMAN in st["fait"] and "qwen_norm" in st["fait"]
    code, _, out = decide_norm.serve("x", "qwen", "POST", "/finish", {"X-Livre": "x"}, b"", suite=suite)
    assert json.loads(out)["tei"] == "" and files == ["tei"]  # rien à reporter : pas de nouvelle TEI


def test_claude_ne_passe_jamais_apres_vous():
    """Audit du 2026-12-12, point 1 : plus de passe Claude proposée après « Livre terminé » ni avant « Publier »."""
    import decide_norm, tableau
    assert "Demander une passe Claude sur ce livre" not in decide_norm.PAGE
    assert "Claude n'a pas encore relu ce livre" not in tableau.PAGE


def test_avertissements_memoire_et_disque(tmp_path, monkeypatch):
    """Audit du 2026-12-12 : le tableau avertit quand la mémoire des décisions met plus de 3 s à charger
    et quand il reste moins de 15 Go sur le disque."""
    import decide_norm, tableau
    monkeypatch.setattr(decide_norm, "DUREE_MEMOIRE", tmp_path / "duree.json")
    assert decide_norm.duree_memoire() == {}
    monkeypatch.setattr(decide_norm, "Memory", lambda *a: "mem")
    assert decide_norm._memory() == "mem" and decide_norm.duree_memoire()["secondes"] < decide_norm.SEUIL_MEMOIRE
    assert "Mémoire des décisions à optimiser" in tableau.PAGE and "supprimer les images des livres publiés" in tableau.PAGE


def test_interrupteur_qwen_dans_la_normalisation(tmp_path, monkeypatch):
    """2026-12-12 : Qwen reste dans la chaîne, activable ou non par livre depuis la fiche. Désactivé avant son
    calcul, il ne tourne pas ; réactivé, les segments qu'il n'a pas relus lui sont rendus."""
    import sys
    import batch, qwen_norm, tableau
    monkeypatch.setattr(qwen_norm, "OUTPUT", tmp_path)
    monkeypatch.setattr(tableau, "OUTPUT", tmp_path)
    monkeypatch.setattr(batch, "OUTPUT", tmp_path)
    monkeypatch.setattr(tableau, "catalogue", lambda: [{"doc_id": "x"}])
    monkeypatch.setattr(qwen_norm, "segments", lambda d: iter([("x_s0", "le roy", "le roi", 0.9)]))
    assert "désactivé" in tableau.act("qwen_norm_non", "x")["message"]
    monkeypatch.setattr(sys, "argv", ["qwen_norm.py", "--id", "x"])
    monkeypatch.setitem(sys.modules, "mlx_vlm", None)  # le modèle ne doit pas être chargé
    qwen_norm.main()
    q = tmp_path / "x" / "norm" / "qwen.jsonl"
    rec = json.loads(q.read_text())
    assert rec["qwen"] == "le roi" and rec["sans_qwen"]
    batch.save_state("x", {"fait": {"tei": "1", "qwen_norm": "1"}})
    assert "Traiter" in tableau.act("qwen_norm_oui", "x")["message"]
    assert q.read_text() == "" and "qwen_norm" not in batch.load_state("x")["fait"]
    assert not (tmp_path / "x" / "norm" / "sans_qwen").exists()


def test_case_qwen_a_cote_de_mise_en_page_terminee():
    """2026-12-12 : « Mise en page terminée » a lancé Qwen sans que l'interrupteur soit visible ;
    la case « Normalisation avec Qwen » est désormais à côté du bouton."""
    import mise_en_page
    assert 'id="qwen"' in mise_en_page.PAGE and "Normalisation avec Qwen" in mise_en_page.PAGE
    assert "qwen_norm_non" in mise_en_page.PAGE and "qwen_norm_oui" in mise_en_page.PAGE


def test_accepter_garde_la_correction_de_claude_pas_qwen():
    """2026-12-12 (responsedvpevple00mill) : sur une ligne déjà corrigée par Claude, « A » prenait la lecture de Qwen."""
    import decide
    cas = {c["line_id"]: c for c in decide.build_cases("responsedvpevple00mill")}
    c = cas.get("eSc_line_6a5ecf97")
    if c is None:  # livre absent ou déjà tranché : rien à vérifier
        return
    assert c["proposal"] == "Dieu Treſ-Catholique," and "Corrigée par Claude" in c["hints"][0]


def test_zone_de_texte_resserree_sur_la_reclame_et_le_folio():
    """2026-12-12 : les zones P descendaient sous le texte et mordaient sur « A ij » (QuireMarksZone),
    et leur haut sur le folio ; elles sont resserrées sans qu'aucune ligne n'en sorte."""
    from lxml import etree
    import mise_en_page as M
    alto = ('<alto xmlns="http://www.loc.gov/standards/alto/ns-v4#"><Tags>'
            '<OtherTag ID="P" LABEL="MainZone-P"/><OtherTag ID="Q" LABEL="QuireMarksZone"/>'
            '<OtherTag ID="N" LABEL="NumberingZone"/></Tags><Layout><Page WIDTH="1000" HEIGHT="2000"><PrintSpace>'
            '<TextBlock ID="n" TAGREFS="N" HPOS="450" VPOS="100" WIDTH="60" HEIGHT="80"/>'
            '<TextBlock ID="p" TAGREFS="P" HPOS="100" VPOS="160" WIDTH="800" HEIGHT="1700">'
            '<Shape><Polygon POINTS="0 0"/></Shape>'
            '<TextLine ID="l1" HPOS="100" VPOS="170" WIDTH="800" HEIGHT="80"/>'
            '<TextLine ID="l2" HPOS="100" VPOS="1750" WIDTH="800" HEIGHT="90"/></TextBlock>'
            '<TextBlock ID="q" TAGREFS="Q" HPOS="600" VPOS="1820" WIDTH="150" HEIGHT="90"/>'
            '</PrintSpace></Page></Layout></alto>')
    t = etree.ElementTree(etree.fromstring(alto))
    assert M.resserrer(t)
    p = next(b for b in t.iter(M.ALTO + "TextBlock") if b.get("ID") == "p")
    haut, bas = int(p.get("VPOS")), int(p.get("VPOS")) + int(p.get("HEIGHT"))
    assert haut == 182 and bas == 1818 and p.find(M.ALTO + "Shape") is None
    assert haut < 170 + 40 and bas > 1750 + 45  # les lignes restent dans leur zone
    assert not M.resserrer(t)  # rien de plus à faire


def test_tei_et_normalisation_avant_l_ocr_dans_la_file(tmp_path, monkeypatch):
    """2026-12-12 : les livres qui attendent leur TEI et leur normalisation passent avant l'OCR des nouveaux."""
    import tableau
    monkeypatch.setattr(tableau, "QUEUE", tmp_path / "file.json")
    ocr = "images,ocr,lettrines,qwen,tei,qwen_norm"
    tableau.write_queue({"courant": None, "attente": [{"id": "a", "steps": ocr}, {"id": "b", "steps": "tei,qwen_norm"},
                                                     {"id": "c", "steps": ocr}, {"id": "d", "steps": "tei"}]})
    assert [j["id"] for j in tableau.read_queue()["attente"]] == ["b", "d", "a", "c"]
