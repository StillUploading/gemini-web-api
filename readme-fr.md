> [!CAUTION]
> **Non officiel, non supporté, et très probablement contraire aux Conditions
> d'utilisation de Google.** Ce projet n'est pas affilié à Google. Son usage
> peut entraîner la suspension de votre compte Google, et il peut cesser de
> fonctionner à tout moment. Ne partagez jamais `cookies.txt` : un cookie de
> session donne un accès complet au compte auquel il appartient. Lisez
> l'[avis juridique](#avis-juridique) avant de l'utiliser.

# gemini-web-api

[English](README.md) | **Français**

Utilisez **Gemini sur gemini.google.com comme une API compatible OpenAI**, en
local, sans clé API et sans dépendance tierce.

`gemini-web-api` rejoue une session navigateur authentifiée contre le point
d'accès interne de Gemini Web et l'expose en HTTP au format OpenAI. N'importe
quel client qui parle OpenAI (les SDK officiels, OpenCode, LangChain, un script
shell…) peut donc dialoguer avec Gemini. **OpenCode est pris en charge
nativement** : voir [Utilisation avec OpenCode](#utilisation-avec-opencode). Le
projet fournit aussi un petit client de discussion en ligne de commande.

---

## Pourquoi

L'API Gemini officielle exige une clé, un quota et une facturation. L'interface
web, non : vous êtes déjà connecté. Ce projet transforme cette session déjà
ouverte en API. Le seul « identifiant » est le pot à cookies de votre
navigateur, importé automatiquement à chaque démarrage.

## Avis juridique

**L'utilisation de ce projet viole très probablement les Conditions
d'utilisation de Google et peut entraîner la suspension de votre compte
Google.** Ne partagez jamais `cookies.txt` : un cookie de session donne un
accès complet au compte auquel il appartient.

Ce projet n'est **ni affilié à, ni approuvé par, ni supporté par Google**. Il
fonctionne en rejouant une session navigateur authentifiée contre un point
d'accès privé de Google. En conséquence :

- Ce n'est **pas une API officielle** et aucun accord Google ne le couvre.
- Son usage **viole très probablement les Conditions d'utilisation de Google**,
  qui interdisent l'accès automatisé, l'extraction et la rétro-ingénierie du
  service. Ces conditions sont un contrat, pas une loi : la conséquence
  habituelle est la **suspension ou la fermeture du compte Google**, pas des
  poursuites.
- **Ne partagez jamais `cookies.txt`.** Un cookie de session Google donne un
  accès complet au compte auquel il appartient. Le partager, le publier ou le
  vendre constitue un accès non autorisé à un système de traitement automatisé
  de données, et est une infraction pénale dans la plupart des juridictions.
- Ne revendez pas l'accès, ne l'exploitez pas comme un service pour des tiers, et
  n'utilisez jamais un compte qui ne vous appartient pas.
- Le point d'accès est privé et non documenté : il peut changer ou cesser de
  fonctionner à tout moment, sans préavis.

Vous êtes responsable de l'usage que vous faites de ce logiciel. Si votre
situation est floue, notamment pour un usage professionnel ou commercial,
consultez un avocat.

## Fonctionnalités

- **Aucune clé API, aucune installation** : uniquement la bibliothèque standard
  de Python, pas de `pip install`.
- **Cookies automatiques** : lit `cookies.sqlite` depuis Zen, Firefox, LibreWolf,
  Waterfox ou Floorp (Linux, macOS, Windows), même navigateur ouvert.
- **Session durable** : rafraîchit `__Secure-1PSIDTS` via
  `accounts.google.com/RotateCookies`, et réimporte les cookies automatiquement
  si la session est refusée.
- **API HTTP compatible OpenAI** : `/v1/models` et `/v1/chat/completions`, JSON
  et streaming SSE.
- **Appels d'outils** : les `tools` d'OpenAI sont pris en charge via un protocole
  textuel, avec un parsing JSON tolérant, une nouvelle tentative « routeur » et
  un prompt de continuation.
- **Continuité de conversation** : les requêtes suivantes poursuivent la même
  discussion Gemini au lieu d'en créer une nouvelle dans l'interface web.
- **Prompts bornés** : compactage automatique, pour que les instructions ne
  soient jamais noyées dans un énorme prompt système d'agent.
- **Confidentialité d'abord** : les fichiers de cookies sont en mode `600`,
  jamais journalisés, et la politique CORS n'autorise que les origines locales.

## Prérequis

- **Python 3.10+**
- Un **navigateur de la famille Firefox** connecté à
  <https://gemini.google.com> (Zen, Firefox, LibreWolf, Waterfox ou Floorp)

> Chrome, Edge et Chromium ne sont **pas** pris en charge : ils chiffrent la base
> de cookies, et la déchiffrer exigerait le trousseau du système.

## Démarrage rapide

### Linux / macOS

```bash
git clone https://github.com/StillUploading/gemini-web-api gemini-web-api
cd gemini-web-api

./chat.sh "Explique les trous noirs simplement"
```

### Windows

```bat
git clone https://github.com/StillUploading/gemini-web-api gemini-web-api
cd gemini-web-api

chat.bat "Explique les trous noirs simplement"
```

C'est tout. Au premier lancement, les cookies sont importés depuis le
navigateur, la session est préparée, et la réponse s'affiche en flux dans le
terminal.

### Lancer l'API à la place

```bash
./serve.sh          # http://127.0.0.1:8765/v1
./serve.sh --port 9000
```

```bat
serve.bat
serve.bat --port 9000
```

## Utilisation avec OpenCode

OpenCode est la cible principale : avec ce projet, Gemini Web apparaît comme un
modèle normal, sans clé API et sans plugin, et les appels d'outils fonctionnent.

Démarrez l'API, puis ajoutez le provider à `~/.config/opencode/opencode.jsonc`,
à côté de vos providers existants :

```jsonc
"providers": {
  "gemini-web": {
    "name": "Gemini Web (local)",
    "package": "@opencode/ai/providers/openai-compatible",
    "settings": {
      "baseURL": "http://127.0.0.1:8765/v1",
      "apiKey": "local"
    },
    "models": {
      "gemini-web": { "name": "Gemini Web" }
    }
  }
}
```

Choisissez ensuite `gemini-web/gemini-web` dans `/models`. OpenCode recharge la
configuration à chaud, il n'y a rien à redémarrer.

Sur un OpenCode plus ancien qui utilise encore le format V1, écrivez la même
entrée sous `"provider"` avec `npm`, `options` et `models.<id>.id` au lieu de
`providers`, `package`, `settings` et `modelID`.

## Client en ligne de commande

Mode interactif :

```bash
./chat.sh
# Vous > bonjour
# Gemini > ...
```

| Commande | Effet |
|---|---|
| `/new` | démarrer une nouvelle conversation |
| `/id` | afficher les identifiants de la conversation |
| `/help` | aide |
| `/quit` | quitter (ou Ctrl+D) |

Mode ponctuel :

```bash
./chat.sh "Résume le théorème CAP en trois lignes"
```

Le contexte est conservé entre les messages d'une même session (`cid` / `rid`
sont mis à jour à chaque réponse), donc la conversation est réellement suivie.

