"""Interface de décision : corrections de lecture proposées par Qwen3.5.

Toutes les lignes où Qwen3.5 corrige la lecture de l'OCR (les changements de pure graphie
sont ignorés) sont montrées, celles où CATMuS est le moins sûr de lui (WC) d'abord. La
proposition est l'OCR avec ces seules corrections appliquées : ſ, tildes, etc. de l'OCR
sont conservés. Une ligne non tranchée garde l'OCR.

Raccourcis : A accepter · O garder l'OCR · E éditer (Entrée valide) · → / ← naviguer.
Chaque décision est enregistrée aussitôt dans output/<id>/qwen/decisions.jsonl
(la dernière décision pour une ligne l'emporte). Réinjection dans l'ALTO : bouton « Appliquer » de
l'interface (ou scripts/apply_decisions.py). Recharger la page fait apparaître les lignes relues
par Qwen depuis le lancement.

Normalement servie par le tableau de bord (scripts/tableau.py, http://localhost:8760/livre/<id>/ocr/).
Seule : .venv/bin/python scripts/decide.py --id histoireampleett00lach [--port 8765]
puis ouvrir http://localhost:8765
"""
from __future__ import annotations

import argparse
import difflib
import datetime
import io
import json
import subprocess
import threading
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from lxml import etree
from PIL import Image

import dialogues
import apply_decisions
import batch
from fichiers import replace_book_rows, write_text
from memory import Memory, last_decisions
from qwen_compare import load, norm

from chemins import ROOT, OUTPUT, LOGS, ENTRAINEMENT, PY
ALTO = "{http://www.loc.gov/standards/alto/ns-v4#}"
MODEL = "qwen3.5"  # un seul modèle depuis le 2026-12-06 (voir le journal du projet, travail/journal.md)
TRAIN = ENTRAINEMENT / "ocr"  # exemples pour adapter Qwen plus tard : image de la ligne + texte validé


