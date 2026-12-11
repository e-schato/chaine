"""Fenêtres de confirmation et de saisie dans la page.

Les fenêtres du navigateur (confirm, prompt, alert) ne s'affichent pas partout : le navigateur intégré
de Claude répond « Annuler » sans rien montrer, et le bouton semble mort. On les remplace par un <dialog>.
BALISE se place avant le script de chaque interface : confirmer(m) -> bool, saisir(m, texte) -> texte ou
null, avertir(m) ; toutes s'attendent avec await.
"""
BALISE = r"""<style>dialog.dem{font:16px/1.5 system-ui,sans-serif;max-width:34em;border:1px solid #999;border-radius:8px;padding:1.2em}
dialog.dem::backdrop{background:#0006}dialog.dem p{margin:0 0 1em;white-space:pre-line}dialog.dem input{width:100%;box-sizing:border-box;font:inherit;padding:.3em;margin-bottom:1em}
dialog.dem div{display:flex;gap:.6em;justify-content:flex-end}dialog.dem button{font:inherit;padding:.3em 1em}dialog.dem .oui{font-weight:600}</style>
<script>
function dem(m,champ,annuler){return new Promise(ok=>{const d=document.createElement('dialog');d.className='dem';
 const p=document.createElement('p');p.textContent=m;d.append(p);let i=null;
 if(champ!==null){i=document.createElement('input');i.value=champ;d.append(i)}
 const z=document.createElement('div'),non=document.createElement('button'),oui=document.createElement('button');
 oui.className='oui';oui.textContent='OK';non.textContent='Annuler';if(annuler)z.append(non);z.append(oui);d.append(z);
 let r=null;oui.onclick=()=>{r=i?i.value:true;d.close()};non.onclick=()=>d.close();
 d.addEventListener('keydown',e=>{e.stopPropagation();if(i&&e.key==='Enter'&&e.target===i){e.preventDefault();oui.click()}});
 d.addEventListener('close',()=>{d.remove();ok(r)});document.body.append(d);d.showModal();(i||oui).focus()})}
const confirmer=async m=>(await dem(m,null,true))===true,saisir=(m,t)=>dem(m,t||'',true),avertir=m=>dem(m,null,false);
</script>
"""


def installer(page: str) -> str:
    """Page avec les fenêtres, placées avant son premier script."""
    return page.replace("<script>", BALISE + "<script>", 1)
