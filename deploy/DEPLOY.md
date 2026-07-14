# Mettre Fluxo en ligne (VPS Hostinger, comme Paris d'Amis)

But : passer de localhost a une vraie URL HTTPS que de vrais utilisateurs peuvent tester,
sans risquer ton budget OpenRouter. La protection anti-abus est deja dans le code
(limite 30 appels couteux/h par IP, plafond global 600/jour, corps > 200KB rejete).

## Prerequis
- Un domaine ou sous-domaine pointant vers l'IP du VPS (ex : `fluxo.tondomaine.fr`, un
  enregistrement A vers l'IP). Tu peux aussi utiliser un `*.sslip.io` comme pour Paris d'Amis.
- Acces SSH root/sudo au VPS. Python 3.12 et `node` installes (node sert a l'executeur de
  verification). nginx installe.

## 1. Deposer le code
```
sudo mkdir -p /opt/fluxo && sudo chown $USER /opt/fluxo
cd /opt/fluxo
git clone <ton-repo> n8n-verified      # ou rsync/scp le dossier n8n-verified
cd n8n-verified
```
Cree le fichier `.env` a la racine du projet (JAMAIS commite) :
```
echo "OPENROUTER_API_KEY=sk-or-...ta-cle..." > .env
```

## 2. Verifier que ca demarre a la main
```
FLUXO_PORT=8800 python3 site/server.py
# dans un autre terminal : curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8800/index.html  -> 200
```
Ctrl+C une fois valide.

## 3. Service systemd (redemarre tout seul)
```
sudo cp deploy/fluxo.service /etc/systemd/system/fluxo.service
sudo nano /etc/systemd/system/fluxo.service   # ADAPTER User= et WorkingDirectory=
sudo systemctl daemon-reload
sudo systemctl enable --now fluxo
sudo systemctl status fluxo        # doit etre "active (running)"
```

## 4. nginx en reverse proxy
```
sudo cp deploy/nginx-fluxo.conf /etc/nginx/sites-available/fluxo
sudo nano /etc/nginx/sites-available/fluxo     # remplace fluxo.tondomaine.fr
sudo ln -s /etc/nginx/sites-available/fluxo /etc/nginx/sites-enabled/fluxo
sudo nginx -t && sudo systemctl reload nginx
```
Test : `http://fluxo.tondomaine.fr` doit afficher le site.

## 5. HTTPS (Let's Encrypt, gratuit)
```
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d fluxo.tondomaine.fr
```
certbot ajoute le bloc 443 + le renouvellement auto. Ton site est en `https://`.

## 6. Verifier la protection anti-abus (une fois en ligne)
- Le proxy transmet `X-Forwarded-For` (deja dans la config nginx) -> la limite par IP marche.
- Regle les seuils si besoin dans `site/server.py` : `RATE_PER_IP_HOUR`, `DAILY_CAP`.
  `DAILY_CAP=600` borne ta depense OpenRouter du jour (un build coute ~1-2 centimes,
  donc 600 builds ~ quelques dollars max, meme sous attaque).

## Mises a jour
```
cd /opt/fluxo/n8n-verified && git pull && sudo systemctl restart fluxo
```

## Rappels securite
- `.env` (cle OpenRouter) : jamais commite, permissions `chmod 600 .env`.
- Le serveur ecoute sur 127.0.0.1 uniquement : jamais joignable en direct, toujours via nginx.
- Rotation : si la cle OpenRouter fuit, revoque-la sur openrouter.ai et remets-en une.
