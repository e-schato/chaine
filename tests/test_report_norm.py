"""Report des décisions de normalisation quand un passage est redécoupé (apply_norm.reporter) : les cas
recomposés à la main le 2026-12-10."""
import json

from lxml import etree

import apply_norm
from chemins import OUTPUT

TEI = "http://www.tei-c.org/ns/1.0"
DOC = "livre_report"


def tei(segments):
    from xml.sax.saxutils import escape
    body = "".join(f'<seg xml:id="{DOC}_s{i}"><orig>{escape(t)}</orig><reg/></seg>' for i, t in enumerate(segments))
    return etree.fromstring(f'<TEI xmlns="{TEI}"><text><body><p>{body}</p></body></text></TEI>')


def decisions(d):
    p = OUTPUT / DOC / "norm" / "decisions.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps({"key": k, "decision": "edit", "text": v}, ensure_ascii=False) + "\n"
                         for k, v in d.items()), encoding="utf-8")
    return p


def reportees(p):
    return {r["key"]: r["text"] for r in map(json.loads, p.read_text(encoding="utf-8").splitlines())
            if r.get("src") == "report"}


def test_phrase_devenue_vers():
    # Mélusine p. 4 : la phrase tranchée devient trois vers
    p = decisions({"Apres que Raymondin entendit le forfait De Geoffroy qui Froimõd ſon frere auoit defait":
                   "Après que Raymondin entendit le forfait De Geoffroy qui Froimond son frère avait défait"})
    old = tei(["Apres que Raymondin entendit le forfait De Geoffroy qui Froimõd ſon frere auoit defait"])
    new = tei(["Apres que Raymondin entendit le forfait", "De Geoffroy qui Froimõd ſon frere auoit defait"])
    assert apply_norm.reporter(old, new, DOC) == 2
    assert reportees(p) == {"Apres que Raymondin entendit le forfait": "Après que Raymondin entendit le forfait",
                            "De Geoffroy qui Froimõd ſon frere auoit defait": "De Geoffroy qui Froimond son frère avait défait"}


def test_vers_devenus_prose_avec_cesure():
    # Brief discours p. 4 : lignes tranchées une à une, réunies en une phrase ; « proſpe¬ / rer » recollé
    p = decisions({"ils puiſſent auancer & faire proſpe¬": "ils puissent avancer et faire prospé¬",
                   "rer les affaires de la guerre.": "rer les affaires de la guerre."})
    old = tei(["ils puiſſent auancer & faire proſpe¬", "rer les affaires de la guerre."])
    new = tei(["ils puiſſent auancer & faire proſperer les affaires de la guerre."])
    assert apply_norm.reporter(old, new, DOC) == 1
    assert reportees(p) == {"ils puiſſent auancer & faire proſperer les affaires de la guerre.":
                            "ils puissent avancer et faire prospérer les affaires de la guerre."}


def test_rien_si_un_morceau_n_est_pas_tranche():
    # le nouveau segment déborde sur un passage que vous n'avez pas relu : on laisse la normalisation automatique
    p = decisions({"Dieu par ſa grace": "Dieu par sa grâce"})
    old = tei(["Dieu par ſa grace", "vueille donner longue vie"])
    new = tei(["Dieu par ſa grace vueille donner longue vie"])
    assert apply_norm.reporter(old, new, DOC) == 0
    assert reportees(p) == {}


def test_segment_deja_tranche_garde_sa_decision():
    p = decisions({"Un deux trois": "Un, deux, trois", "Un deux": "Un deux (déjà tranché)"})
    assert apply_norm.reporter(tei(["Un deux trois"]), tei(["Un deux", "trois"]), DOC) == 1
    assert reportees(p) == {"trois": "trois"}