def crop_line(doc_id: str, line_id: str, boxes: dict, out: Path) -> bool:
    """Image de la ligne, même cadrage que celui envoyé à Qwen par qwen_check.py."""
    if line_id not in boxes:
        return False
    name, (x, y, w, h) = boxes[line_id]
    src = OUTPUT / doc_id / "escriptorium" / name
    if not src.exists():
        return False
    pad = max(4, h // 6)
    out.parent.mkdir(parents=True, exist_ok=True)
    Image.open(src).convert("RGB").crop((max(0, x - pad), max(0, y - pad), x + w + pad, y + h + pad)).save(out, quality=92)
    return True


def ecrire_exemples(doc_id: str, dec_path: Path, boxes: dict | None = None, recadrer: bool = False) -> int:
    """Exemples d'entraînement du livre : une ligne par ligne tranchée par vous, avec l'image de la ligne
    (source, gardée pour survivre à l'archivage des pages) et la dernière transcription retenue (cible).
    Ni décisions d'office (personne ne les a validées) ni lignes supprimées. Récrit à chaque décision :
    seule la version finale reste. recadrer : redécoupe les images des lignes dont le cadre a changé depuis
    (cadre agrandi, ligne déplacée), sinon l'exemple montrerait autre chose que le texte ; l'image d'une page
    archivée est gardée telle quelle."""
    if not dec_path.exists():
        return 0
    rows = []
    cadres_path = TRAIN / doc_id / "cadres.json"  # cadre de chaque image au moment de sa découpe
    cadres = json.loads(cadres_path.read_text(encoding="utf-8")) if recadrer and cadres_path.exists() else {}
    if recadrer:
        boxes = line_boxes(doc_id)
    for line_id, d in last_decisions(dec_path).items():
        img = TRAIN / doc_id / f"{line_id}.jpg"
        if d["decision"] == "delete" or d.get("exemple") is False:
            # ligne supprimée, ou transcription volontairement incomplète (ligne coupée par la numérisation) :
            # rien à apprendre, l'exemple apprendrait à l'OCR à laisser tomber du texte
            img.unlink(missing_ok=True)
            continue
        if d["decision"].startswith("auto") or not d.get("text"):
            continue
        if recadrer and line_id in boxes and cadres.get(line_id) != list(boxes[line_id][1]):
            if crop_line(doc_id, line_id, boxes, img):
                cadres[line_id] = list(boxes[line_id][1])
        if not img.exists():
            if boxes is None:
                boxes = line_boxes(doc_id)
            if not crop_line(doc_id, line_id, boxes, img):
                continue
        rows.append({"doc_id": doc_id, "line_id": line_id, "page": d.get("page"),
                     "image": f"{doc_id}/{img.name}", "cible": d["text"]})
    replace_book_rows(TRAIN / "lignes.jsonl", doc_id, rows)
    if recadrer and cadres:
        write_text(cadres_path, json.dumps({k: v for k, v in sorted(cadres.items()) if (TRAIN / doc_id / f"{k}.jpg").exists()}))
    return len(rows)


def units(ocr: str, text: str):
    """Diff mot à mot ; un remplacement de n mots par n mots est découpé mot par mot."""
    a = unicodedata.normalize("NFC", ocr).split()
    b = unicodedata.normalize("NFC", text).split()
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "replace" and i2 - i1 == j2 - j1:
            yield from ((x, y) for x, y in zip(a[i1:i2], b[j1:j2]))
        else:
            yield " ".join(a[i1:i2]), " ".join(b[j1:j2])


def is_reading(src: str, dst: str) -> bool:
    return src != dst and norm(src.replace(" ", "")) != norm(dst.replace(" ", ""))


def reading_pairs(ocr: str, text: str) -> list[tuple[str, str]]:
    return [(x, y) for x, y in units(ocr, text) if is_reading(x, y)]


def trim_overflow(ocr: str, qwen: str) -> tuple[str, list[str]]:
    """Qwen lit parfois aussi un bout de la ligne du dessus ou du dessous (visibles en bord d'image) :
    les mots qu'il ajoute en début ou en fin de ligne (au moins deux de plus que l'OCR) sont retirés.
    Renvoie la lecture nettoyée et les morceaux retirés."""
    us = list(units(ocr, qwen))
    cut = []
    for k in {0, len(us) - 1} if us else ():
        x, y = us[k]
        if len(y.split()) - len(x.split()) >= 2:
            cut.append(y)
            us[k] = (x, x)
    return " ".join(y for _, y in us if y), cut


def proposal(ocr: str, qwen: str, skip=frozenset()) -> str:
    """OCR + corrections de lecture de Qwen (sauf celles de skip), graphie de l'OCR ailleurs."""
    out = [y if is_reading(x, y) and (x, y) not in skip else x for x, y in units(ocr, qwen)]
    return " ".join(w for w in out if w)


def image_of(xml: Path) -> Path:
    """Image associée à un ALTO (même nom, .png ou .jpg)."""
    return next((xml.with_suffix(e) for e in (".png", ".jpg") if xml.with_suffix(e).exists()), xml.with_suffix(".png"))


def line_boxes(doc_id: str) -> dict[str, tuple[str, tuple[int, int, int, int]]]:
    esc = OUTPUT / doc_id / "escriptorium"
    boxes = {}
    for xml in sorted(esc.glob(f"{doc_id}_page_*.xml")):
        for tl in etree.parse(str(xml)).iter(f"{ALTO}TextLine"):
            x, y, w, h = (int(float(tl.get(k))) for k in ("HPOS", "VPOS", "WIDTH", "HEIGHT"))
            boxes[tl.get("ID")] = (image_of(xml).name, (x, y, w, h))
    return boxes


def build_cases(doc_id: str, mem: Memory | None = None) -> list[dict]:
    qdir = OUTPUT / doc_id / "qwen"
    path = qdir / f"{MODEL}.jsonl"
    run = load(path) if path.exists() else {}
    boxes = line_boxes(doc_id)
    cases = []
    # CATMuS le moins sûr de lui d'abord : là où une correction a le plus de chances d'être juste
    for lid in sorted(run, key=lambda l: (run[l]["wc"], run[l]["page"], l)):
        r0 = run[lid]
        qwen, cut = trim_overflow(r0["ocr"], r0["qwen"])
        if len(qwen.split()) - len(r0["ocr"].split()) >= 3:
            continue  # lecture qui déborde encore : inutilisable
        pairs = reading_pairs(r0["ocr"], qwen)
        if not pairs or lid not in boxes or len(r0["ocr"].replace(" ", "")) <= 2:  # bruit ou lettrine
            continue
        status = {p: mem.status(p, norm) if mem else "new" for p in pairs}
        refused = {p for p in pairs if status[p] == "refused"}
        rest = [p for p in pairs if p not in refused]
        auto = "auto_reject" if not rest else "auto_accept" if all(status[p] == "auto" for p in rest) else None
        cases.append({"line_id": lid, "page": r0["page"], "wc": r0["wc"], "ocr": r0["ocr"],
                      "proposal": proposal(r0["ocr"], qwen, refused), "cut": cut,
                      "pairs": [list(p) for p in pairs], "auto": auto,
                      "hints": [h for p in rest if mem and (h := mem.hint(p))],
                      "refused": [f"{s} → {t}" for s, t in refused]})
    claude = claude_lignes(doc_id)  # propositions et doutes de Claude : ils remplacent ceux de Qwen sur la ligne
    if claude:
        wc = {lid: r["wc"] for lid, r in run.items()}
        pris = {c["line_id"] for c in claude if c["line_id"] in boxes}
        cases = [{"line_id": c["line_id"], "page": c["page"], "wc": wc.get(c["line_id"], "–"), "ocr": c["ocr"],
                  "proposal": c["proposal"], "cut": [], "pairs": [list(p) for p in reading_pairs(c["ocr"], c["proposal"])],
                  "auto": None, "hints": [f"Claude : {c['note']}"] if c.get("note") else [], "refused": [],
                  "src": "claude", "lot": c["lot"]} for c in claude if c["line_id"] in boxes] \
            + [c for c in cases if c["line_id"] not in pris]
    # Ligne déjà corrigée par Claude ou depuis la normalisation (src) : « Accepter » doit garder cette correction,
    # pas la lecture de Qwen (2026-12-12 : 14 corrections de Claude remplacées par les erreurs de Qwen)
    faites = last_decisions(qdir / "decisions.jsonl") if (qdir / "decisions.jsonl").exists() else {}
    for c in cases:
        f = faites.get(c["line_id"])
        if c.get("src") != "claude" and f and f.get("src") and f["decision"] == "edit" and f["text"] != c["proposal"]:
            c["hints"] = [f"Corrigée par Claude (lisible sur l'image) ; Qwen lisait : {c['proposal']}"] + c["hints"]
            c["proposal"], c["pairs"] = f["text"], [list(p) for p in reading_pairs(c["ocr"], f["text"])]
    return cases


def claude_lignes(doc_id: str) -> list[dict]:
    """Lignes sur lesquelles Claude propose une lecture ou a un doute (qwen/claude_ocr.jsonl, claude_norm.import_ocr)."""
    path = OUTPUT / doc_id / "qwen" / "claude_ocr.jsonl"
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()] if path.exists() else []


