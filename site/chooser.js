/* Sélecteur de compte façon Google, réutilisable (connexion + connecteurs).
   usage: openChooser({provider:'Google', appName:'Fluxo', onPick:(email)=>{}}) */

const CHOOSER_CSS = `
.gchooser{position:fixed;inset:0;background:#0e0e0e;z-index:100;display:flex;
  align-items:center;justify-content:center;font-family:'Google Sans',Roboto,system-ui,sans-serif}
.gchooser .box{background:#1f1f1f;border-radius:28px;max-width:920px;width:94%;
  min-height:480px;display:flex;padding:48px 40px;gap:40px;color:#e3e3e3;position:relative}
.gchooser .left{flex:1;min-width:280px}
.gchooser .glogo{font-size:28px;font-weight:500;margin-bottom:26px;letter-spacing:.5px}
.gchooser .glogo .b{color:#4285F4}.gchooser .glogo .r{color:#EA4335}
.gchooser .glogo .y{color:#FBBC05}.gchooser .glogo .g{color:#34A853}
.gchooser h2{font-size:34px;font-weight:400;color:#fff;margin-bottom:14px;font-family:inherit}
.gchooser .sub{font-size:15px;color:#bdbdbd}
.gchooser .sub b{color:#8ab4f8;font-weight:500}
.gchooser .right{flex:1.2;display:flex;flex-direction:column;justify-content:center}
.gchooser .acct{display:flex;align-items:center;gap:16px;padding:14px 10px;
  border-bottom:1px solid #3a3a3a;cursor:pointer;border-radius:8px}
.gchooser .acct:hover{background:#2a2a2a}
.gchooser .av{width:36px;height:36px;border-radius:50%;display:flex;align-items:center;
  justify-content:center;color:#fff;font-weight:600;font-size:16px;flex-shrink:0}
.gchooser .acct b{display:block;font-size:15px;color:#fff;font-weight:500}
.gchooser .acct .em{font-size:13.5px;color:#bdbdbd}
.gchooser .other{display:flex;align-items:center;gap:16px;padding:16px 10px;cursor:pointer;
  color:#e3e3e3;font-size:15px;border-radius:8px}
.gchooser .other:hover{background:#2a2a2a}
.gchooser .other .ic{width:36px;height:36px;border-radius:50%;border:1.5px solid #8a8a8a;
  display:flex;align-items:center;justify-content:center;font-size:18px;color:#bdbdbd}
.gchooser .legal{font-size:13px;color:#9a9a9a;margin-top:26px;line-height:1.5}
.gchooser .legal a{color:#8ab4f8;text-decoration:none}
.gchooser .foot{position:absolute;bottom:14px;left:40px;right:40px;display:flex;
  font-size:12.5px;color:#9a9a9a}
.gchooser .foot .links{margin-left:auto;display:flex;gap:26px}
.gchooser .foot a{color:#9a9a9a;text-decoration:none}
.gchooser .close{position:absolute;top:18px;right:22px;color:#9a9a9a;cursor:pointer;
  font-size:22px;background:none;border:none}
.gchooser input.newacct{background:#2a2a2a;border:1px solid #4a4a4a;border-radius:8px;
  color:#fff;padding:12px;width:100%;font-size:15px;margin-top:10px}
@media(max-width:760px){.gchooser .box{flex-direction:column;gap:18px;padding:32px 22px}}
`;

(function(){ const s=document.createElement('style'); s.textContent=CHOOSER_CSS; document.head.appendChild(s); })();

const PROVIDER_LOGOS = {
  Google: '<span class="b">G</span><span class="r">o</span><span class="y">o</span><span class="b">g</span><span class="g">l</span><span class="r">e</span>',
  Facebook: '<span style="color:#1877F2;font-weight:700">facebook</span>',
  Apple: '<span style="color:#fff">⌘ Apple</span>'
};
const AV_COLORS = ['#e91e63','#607d8b','#009688','#7b1fa2','#f57c00'];

function chooserAccounts(){
  const saved = JSON.parse(localStorage.fluxo_accounts || '[]');
  if(saved.length) return saved;
  const base = [];
  if(localStorage.fluxo_user && localStorage.fluxo_user.includes('@'))
    base.push({name:'Mon compte', email:localStorage.fluxo_user});
  base.push({name:'Compte de démonstration', email:'demo@fluxo.fr'});
  return base;
}
function rememberAccount(email){
  const a = chooserAccounts().filter(x=>x.email!==email);
  a.unshift({name: email.split('@')[0], email});
  localStorage.fluxo_accounts = JSON.stringify(a.slice(0,5));
}

function openChooser(opts){
  const {provider='Google', appName='Fluxo', onPick} = opts;
  const el = document.createElement('div');
  el.className = 'gchooser';
  const accounts = chooserAccounts();
  el.innerHTML = `
    <div class="box">
      <button class="close" title="Fermer">✕</button>
      <div class="left">
        <div class="glogo">${PROVIDER_LOGOS[provider]||provider}</div>
        <h2>Sélectionnez un compte</h2>
        <p class="sub">pour accéder à l'application <b>${appName}</b></p>
      </div>
      <div class="right">
        ${accounts.map((a,i)=>`
          <div class="acct" data-em="${a.email}">
            <div class="av" style="background:${AV_COLORS[i%AV_COLORS.length]}">${(a.name||a.email)[0].toUpperCase()}</div>
            <div><b>${a.name||a.email.split('@')[0]}</b><span class="em">${a.email}</span></div>
          </div>`).join('')}
        <div class="other" id="chOther">
          <div class="ic">👤</div><span>Utiliser un autre compte</span>
        </div>
        <input class="newacct" id="chNew" placeholder="votre@adresse.fr" hidden>
        <p class="legal">Avant d'utiliser l'appli ${appName}, vous pouvez consulter ses
          <a href="securite.html" target="_blank">Règles de confidentialité</a> et ses
          <a href="securite.html" target="_blank">Conditions d'utilisation</a>.</p>
      </div>
      <div class="foot"><span>Français (France)</span>
        <div class="links"><a href="#">Aide</a><a href="securite.html" target="_blank">Confidentialité</a><a href="securite.html" target="_blank">Conditions</a></div>
      </div>
    </div>`;
  document.body.appendChild(el);
  const close = ()=> el.remove();
  el.querySelector('.close').onclick = close;
  el.querySelectorAll('.acct').forEach(a=>a.onclick = ()=>{
    const em = a.dataset.em; rememberAccount(em); close(); onPick && onPick(em);
  });
  el.querySelector('#chOther').onclick = ()=>{
    const inp = el.querySelector('#chNew'); inp.hidden=false; inp.focus();
    inp.onkeydown = e=>{ if(e.key==='Enter' && inp.value.includes('@')){
      rememberAccount(inp.value); close(); onPick && onPick(inp.value); } };
  };
}
