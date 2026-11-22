# Pilotage Reachy Mini — Raspberry Pi 5

Application Tkinter de pilotage du robot **Reachy Mini Wireless** (Pollen Robotics / Hugging Face) depuis un Raspberry Pi 5, avec possibilité de recevoir des ordres depuis [agent_groq_ng.py](../Groq_agent) (agent IA personnel basé sur l'API Groq, boucle agentique à function-calling natif).

**Statut : en développement — robot assemblé début août 2026.** Le schéma de `/api/move` dans `reachy_client.py` (poses en radians, `head_pose`, endpoints `/move/play/...`) a été mis à jour à partir de la spécification OpenAPI/Swagger publique du daemon — reste à valider en direct sur le robot (`http://reachy-mini.local:8000/docs`).

## Matériel
- Raspberry Pi 5 (16 Go RAM, SSD NVMe 256 Go, Raspberry Pi OS Bookworm) — poste de pilotage, usage bureautique classique (écran, clavier, souris)
- Reachy Mini Wireless (assemblé début août 2026 ; CM4 embarqué, Wi-Fi, batterie) — tête 6 ddl, rotation du corps, 2 antennes animées, caméra IMX708, 4 micros, haut-parleur 5 W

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

**Principe clé : `agent_groq_ng.py` n'a reçu qu'une modification minimale (une ligne).** Le tool `shell` existant a été étendu pour autoriser `python3` dans sa whitelist — aucun tool `robot` dédié n'a été créé. `agent_groq_ng.py` appelle `reachy_cmd.py`, qui dépose une commande dans une file JSON. `pilotage_reachy_Pi5.py` — lancé manuellement au démarrage de session (raccourci bureau / autostart) — lit cette file et exécute les commandes reçues, en plus de son pilotage manuel via l'interface graphique.

## Fichiers
| Fichier                  | Rôle                                                                                                                             |
|---                       |---                                                                                                                               |
| `pilotage_reachy_Pi5.py` | Appli Tkinter principale — onglets État / Tête / Antennes / Voix (à venir), splash de démarrage, polling de la file de commandes |
| `reachy_client.py`       | Client HTTP minimal vers l'API REST du daemon Reachy Mini (état, mouvements de tête, antennes, rejeu de mouvements enregistrés)  |
| `reachy_cmd.py`          | Pont en ligne de commande — écrit une commande dans la file JSON ; c'est le seul point que `agent_groq_ng.py` appelle            |
| `icons/reachy-mini.png`  | Image du splash de démarrage                                                                                                     |
| `reachy_cmd_queue.json`  | File de commandes (générée automatiquement, pas versionnée — voir `.gitignore`)                                                  |

## Installation
```bash
git clone <url-du-repo> ~/Projects/Reachy
cd ~/Projects/Reachy
python3 -m venv .venv
source .venv/bin/activate
pip install pillow          # pour le splash ; l'appli fonctionne aussi sans (repli texte)
```

Placer une icône `reachy-mini.png` dans `~/Projects/Reachy/icons/` (facultatif — un splash texte de secours s'affiche sinon).

Le Reachy Mini doit être allumé, connecté au même réseau Wi-Fi que le Pi5, et résoluble via `reachy-mini.local`.

## Lancement

```bash
python3 pilotage_reachy_Pi5.py
```

Pour un lancement automatique à l'ouverture de session, ajouter un fichier `.desktop` dans `~/.config/autostart/`.

## Onglets
- **État** — lecture batterie, pose tête, orientation IMU, direction du son (`GET /api/state/full`)
- **Tête** — 5 boutons de direction (haut/bas/gauche/droite/centre)
- **Antennes** — deux curseurs pour positionner indépendamment chaque antenne
- **Voix** *(à venir)* — conversation vocale (micro/haut-parleur du robot). En attente de vérifier si le SDK audio (`microphones.record()` / `speaker.play_audio()`) fonctionne à distance depuis le Pi5 ou doit tourner sur le CM4 du robot

## Intégration avec agent_groq_ng.py

Une seule ligne a été ajoutée dans `agent_groq_ng.py` : `python3` a été ajouté à la whitelist du tool `shell` existant (aucune restriction de script — autonomie complète). Aucun tool `robot` dédié n'a été créé. Le tool `shell` ainsi étendu suffit à transmettre un ordre à `pilotage_reachy_Pi5.py`, tant que celui-ci tourne en arrière-plan sur le Pi5.

Depuis Telegram ou le terminal de l'agent :

```
/tool shell python3 /home/jfbrunet/Projects/Reachy/reachy_cmd.py look right
/tool shell python3 /home/jfbrunet/Projects/Reachy/reachy_cmd.py gesture nod
/tool shell python3 /home/jfbrunet/Projects/Reachy/reachy_cmd.py antennas 20 -20
/tool shell python3 /home/jfbrunet/Projects/Reachy/reachy_cmd.py state
```

Actions autorisées par `reachy_cmd.py` : `look` (`left`/`right`/`up`/`down`/`center`), `gesture` (nom d'un mouvement pré-enregistré), `antennas` (angles gauche/droite en degrés), `state` (déclenche un rafraîchissement dans l'onglet État de l'appli).

## Maintenance du robot — diagnostic de compatibilité des paquets

À consulter quand une application du robot (dashboard) ne démarre plus ou se comporte mal après une mise à jour. Connexion : `ssh pollen@reachy-mini.local`.

### Deux environnements Python distincts
| Environnement          | Contenu                                                                 | À modifier ?                                   |
|---                     |---                                                                      |---                                             |
| `/venvs/mini_daemon`   | Daemon Reachy Mini et SDK `reachy_mini`                                 | Non, sauf mise à jour officielle du robot      |
| `/venvs/apps_venv`     | Applications du dashboard (conversation, openwebui, Gradio, mediapipe…) | Oui, c'est là que les conflits apparaissent    |

Le SDK `reachy_mini` doit rester **à la même version dans les deux environnements** : ne jamais le rétrograder pour satisfaire une application en retard.

### Démarche de diagnostic
1. **Daemon** — vérifier qu'aucune unité n'est en échec : `systemctl list-units --type=service --state=failed`
2. **Erreurs récentes** — `journalctl -u reachy-mini-daemon --since "1 hour ago" --no-pager | grep -i -E "traceback|exception|failed|critical"`. Les lignes `uvicorn.error - INFO` ne sont pas des erreurs (nom du logger), et l'avertissement GStreamer sur `rtpgccbwe` est sans conséquence.
3. **Dépendances des applications** — `/venvs/apps_venv/bin/pip check`
4. **Sauvegarde avant toute modification** — `/venvs/apps_venv/bin/pip freeze > ~/apps_venv_freeze_AAAAMMJJ.txt`
5. **Simulation** — `pip install --dry-run ...`. Attention : elle ne vérifie que les paquets à installer, pas les exigences de ceux déjà présents. Relancer `pip check` après l'installation réelle.
6. **Retour arrière** — `/venvs/apps_venv/bin/pip install -r ~/apps_venv_freeze_AAAAMMJJ.txt`

### Règles
- Priorité au SDK `reachy_mini` : toute borne de version qui le casserait est à écarter.
- Une exigence de version dans `pip check` est une déclaration, pas forcément une panne : tester l'application avant de forcer quoi que ce soit.
- Ne pas faire de `pip install -U` global dans `apps_venv` : c'est ce qui crée la dérive (versions majeures trop récentes pour les anciens paquets).
- Une application dont le SDK exigé est très en retard, et qui plante, se met à jour ou se désinstalle ; le SDK ne se rétrograde pas.
- Quand deux applications exigent des versions incompatibles d'un même paquet, une seule peut être satisfaite : choisir celle que l'on utilise le plus.

### État constaté le 22/11/2026
- SDK `reachy_mini` 1.14.0, identique dans les deux environnements ; daemon sain.
- Versions retenues dans `apps_venv` : protobuf 4.25.9 (requis par mediapipe), openai 2.28.0 (requis par l'app de conversation), starlette 1.10.0 et pydantic 2.12.5 (requis par `reachy_mini`).
- Avertissements `pip check` restants, sans effet constaté : gradio (starlette, pydantic), `reachy-openwebui` (openai ≥ 2.30.0), `reachy-radio-dancer` (SDK < 1.10, l'app fonctionne).
- `reachy-follow-me` désinstallé (SDK attendu 1.11.x).

## Roadmap
- [ ] Valider en direct le schéma de `/api/move` (`reachy_client.py`, déjà mis à jour depuis le Swagger public) sur le robot
- [ ] Vérifier l'accès réseau au micro/haut-parleur depuis le Pi5 (SDK) ou prévoir un script compagnon sur le CM4
- [ ] Implémenter l'onglet Voix : STT (Faster-Whisper, réutilisé depuis [Studio_Audio](../Studio_Audio)) → Groq → TTS (eSpeak/MBROLA, réutilisé depuis [eSpeak](../eSpeak))
- [ ] Ajouter une action `move` générique dans `reachy_cmd.py` pour rejouer des mouvements pré-enregistrés depuis l'agent

## Auteur
Jean-François BRUNET — JFBConseils - Aout 2026