def tranchees(cases: list[dict], done: dict) -> dict:
    """Décisions qui comptent pour ces cas : une proposition de Claude est à trancher même si vous aviez déjà
    décidé de la ligne avant lui."""
    lots = {c["line_id"]: c["lot"] for c in cases if c.get("lot")}
    return {k: d for k, d in done.items() if k not in lots or d.get("lot") == lots[k]}


PAGE = """<!doctype html><html lang="fr"><meta charset="utf-8"><title>Décisions — __ID__</title>
<style>
body{font:16px/1.5 system-ui,sans-serif;max-width:1100px;margin:2em auto;padding:0 1em;color:#222}
img{max-width:100%;border:1px solid #ccc;display:block;margin:.5em 0}
.t{font:20px/1.6 "Junicode","Palemonas",Georgia,serif;padding:.3em .5em;border-radius:4px}
.ocr{background:#f6f6f6}.prop{background:#eef6ee}
del{background:#f4c7c7;text-decoration:none}ins{background:#bfe5bf;text-decoration:none}
input{font:20px Georgia,serif;width:100%;padding:.3em}
.bar{display:flex;gap:1em;align-items:center;color:#666;font-size:14px}
.st{font-weight:600}.accept,.auto_accept{color:#2a7a2a}.auto_reject{color:#a33}.ocr_kept{color:#a33}.edit{color:#2a4fa3}
kbd{border:1px solid #bbb;border-radius:3px;padding:0 .3em;font-size:13px}
.verdict{border:2px dashed #bbb;color:#888;font:italic 17px system-ui,sans-serif}
.v-accept,.v-edit,.v-auto_accept{background:#d6efd6;border:2px solid #2a7a2a;color:#222;font:20px/1.6 "Junicode",Georgia,serif}
.v-delete{background:#eee;border:2px solid #666;color:#666;font:20px/1.6 "Junicode",Georgia,serif;text-decoration:line-through}
.btns button{font:15px system-ui;padding:.3em .8em;margin-right:.5em;cursor:pointer;border-radius:4px;border:1px solid #999;background:#fff}
.btns .ok{background:#2a7a2a;color:#fff;border-color:#2a7a2a}.btns .del{color:#a33;border-color:#a33}
.delete{color:#666}
.v-ocr_kept,.v-auto_reject{background:#f4dede;border:2px solid #a33;color:#222;font:20px/1.6 "Junicode",Georgia,serif}
.lab{font:600 14px system-ui,sans-serif;margin-right:.6em}
body{transition:background .2s}body.tranche{background:#f1f8f1}
</style>
__NAV__
<div id="fini" hidden><p><b>Toutes les lignes sont tranchées.</b> <span id="finimsg"></span></p>
<p class="btns"><button class="ok" id="finir">Livre terminé</button> <button id="revoir">Revoir les décisions</button></p></div>
<div id="cas">
<div class="bar"><span id="pos"></span><span id="meta"></span><span id="st" class="st"></span></div>
<div class="bar" id="mem" style="color:#7a5a00"></div>
<img id="img">
<div>OCR</div><div id="ocr" class="t ocr"></div>
<div id="plab">Proposition (Qwen3.5)</div><div id="prop" class="t prop"></div>
<div>Verdict</div><div id="verdict" class="t verdict"></div>
<p class="btns"><button class="ok" data-k="a">Accepter (A)</button><button data-k="o">Garder l'OCR (O)</button><button data-k="e">Éditer (E)</button><button class="del" data-k="s" title="Fausse ligne (erreur de détection : ornement, tache, texte de l'autre page…) : elle sera retirée de l'ALTO et de la TEI">Supprimer la ligne (S)</button><button data-k="ArrowLeft">←</button><button data-k="ArrowRight">→</button><button data-k="n">Prochain non tranché (N)</button></p>
<div id="ed" hidden><input id="inp"><div class="bar">Entrée : enregistrer · Échap : annuler</div></div>
<p class="bar"><kbd>A</kbd> accepter <kbd>O</kbd> garder l'OCR <kbd>E</kbd> éditer <kbd>S</kbd> supprimer la ligne (erreur de détection)
<kbd>←</kbd><kbd>→</kbd> naviguer sans trancher <kbd>N</kbd> prochain cas non tranché · <span id="done"></span></p>
</div>
<p class="bar"><button id="apply">Appliquer à l'ALTO ce qui est tranché</button><span id="applied"></span></p>
<p class="bar"><button id="finish">Livre terminé : lancer la TEI et sa normalisation</button><span id="finished"></span></p>
<p class="bar" id="info" style="color:#7a5a00"></p>
<script>
const post=async u=>{let r;try{r=await fetch(u.url||u,{method:'POST',headers:{'X-Livre':'__ID__'},body:u.body})}catch(e){avertir('Le serveur ne répond pas (tableau de bord fermé ?) : rien n’a été enregistré. Relancez-le, puis rechargez cette page.');throw e}
 if(r.status===409){avertir('Cette page est restée ouverte sur « __ID__ », mais l’interface sert maintenant un autre livre. Rien n’a été enregistré : rouvrez le livre depuis le tableau de bord.');throw new Error('autre livre')}
 if(!r.ok){avertir('Erreur '+r.status+' du serveur : rien n’a été enregistré.');throw new Error(r.status)}return r};
let C=[],D={},i=0;
const LAB={accept:'Acceptée',ocr_kept:'OCR gardé',edit:'Éditée',auto_accept:'Acceptée par la mémoire',auto_reject:'Refusée par la mémoire',delete:'Ligne supprimée (erreur de détection)'};
const $=id=>document.getElementById(id);
function esc(s){return s.replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]))}
function diff(a,b){a=a.normalize('NFC').split(' ');b=b.normalize('NFC').split(' ');const m=a.length,n=b.length,L=[...Array(m+1)].map(()=>Array(n+1).fill(0));
 for(let x=m-1;x>=0;x--)for(let y=n-1;y>=0;y--)L[x][y]=a[x]===b[y]?L[x+1][y+1]+1:Math.max(L[x+1][y],L[x][y+1]);
 let x=0,y=0,A=[],B=[];while(x<m||y<n){if(x<m&&y<n&&a[x]===b[y]){A.push(esc(a[x]));B.push(esc(b[y]));x++;y++}
 else if(y<n&&(x>=m||L[x][y+1]>=L[x+1][y])){B.push('<ins>'+esc(b[y])+'</ins>');y++}else{A.push('<del>'+esc(a[x])+'</del>');x++}}
 return [A.join(' '),B.join(' ')]}
function show(){if(!C.length){$('pos').textContent='Aucun cas.';return}
 const c=C[i],d=D[c.line_id],[o,p]=diff(c.ocr,c.proposal);
 $('pos').textContent=`${i+1} / ${C.length}`;$('meta').textContent=`page ${c.page} · WC ${c.wc}`;
 $('mem').textContent=[...c.hints.map(h=>h.startsWith('Claude')?h:'mémoire : '+h),...c.refused.map(r=>'déjà refusée, retirée : '+r),
  ...(c.cut||[]).map(r=>'ligne voisine, retiré : « '+r+' »')].join(' · ');
 $('plab').textContent=c.src==='claude'?(c.ocr===c.proposal?'Doute de Claude (pas de proposition)':'Proposition (Claude)'):'Proposition (Qwen3.5)';
 $('img').src='img/'+c.line_id;$('ocr').innerHTML=o;$('prop').innerHTML=p;
 $('st').textContent=d?'tranché':'pas encore tranché';$('st').className='st '+(d?d.decision:'');
 const v=$('verdict');document.body.classList.toggle('tranche',!!d);
 if(d){v.className='t verdict v-'+d.decision;v.innerHTML=`<span class="lab">${LAB[d.decision]}</span>${esc(d.decision==='delete'?c.ocr:d.text)}`}
 else{v.className='t verdict';v.textContent='Pas encore tranché : A, O ou E pour trancher, flèches pour passer'}
 $('done').textContent=`${Object.keys(D).length} décidées (dont ${Object.values(D).filter(d=>d.decision.startsWith('auto')).length} par la mémoire)`;$('ed').hidden=true}
async function save(decision,text){const c=C[i];const r={line_id:c.line_id,page:c.page,decision,ocr:c.ocr,text,pairs:c.pairs,lot:c.lot||undefined};
 await post({url:'decide',body:JSON.stringify(r)});D[c.line_id]=r;show()}  // on reste sur le cas : le verdict s'affiche
document.addEventListener('keydown',e=>{if($('cas').hidden)return;if(!$('ed').hidden){if(e.key==='Enter'){save('edit',$('inp').value.trim())}
 else if(e.key==='Escape'){$('ed').hidden=true}return}
 const k=e.key.toLowerCase(),c=C[i];
 if(k==='a')save('accept',c.proposal);else if(k==='o')save('ocr_kept',c.ocr);else if(k==='s')save('delete','');
 else if(k==='e'){e.preventDefault();$('ed').hidden=false;$('inp').value=(D[c.line_id]||{}).text||c.proposal;$('inp').focus()}
 else if(k==='n'){const j=C.findIndex((x,m)=>m>i&&!D[x.line_id]);const j0=j>=0?j:C.findIndex(x=>!D[x.line_id]);if(j0>=0){i=j0;show()}}
 else if(e.key==='ArrowRight'&&i<C.length-1){i++;show()}else if(e.key==='ArrowLeft'&&i>0){i--;show()}});
$('finish').onclick=async()=>{const left=C.filter(c=>!D[c.line_id]).length;
 if(!await confirmer(`Noter ce livre comme terminé ?${left?` (${left} cas non tranchés garderont l’OCR)`:''}\nLes décisions sont reportées dans l’ALTO ; le lot fera ensuite la TEI normalisée et sa relecture par Qwen.`))return;
 const r=await (await post('finish')).json();
 $('finished').textContent=`Livre noté terminé : ${r.changed} lignes modifiées dans l’ALTO. `+({lancée:'TEI et relecture de la normalisation lancées (une heure environ pour 100 pages).',lot:'Le lot qwen en cours fera la TEI et la relecture de la normalisation.','en cours':'Un calcul tourne déjà sur ce livre ; il fera la suite.'}[r.suite]||(r.suite||'').replace('file : ','Tableau de bord : '));$('finimsg').textContent=$('finished').textContent;$('finir').hidden=true;$('finish').blur()};
$('finir').onclick=()=>$('finish').onclick();$('revoir').onclick=()=>{$('fini').hidden=true;$('cas').hidden=false};
const press=k=>document.dispatchEvent(new KeyboardEvent('keydown',{key:k}));
document.querySelectorAll('.btns button[data-k]').forEach(b=>b.onclick=()=>{b.blur();press(b.dataset.k)});
$('apply').onclick=async()=>{$('applied').textContent='…';const r=await (await post('apply')).json();
 $('applied').textContent=`${r.changed} lignes modifiées dans l'ALTO (${r.decided} décisions reportées)`;$('apply').blur()};
fetch('cases').then(r=>r.json()).then(j=>{C=j.cases;D=j.decisions;i=Math.max(0,C.findIndex(c=>!D[c.line_id]));
 if(j.finished)$('finished').textContent='Livre noté terminé le '+j.finished+'. Une nouvelle décision le rouvre (TEI et normalisation seront refaites).';
 const left=C.filter(c=>!D[c.line_id]).length;
 $('info').textContent=(j.qwen_running?'Relecture Qwen encore en cours sur ce livre : rechargez la page plus tard pour voir les nouvelles lignes. ':'');
 show();if(C.length&&!left&&!j.qwen_running){$('cas').hidden=true;$('fini').hidden=false;
  $('finimsg').textContent=j.finished?'Livre noté terminé le '+j.finished+'.':'Cliquez sur « Livre terminé » pour passer à la suite.';$('finir').hidden=!!j.finished}});
</script></html>"""
PAGE = dialogues.installer(PAGE)


