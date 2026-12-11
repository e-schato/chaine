"""Corrections de mise en page depuis le tableau (mise_en_page.py) : chaque cas corrigé à la main le
2026-12-10 devient une opération rejouable."""
from lxml import etree

import mise_en_page as M
from chemins import OUTPUT

A = "http://www.loc.gov/standards/alto/ns-v4#"
DOC = "livre_test"


def alto(blocs) -> bytes:
    """blocs : [(id, label, [(id_ligne, hpos, vpos, texte)])]"""
    labels = sorted({lab for _, lab, _ in blocs if lab})
    tags = "".join(f'<OtherTag ID="BT{i + 1}" LABEL="{lab}" DESCRIPTION="block type {lab}"/>'
                   for i, lab in enumerate(labels))
    ids = {lab: f"BT{i + 1}" for i, lab in enumerate(labels)}
    body = ""
    for bid, lab, lignes in blocs:
        ref = f' TAGREFS="{ids[lab]}"' if lab else ""
        body += f'<TextBlock ID="{bid}"{ref} HPOS="0" VPOS="0" WIDTH="1" HEIGHT="1">'
        for lid, h, v, t in lignes:
            body += (f'<TextLine ID="{lid}" HPOS="{h}" VPOS="{v}" WIDTH="500" HEIGHT="40">'
                     f'<String CONTENT="{t}"/></TextLine>')
        body += "</TextBlock>"
    return (f'<alto xmlns="{A}"><Tags>{tags}<OtherTag ID="LT1" LABEL="default"/></Tags><Layout>'
            f'<Page WIDTH="1000" HEIGHT="1600"><PrintSpace>{body}</PrintSpace></Page></Layout></alto>').encode()


def ecrire(blocs, n=1):
    d = OUTPUT / DOC / "escriptorium"
    d.mkdir(parents=True, exist_ok=True)
    for f in (OUTPUT / DOC).rglob("*"):
        if f.is_file() and f.suffix in (".xml", ".jsonl"):
            f.unlink()
    (d / f"{DOC}_page_{n:03d}.xml").write_bytes(alto(blocs))


def lire(n=1):
    t = etree.parse(str(M.page_path(DOC, n)))
    tags = M.etiquettes(t)
    return [(b.get("ID"), tags.get(b.get("TAGREFS")), [M.texte(l) for l in b.iter(f"{{{A}}}TextLine")])
            for b in t.iter(f"{{{A}}}TextBlock")]


def test_couper_une_strophe_et_rejouer():
    # 2026-12-10, Mélusine : « Il ne m'eut ſi toſt fait… » ouvre une strophe
    ecrire([("b1", "MainZone-Lg", [("l1", 90, 100, "Le meffait"), ("l2", 125, 150, "Il ne m'eut"),
                                   ("l3", 90, 200, "Que ie ne tombe")])])
    assert M.faire(DOC, {"op": "couper", "page": 1, "bloc": "b1", "ligne": "l2", "nouveau": "b2"})
    assert lire() == [("b1", "MainZone-Lg", ["Le meffait"]), ("b2", "MainZone-Lg", ["Il ne m'eut", "Que ie ne tombe"])]
    # l'ALTO est régénéré (page reprise de l'OCR) : le rejeu refait la coupe, et ne refait rien ensuite
    ecrire([("b1", "MainZone-Lg", [("l1", 90, 100, "Le meffait"), ("l2", 125, 150, "Il ne m'eut"),
                                   ("l3", 90, 200, "Que ie ne tombe")])])
    M.journal_path(DOC).write_text('{"op": "couper", "page": 1, "bloc": "b1", "ligne": "l2", "nouveau": "b2"}\n')
    assert M.rejouer(DOC) == 1
    assert M.rejouer(DOC) == 0
    assert [b[0] for b in lire()] == ["b1", "b2"]


def test_isoler_une_note_manuscrite():
    # 2026-12-10, Montalte : « no .10 » hors zone → note manuscrite
    ecrire([("d", None, [("n", 800, 20, "no .10"), ("x", 100, 400, "2")]),
            ("p", "MainZone-P", [("l1", 100, 300, "Lluſtriſs")])])
    assert M.faire(DOC, {"op": "isoler", "page": 1, "ligne": "n", "label": "MarginTextZone-ManuscriptAddendum",
                         "nouveau": "note"})
    assert ("note", "MarginTextZone-ManuscriptAddendum", ["no .10"]) in lire()


