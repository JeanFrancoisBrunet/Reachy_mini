#!/usr/bin/env python3
"""
reachy_cmd.py — dépose une commande dans la file JSON lue par pilotage_reachy_Pi5.py.

Appelé par agent_groq_ng.py via le script autorisé « reachy » (commande /reachy, liste blanche LAUNCHABLE_SCRIPTS) :
    python3 reachy_cmd.py look <left|right|up|down|center>
    python3 reachy_cmd.py gesture <mouvement> [jeu_de_mouvements]
    python3 reachy_cmd.py antennas <gauche_deg> [droite_deg]
    python3 reachy_cmd.py body <angle_deg>
    python3 reachy_cmd.py volume <0-100>
    python3 reachy_cmd.py speak <texte>
    python3 reachy_cmd.py stop
    python3 reachy_cmd.py wake     (réveille le robot et active les moteurs)
    python3 reachy_cmd.py sleep    (position de repli, puis moteurs désactivés)
    python3 reachy_cmd.py camera <on|off>   (démarre / arrête la caméra ; le robot doit être réveillé)
    python3 reachy_cmd.py state

Si l'interface de pilotage n'est pas lancée, elle est démarrée automatiquement (voir ensure_gui) :
désactivable avec la variable d'environnement REACHY_AUTOSTART=0.

agent_groq_ng.py ne connaît jamais le format JSON interne : cet unique script fait le pont,
avec un verrou fcntl (même pattern que append_exchange_to_history() dans agent_groq_ng.py)
pour éviter toute écriture concurrente corrompue si plusieurs commandes arrivent vite.
Les arguments sont validés ici, pour que l'agent reçoive tout de suite un message d'erreur clair.
"""

import sys
import json
import fcntl
import time
import os
import subprocess

from reachy_client import QUEUE_FILE  # chemin partagé avec pilotage_reachy_Pi5.py

GUI_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pilotage_reachy_Pi5.py")
GUI_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pilotage_reachy_auto.log")
AUTOSTART = os.environ.get("REACHY_AUTOSTART", "1").strip().lower() not in ("0", "non", "no", "false", "off")
GUI_START_GRACE_S = 14      # après le lancement : l'interface réveille le robot (jusqu'à plusieurs secondes) avant d'écouter la file
GUI_CRASH_CHECK_S = 4       # si le processus s'arrête dans ce délai : le lancement a échoué (pas d'écran, erreur…)

ALLOWED_ACTIONS = {"look", "gesture", "state", "antennas", "speak", "body", "volume", "stop", "wake", "sleep", "camera"}
DIRECTIONS = {"left", "right", "up", "down", "center"}


def _numbers(args: str, minimum: int, maximum: int) -> list[float] | None:
    parts = args.split()
    if not minimum <= len(parts) <= maximum:
        return None
    try:
        return [float(p) for p in parts]
    except ValueError:
        return None


def validate(action: str, args: str) -> str | None:
    """Renvoie un message d'erreur si les arguments sont invalides, sinon None."""
    if action == "look" and args.strip() not in DIRECTIONS:
        return f"direction attendue : {', '.join(sorted(DIRECTIONS))}"
    if action == "gesture" and not args.strip():
        return "nom de mouvement attendu"
    if action == "antennas" and _numbers(args, 1, 2) is None:
        return "angles attendus en degrés : <gauche> [droite]"
    if action == "body" and _numbers(args, 1, 1) is None:
        return "angle attendu en degrés"
    if action == "volume":
        nums = _numbers(args, 1, 1)
        if nums is None or not 0 <= nums[0] <= 100:
            return "volume attendu entre 0 et 100"
    if action == "speak" and not args.strip():
        return "texte attendu"
    if action == "camera" and args.strip() not in {"on", "off"}:
        return "on ou off attendu"
    if action in {"stop", "state", "wake", "sleep"} and args.strip():
        return "aucun argument attendu"
    return None


def _gui_running() -> bool:
    """Vrai si un processus Python exécute pilotage_reachy_Pi5.py (lecture de /proc, aucune commande lancée)."""
    me = os.getpid()
    name = os.path.basename(GUI_SCRIPT)
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit() and int(p) != me]
    except OSError:
        return False
    for pid in pids:
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                argv = f.read().split(b"\0")
        except OSError:
            continue
        if any(a.decode("utf-8", "replace").endswith(name) for a in argv[1:3] if a):
            return True
    return False


def _gui_env() -> dict:
    """Environnement graphique : celui de l'appelant si présent, sinon la session du bureau (DISPLAY :0)."""
    env = dict(os.environ)
    uid = os.getuid()
    env.setdefault("DISPLAY", ":0")
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    xauth = os.path.expanduser("~/.Xauthority")
    if "XAUTHORITY" not in env and os.path.exists(xauth):
        env["XAUTHORITY"] = xauth
    if "WAYLAND_DISPLAY" not in env and os.path.exists(f"/run/user/{uid}/wayland-0"):
        env["WAYLAND_DISPLAY"] = "wayland-0"
    return env