def etat(doc_id: str, mem: Memory) -> dict:
    """Avancement pour le tableau de bord : cas à trancher par vous (hors décisions d'office de la
    mémoire, sauf si vous les avez reprises) et cas déjà tranchés par vous."""
    cases = build_cases(doc_id, mem)
    done = tranchees(cases, last_decisions(OUTPUT / doc_id / "qwen" / "decisions.jsonl"))
    yours = {c["line_id"] for c in cases if c["line_id"] in done and not done[c["line_id"]]["decision"].startswith("auto")}
    mine = [c for c in cases if not c["auto"] or c["line_id"] in yours]
    return {"a_vous": len(mine), "par_vous": len(yours), "cas": len(cases)}


def prepare(doc_id: str, dec_path: Path) -> tuple[list[dict], dict, int, int]:
    """Cas à trancher, recalculés d'après les sorties Qwen et la mémoire du moment ; les décisions
    automatiques de la mémoire sont écrites pour les lignes encore jamais tranchées."""
    mem = Memory("*/qwen/decisions.jsonl", "ocr", reading_pairs)
    mem.write_tsv()
    cases = build_cases(doc_id, mem)
    done = tranchees(cases, last_decisions(dec_path))
    auto = [c for c in cases if c["auto"] and c["line_id"] not in done]
    with dec_path.open("a", encoding="utf-8") as fh:
        for c in auto:
            text = c["ocr"] if c["auto"] == "auto_reject" else c["proposal"]
            fh.write(json.dumps({"line_id": c["line_id"], "page": c["page"], "decision": c["auto"],
                                 "ocr": c["ocr"], "text": text, "pairs": c["pairs"]}, ensure_ascii=False) + "\n")
    todo = sum(1 for c in cases if c["line_id"] not in done and not c["auto"])
    return cases, line_boxes(doc_id), len(auto), todo