def test_deplacer_fusionner_ordre_etiquette():
    # 2026-12-10 : distique de Mélusine, page 5 de Montalte (signature à la fin), SENAULT en signature
    ecrire([("a", "MainZone-Lg", [("l1", 100, 100, "Comme ie contemploy")]),
            ("b", "MainZone-P", [("l2", 100, 150, "La Fée en cette ſorte"), ("l3", 100, 200, "Hé que m'a-il")]),
            ("s", "QuireMarksZone", [("l4", 600, 500, "SENAVLT.")]),
            ("i", "MainZone-DropCapital", [("l5", 50, 300, "I")])])
    M.faire(DOC, {"op": "deplacer", "page": 1, "ligne": "l2", "vers": "a"})
    M.faire(DOC, {"op": "etiquette", "page": 1, "bloc": "s", "label": "MainZone-Signed"})
    M.faire(DOC, {"op": "ordre", "page": 1, "bloc": "i", "avant": "b"})
    assert lire() == [("a", "MainZone-Lg", ["Comme ie contemploy", "La Fée en cette ſorte"]),
                      ("i", "MainZone-DropCapital", ["I"]), ("b", "MainZone-P", ["Hé que m'a-il"]),
                      ("s", "MainZone-Signed", ["SENAVLT."])]
    M.faire(DOC, {"op": "fusionner", "page": 1, "bloc": "b", "dans": "a"})
    assert [b[0] for b in lire()] == ["a", "i", "s"]
    assert "MainZone-Signed" in M.etiquettes(etree.parse(str(M.page_path(DOC, 1)))).values()


def test_annuler_la_derniere_operation():
    ecrire([("b1", "MainZone-P", [("l1", 100, 100, "Un"), ("l2", 100, 150, "Deux")])])
    M.faire(DOC, {"op": "etiquette", "page": 1, "bloc": "b1", "label": "MainZone-PStyled"})
    M.faire(DOC, {"op": "couper", "page": 1, "bloc": "b1", "ligne": "l2", "nouveau": "b2"})
    assert len(lire()) == 2
    assert M.annuler(DOC)["op"] == "couper"
    assert lire() == [("b1", "MainZone-PStyled", ["Un", "Deux"])]
    assert [o["op"] for o in M.journal(DOC)] == ["etiquette"]


def test_operation_deja_faite_ou_inconnue():
    ecrire([("b1", "MainZone-P", [("l1", 100, 100, "Un")])])
    assert not M.faire(DOC, {"op": "etiquette", "page": 1, "bloc": "b1", "label": "MainZone-P"})
    assert M.journal(DOC) == []
    import pytest
    with pytest.raises(ValueError):
        M.faire(DOC, {"op": "etiquette", "page": 1, "bloc": "b1", "label": "Nimporte"})


def test_rejeu_apres_report_des_decisions_ocr():
    # une ligne supprimée puis rétablie fait reprendre la page depuis alto_raw : les zones corrigées reviennent
    import apply_decisions
    ecrire([("b1", "MainZone-P", [("l1", 100, 100, "Un"), ("l2", 100, 150, "Deux")])])
    M.journal_path(DOC).parent.mkdir(parents=True, exist_ok=True)
    M.journal_path(DOC).write_text('{"op": "etiquette", "page": 1, "bloc": "b1", "label": "MainZone-PStyled"}\n')
    apply_decisions.apply(DOC)
    assert lire()[0][1] == "MainZone-PStyled"


def test_zones_hors_zone_au_meme_identifiant():
    # l'OCR nomme « eSc_dummyblock_ » toutes ses zones non classées : renumérotées de façon stable
    ecrire([("eSc_dummyblock_", None, [("l1", 800, 20, "no .10")]),
            ("p", "MainZone-P", [("l2", 100, 300, "Texte")]),
            ("eSc_dummyblock_", None, [("l3", 100, 900, "Ma perche")])])
    ids = [b["id"] for b in M.page_json(DOC, 1)["blocs"]]
    assert sorted(ids) == ["eSc_dummyblock_", "eSc_dummyblock_1", "p"]  # ordre : celui de la TEI
    assert M.faire(DOC, {"op": "etiquette", "page": 1, "bloc": "eSc_dummyblock_1", "label": "MainZone-P"})
    assert lire()[2] == ("eSc_dummyblock_1", "MainZone-P", ["Ma perche"])