def ensure_gui() -> bool:
    """Lance l'interface de pilotage si elle ne tourne pas. Renvoie False si elle est absente ET n'a pas pu démarrer.
    Un verrou évite deux lancements simultanés quand plusieurs ordres arrivent d'affilée."""
    if _gui_running():
        return True
    if not AUTOSTART:
        return False
    if not os.path.isfile(GUI_SCRIPT):
        print(f"⚠️ Interface introuvable : {GUI_SCRIPT}")
        return False
    lock = open(QUEUE_FILE + ".launch", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if _gui_running():                      # lancée entre-temps par un autre ordre
            return True
        print("🚀 Interface de pilotage non lancée : démarrage automatique…")
        try:
            log_start = os.path.getsize(GUI_LOG) if os.path.exists(GUI_LOG) else 0
            log = open(GUI_LOG, "a")
            proc = subprocess.Popen([sys.executable, GUI_SCRIPT], cwd=os.path.dirname(GUI_SCRIPT),
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                    start_new_session=True, env=_gui_env())
        except OSError as e:
            print(f"❌ Lancement impossible : {e}")
            return False
        for _ in range(GUI_CRASH_CHECK_S * 4):
            time.sleep(0.25)
            if proc.poll() is not None:
                tail = ""
                try:
                    with open(GUI_LOG, "rb") as f:               # seulement ce que CE lancement a écrit
                        f.seek(log_start)
                        tail = " ".join(f.read().decode("utf-8", "replace").strip().splitlines()[-2:])[-200:]
                except OSError:
                    pass
                print(f"❌ L'interface s'est arrêtée au démarrage (code {proc.returncode}) : {tail or 'voir ' + GUI_LOG}")
                print("   Elle a besoin du bureau graphique du Pi (session ouverte).")
                return False
        print(f"⏳ Interface démarrée : attente du réveil du robot ({GUI_START_GRACE_S} s)…")
        time.sleep(GUI_START_GRACE_S)
        return True
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def _withdraw(ts: float) -> None:
    """Retire de la file un ordre que personne n'a pris en charge : il ne doit pas s'exécuter plus tard, sans prévenir."""
    try:
        with open(QUEUE_FILE, "r+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                f.seek(0)
                raw = f.read()
                cmds = json.loads(raw) if raw.strip() else []
                keep = [c for c in cmds if not (isinstance(c, dict) and c.get("ts") == ts)]
                f.seek(0)
                f.truncate()
                json.dump(keep, f)
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
    except (OSError, json.JSONDecodeError):
        pass


def append_command(action: str, args: str) -> None:
    if action not in ALLOWED_ACTIONS:
        print(f"❌ Action non autorisée : {action} (autorisées : {', '.join(sorted(ALLOWED_ACTIONS))})")
        sys.exit(1)

    error = validate(action, args)
    if error:
        print(f"❌ Arguments invalides pour '{action}' : {error}")
        sys.exit(1)

    gui_ok = ensure_gui()
    entry = {"action": action, "args": args, "ts": time.time()}

    if not os.path.exists(QUEUE_FILE):
        with open(QUEUE_FILE, "w") as f:
            json.dump([], f)

    with open(QUEUE_FILE, "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.seek(0)
            raw = f.read()
            cmds = json.loads(raw) if raw.strip() else []
            cmds.append(entry)
            f.seek(0)
            f.truncate()
            json.dump(cmds, f)
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)

    print(f"🤖 Commande '{action}' ({args or '—'}) mise en file.")
    # L'interface vide la file toutes les 250 ms : si l'ordre y est encore après 2 s, elle n'est pas lancée.
    for _ in range(8 if not gui_ok else 16):
        time.sleep(0.25)
        try:
            with open(QUEUE_FILE) as f:
                pending = json.loads(f.read() or "[]")
        except (OSError, json.JSONDecodeError):
            return
        if not any(isinstance(c, dict) and c.get("ts") == entry["ts"] for c in pending):
            print("✅ Prise en charge par l'interface de pilotage.")
            return
    _withdraw(entry["ts"])
    print("⚠️ Ordre annulé : l'interface pilotage_reachy_Pi5.py n'est pas lancée." if not gui_ok else
          "⚠️ Ordre annulé : l'interface tourne mais n'a pas répondu à temps (démarrage lent ?) — réessayez dans un instant.")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage : reachy_cmd.py <action> [args...]")
        sys.exit(1)
    action = sys.argv[1]
    args = " ".join(sys.argv[2:])
    append_command(action, args)
