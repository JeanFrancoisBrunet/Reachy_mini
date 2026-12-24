# Pilotage Reachy Mini — Raspberry Pi 5

Application Tkinter de pilotage du robot **Reachy Mini Wireless** (Pollen Robotics / Hugging Face) depuis un Raspberry Pi 5, avec possibilité de recevoir des ordres depuis [agent_groq_ng.py](../Groq_agent) (agent IA personnel basé sur l'API Groq, boucle agentique à function-calling natif).

**Statut : fonctionnel, en évolution — robot assemblé début août 2026.** Le client REST suit la spécification OpenAPI du daemon (`http://reachy-mini.local:8000/docs`), vérifiée sur la version 1.15.1 du SDK (novembre 2026) ; le robot et le SDK du Pi5 sont passés en 1.16.0 en décembre 2026 (pas de changement constaté dans l'appli, mais la spécification n'a pas été revérifiée). Reste à valider en direct sur le robot : le pilotage continu (`/api/move/set_target`), l'arrêt des mouvements (`/api/move/stop`), les volumes, la caméra et le démarrage des applications.

## Matériel
- Raspberry Pi 5 (16 Go RAM, SSD NVMe 256 Go, Raspberry Pi OS Bookworm) — poste de pilotage, usage bureautique classique (écran, clavier, souris)
- Reachy Mini Wireless (assemblé début août 2026 ; CM4 embarqué sous Debian 13, Wi-Fi, batterie) — tête 6 ddl, rotation du corps, 2 antennes animées, caméra IMX708, 4 micros, haut-parleur 5 W

## Architecture
Le robot expose nativement une API REST + WebSocket via son daemon embarqué (`http://reachy-mini.local:8000/api`) — aucun serveur pont n'est nécessaire côté Pi5, seulement un client HTTP.

```
┌───────────────────────┐        /tool shell            ┌───────────────┐
│   agent_groq_ng.py    │ ───────────────────────────▶ │ reachy_cmd.py │
│  (Telegram / terminal)│                               └───────┬───────┘
└───────────────────────┘                                       │ écrit (fcntl.flock)
                                                                ▼
                                                    reachy_cmd_queue.json
                                                                │ lu toutes les 250 ms
                                                                ▼
                                                   ┌────────────────────────┐
                                                   │ pilotage_reachy_Pi5.py │
                                                   │      (Tkinter)         │
                                                   └───────────┬────────────┘
                                                                │ REST (reachy_client.py)
                                                                ▼
                                                    daemon Reachy Mini (CM4)
                                                    http://reachy-mini.local:8000/api
```

**Principe clé : `agent_groq_ng.py` n'a reçu qu'une modification minimale (une ligne).** Le tool `shell` existant a été étendu pour autoriser `python3` dans sa whitelist — aucun tool `robot` dédié n'a été créé. `agent_groq_ng.py` appelle `reachy_cmd.py`, qui valide les arguments puis dépose une commande dans une file JSON. `pilotage_reachy_Pi5.py` — lancé manuellement au démarrage de session (raccourci bureau / autostart) — lit cette file et exécute les commandes reçues, en plus de son pilotage manuel via l'interface graphique.

**Fenêtre toujours réactive.** Tous les appels réseau passent par un thread de travail unique : l'interface ne se fige jamais, et les ordres (interface ou agent) sont exécutés dans l'ordre d'arrivée. Une erreur de l'API (refus 404, 422…) est distinguée d'un robot injoignable, et une commande défaillante n'empêche pas l'exécution des suivantes.

## Fichiers
| Fichier                      | Rôle                                                                                                                                                                       |
|---                           |---                                                                                                                                                                         |
| `pilotage_reachy_Pi5.py`     | Appli Tkinter principale — onglets État / Tête / Antennes / Mouvements / Voix, splash de démarrage, polling de la file de commandes                                        |
| `reachy_client.py`           | Client HTTP vers l'API REST du daemon (état, mouvements, pilotage continu, volumes, sons, mouvements enregistrés)                                                          |
| `reachy_cmd.py`              | Pont en ligne de commande — valide puis écrit une commande dans la file JSON ; c'est le seul point que `agent_groq_ng.py` appelle                                          |
| `reachy_camera.py`           | Capture de l'image de la caméra via le SDK officiel (WebRTC) et écriture dans un fichier JPEG ; lancé par l'onglet Caméra, ou à la main avec `--once` pour un test         |
| `icons/reachy-mini.png`      | Image du splash de démarrage et icône de fenêtre                                                                                                                           |
| `reachy_cmd_queue.json`      | File de commandes (générée automatiquement, pas versionnée — voir `.gitignore`)                                                                                            |
| `images/`                    | Photos (`reachy_AAAAMMJJ_HHMMSS.jpg`) et films (`reachy_film_AAAAMMJJ_HHMMSS.mp4`), enregistrés **uniquement sur clic** ; créé automatiquement, à mettre dans `.gitignore` |
| `voices/`                    | Modèles de voix Piper (`.onnx`) téléchargés ; à mettre dans `.gitignore`                                                                                                   |
| `reachy_prononciations.json` | Facultatif : mots mal prononcés et leur écriture phonétique (`{"mot": "écriture phonétique"}`)                                                                             |

## Installation
```bash
git clone <url-du-repo> ~/Projects/Reachy
cd ~/Projects/Reachy
python3 -m venv .venv
source .venv/bin/activate
pip install pillow          # pour le splash ; l'appli fonctionne aussi sans (repli texte)
```

Placer une icône `reachy-mini.png` dans le dossier `icons/` du projet (facultatif — un splash texte de secours s'affiche sinon). `espeak-ng` doit être installé pour l'onglet Voix (voix de repli).

### Voix naturelle Piper (facultatif)
Piper est un moteur de synthèse neuronal qui tourne en local sur le Pi5, sans connexion. Il s'installe dans le venv du projet (celui du SDK) et la synthèse se fait sur le Pi5 : le fichier son est ensuite envoyé au robot. Sauvegarder d'abord le venv, car `reachy_mini` impose la version d'`onnxruntime` :
```bash
venv/bin/pip freeze > ~/venv_reachy_freeze_AAAAMMJJ.txt
venv/bin/pip install piper-tts
venv/bin/pip check
mkdir -p voices
venv/bin/python -m piper.download_voices                                   # liste des voix
venv/bin/python -m piper.download_voices fr_FR-siwis-medium --data-dir voices
venv/bin/python -m piper -m fr_FR-siwis-medium --data-dir voices -f test.wav -- "Bonjour."
```
(remplacer `venv` par `.venv` selon le nom du dossier). L'onglet Voix propose ensuite « Piper (naturelle) » et la liste des voix présentes dans `voices/` ; sans Piper, eSpeak reste utilisé. Un mot mal prononcé se corrige en l'écrivant phonétiquement dans `reachy_prononciations.json` (le nom du robot est déjà corrigé par défaut), sans modifier le texte saisi.

### Caméra (facultatif)
La caméra n'est pas exposée par l'API REST : l'image arrive par WebRTC et se lit avec le SDK officiel. Il faut donc, dans un environnement Python à part (par défaut `.venv` ou `venv` du projet) :
- le SDK `reachy_mini` **à la même version que le daemon du robot** (`<venv>/bin/pip install reachy_mini==<version du daemon>` ; le SDK affiche un avertissement `SDK=… daemon=…` au démarrage s'ils diffèrent) ;
- GStreamer avec le plugin WebRTC (`webrtcsink`, vérifiable par `gst-inspect-1.0 webrtcsink`) et ses liaisons Python ;
- Pillow (ou OpenCV) pour encoder l'image : `<venv>/bin/pip install pillow` (sans lui, `reachy_camera.py` s'arrête avec le code 4 et un message explicite).

Tests sans l'interface : `<venv>/bin/python reachy_camera.py --once` doit enregistrer une image et afficher sa taille ; `<venv>/bin/python reachy_camera.py --seconds 20` mesure le débit réel du flux (messages « Flux : X images/s » avec le temps d'attente de l'image et d'encodage, pour repérer si la lenteur vient du réseau/robot ou du Pi5). **Flux saccadé** : le SDK ne prévoit que 10 ms de tampon de réception, trop peu sur un Wi-Fi 2,4 GHz qui perd ou retarde des paquets (symptôme : environ 0,5 image/s avec une attente et un encodage courts). `reachy_camera.py` règle donc ce tampon (150 ms par défaut) dans `~/.config/reachy_mini/daemon_config.json` (clé `webrtc_latency_ms`, autres réglages conservés). Compromis : un tampon plus court réduit le retard de l'image mais risque de la saccader ; `--latency 80` pour moins de retard, `--latency 300` si le flux saccade (0 à 10000, ou `REACHY_WEBRTC_LATENCY_MS`). Le débit d'images par défaut est de 15 par seconde (`--fps`, `--width` pour réduire la taille). Le message `No Reachy Mini Audio USB device found!` est normal sur le Pi5 (pas de carte son USB du robot). L'appli choisit le venv du projet qui contient `reachy_mini` (`.venv` puis `venv`). Si l'environnement du SDK est ailleurs, renseigner `REACHY_SDK_PYTHON`. **Piper doit être installé dans ce même environnement** : si le projet contient deux environnements (`.venv` et `venv`), l'appli prend le premier qui contient `reachy_mini` ; pour en imposer un autre, `export REACHY_SDK_PYTHON=<projet>/venv/bin/python` (ou `env REACHY_SDK_PYTHON=… python3 …` devant la commande du lanceur `.desktop`).

Le Reachy Mini doit être allumé, connecté au même réseau Wi-Fi que le Pi5, et résoluble via `reachy-mini.local`.

### Réglages facultatifs (variables d'environnement)
| Variable                    | Rôle                                                                                | Défaut                                                                          |
|---                          |---                                                                                  |---                                                                              |
| `REACHY_BASE_URL`           | URL de base de l'API du daemon                                                      | `http://reachy-mini.local:8000/api`                                             |
| `REACHY_QUEUE_FILE`         | Chemin de la file de commandes JSON                                                 | `reachy_cmd_queue.json` à côté des scripts                                      |
| `REACHY_DEFAULT_DATASET`    | Jeu de mouvements enregistrés utilisé par défaut                                    | `pollen-robotics/reachy-mini-emotions-library`                                  |
| `REACHY_IMAGES_DIR`         | Dossier des photos et des films enregistrés à la demande                            | `images/` à côté des scripts                                                    |
| `REACHY_CAMERA_FILE`        | Image courante du flux (écrasée en continu, jamais conservée)                       | `reachy_camera_frame.jpg` dans le dossier temporaire du système                 |
| `REACHY_APPS_FILE`          | Fichier JSON de la liste courte des applications validées                           | `reachy_apps_validees.json` à côté des scripts                                  |
| `REACHY_VOICES_DIR`         | Dossier des modèles de voix Piper                                                   | `voices/` à côté des scripts                                                    |
| `REACHY_PRONUNCIATION_FILE` | Fichier JSON des prononciations                                                     | `reachy_prononciations.json` à côté des scripts                                 |
| `REACHY_GST_PLUGIN_PATH`    | Dossier des plugins GStreamer WebRTC, utilisé si `GST_PLUGIN_PATH` n'est pas défini | `/opt/gst-plugins-rs/lib`                                                       |
| `REACHY_WEBRTC_LATENCY_MS`  | Tampon de réception WebRTC (ms) appliqué par `reachy_camera.py`                     | `150`                                                                           |
| `REACHY_SDK_PYTHON`         | Interpréteur du venv qui contient le SDK `reachy_mini` (et Piper)                   | `.venv/bin/python` ou `venv/bin/python` du projet, sinon l'interpréteur courant |

Aucun chemin personnel n'est codé en dur : les scripts retrouvent leur dossier eux-mêmes.

## Lancement

```bash
python3 pilotage_reachy_Pi5.py
```

Pour un lancement automatique à l'ouverture de session, ajouter un fichier `.desktop` dans `~/.config/autostart/`.

## Onglets
- **État** — lecture batterie, pose tête, orientation IMU, direction du son (`GET /api/state/full`), avec actualisation automatique facultative (2 s)
- **Tête** — 5 boutons de direction, plus quatre curseurs de pilotage continu (inclinaison, rotation, roulis, rotation du corps) envoyés en direct à `/api/move/set_target` pour un mouvement fluide ; boutons « Centrer tout » et « Stop mouvements »
- **Antennes** — deux curseurs pour positionner indépendamment chaque antenne
- **Mouvements** — liste des mouvements d'un jeu de mouvements enregistrés du robot, lecture par double-clic, arrêt. **▶ Jouer** avec « Au hasard » coché joue un mouvement tiré au hasard (différent du précédent). Le bouton **🔁 Répéter** relance le mouvement sélectionné dès qu'il est terminé, après une pause réglable (0 à 30 s) ; la case « Au hasard dans la liste » enchaîne des mouvements différents (la sélection est effacée et l'ancien choix exclu du premier tirage). Le mouvement en cours est surligné dans la liste. Tout bouton Stop (ou la commande `stop` de l'agent) interrompt la boucle
- **Caméra** — image en direct de la caméra du robot (`▶ Démarrer` / `⏹ Arrêter`) avec **📷 Enregistrer une photo** et **⏺ Enregistrer un film** (MP4 H.264 via `ffmpeg`, à installer : `sudo apt install ffmpeg`) ; photos et films ne sont créés que sur clic, dans le dossier `images/`. L'image courante du flux n'est écrite que dans le dossier temporaire du système. Le flux n'est actif que sur demande. Si plus aucune nouvelle image n'arrive, un avertissement s'affiche sous l'image et le script se reconnecte seul après 10 s ; son journal est `reachy_camera_frame.jpg.log` dans le dossier temporaire du système (`/tmp/reachy_camera_<identifiant utilisateur>/`)
- **Apps** — liste, démarrage et arrêt des applications installées sur le robot (dont l'app de conversation, bouton **💬 Conversation**) et état de l'application en cours. La liste complète du robot contient plusieurs centaines d'applications, dont la plupart sont seulement publiées en ligne et **non installées** : les démarrer renvoie une erreur 500. La case « Installées seulement (au listage) » (cochée par défaut) ne liste que celles installées sur le robot (`GET /api/apps/list-available/installed`). À chaque « Lister », l'appli lit aussi cette liste des installées : les applications seulement publiées en ligne s'affichent **en gris**, et « ▶ Démarrer » (ou le double-clic) refuse de les lancer sans interroger le daemon, au lieu de provoquer une erreur 500 ; les boutons **⬇ Installer sur le robot** et **🗑 Désinstaller** lancent l'installation ou la suppression par le daemon (`POST /api/apps/install`, `POST /api/apps/remove/<nom>`, suivi de la tâche par `GET /api/apps/job-status/<id>`, journal affiché dans l'onglet). Pour installer : décocher « Installées seulement », « Lister », choisir une application grise (seuls les Spaces Hugging Face s'installent ainsi ; si plusieurs auteurs publient sous le même nom, une fenêtre propose de choisir l'adresse) et confirmer. **L'installation modifie `apps_venv`**, partagé par toutes les applications : elle peut durer plusieurs minutes et perturber des applications qui fonctionnent (voir la maintenance ci-dessous) ; sauvegarder l'environnement avant (`pip freeze`) et refaire `pip check` après. L'onglet affiche par défaut une **liste courte d'applications validées** (case « Validées seulement », fichier `reachy_apps_validees.json` à côté des scripts, modifiable par `REACHY_APPS_FILE`). **★ Valider** ajoute l'application sélectionnée, **✖ Retirer** l'enlève ; un champ de filtre aide à chercher dans la liste complète. En cas d'erreur de l'API (par exemple 500), le message complet du daemon s'affiche dans la zone d'état de l'onglet. Une application démarrée prend la main sur le robot ; l'app de conversation utilise très probablement un service en ligne, à configurer dans l'application elle-même
- **Voix** — synthèse (Piper « naturelle » avec choix de la voix, ou `espeak-ng` « robotique ») → envoi → lecture sur le haut-parleur du robot, curseurs de volume haut-parleur et micro, chaque phrase est envoyée sous un nom horodaté (`reachy_speak_AAAAMMJJ_HHMMSS_mmm.wav`) et **conservée** : la liste « Phrases gardées » permet de la rejouer par double-clic sans nouvelle synthèse (les 30 dernières sont gardées, les plus anciennes supprimées du robot). Le bouton « 🧹 Effacer le texte » vide la zone de saisie. « 🗑️ Nettoyer les sons » supprime tous les fichiers `reachy_speak_*` du robot ; la liste des sons du robot se joue aussi par double-clic. L'écoute du micro en direct n'est pas disponible via l'API REST : elle passera par le pipeline WebRTC

## Intégration avec agent_groq_ng.py

Une seule ligne a été ajoutée dans `agent_groq_ng.py` : `python3` a été ajouté à la whitelist du tool `shell` existant (aucune restriction de script — autonomie complète). Aucun tool `robot` dédié n'a été créé. Le tool `shell` ainsi étendu suffit à transmettre un ordre à `pilotage_reachy_Pi5.py`, tant que celui-ci tourne en arrière-plan sur le Pi5.

Depuis Telegram ou le terminal de l'agent :

```
/tool shell python3 /chemin/du/projet/reachy_cmd.py look right
/tool shell python3 /chemin/du/projet/reachy_cmd.py gesture <mouvement> [jeu_de_mouvements]
/tool shell python3 /chemin/du/projet/reachy_cmd.py antennas 20 -20
/tool shell python3 /chemin/du/projet/reachy_cmd.py body 30
/tool shell python3 /chemin/du/projet/reachy_cmd.py volume 50
/tool shell python3 /chemin/du/projet/reachy_cmd.py speak <texte>
/tool shell python3 /chemin/du/projet/reachy_cmd.py stop
/tool shell python3 /chemin/du/projet/reachy_cmd.py state
```

Actions autorisées par `reachy_cmd.py` :
- `look` : `left`, `right`, `up`, `down` ou `center`
- `gesture` : nom d'un mouvement enregistré, avec en option le jeu de mouvements
- `antennas` : angles gauche et droite en degrés (un seul angle = les deux antennes)
- `body` : rotation du corps en degrés
- `volume` : volume du haut-parleur, de 0 à 100
- `speak` : texte à faire dire au robot
- `stop` : arrête tous les mouvements en cours
- `state` : déclenche un rafraîchissement dans l'onglet État

Les arguments sont validés par `reachy_cmd.py` : en cas d'erreur, l'agent reçoit immédiatement un message clair au lieu d'une commande perdue dans la file.

## Dépannage rapide
| Message affiché                                                                                        | Cause probable                                                                                                         | Action                                                                                                                                                                                  |
|---                                                                                                     |---                                                                                                                     |---                                                                                                                                                                                      |
| `Robot injoignable … Connection refused`                                                               | Daemon arrêté ou pas encore prêt (robot qui démarre)                                                                   | Attendre puis « ⏻ Réveiller » (l'appli retente seule au lancement)                                                                                                                      |
| `Erreur API 503 : Backend not running`                                                                 | Le daemon répond mais son pilote du robot est arrêté, souvent après l'arrêt ou la fermeture de l'application de bureau | « ⏻ Réveiller » relance le pilote tout seul ; à la main : `curl -X POST http://reachy-mini.local:8000/api/daemon/start`                                                                 |
| Caméra : `ModuleNotFoundError: No module named 'PIL'`                                                  | Pillow absent du venv du SDK                                                                                           | `<venv>/bin/pip install pillow`                                                                                                                                                         |
| Caméra lancée depuis l'appli : `Failed to create webrtcsrc element` (alors que le terminal fonctionne) | L'appli lance un autre interpréteur, ou n'hérite pas des variables du terminal (`GST_PLUGIN_PATH`)                     | L'appli complète `GST_PLUGIN_PATH` elle-même (`/opt/gst-plugins-rs/lib`, ou `REACHY_GST_PLUGIN_PATH`) ; sinon lire la 1re ligne du journal (interpréteur et `GST_PLUGIN_PATH` utilisés) |
| Caméra : flux saccadé (≈ 0,5 image/s) ou image en retard                                               | Tampon WebRTC trop court pour le Wi-Fi                                                                                 | `reachy_camera.py --seconds 20 --latency 300` si saccadé, `--latency 80` si en retard                                                                                                   |
| Caméra : `Une autre capture de la caméra est déjà en cours` (code 6), ou `FileNotFoundError … .tmp`    | Deux captures simultanées (appli ouverte avec sa caméra démarrée, et un test en terminal)                              | Arrêter l'une des deux ; une seule capture à la fois est acceptée                                                                                                                       |
| Caméra : `Timeout while waiting for connection`                                                        | Même cause : le SDK ne reçoit aucune réponse du daemon                                                                 | Rétablir le robot, puis `reachy_camera.py --once`                                                                                                                                       |
| `Erreur API 500` à l'ouverture d'une application                                                       | Application non installée sur le robot (présente seulement dans la liste en ligne), ou erreur interne du daemon        | Cocher « Installées seulement » puis « Lister » ; sinon lire le détail affiché dans l'onglet et le journal : `journalctl -u reachy-mini-daemon` sur le robot                            |
| Voix : « Piper introuvable dans … » ou Piper grisé (alors que `python -m piper` marche)                | L'appli lance un autre environnement que celui de Piper (`.venv` contre `venv`)                                        | `python3 -c "import reachy_client as rc; print(rc.SDK_PYTHON)"`, puis fixer `REACHY_SDK_PYTHON`                                                                                         |

L'état du daemon se lit avec `GET /api/daemon/status`. Les commandes `systemctl` et `journalctl` du service se lancent **sur le robot** (connexion SSH), pas sur le Pi5. L'application de bureau pilote le cycle de vie du daemon : éviter de la laisser ouverte en même temps que cette appli.

## Maintenance du robot — diagnostic de compatibilité des paquets

À consulter quand une application du robot (dashboard) ne démarre plus ou se comporte mal après une mise à jour. Connexion : `ssh pollen@reachy-mini.local` (ajouter `LC_ALL=C` devant `ssh` pour supprimer l'avertissement `setlocale`).

### Deux environnements Python distincts
| Environnement        | Contenu                                                                 | À modifier ?                                |
|---                   |---                                                                      |---                                          |
| `/venvs/mini_daemon` | Daemon Reachy Mini et SDK `reachy_mini`                                 | Non, sauf mise à jour officielle du robot   |
| `/venvs/apps_venv`   | Applications du dashboard (conversation, openwebui, Gradio, mediapipe…) | Oui, c'est là que les conflits apparaissent |

Le SDK `reachy_mini` doit rester **à la même version dans les deux environnements** : ne jamais le rétrograder pour satisfaire une application en retard.

### Démarche de diagnostic
1. **Daemon** — vérifier qu'aucune unité n'est en échec : `systemctl list-units --type=service --state=failed`
2. **Erreurs récentes** — `journalctl -u reachy-mini-daemon --since "1 hour ago" --no-pager | grep -i -E "traceback|exception|failed|critical"`. Les lignes `uvicorn.error - INFO` ne sont pas des erreurs (nom du logger), l'avertissement GStreamer sur `rtpgccbwe` est sans conséquence, et un `ClientDisconnected` isolé correspond à la fermeture d'une page du dashboard.
3. **Dépendances des applications** — `/venvs/apps_venv/bin/pip check`
4. **Sauvegarde avant toute modification** — `/venvs/apps_venv/bin/pip freeze > ~/apps_venv_freeze_AAAAMMJJ.txt`
5. **Simulation** — `pip install --dry-run ...`. Attention : elle ne vérifie que les paquets à installer, pas les exigences de ceux déjà présents. Relancer `pip check` après l'installation réelle.
6. **Retour arrière** — `/venvs/apps_venv/bin/pip install -r ~/apps_venv_freeze_AAAAMMJJ.txt`
7. **Nettoyage** — supprimer la sauvegarde une fois le système stable.

### Règles
- Priorité au SDK `reachy_mini` : toute borne de version qui le casserait est à écarter.
- Une exigence de version dans `pip check` est une déclaration, pas forcément une panne : tester l'application avant de forcer quoi que ce soit.
- Ne pas faire de `pip install -U` global dans `apps_venv`.
- Une mise à jour du daemon (dashboard ou application de bureau) réinstalle des paquets dans `apps_venv` et peut défaire les corrections manuelles : refaire le diagnostic après chaque mise à jour, et ne corriger que ce qui casse réellement une application utilisée.
- Une application dont le SDK exigé est très en retard, et qui plante, se met à jour ou se désinstalle ; le SDK ne se rétrograde pas.
- Quand deux applications exigent des versions incompatibles d'un même paquet, une seule peut être satisfaite : choisir celle que l'on utilise le plus.

### État constaté le 28/11/2026
- SDK `reachy_mini` 1.15.1, identique dans les deux environnements ; daemon sain.
- Corrections manuelles dans `apps_venv` : protobuf 4.25.9 (requis par mediapipe, que la mise à jour avait remonté en 7.x), openai 2.28.0 (requis par l'app de conversation), starlette 1.10.0 et pydantic 2.14.x (requis par `reachy_mini`, ne pas rétrograder).
- Avertissements `pip check` restants, sans effet constaté : gradio (starlette, pydantic), `reachy-openwebui` (openai ≥ 2.30.0), `reachy-radio-dancer` (SDK < 1.10, l'app fonctionne), litellm (filelock < 4).
- `reachy-follow-me` désinstallé (SDK attendu 1.11.x).

### État constaté le 12/12/2026
- Mise à jour du robot (probablement par la nouvelle version de l'application de bureau) : daemon et `apps_venv` en `reachy_mini` **1.16.0** ; le SDK du Pi5 a été aligné (`venv/bin/pip install reachy_mini==1.16.0`, `pip check` propre).
- `pip check` sur `apps_venv` : mêmes familles d'avertissements qu'avant (gradio, `reachy-openwebui`, mediapipe/protobuf, litellm, `reachy-radio-dancer`), sans effet constaté ; ne pas rétrograder `pydantic`, `starlette` ni `protobuf` au risque de casser le SDK.

### Appli mobile ReachyMini (Android) — appairage Bluetooth
- Le Bluetooth ne sert qu'à la première configuration (service `reachy-mini-bluetooth` du robot, annonce « ReachyMini ») ; ensuite l'appli passe par le service central de Hugging Face (même compte que sur l'application de bureau, robot connecté à Internet).
- Après une mise à jour, un ancien appairage du téléphone peut bloquer la configuration à l'étape « Find me » (liaison coupée au bout de quelques secondes). Remède qui a débloqué cette étape : sur le robot `bluetoothctl devices Paired`, puis `bluetoothctl remove <adresse du téléphone>` (jamais celle de l'application de bureau) et `sudo systemctl restart reachy-mini-bluetooth` ; sur le téléphone « Oublier » ReachyMini, autoriser « Appareils à proximité », vider le cache de l'appli.
- Suivre l'essai sur le robot : `journalctl -u reachy-mini-bluetooth -f` (heures en UTC si le fuseau n'est pas réglé).
- **Non résolu** (décembre 2026) : l'étape suivante (liaison Hugging Face, session) peut encore se terminer par « Something went wrong » / « Connection interrupted » alors que le robot est en ligne (relais central actif, connexion Hugging Face réussie). Signalement à faire à Pollen ; en attendant, piloter depuis l'application de bureau, le Pi5 ou le tableau de bord du robot (`http://reachy-mini.local:8000`).

## Roadmap
- [ ] Valider en direct sur le robot le pilotage continu (`set_target`), l'arrêt des mouvements, les volumes, la répétition des mouvements, la caméra et le démarrage des applications
- [x] Voix plus naturelle : synthèse neuronale locale Piper (la voix de l'app de conversation n'est pas réutilisable : elle est produite par un service vocal temps réel, sans interface de synthèse seule)
- [ ] Confirmer le jeu de mouvements par défaut avec l'onglet Mouvements (bouton « Lister »)
- [ ] Vérifier l'accès réseau au micro depuis le Pi5 (SDK) ou prévoir un script compagnon sur le CM4
- [ ] Ajouter l'écoute : STT (Faster-Whisper, réutilisé depuis [Studio_Audio](../Studio_Audio)) → Groq → TTS (eSpeak/MBROLA, réutilisé depuis [eSpeak](../eSpeak))
- [ ] Exploiter le suivi de visage du daemon (`/api/media/tracking/...`) et l'animation de la tête pendant la parole (`/api/media/wobbling/...`)
- [ ] Lecture de l'état en direct par WebSocket

## Auteur
Jean-François BRUNET — JFBConseils - Aout 2026 (mise à jour Décembre 2026)