def test_zone_sans_cadre_garde_sa_place():
    # 2026-12-10, Montalte p. 3 : zone hors zone (cadre 0,0) étiquetée MainZone-P → lue avant le haut de la
    # page, la suite du paragraphe de la page 2 (MainZone-Continued) ne s'y recollait plus
    ecrire([("c", "MainZone-Continued", [("l1", 100, 300, "ſono paſſati")]),
            ("d", None, [("l2", 100, 600, "Ma perche")])])
    t = etree.parse(str(M.page_path(DOC, 1)))
    d = next(b for b in t.iter(f"{{{A}}}TextBlock") if b.get("ID") == "d")
    for k in ("HPOS", "VPOS", "WIDTH", "HEIGHT"):
        d.set(k, "0")
    t.write(str(M.page_path(DOC, 1)))
    M.faire(DOC, {"op": "etiquette", "page": 1, "bloc": "d", "label": "MainZone-P"})
    d = next(b for b in etree.parse(str(M.page_path(DOC, 1))).iter(f"{{{A}}}TextBlock") if b.get("ID") == "d")
    assert d.get("VPOS") == "600" and d.get("WIDTH") == "500"


def test_tei_attend_la_mise_en_page():
    # 2026-12-10 : la mise en page est une étape « à vous » entre la relecture de l'OCR et la TEI
    import batch
    assert batch.PAGE_HUMAN in batch.NEEDS["tei"] and batch.HUMAN in batch.NEEDS["tei"]


def test_liste_dans_l_ordre_de_la_tei(tmp_path):
    # 2026-12-10, ordonnanceduroyp00fran_0 p. 2 : la liste suivait l'ordre du fichier, LADAS2TEI lit d'après
    # la position ; « fusionner avec la précédente » ne visait pas la zone voisine
    from lxml import etree
    import mise_en_page
    A = "http://www.loc.gov/standards/alto/ns-v4#"
    xml = f"""<alto xmlns="{A}"><Tags><OtherTag ID="BT1" LABEL="MainZone-P"/><OtherTag ID="BT2" LABEL="MainZone-Head"/></Tags>
<Layout><Page WIDTH="2000" HEIGHT="3000"><PrintSpace>
<TextBlock ID="bas" TAGREFS="BT1" HPOS="400" VPOS="1500" WIDTH="1200" HEIGHT="300"><TextLine ID="l1" HPOS="400" VPOS="1500" WIDTH="1200" HEIGHT="60"><String CONTENT="fin"/></TextLine></TextBlock>
<TextBlock ID="haut" TAGREFS="BT2" HPOS="400" VPOS="500" WIDTH="1200" HEIGHT="300"><TextLine ID="l2" HPOS="400" VPOS="500" WIDTH="1200" HEIGHT="60"><String CONTENT="TITRE"/></TextLine></TextBlock>
</PrintSpace></Page></Layout></alto>"""
    assert mise_en_page.ordre_lecture(etree.ElementTree(etree.fromstring(xml))) == ["haut", "bas"]


def test_supprimer_une_zone():
    # 2026-12-10 : « Supprimer » sur chaque zone (zones vides, bruit de l'OCR) ; rejouable et annulable
    import mise_en_page as M
    from lxml import etree
    A = "http://www.loc.gov/standards/alto/ns-v4#"
    t = etree.ElementTree(etree.fromstring(f"""<alto xmlns="{A}"><Tags><OtherTag ID="BT1" LABEL="MainZone-P"/></Tags><Layout><Page><PrintSpace>
<TextBlock ID="a" TAGREFS="BT1"><TextLine ID="l1"><String CONTENT="x"/></TextLine></TextBlock><TextBlock ID="b" TAGREFS="BT1"/></PrintSpace></Page></Layout></alto>"""))
    assert M.appliquer(t, {"op": "supprimer", "bloc": "b"})
    assert not M.appliquer(t, {"op": "supprimer", "bloc": "b"})  # déjà fait : rien
    assert [b.get("ID") for b in t.iter(f"{{{A}}}TextBlock")] == ["a"]


def test_page_terminee_relance_la_normalisation(monkeypatch):
    # 2026-12-10 : TEI à refaire mais normalisation encore notée faite : le lot aurait sauté Qwen
    import batch
    import tableau
    import transcription
    doc = "livre_page_terminee"
    (OUTPUT / doc).mkdir(parents=True, exist_ok=True)
    batch.save_state(doc, {"fait": {"qwen": "x", batch.HUMAN: "x", "qwen_norm": "x"}, transcription.FLAG: "x"})
    file = []
    monkeypatch.setattr(tableau, "catalogue", lambda: [{"id": doc, "doc_id": doc}])
    monkeypatch.setattr(tableau, "enqueue", lambda d, steps, label: file.append((d, steps)) or "ok")
    tableau.act("page_terminee", doc)
    st = batch.load_state(doc)
    assert "qwen_norm" not in st["fait"] and batch.PAGE_HUMAN in st["fait"]
    assert transcription.FLAG not in st
    assert file == [(doc, "tei,qwen_norm")]
