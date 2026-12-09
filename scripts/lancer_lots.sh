#!/bin/zsh
# Lance toute la chaîne en tâches de fond, détachées du terminal (on peut le fermer) :
#   images (IA et BSB en parallèle) -> ocr,lettrines -> qwen,tei,qwen_norm
# (tei et qwen_norm seulement pour les livres notés « terminés » dans decide.py)
# Chaque lot est en --boucle : il prend les livres au fur et à mesure que le lot précédent
# les prépare, et s'arrête quand plus aucun lot ne travaille. Sans Internet, les lots
# « images » attendent (ils reprennent seuls au retour du réseau) et les autres traitent
# les livres déjà téléchargés. Un lot déjà en cours n'est pas relancé.
#
# Usage : zsh scripts/lancer_lots.sh [images] [ocr] [qwen]     (sans argument : les trois)
# Suivi : .venv/bin/python scripts/batch.py --etat   et   tail -f ../travail/logs/batch_*.log
# Arrêt : pkill -f scripts/batch.py   (arrêt propre ; les étapes faites sont gardées, relancer reprend)
cd "${0:A:h}/.." || exit 1          # dépôt de la chaîne
LOGS=${CHAINE_TRAVAIL:-../travail}/logs  # journaux : dossier de travail voisin
mkdir -p "$LOGS"
if (( $# )); then wanted=("$@"); else wanted=(images ocr qwen); fi

lance() {  # lance() <journal> <options de batch.py…>
  local journal=$1; shift
  if pgrep -f -- "scripts/batch.py $*" >/dev/null; then
    echo "déjà en cours : batch.py $*"
    return
  fi
  nohup caffeinate -is .venv/bin/python scripts/batch.py "$@" >> "$LOGS/$journal" 2>&1 &
  echo "lancé : batch.py $*   (journal : $LOGS/$journal)"
}

if (( ${wanted[(Ie)images]} )); then
  lance batch_images_IA.log --steps images --source IA --ordre pages --min-free 15 --boucle
  lance batch_images_BSB.log --steps images --source BSB --ordre pages --min-free 15 --boucle
fi
if (( ${wanted[(Ie)ocr]} )); then
  lance batch_ocr.log --steps ocr,lettrines --ordre pages --boucle
fi
if (( ${wanted[(Ie)qwen]} )); then
  sleep 30  # laisse les autres lots s'inscrire avant que le lot qwen ne cherche du travail
  lance batch_qwen.log --steps qwen,tei,qwen_norm --ordre pages --boucle
fi
echo "Mac branché sur secteur et capot ouvert : capot fermé, le Mac se met en veille et tout s'arrête."
