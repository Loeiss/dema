/* Layout partagé Fluxo : état de connexion dans le nav + footer riche.
   Inclure <script src="layout.js"></script> sur chaque page. */
(function(){
  // Un seul origin local : les cookies HttpOnly et les retours OAuth ne sont pas
  // partageables entre 127.0.0.1 et localhost.
  if(location.hostname==='127.0.0.1'){
    const port=location.port?':'+location.port:'';
    location.replace('http://localhost'+port+location.pathname+location.search+location.hash);
    return;
  }
  let user = localStorage.fluxo_user || '';
  const CREDIT_CACHE_KEY = 'fluxo_server_credits_cache';
  const PROTECTED_PAGES = new Set(['app.html','projets.html','profil.html','credits.html']);
  const ACCOUNT_DATA_KEYS = [
    'fluxo_runs','fluxo_wizard','fluxo_activeBuild','fluxo_resumeId','fluxo_profile',
    'fluxo_email','fluxo_telegram','fluxo_telegram_chat','fluxo_credentials',
    'fluxo_credvault','fluxo_keyvault','fluxo_source_keys','fluxo_members',
    'fluxo_platforms','fluxo_n8n_url','fluxo_n8n_key',CREDIT_CACHE_KEY,
  ];

  function pageName(){ return location.pathname.split('/').pop() || 'index.html'; }
  function clearAccountData(){ ACCOUNT_DATA_KEYS.forEach(key=>localStorage.removeItem(key)); }
  function clearIdentity(){
    ['fluxo_user','fluxo_name','fluxo_workspace'].forEach(key=>localStorage.removeItem(key));
    user='';
  }
  function adoptAccount(account){
    if(!account || !account.email || !account.workspace_id) return null;
    const oldWorkspace=String(localStorage.fluxo_workspace||'');
    const oldUser=String(localStorage.fluxo_user||'').toLowerCase();
    const nextWorkspace=String(account.workspace_id);
    const nextUser=String(account.email).toLowerCase();
    if((oldWorkspace && oldWorkspace!==nextWorkspace) || (oldUser && oldUser!==nextUser)){
      clearAccountData();
      localStorage.removeItem('fluxo_org');
      localStorage.removeItem('fluxo_org_role');
    }
    localStorage.fluxo_workspace=nextWorkspace;
    localStorage.fluxo_user=nextUser;
    if(account.display_name) localStorage.fluxo_name=String(account.display_name).slice(0,120);
    user=nextUser;
    return account;
  }
  async function endSession(redirect){
    clearIdentity();
    localStorage.removeItem(CREDIT_CACHE_KEY);
    if(redirect && PROTECTED_PAGES.has(pageName())){
      location.replace('connexion.html?session=expired');
    }
  }
  async function logoutSession(){
    try{ await fetch('/api/auth/logout',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:'{}'}); }
    catch(_){ /* le nettoyage local reste nécessaire même hors-ligne */ }
    await endSession(false);
    location.href='index.html';
  }
  const sessionReady=fetch('/api/auth/me',{credentials:'same-origin',cache:'no-store',headers:{'Accept':'application/json'}})
    .then(async response=>{
      const body=await response.json().catch(()=>({}));
      if(response.ok && body.authenticated && body.account) return adoptAccount(body.account);
      await endSession(true);
      return null;
    })
    .catch(()=>{
      // Une panne réseau ne doit pas effacer une session potentiellement valide.
      // Les opérations sensibles restent de toute façon refusées côté serveur.
      return null;
    });
  window.FluxoSession={ready:sessionReady,adopt:adoptAccount,expire:()=>endSession(true),logout:logoutSession};

  function normaliseCredits(raw){
    const c=(raw&&raw.credits)||raw;
    if(!c || typeof c!=='object') return null;
    const out={};
    ['allowance','spent','reserved','available'].forEach(k=>{
      const n=Number(c[k]); out[k]=Number.isFinite(n)?Math.max(0,Math.floor(n)):0;
    });
    out.period=String(c.period||'');
    out.workspace_id=String(raw&&raw.workspace_id || localStorage.fluxo_workspace || '');
    return out;
  }
  function cachedCredits(){
    try{
      const raw=JSON.parse(localStorage.getItem(CREDIT_CACHE_KEY)||'null');
      if(!raw || !raw.workspace_id || raw.workspace_id!==localStorage.fluxo_workspace) return null;
      return normaliseCredits(raw);
    }
    catch(e){ return null; }
  }
  function paintCredits(c){
    if(!c) return;
    document.querySelectorAll('#credits, #navCredits').forEach(el=>{
      el.textContent=c.available.toLocaleString('fr-FR')+' crédits';
      el.dataset.creditSource='server';
    });
  }
  let creditsRequest=null;
  async function loadCredits(force){
    const account=await sessionReady;
    if(!account) throw new Error('Connexion Fluxo requise');
    if(creditsRequest && !force) return creditsRequest;
    creditsRequest=fetch('/api/credits',{method:'GET',credentials:'same-origin',cache:'no-store',headers:{'Accept':'application/json'}})
      .then(async r=>{
        let body={}; try{ body=await r.json(); }catch(e){}
        if(r.status===401){ await endSession(true); throw new Error('Connexion Fluxo requise'); }
        if(!r.ok || !body.ok) throw new Error((body&&body.message)||'Solde indisponible');
        const c=normaliseCredits(body);
        if(!c) throw new Error('Réponse de crédits invalide');
        try{ localStorage.setItem(CREDIT_CACHE_KEY,JSON.stringify(Object.assign({},c,{workspace_id:account.workspace_id}))); }catch(e){}
        paintCredits(c);
        window.dispatchEvent(new CustomEvent('fluxo:credits',{detail:c}));
        return c;
      })
      .finally(()=>{ creditsRequest=null; });
    return creditsRequest;
  }
  // Le cache sert uniquement à éviter un badge vide pendant le chargement. Toute
  // décision payante doit appeler refresh() et être acceptée par le serveur.
  window.FluxoCredits={refresh:()=>loadCredits(true),load:()=>loadCredits(false),cached:cachedCredits,paint:paintCredits,normalise:normaliseCredits};

  function initNav(){
    const links = document.querySelector('nav .links');
    if(!links) return;
    const page = pageName();
    const act = p => page===p ? ' class="navactive"' : '';
    const cached = cachedCredits();
    const credits = cached ? cached.available.toLocaleString('fr-FR')+' crédits' : 'Crédits';
    // on RECONSTRUIT entièrement le nav -> zéro doublon, cohérent sur toutes les pages
    if(user){
      // badge d'espace : on VOIT qu'on travaille dans l'organisation (cliquable -> réglages)
      const org = String(localStorage.fluxo_org||'').replace(/[<>&"]/g,'').slice(0,32);
      // « Sécurité » quitte le nav principal (rien à y faire pendant la création) :
      // il vit dans le menu du compte + le footer (décision du 18/07)
      links.innerHTML =
        (org ? `<a class="org-chip" href="profil.html" title="Espace de travail : ${org}">⌂ ${org}</a>` : '')+
        `<a href="projets.html"${act('projets.html')}>Mes automatisations</a>`+
        `<a href="credits.html" class="credits" id="credits">${credits}</a>`+
        `<span class="account" style="cursor:pointer;position:relative">
           <span class="av-mini">${(user[0]||'?').toUpperCase()}</span>
           <div class="acct-menu">
             <div class="acct-head"><b>${(localStorage.fluxo_name||user.split('@')[0])}</b><div class="small">${user}</div></div>
             <a href="profil.html">Mon profil</a>
             <a href="credits.html">Crédits et abonnement</a>
             <a href="securite.html">Sécurité et données</a>
             <a class="danger" id="logoutBtn">Se déconnecter</a>
           </div></span>`;
      const wrap = links.querySelector('.account'), menu = wrap.querySelector('.acct-menu');
      wrap.querySelector('.av-mini').onclick = (e)=>{ e.stopPropagation(); menu.classList.toggle('open'); };
      document.addEventListener('click', ()=>{ menu.classList.remove('open'); });
      links.querySelector('#logoutBtn').onclick = logoutSession;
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
    // pages de TRAVAIL (création d'automatisation) : footer MINI d'une ligne — le grand
    // footer marketing y mangeait un tiers de l'écran (retour du 21/07)
    const page = (location.pathname.split('/').pop() || 'index.html');
    if(page === 'app.html'){
      foot.className = 'site-footer foot-mini';
      foot.innerHTML = `<div class="foot-mini-row">
        <span>© 2026 Fluxo</span>
        <span><a href="securite.html">Sécurité et données</a> · <a href="conditions.html">Conditions</a> · <a href="mailto:contact@fluxo.fr">Contact</a></span>
      </div>`;
      return;
    }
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

  function initialise(){
    initNav(); initFooter(); initSmartLinks();
    sessionReady.then(account=>{
      if(!account) return;
      initNav(); initSmartLinks(); loadCredits(false).catch(()=>{});
    });
  }
  if(document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initialise);
  else initialise();
})();

/* Affiliation : si on arrive via un lien ?ref=..., on retient le parrain jusqu'à l'inscription */
(function(){
  try{
    const ref = new URLSearchParams(location.search).get('ref');
    if(ref && !localStorage.fluxo_user) localStorage.fluxo_ref_pending = ref;
  }catch(e){}
})();

/* Invitation d'organisation : OUVRIR le lien ?invite=...&org=... fait vraiment rejoindre
   l'espace (badge dans le nav + rôle Membre), dès que la personne est connectée.
   La synchronisation des membres entre appareils viendra avec les comptes serveur. */
(function(){
  try{
    const p = new URLSearchParams(location.search);
    const org = p.get('org'), inv = p.get('invite');
    if(inv && org) localStorage.fluxo_org_invite = JSON.stringify({org, token: inv});
    const pend = JSON.parse(localStorage.fluxo_org_invite || 'null');
    if(pend && pend.org && localStorage.fluxo_user){
      localStorage.fluxo_org = pend.org;
      localStorage.fluxo_org_role = 'Membre';
      localStorage.removeItem('fluxo_org_invite');
      setTimeout(()=>{ window.toast && window.toast('Vous avez rejoint l\'espace « ' + pend.org + ' ».'); }, 400);
    }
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

/* Modale du site : remplace les confirm()/prompt() natifs (« pop-up navigateur » moche).
   Belle boîte centrée, clavier (Entrée = OK, Échap = Annuler), clic dehors = Annuler.
   Renvoie une Promise : confirm -> booléen ; prompt -> texte ou null ; alert -> true. */
function _fxEsc(s){ return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
window.fluxoModal = function(opts){
  opts = opts || {};
  return new Promise(resolve=>{
    const old = document.querySelector('.fx-modal-back'); if(old) old.remove();
    const isPrompt = opts.kind==='prompt', isAlert = opts.kind==='alert';
    const back = document.createElement('div'); back.className='fx-modal-back';
    const card = document.createElement('div'); card.className='fx-modal';
    card.innerHTML =
      (opts.title?'<h3 class="fx-modal-title">'+_fxEsc(opts.title)+'</h3>':'')
      +'<div class="fx-modal-msg">'+_fxEsc(opts.message||'')+'</div>'
      +(isPrompt?'<input class="fx-modal-input" type="text" placeholder="'+_fxEsc(opts.placeholder||'')+'" value="'+_fxEsc(opts.value||'')+'">':'')
      +'<div class="fx-modal-actions">'
        +(isAlert?'':'<button class="secondary fx-cancel">'+_fxEsc(opts.cancelText||'Annuler')+'</button>')
        +'<button class="'+(opts.danger?'fx-danger':'primary')+' fx-ok">'+_fxEsc(opts.okText||(isAlert?'OK':'Confirmer'))+'</button>'
      +'</div>';
    back.appendChild(card); document.body.appendChild(back);
    const input = card.querySelector('.fx-modal-input');
    function close(val){ back.classList.remove('show'); document.removeEventListener('keydown', onKey);
      setTimeout(()=>{ if(back.parentNode) back.parentNode.removeChild(back); }, 160); resolve(val); }
    function ok(){ close(isPrompt ? (input?input.value:'') : true); }
    function cancel(){ close(isPrompt ? null : false); }
    card.querySelector('.fx-ok').addEventListener('click', ok);
    const cx = card.querySelector('.fx-cancel'); if(cx) cx.addEventListener('click', cancel);
    back.addEventListener('click', e=>{ if(e.target===back && !isAlert) cancel(); });
    function onKey(e){ if(e.key==='Enter'){ e.preventDefault(); ok(); } else if(e.key==='Escape'){ e.preventDefault(); if(!isAlert) cancel(); else ok(); } }
    document.addEventListener('keydown', onKey);
    requestAnimationFrame(()=>{ back.classList.add('show'); if(input){ input.focus(); input.select(); } else card.querySelector('.fx-ok').focus(); });
  });
};
window.fluxoConfirm = function(message, opts){ return window.fluxoModal(Object.assign({kind:'confirm', message:message}, opts||{})); };
window.fluxoAlert   = function(message, opts){ return window.fluxoModal(Object.assign({kind:'alert',   message:message}, opts||{})); };
window.fluxoPrompt  = function(message, opts){ return window.fluxoModal(Object.assign({kind:'prompt',  message:message}, opts||{})); };

/* Commande vocale : reconnaissance native quand le navigateur la fournit (aucune clé
   serveur requise), sinon transcription Whisper via MediaRecorder + /api/transcribe.
   Clic = démarrer / re-clic = terminer. Attache un bouton micro à un champ texte. */
window.fluxoAttachVoice = function(btn, target){
  if(!btn || !target || btn._voiceWired) return;
  const md = navigator.mediaDevices;
  const NativeRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const canRecord = !!(md && md.getUserMedia && window.MediaRecorder);
  if(!NativeRecognition && !canRecord){ btn.style.display = 'none'; return; }
  btn._voiceWired = true;
  btn.setAttribute('title', 'Dicter à la voix (cliquez pour parler, re-cliquez pour transcrire)');
  const MAX_MS = 60000, MAX_BYTES = 190000;   // ~1 min ; le moteur limite le corps à 200 Ko
  let rec = null, nativeRec = null, stream = null, chunks = [], state = 'idle', cutoff = null;
  function setState(s){ state = s;
    btn.classList.toggle('listening', s === 'recording');
    btn.classList.toggle('working',  s === 'working'); }
  function stopStream(){ if(stream){ stream.getTracks().forEach(t=>t.stop()); stream = null; } }
  function insertText(text){
    text = String(text||'').trim(); if(!text) return false;
    const base = target.value ? target.value.replace(/\s+$/,'') + ' ' : '';
    target.value = base + text;
    target.dispatchEvent(new Event('input', { bubbles:true }));
    target.focus(); return true;
  }
  function startNative(){
    let heard = false;
    try{ nativeRec = new NativeRecognition(); }
    catch(_){ if(canRecord) startRec(); return; }
    nativeRec.lang = 'fr-FR'; nativeRec.continuous = false; nativeRec.interimResults = false;
    nativeRec.onresult = e=>{
      let text='';
      for(let i=e.resultIndex||0;i<e.results.length;i++) text += (e.results[i][0]&&e.results[i][0].transcript)||'';
      heard = insertText(text) || heard;
    };
    nativeRec.onerror = e=>{
      if(e && (e.error==='not-allowed'||e.error==='service-not-allowed'))
        window.toast && window.toast('Autorisez le micro dans le navigateur pour dicter.');
      else if(e && e.error!=='aborted' && e.error!=='no-speech')
        window.toast && window.toast('La dictée vocale a échoué — réessayez.');
    };
    nativeRec.onend = ()=>{
      if(cutoff){ clearTimeout(cutoff); cutoff=null; }
      nativeRec=null; setState('idle');
      if(!heard) window.toast && window.toast('Je n’ai rien entendu — réessayez en parlant plus près du micro.');
    };
    try{ nativeRec.start(); setState('recording');
      window.toast && window.toast('Parlez, puis re-cliquez le micro pour terminer.');
      cutoff=setTimeout(()=>{ if(nativeRec) try{ nativeRec.stop(); }catch(_){} },MAX_MS);
    }catch(_){ nativeRec=null; setState('idle'); if(canRecord) startRec(); }
  }
  async function startRec(){
    try{ stream = await md.getUserMedia({ audio: true }); }
    catch(err){ try{ console.warn('[Fluxo dictée] micro refusé :', err && err.name); }catch(_){}
      window.toast && window.toast('Autorisez le micro pour dicter (Chrome : icône micro dans la barre d\'adresse).'); return; }
    chunks = [];
    const pick = ['audio/webm;codecs=opus','audio/webm','audio/mp4','audio/ogg']
      .find(t=>{ try{ return MediaRecorder.isTypeSupported(t); }catch(_){ return false; } });
    try{ rec = pick ? new MediaRecorder(stream,{ mimeType: pick, audioBitsPerSecond: 24000 })
                    : new MediaRecorder(stream); }
    catch(_){ try{ rec = new MediaRecorder(stream); }catch(e){ stopStream();
      window.toast && window.toast('Enregistrement audio impossible sur ce navigateur.'); return; } }
    rec.ondataavailable = e=>{ if(e.data && e.data.size) chunks.push(e.data); };
    rec.onstop = ()=>{ stopStream();
      transcribe(new Blob(chunks, { type: (rec && rec.mimeType) || pick || 'audio/webm' })); };
    rec.start();
    setState('recording');
    window.toast && window.toast('🎤 Parlez, puis re-cliquez le micro pour transcrire.');
    cutoff = setTimeout(()=>{ if(state === 'recording') stopRec(); }, MAX_MS);   // sécurité : coupe à 1 min
  }
  function stopRec(){
    if(cutoff){ clearTimeout(cutoff); cutoff = null; }
    setState('working');
    if(rec && rec.state !== 'inactive'){ try{ rec.stop(); }catch(_){ stopStream(); setState('idle'); } }
  }
  async function transcribe(blob){
    if(!blob || !blob.size){ setState('idle'); return; }
    if(blob.size > MAX_BYTES){ window.toast && window.toast('Message vocal trop long — parlez plus court (max ~1 min).'); setState('idle'); return; }
    try{
      const r = await fetch('/api/transcribe?lang=fr', { method:'POST',
        headers:{ 'Content-Type': blob.type || 'audio/webm' }, body: blob });
      if(r.status === 404 || r.status === 501){
        window.toast && window.toast('La dictée par IA arrive très bientôt (mise en place côté serveur).'); setState('idle'); return; }
      const d = await r.json().catch(()=>({}));
      if(r.ok && d && d.ok && d.text && d.text.trim()){
        insertText(d.text);
      } else if(r.ok && d && d.ok){
        window.toast && window.toast('Je n\'ai rien entendu — réessayez en parlant plus près du micro.');
      } else {
        window.toast && window.toast((d && d.error) || 'La transcription a échoué, réessayez.');
      }
    }catch(err){
      try{ console.warn('[Fluxo dictée] transcription :', err); }catch(_){}
      window.toast && window.toast('Transcription indisponible (serveur injoignable).');
    }
    setState('idle');
  }
  btn.addEventListener('click', function(e){
    e.preventDefault();
    if(state === 'recording'){
      if(nativeRec){ setState('working'); try{ nativeRec.stop(); }catch(_){} }
      else stopRec();
      return;
    }
    if(state === 'working'){ return; }   // transcription en cours -> on ignore les clics
    if(NativeRecognition) startNative(); else startRec();
  });
};

/* auto-branche tout bouton [data-voice] -> #id du champ cible (pour les champs statiques) */
(function(){
  function wire(){ document.querySelectorAll('[data-voice]').forEach(b=>{
    window.fluxoAttachVoice(b, document.getElementById(b.getAttribute('data-voice'))); }); }
  if(document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire);
  else wire();
})();
