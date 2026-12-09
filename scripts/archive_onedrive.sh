#!/bin/zsh
# Déplace un livre terminé (travail/output/<id>) vers OneDrive et laisse un lien à sa place :
# les scripts continuent de fonctionner (les fichiers libérés sont re-téléchargés à l'ouverture).
# Le PDF source (travail/data/pdf/<id>.pdf) est déplacé dans le même dossier OneDrive.
#
#   scripts/archive_onedrive.sh <id>          déplacement + lien
#   swift scripts/onedrive.swift status ~/Library/CloudStorage/.../lorenzo_corpus/<id>
#   swift scripts/onedrive.swift evict  ~/Library/CloudStorage/.../lorenzo_corpus/<id>
set -euo pipefail
ROOT=${0:A:h:h}                              # dépôt de la chaîne
TRAVAIL=${CHAINE_TRAVAIL:-${ROOT:h}/travail}  # dossier de travail voisin
# dossier OneDrive : variable CHAINE_ONEDRIVE (même valeur par défaut que scripts/chemins.py)
ONEDRIVE=${CHAINE_ONEDRIVE:-$HOME/Library/CloudStorage/OneDrive-UniversitédeGenève/github}
CORPUS="$ONEDRIVE/lorenzo_corpus"
id=$1
src="$TRAVAIL/output/$id"
dst="$CORPUS/$id"

[[ -L $src ]] && { echo "déjà archivé : $src -> $(readlink $src)"; exit 0; }
[[ -d $src ]] || { echo "introuvable : $src"; exit 1; }
[[ -e $dst ]] && { echo "existe déjà sur OneDrive : $dst"; exit 1; }
if pgrep -f "(qwen_check|decide|apply_decisions|make_tei|ocr_pipeline|fix_dropcaps).py.*$id" >/dev/null; then
  echo "un traitement tourne encore sur $id : on n'y touche pas"; exit 1
fi

mkdir -p "$CORPUS"
n_src=$(find "$src" -type f | wc -l)
cp -R "$src" "$dst"
[[ -f "$TRAVAIL/data/pdf/$id.pdf" ]] && cp "$TRAVAIL/data/pdf/$id.pdf" "$dst/"
n_dst=$(find "$dst" -type f ! -name "$id.pdf" | wc -l)
if [[ $n_src -ne $n_dst ]] || ! diff -rq "$src" "$dst" -x "$id.pdf" >/dev/null; then
  echo "copie incomplète ($n_dst/$n_src) : rien n'est supprimé"; exit 1
fi
rm -rf "$src"
ln -s "$dst" "$src"
[[ -f "$TRAVAIL/data/pdf/$id.pdf" ]] && rm "$TRAVAIL/data/pdf/$id.pdf" && ln -s "$dst/$id.pdf" "$TRAVAIL/data/pdf/$id.pdf"
echo "$id -> $dst ($n_dst fichiers + PDF) ; envoi OneDrive en cours"
