/* Layout partagé Fluxo : état de connexion dans le nav + footer riche.
   Inclure <script src="layout.js"></script> sur chaque page. */
(function(){
  const user = localStorage.fluxo_user;

  function initNav(){
    const links = document.querySelector('nav .links');
    if(!links) return;
    const page = (location.pathname.split('/').pop() || 'index.html');
    const act = p => page===p ? ' class="navactive"' : '';
    const credits = (+(localStorage.credits||8000)).toLocaleString('fr-FR');
    // on RECONSTRUIT entièrement le nav -> zéro doublon, cohérent sur toutes les pages
    if(user){
      links.innerHTML =
        `<a href="projets.html"${act('projets.html')}>Mes automatisations</a>`+
        `<a href="securite.html"${act('securite.html')}>Sécurité</a>`+
        `<a href="credits.html" class="credits" id="credits">${credits} crédits</a>`+
        `<span class="account" style="cursor:pointer;position:relative">
           <span class="av-mini">${(user[0]||'?').toUpperCase()}</span>
           <div class="acct-menu">
             <div class="acct-head"><b>${(localStorage.fluxo_name||user.split('@')[0])}</b><div class="small">${user}</div></div>
             <a href="profil.html">Mon profil</a>
             <a href="credits.html">Crédits et abonnement</a>
             <a href="profil.html#affil">Programme d'affiliation</a>
             <a class="danger" id="logoutBtn">Se déconnecter</a>
           </div></span>`;
      const wrap = links.querySelector('.account'), menu = wrap.querySelector('.acct-menu');
      wrap.querySelector('.av-mini').onclick = (e)=>{ e.stopPropagation(); menu.classList.toggle('open'); };
      document.addEventListener('click', ()=>{ menu.classList.remove('open'); });
      links.querySelector('#logoutBtn').onclick = ()=>{
        localStorage.removeItem('fluxo_user'); location.href='index.html'; };
    } else {
      links.innerHTML =
        `<a href="app.html"${act('app.html')}>Créer</a>`+
        `<a href="securite.html"${act('securite.html')}>Sécurité</a>`+
        `<a href="credits.html"${act('credits.html')}>Crédits</a>`+
        `<a class="cta" href="connexion.html">Se connecter</a>`;
    }
  }

  function initFooter(){
    const foot = document.querySelector('footer');
    if(!foot) return;
    foot.className = 'site-footer';
    foot.innerHTML = `
      <div class="foot-grid">
        <div class="foot-col foot-brand">
          <div class="foot-logo">Flux<span>o</span></div>
          <p>Des automatisations qui marchent, prouvées par exécution réelle avant livraison.</p>
        </div>
        <div class="foot-col">
          <h4>Produit</h4>
          <a href="app.html">Créer une automatisation</a>
          <a href="projets.html">Mes automatisations</a>
          <a href="credits.html">Crédits et tarifs</a>
        </div>
        <div class="foot-col">
          <h4>Sécurité et données</h4>
          <a href="securite.html">Politique de sécurité</a>
          <a href="securite.html">Conformité RGPD</a>
          <a href="securite.html">Traitement des données</a>
          <a href="securite.html">Sous-traitants</a>
        </div>
        <div class="foot-col">
          <h4>Légal</h4>
          <a href="conditions.html">Conditions d'utilisation</a>
          <a href="conditions.html#confidentialite">Politique de confidentialité</a>
          <a href="conditions.html#cookies">Cookies</a>
          <a href="conditions.html#mentions">Mentions légales</a>
        </div>
        <div class="foot-col">
          <h4>Aide</h4>
          <a href="mailto:contact@fluxo.fr">Nous contacter</a>
          <a href="mailto:securite@fluxo.fr">Question sécurité</a>
          <a href="connexion.html">Connexion</a>
        </div>
      </div>
      <div class="foot-bottom">
        <span>© 2026 Fluxo. Construit avec rigueur, mesuré, jamais promis.</span>
        <span>Hébergé dans l'Union européenne.</span>
      </div>`;
  }

  // liens intelligents : connecté -> "Commencer"/"Se connecter" vont DIRECTEMENT au
  // bon endroit (fini le passage éclair par la page de connexion qui "clignote")
  function initSmartLinks(){
    if(!user) return;
    document.querySelectorAll('a[href="connexion.html"]').forEach(a=>{
      if(a.closest('.foot-col')){ a.href='projets.html'; a.textContent='Mes automatisations'; return; }
      a.href = /commencer/i.test(a.textContent) ? 'app.html' : 'projets.html';
      if(/se connecter/i.test(a.textContent)) a.textContent='Mon espace';
    });
  }

  if(document.readyState === 'loading'){
    document.addEventListener('DOMContentLoaded', ()=>{ initNav(); initFooter(); initSmartLinks(); });
  } else { initNav(); initFooter(); initSmartLinks(); }
})();

/* Affiliation : si on arrive via un lien ?ref=..., on retient le parrain jusqu'à l'inscription */
(function(){
  try{
    const ref = new URLSearchParams(location.search).get('ref');
    if(ref && !localStorage.fluxo_user) localStorage.fluxo_ref_pending = ref;
  }catch(e){}
})();

/* Toast global : feedback discret, à la place des alert() bloquants */
window.toast = function(msg){
  let t = document.querySelector('.toast');
  if(!t){ t = document.createElement('div'); t.className='toast'; document.body.appendChild(t); }
  t.textContent = msg;
  requestAnimationFrame(()=>t.classList.add('show'));
  clearTimeout(t._h); t._h = setTimeout(()=>t.classList.remove('show'), 2600);
};

/* Commande vocale : dictée en français via la reconnaissance vocale NATIVE du navigateur
   (aucune dépendance, aucun appel externe). Attache un bouton micro à un champ texte.
   Marche sur HTTPS (ou localhost) + autorisation micro. Absente -> le bouton se cache. */
window.fluxoAttachVoice = function(btn, target){
  if(!btn || !target || btn._voiceWired) return;
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if(!SR){ btn.style.display = 'none'; return; }   // navigateur sans reconnaissance
  btn._voiceWired = true;
  let rec = null, listening = false;
  btn.setAttribute('title', 'Dicter à la voix');
  btn.addEventListener('click', function(e){
    e.preventDefault();
    if(listening){ try{ rec.stop(); }catch(_){} return; }
    rec = new SR();
    rec.lang = 'fr-FR'; rec.interimResults = true; rec.continuous = false;
    const base = target.value ? target.value.replace(/\s+$/,'') + ' ' : '';
    rec.onstart = ()=>{ listening = true; btn.classList.add('listening'); };
    rec.onend   = ()=>{ listening = false; btn.classList.remove('listening'); };
    rec.onerror = (ev)=>{ listening = false; btn.classList.remove('listening');
      if(ev && ev.error === 'not-allowed') window.toast && window.toast('Autorisez le micro pour dicter.'); };
    rec.onresult = (ev)=>{
      let txt = '';
      for(let i = 0; i < ev.results.length; i++) txt += ev.results[i][0].transcript;
      target.value = base + txt;
      target.dispatchEvent(new Event('input', {bubbles:true}));   // déclenche autoGrow / oninput
    };
    try{ rec.start(); }catch(_){}
  });
};

/* auto-branche tout bouton [data-voice] -> #id du champ cible (pour les champs statiques) */
(function(){
  function wire(){ document.querySelectorAll('[data-voice]').forEach(b=>{
    window.fluxoAttachVoice(b, document.getElementById(b.getAttribute('data-voice'))); }); }
  if(document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire);
  else wire();
})();