## API HTTP

| Point d'accès | Description |
|---|---|
| `GET /health` | état du serveur |
| `GET /v1/models` | liste le modèle `gemini-web` |
| `POST /v1/chat/completions` | complétion JSON ou streaming SSE |

### curl

```bash
curl -s http://127.0.0.1:8765/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{
        "model": "gemini-web",
        "messages": [{"role": "user", "content": "Bonjour !"}]
      }'
```

### SDK Python OpenAI

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8765/v1", api_key="local")

for chunk in client.chat.completions.create(
    model="gemini-web",
    messages=[{"role": "user", "content": "Écris un haïku sur Unix."}],
    stream=True,
):
    print(chunk.choices[0].delta.content or "", end="")
```

### OpenCode

Voir [Utilisation avec OpenCode](#utilisation-avec-opencode).

## Fonctionnement

1. **Cookies** : `gemini_web/cookies.py` copie le `cookies.sqlite` du navigateur
   (avec son journal WAL), ne garde que les cookies envoyés à
   `gemini.google.com`, et les écrit dans `cookies.txt` (mode `600`).
2. **Jetons** : le client charge `/app` avec ces cookies et en extrait le jeton
   d'accès `SNlM0e`, l'identifiant de session `FdrFJe` et l'étiquette de build
   `cfb2h`.
3. **Streaming** : le message est posté au point d'accès interne `StreamGenerate`
   sous forme de tableau JSON positionnel ; la réponse est décodée ligne par
   ligne à mesure qu'elle arrive.
4. **Continuité** : les `cid` / `rid` de la réponse précédente sont réutilisés
   pour conserver la même conversation.

## Appels d'outils

Gemini Web est un modèle de discussion, pas un modèle de function calling. Les
outils sont donc émulés par un protocole textuel : les outils sont décrits à
Gemini, qui doit répondre par un unique objet JSON :

```json
{"tool_calls":[{"name":"write","arguments":{"path":"a.txt","content":"hi"}}]}
```

La réponse est convertie en vrais `tool_calls` OpenAI (avec
`finish_reason: "tool_calls"`), y compris en streaming.

### Les cinq garde-fous

| Garde-fou | Ce qu'il résout |
|---|---|
| **Prompt de continuation** | Un prompt système d'agent complet pousse Gemini à répondre « je n'ai pas accès à un terminal » et à coller du code au lieu d'appeler un outil. Dès qu'un résultat d'outil existe, le prompt système est abandonné au profit d'un prompt court : outils, demande de l'utilisateur, et trace des actions passées. |
| **Protocole à la fin** | Le bloc d'outils est ajouté après la transcription, pour ne pas être noyé dans un gros prompt système. |
| **Compactage** | Seuls les 12 derniers messages sont conservés, les résultats d'outils sont tronqués à 2 000 caractères, et le total est plafonné à 60 000 caractères, en supprimant d'abord les anciens messages, jamais le protocole. |
| **Parsing tolérant** | Les balises Markdown, le JSON enfoui dans de la prose, les retours à la ligne bruts, les **guillemets doubles non échappés**, les virgules finales, les guillemets typographiques et les liens Markdown sont tous acceptés. Les noms d'outils inconnus sont rejetés. |
| **Nouvelle tentative ciblée** | En cas de refus explicite ou de code collé, une seconde requête courte (outils + dernière demande + derniers résultats, sans prompt système) est envoyée pour obtenir l'appel. Une réponse textuelle normale ne déclenche rien, donc aucune latence ajoutée. |

Mesuré sur une vraie requête OpenCode (trois essais par variante) :

| Prompt envoyé à Gemini | Appel d'outil obtenu |
|---|---|
| prompt système complet (24 000 caractères) | 0/3 |
| sans prompt système, transcription complète | 2/3 |
| **prompt de continuation** | **3/3** |

### Limites

Gemini reste un modèle de discussion. Sur des demandes inhabituelles, il peut
encore dériver ; la nouvelle tentative rattrape la plupart des cas. Le streaming
est mis en tampon lorsque des outils sont présents, car l'appel doit être détecté
avant que quoi que ce soit soit envoyé au client.

## Arborescence du projet

```
gemini-web-api/
├── chat.sh    chat.bat     lanceurs (Unix + Windows)
├── serve.sh   serve.bat
├── cleanup.sh cleanup.bat
├── gemini_web/             le paquet
│   ├── __init__.py
│   ├── config.py           chemins et valeurs partagés
│   ├── log.py              journalisation sur une ligne
│   ├── cookies.py          import des cookies du navigateur
│   ├── client.py           client Gemini Web + CLI
│   ├── tools.py            parsing tolérant du JSON d'outils
│   ├── prompts.py          compactage et construction des prompts
│   ├── backend.py          session partagée, un tour à la fois
│   ├── server.py           API HTTP compatible OpenAI
│   └── cleanup.py          suppression des cookies et traces locales
├── tests/                  tests unitaires (unittest)
├── .gitignore
├── README.md               anglais
└── readme-fr.md            français
```

## Options

### Client (`./chat.sh`)

| Option | Description |
|---|---|
| `--cookies FICHIER` | fichier de cookies (défaut : `cookies.txt`) |
| `--lang LANG` | langue des réponses (défaut : `en`) |
| `--new` | forcer une nouvelle conversation |
| `--timeout SECONDES` | délai réseau (défaut : 180) |
| `--no-browser` | ne pas lire les cookies depuis le navigateur |
| `--no-rotate` | ne pas rafraîchir la session via RotateCookies |
| `--import-har HAR` | importer les cookies depuis une capture HAR, puis quitter |

### Serveur (`./serve.sh`)

| Option | Description |
|---|---|
| `--host ADRESSE` | adresse d'écoute (défaut : `127.0.0.1`) |
| `--port PORT` | port (défaut : `8765`) |
| `--cookies FICHIER` | fichier de cookies (défaut : `cookies.txt`) |
| `--lang LANG` | langue des réponses (défaut : `en`) |
| `--timeout SECONDES` | délai Gemini (défaut : 300) |
| `--no-browser` | ne pas lire les cookies depuis le navigateur |
| `--no-rotate` | ne pas rafraîchir la session |
| `--no-reuse` | nouvelle discussion Gemini à chaque requête (ancien comportement) |
| `--api-key CLE` | exiger cette clé d'API à chaque requête (optionnel) |

### Environnement

| Variable | Description |
|---|---|
| `GEMINI_DUMP_DIR` | si définie, chaque corps de requête y est écrit en JSON (mode `600` ; débogage ; ces fichiers contiennent toute la conversation) |
| `GEMINI_WEB_API_KEY` | équivalent de `--api-key` |

## Sécurité et confidentialité

**Le pot à cookies, c'est votre compte Google.** `__Secure-1PSID` n'est pas un
jeton propre à Gemini : il donne accès au compte connecté. Traitez `cookies.txt`
comme un mot de passe.

Ce que le projet fait pour cela :

- `cookies.txt` est écrit en mode `600` et listé dans `.gitignore`.
- Aucune valeur de cookie n'est jamais affichée ni journalisée : seulement des
  comptes et des chemins.
- Les cookies ne sont envoyés qu'à `gemini.google.com` et, pour la rotation, à
  `accounts.google.com`.
- **CORS** n'autorise que les origines locales (`localhost`, `127.0.0.1`,
  `::1`). Avec `Access-Control-Allow-Origin: *`, n'importe quel site que vous
  visitez aurait pu piloter votre session via `127.0.0.1:8765`.
- L'API HTTP n'a **aucune authentification par défaut** : elle écoute sur
  `127.0.0.1` par défaut. Ne l'exposez pas sur une interface publique.
  Utilisez `--api-key` (ou `GEMINI_WEB_API_KEY`) pour exiger une clé ; les
  clients envoient alors `Authorization: Bearer CLE` ou `X-API-Key: CLE`.
- Les requêtes avec un en-tête `Host` étranger sont refusées tant que le serveur
  écoute en loopback (protection contre le DNS rebinding), le corps des requêtes
  est limité à 10 Mo, et `cookies.txt` est écrit atomiquement avec des
  permissions réservées au propriétaire quand la plateforme le permet.
- Si vous publiez ce projet, assurez-vous que `cookies.txt`, `*.har` et
  `.cache/` n'entrent jamais dans le dépôt. Ils sont dans `.gitignore`, et
  `./cleanup.sh --verify` vérifie qu'il ne reste rien.

## Nettoyage

Supprimez les cookies importés et toute trace locale (journaux, caches, copies
temporaires de la base, et éventuellement l'historique du shell) :

```bash
./cleanup.sh --dry-run     # afficher ce qui serait supprimé
./cleanup.sh               # supprimer, après confirmation
./cleanup.sh --history     # nettoyer aussi l'historique du shell
./cleanup.sh --verify      # confirmer qu'il ne reste rien
```

```bat
cleanup.bat --dry-run
cleanup.bat --history
cleanup.bat --verify
```

Deux choses à garder en tête :

- Supprimer les cookies **ne révoque pas la session** côté Google. Pour la
  couper réellement, déconnectez-vous de gemini.google.com ou révoquez
  l'appareil sur <https://myaccount.google.com/deviceactivity>.
- Au démarrage suivant, les cookies sont réimportés depuis le navigateur, par
  conception. Utilisez `--no-browser` si ce n'est pas ce que vous voulez.

## Notes Windows

- Utilisez les lanceurs `*.bat` à la racine du projet ; ils appellent
  `python -m gemini_web.*`.
- L'import des cookies prend en charge les profils Firefox, Zen, LibreWolf,
  Waterfox et Floorp sous `%APPDATA%`.
- `chmod 600` n'a aucun effet sous Windows ; le fichier hérite des permissions
  de votre dossier de profil utilisateur (normalement lisible par vous seul).
- Si `python` n'est pas dans votre `PATH`, installez Python 3.10+ et cochez
  *« Add Python to PATH »*.

## Dépannage

| Symptôme | Solution |
|---|---|
| `No profile contains a signed-in Google session` | Connectez-vous à gemini.google.com dans Zen/Firefox, puis réessayez. |
| `HTTP 302` vers la page de connexion | La session du navigateur est fermée ; reconnectez-vous, l'import se refera. |
| Le navigateur est en fenêtre privée / onglet conteneur | Ces cookies sont volontairement ignorés. Utilisez un onglet normal. |
| `Session refused (HTTP 403)` | Le jeton a expiré. Redémarrez ; les cookies sont réimportés automatiquement. |
| Gemini répond « je n'ai pas accès à un terminal » | Dérive connue. La nouvelle tentative la rattrape souvent ; sinon, reformulez ou découpez la tâche. |
| Plus rien ne fonctionne après une mise à jour | Lancez `./cleanup.sh` puis réessayez, pour qu'aucun fichier de cookies périmé ne soit réutilisé. |

## Développement

Aucune dépendance à installer. Lancez la suite de tests depuis la racine du
projet :

```bash
python3 -m unittest discover -s tests -t .
```

Les tests couvrent le parsing JSON tolérant, le compactage des prompts, les
heuristiques de dérive, le filtrage des cookies, la validation et la sécurité
HTTP, les nouvelles tentatives du client et l'écriture privée des fichiers.

## Licence

[MIT](LICENSE) © 2026 StillUploading. Fourni « en l'état », sans garantie
d'aucune sorte. Voir l'[avis juridique](#avis-juridique) : ce projet est non
officiel, non affilié à Google, et non supporté.