def qwen_running(doc_id: str) -> bool:
    return subprocess.run(["pgrep", "-f", "--", f"qwen_check.py --id {doc_id} "], capture_output=True).returncode == 0


def launch_rest(doc_id: str) -> str:
    """Met TEI et relecture de la normalisation dans la file du tableau de bord (un calcul à la fois) ;
    tableau fermé : les lance, sauf si un lot `qwen` ou un calcul sur ce livre s'en charge."""
    import urllib.request
    try:
        req = urllib.request.Request("http://127.0.0.1:8760/action", method="POST",
                                     data=json.dumps({"action": "suite", "id": doc_id}).encode())
        with urllib.request.urlopen(req, timeout=10) as r:
            return "file : " + json.load(r).get("message", "")
    except OSError:
        pass
    lot = subprocess.run(["pgrep", "-f", r"scripts/batch\.py .*--steps [^ ]*tei.*--boucle"], capture_output=True)
    if lot.returncode == 0:
        return "lot"
    if batch.busy(doc_id):
        return "en cours"
    log = LOGS / "batch" / f"tableau_{doc_id}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    cmd = [PY, "scripts/batch.py", "--ids", doc_id, "--steps", "tei,qwen_norm"]
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(f"\n=== {datetime.datetime.now():%Y-%m-%d %H:%M:%S} {' '.join(cmd)}\n")
        fh.flush()
        subprocess.Popen(["caffeinate", "-is"] + cmd, cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    return "lancée"


_books: dict[str, dict] = {}  # état par livre (boîtes des lignes, verrou), pour servir plusieurs livres
_books_lock = threading.Lock()


def _book(doc_id: str) -> dict:
    with _books_lock:
        if doc_id not in _books:
            dec_path = OUTPUT / doc_id / "qwen" / "decisions.jsonl"
            dec_path.parent.mkdir(parents=True, exist_ok=True)
            _books[doc_id] = {"lock": threading.Lock(), "boxes": None, "dec": dec_path, "backfill": False}
        return _books[doc_id]


def serve(doc_id: str, method: str, path: str, headers, body: bytes = b"", nav: str = "",
          suite=None) -> tuple[int, str, bytes]:
    """Une requête de l'interface d'un livre -> (code, type, contenu). Sert l'interface seule (main) ou
    montée dans le tableau de bord sous /livre/<id>/ocr/ (les URL de la page sont relatives).
    nav : barre de navigation du tableau ; suite : fonction appelée par « Livre terminé » (sinon launch_rest)."""
    bk = _book(doc_id)
    dec_path, lock = bk["dec"], bk["lock"]
    js = "application/json"
    if method == "GET":
        if path == "/":
            return 200, "text/html; charset=utf-8", PAGE.replace("__NAV__", nav).replace("__ID__", doc_id).encode()
        if path == "/cases":  # à chaque chargement de la page : nouvelles lignes relues comprises
            with lock:
                cases, bk["boxes"], _, _ = prepare(doc_id, dec_path)
                if not bk["backfill"]:
                    ecrire_exemples(doc_id, dec_path, bk["boxes"])
                    bk["backfill"] = True
                decisions = tranchees(cases, load(dec_path) if dec_path.exists() else {})
            finished = batch.load_state(doc_id).get("fait", {}).get(batch.HUMAN, "")[:16]
            return 200, js, json.dumps({"cases": cases, "decisions": decisions, "qwen_running": qwen_running(doc_id),
                                        "finished": finished}, ensure_ascii=False).encode()
        if path.startswith("/img/"):
            if bk["boxes"] is None:
                bk["boxes"] = line_boxes(doc_id)
            if path[5:] not in bk["boxes"]:
                return 404, "text/plain", b"ligne inconnue"
            png, (x, y, w, h) = bk["boxes"][path[5:]]
            m = max(6, h // 3)
            im = Image.open(OUTPUT / doc_id / "escriptorium" / png)
            crop = im.crop((max(0, x - m), max(0, y - m), min(im.width, x + w + m), min(im.height, y + h + m)))
            buf = io.BytesIO()
            crop.save(buf, "PNG")
            return 200, "image/png", buf.getvalue()
        return 404, "text/plain", b"introuvable"
    if headers.get("X-Livre") != doc_id:  # page restée ouverte sur un autre livre : on n'écrit rien
        return 409, "text/plain", "page d'un autre livre".encode()
    if path == "/apply":  # report dans l'ALTO de tout ce qui est tranché ; relançable à volonté
        with lock:
            stats, changed = apply_decisions.apply(doc_id)
        return 200, js, json.dumps({"decided": sum(stats.values()), "changed": changed}).encode()
    if path == "/finish":  # livre terminé : report dans l'ALTO, puis le lot fera TEI et normalisation
        with lock:
            stats, changed = apply_decisions.apply(doc_id)
            batch.mark(doc_id, batch.HUMAN, None, 0)
        rest = (suite or launch_rest)(doc_id)
        return 200, js, json.dumps({"decided": sum(stats.values()), "changed": changed, "suite": rest},
                                   ensure_ascii=False).encode()
    if path != "/decide":
        return 404, "text/plain", b"introuvable"
    rec = json.loads(body)
    with lock:
        with dec_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if bk["boxes"] is None:
            bk["boxes"] = line_boxes(doc_id)
        ecrire_exemples(doc_id, dec_path, bk["boxes"])
        batch.unmark(doc_id, [batch.HUMAN, "tei", "qwen_norm", batch.NORM_HUMAN])  # livre rouvert : TEI à refaire
    return 200, "text/plain", b"ok"


def make_handler(doc_id: str, serve_fn):
    """Serveur propre à une interface (usage en ligne de commande) ; serve_fn(method, path, headers, body)."""
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, method: str):
            n = int(self.headers.get("Content-Length") or 0)
            code, ctype, out = serve_fn(method, urlparse(self.path).path, self.headers, self.rfile.read(n) if n else b"")
            if code != 200:
                return self.send_error(code, out.decode())
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def do_GET(self):
            self.reply("GET")

        def do_POST(self):
            self.reply("POST")

    return H


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--id", required=True)
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    dec_path = OUTPUT / args.id / "qwen" / "decisions.jsonl"
    dec_path.parent.mkdir(parents=True, exist_ok=True)
    cases, _, n_auto, todo = prepare(args.id, dec_path)
    ecrire_exemples(args.id, dec_path)
    _book(args.id)["backfill"] = True
    print(f"{len(cases)} cas, dont {n_auto} tranchés par la mémoire ; {todo} à trancher"
          f" -> http://localhost:{args.port}  (Ctrl-C pour arrêter)\n"
          "Recharger la page fait apparaître les lignes relues depuis ; le bouton « Appliquer » reporte "
          "dans l'ALTO tout ce qui est tranché.")
    ThreadingHTTPServer(("127.0.0.1", args.port),
                        make_handler(args.id, lambda *r: serve(args.id, *r))).serve_forever()


if __name__ == "__main__":
    main()
