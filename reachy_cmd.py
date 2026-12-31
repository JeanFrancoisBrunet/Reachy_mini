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
    python3 reachy_cmd.py state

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

from reachy_client import QUEUE_FILE  # chemin partagé avec pilotage_reachy_Pi5.py

ALLOWED_ACTIONS = {"look", "gesture", "state", "antennas", "speak", "body", "volume", "stop", "wake", "sleep"}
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
    if action in {"stop", "state", "wake", "sleep"} and args.strip():
        return "aucun argument attendu"
    return None


def append_command(action: str, args: str) -> None:
    if action not in ALLOWED_ACTIONS:
        print(f"❌ Action non autorisée : {action} (autorisées : {', '.join(sorted(ALLOWED_ACTIONS))})")
        sys.exit(1)

    error = validate(action, args)
    if error:
        print(f"❌ Arguments invalides pour '{action}' : {error}")
        sys.exit(1)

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
    for _ in range(8):
        time.sleep(0.25)
        try:
            with open(QUEUE_FILE) as f:
                pending = json.loads(f.read() or "[]")
        except (OSError, json.JSONDecodeError):
            return
        if not any(isinstance(c, dict) and c.get("ts") == entry["ts"] for c in pending):
            print("✅ Prise en charge par l'interface de pilotage.")
            return
    print("⚠️ Ordre en attente : l'interface pilotage_reachy_Pi5.py ne semble pas lancée.")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage : reachy_cmd.py <action> [args...]")
        sys.exit(1)
    action = sys.argv[1]
    args = " ".join(sys.argv[2:])
    append_command(action, args)
