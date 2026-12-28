"""
reachy_client.py
Client HTTP minimal pour l'API REST du daemon Reachy Mini Wireless.
Réutilisé par pilotage_reachy_Pi5.py et par reachy_cmd.py.

Doc de référence : http://reachy-mini.local:8000/docs (Swagger) et /openapi.json

Réglages facultatifs, par variables d'environnement :
    REACHY_BASE_URL         URL de base de l'API du daemon
    REACHY_QUEUE_FILE       chemin de la file de commandes JSON
    REACHY_DEFAULT_DATASET  jeu de mouvements enregistrés utilisé par défaut
    REACHY_IMAGES_DIR       dossier des photos et des films enregistrés à la demande
    REACHY_GST_PLUGIN_PATH  dossier des plugins GStreamer WebRTC si GST_PLUGIN_PATH n'est pas défini
    REACHY_CAMERA_FILE      fichier JPEG où reachy_camera.py écrit l'image courante
    REACHY_SDK_PYTHON       interpréteur Python du venv qui contient le SDK `reachy_mini`
    REACHY_SSH_USER         utilisateur SSH du robot (lecture de son espace disque), `pollen` par défaut
"""

import http.client
import json
import math
import mimetypes
import os
import socket
import subprocess
import sys
import tempfile
import uuid
import urllib.error
import urllib.request
from urllib.parse import quote, urlparse

REACHY_BASE_URL = os.environ.get("REACHY_BASE_URL", "http://reachy-mini.local:8000/api")
REACHY_TIMEOUT = 3          # secondes — ne jamais bloquer l'appelant si le robot dort/hors ligne
REACHY_UPLOAD_TIMEOUT = 10  # secondes — un peu plus long pour l'upload de fichiers son
REACHY_APPS_TIMEOUT = 15    # secondes — démarrage/arrêt/liste des applications du robot

# File de commandes partagée entre reachy_cmd.py (écrit) et pilotage_reachy_Pi5.py (lit)
QUEUE_FILE = os.environ.get(
    "REACHY_QUEUE_FILE",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "reachy_cmd_queue.json"),
)

# Caméra : l'image n'est pas exposée par l'API REST mais par le SDK officiel (WebRTC).
# reachy_camera.py, lancé avec l'interpréteur du venv du SDK, écrit l'image courante dans CAMERA_FILE.
_HERE = os.path.dirname(os.path.abspath(__file__))
# Les photos et les films enregistrés à la demande vont dans un seul dossier, à côté des scripts par défaut.
IMAGES_DIR = os.environ.get("REACHY_IMAGES_DIR") or os.path.join(_HERE, "images")
# L'image courante du flux (écrasée en continu) reste dans le dossier temporaire : elle n'est jamais
# conservée, sauf si l'utilisateur clique sur « Enregistrer une photo ».
_CAMERA_TMP = os.path.join(tempfile.gettempdir(), f"reachy_camera_{os.getuid()}")
CAMERA_FILE = os.environ.get("REACHY_CAMERA_FILE") or os.path.join(_CAMERA_TMP, "reachy_camera_frame.jpg")
# Plugins GStreamer WebRTC (gst-plugins-rs) : un lancement depuis le bureau n'hérite pas du GST_PLUGIN_PATH du terminal.
GST_PLUGIN_DIRS = os.environ.get("REACHY_GST_PLUGIN_PATH") or "/opt/gst-plugins-rs/lib"


def camera_env() -> dict:
    """Environnement du script caméra : celui de l'appli, avec GST_PLUGIN_PATH complété si besoin."""
    import glob
    env = dict(os.environ)
    if not env.get("GST_PLUGIN_PATH", "").strip(":"):
        found = [p for p in glob.glob(os.path.join(GST_PLUGIN_DIRS, "*")) if os.path.isdir(p)]
        if os.path.isdir(GST_PLUGIN_DIRS):
            found.append(GST_PLUGIN_DIRS)
        if found:
            env["GST_PLUGIN_PATH"] = ":".join(found)
    return env


def _find_sdk_python() -> str:
    """Venv du projet (.venv ou venv) qui contient le SDK reachy_mini ; à défaut le premier venv
    trouvé, sinon l'interpréteur courant."""
    import glob
    found = []
    for name in (".venv", "venv"):
        candidate = os.path.join(_HERE, name, "bin", "python")
        if os.path.exists(candidate):
            found.append(candidate)
            if glob.glob(os.path.join(_HERE, name, "lib", "python*", "site-packages", "reachy_mini")):
                return candidate
    return found[0] if found else sys.executable


SDK_PYTHON = os.environ.get("REACHY_SDK_PYTHON") or _find_sdk_python()

# Jeu de mouvements enregistrés par défaut (à adapter à ceux présents sur le robot)
DEFAULT_DATASET = os.environ.get(
    "REACHY_DEFAULT_DATASET", "pollen-robotics/reachy-mini-emotions-library"
)


# =============================================================================
#  ERREURS
# =============================================================================

class ReachyError(Exception):
    """Classe de base des erreurs du client Reachy."""


class ReachyUnavailable(ReachyError):
    """Levée quand le robot ne répond pas (éteint, hors Wi-Fi, daemon down)."""


class ReachyApiError(ReachyError):
    """Levée quand le daemon répond mais refuse la requête (404, 422, 503…)."""

    def __init__(self, status: int, detail: str = ""):
        self.status = status
        self.detail = detail
        super().__init__(f"Erreur API {status}" + (f" : {detail}" if detail else ""))


# =============================================================================
#  REQUÊTES
# =============================================================================

def _http_detail(e: urllib.error.HTTPError) -> str:
    """Extrait un message lisible du corps d'une réponse d'erreur HTTP."""
    try:
        raw = e.read().decode("utf-8", "replace")
    except Exception:
        return str(e.reason or "")
    try:
        data = json.loads(raw)
        detail = data.get("detail", data) if isinstance(data, dict) else data
        raw = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)
    except ValueError:
        pass
    return raw.strip()[:1500]


def _send(req: urllib.request.Request, timeout: float):
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
    except urllib.error.HTTPError as e:  # à intercepter avant URLError (sous-classe)
        raise ReachyApiError(e.code, _http_detail(e)) from e
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        raise ReachyUnavailable(f"Robot injoignable ({e})") from e
    if not body:
        return {}
    try:
        return json.loads(body)
    except ValueError:
        return {"raw": body.decode("utf-8", "replace")}


def _request(method: str, path: str, payload: dict | None = None, timeout: float = REACHY_TIMEOUT):
    url = f"{REACHY_BASE_URL}{path}"
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    return _send(req, timeout)


# =============================================================================
#  ÉTAT
# =============================================================================

def get_state() -> dict:
    """État complet : pose tête, yaw corps, antennes, direction du son, control_mode, batterie..."""
    return _request("GET", "/state/full")


# =============================================================================
#  DAEMON (/api/daemon/...)
# =============================================================================

def daemon_status() -> dict:
    """État du daemon (en cours, arrêté, en erreur…)."""
    return _request("GET", "/daemon/status")


def start_daemon() -> dict:
    """
    Relance le pilote du robot quand le daemon répond mais renvoie « Backend not running »
    (503) — typiquement après l'arrêt de l'application de bureau.
    """
    return _request("POST", "/daemon/start", timeout=REACHY_APPS_TIMEOUT)


# =============================================================================
#  MOTEURS / RÉVEIL
# =============================================================================

def wake_up() -> dict:
    """Réveille le robot (POST /api/move/play/wake_up, sans body)."""
    return _request("POST", "/move/play/wake_up")


def goto_sleep() -> dict:
    """Met le robot en veille (POST /api/move/play/goto_sleep, sans body)."""
    return _request("POST", "/move/play/goto_sleep")


def enable_motors() -> dict:
    """
    Active le contrôle moteur (control_mode -> "enabled").
    Indispensable après wake_up() : sans ça, les commandes de mouvement sont
    acceptées par l'API (pas d'erreur) mais n'ont aucun effet physique.
    """
    return _request("POST", "/motors/set_mode/enabled")


def disable_motors() -> dict:
    """Repasse le contrôle moteur en mode désactivé."""
    return _request("POST", "/motors/set_mode/disabled")


# =============================================================================
#  MOUVEMENT
# =============================================================================

def move_head(pitch: float = 0.0, yaw: float = 0.0, roll: float = 0.0, duration: float = 0.8,
              body_yaw_deg: float | None = None) -> dict:
    """
    Déplace la tête vers une pose cible, avec interpolation côté daemon
    (angles de la tête en RADIANS, conforme au schéma GotoModelRequest/XYZRPYPose
    de la spec OpenAPI). body_yaw_deg (degrés) fait tourner aussi le corps.
    """
    payload = {"head_pose": {"pitch": pitch, "yaw": yaw, "roll": roll}, "duration": duration}
    if body_yaw_deg is not None:
        payload["body_yaw"] = math.radians(body_yaw_deg)
    return _request("POST", "/move/goto", payload)


def look(direction: str, amplitude_deg: float = 15.0, duration: float = 0.8) -> dict:
    """Raccourcis pratiques pour le tool `robot look <direction>` (conversion degrés → radians) avec un pas de 15° ici."""
    amp = math.radians(amplitude_deg)
    presets = {
        "left":   dict(yaw=-amp),               # chgt sens avec le signe (-/+)
        "right":  dict(yaw=amp),                # chgt sens avec le signe (-/+)
        "up":     dict(pitch=-amp),
        "down":   dict(pitch=amp),
        "center": dict(pitch=0, yaw=0, roll=0),
    }
    if direction not in presets:
        raise ValueError(f"Direction inconnue : {direction} (attendu : {', '.join(presets)})")
    return move_head(duration=duration, **presets[direction])


def antennas(left_deg: float, right_deg: float, duration: float = 0.6) -> dict:
    """Positionne les deux antennes (angles en degrés en entrée, convertis en radians)."""
    payload = {
        "antennas": [math.radians(left_deg), math.radians(right_deg)],
        "duration": duration,
    }
    return _request("POST", "/move/goto", payload)


def body_yaw(angle_deg: float, duration: float = 0.8) -> dict:
    """Fait tourner le corps (angle en degrés), avec interpolation côté daemon."""
    return _request("POST", "/move/goto", {"body_yaw": math.radians(angle_deg), "duration": duration})


def set_target(head_deg: tuple | None = None, body_yaw_deg: float | None = None,
               antennas_deg: tuple | None = None) -> dict:
    """
    Pilotage continu (POST /api/move/set_target) : la cible est appliquée immédiatement,
    sans interpolation côté daemon. À appeler à cadence régulière pour un mouvement fluide.
    head_deg = (pitch, yaw, roll) en degrés ; antennas_deg = (gauche, droite) en degrés.
    Les éléments à None sont omis de la requête.
    """
    payload = {}
    if head_deg is not None:
        pitch, yaw, roll = head_deg
        payload["target_head_pose"] = {
            "pitch": math.radians(pitch), "yaw": math.radians(yaw), "roll": math.radians(roll),
        }
    if body_yaw_deg is not None:
        payload["target_body_yaw"] = math.radians(body_yaw_deg)
    if antennas_deg is not None:
        payload["target_antennas"] = [math.radians(antennas_deg[0]), math.radians(antennas_deg[1])]
    return _request("POST", "/move/set_target", payload)


def _uuid_of(item) -> str | None:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        return item.get("uuid")
    return None


def running_moves() -> list:
    """Identifiants des mouvements en cours d'exécution (GET /api/move/running)."""
    res = _request("GET", "/move/running")
    if isinstance(res, dict):
        res = res.get("moves", res.get("running", []))
    return [u for u in (_uuid_of(i) for i in (res or [])) if u]


def stop_move(move_uuid: str) -> dict:
    """Arrête un mouvement précis (POST /api/move/stop)."""
    return _request("POST", "/move/stop", {"uuid": move_uuid})


def stop_all_moves() -> int:
    """Arrête tous les mouvements en cours ; renvoie leur nombre."""
    running = running_moves()
    for move_uuid in running:
        stop_move(move_uuid)
    return len(running)


def _dataset_path(dataset_name: str) -> str:
    return quote(dataset_name.strip("/"), safe="/")


def list_recorded_moves(dataset_name: str = DEFAULT_DATASET):
    """Liste les mouvements d'un jeu de mouvements enregistrés."""
    return _request("GET", f"/move/recorded-move-datasets/list/{_dataset_path(dataset_name)}")


def play_recorded_move(move_name: str, dataset_name: str = DEFAULT_DATASET) -> dict:
    """
    Rejoue un mouvement pré-enregistré via
    /api/move/play/recorded-move-dataset/{dataset_name}/{move_name} (POST sans body).
    """
    return _request(
        "POST", f"/move/play/recorded-move-dataset/{_dataset_path(dataset_name)}/{quote(move_name)}"
    )


# =============================================================================
#  APPLICATIONS DU ROBOT (/api/apps/...)
# =============================================================================

def list_apps(source_kind: str | None = None):
    """Applications du robot. Sans argument : toutes (installées ou seulement publiées en ligne).
    `source_kind="installed"` : uniquement celles qui sont installées et donc démarrables."""
    path = "/apps/list-available" + (f"/{quote(source_kind)}" if source_kind else "")
    return _request("GET", path, timeout=REACHY_APPS_TIMEOUT)


REACHY_SSH_USER = os.environ.get("REACHY_SSH_USER", "pollen")


def robot_disk(timeout: float = 6.0) -> dict:
    """Espace disque du robot en octets : {"size", "used", "avail"}.

    L'API du daemon n'expose pas l'espace disque : on interroge le robot par SSH, sans mot de passe
    (clé installée une fois avec `ssh-copy-id`). Lève ReachyError, avec la raison, si ce n'est pas possible."""
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", f"{REACHY_SSH_USER}@{robot_host()}",
           "df -B1 --output=size,used,avail /"]
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise ReachyError("ssh n'est pas installé sur ce poste") from None
    except subprocess.TimeoutExpired:
        raise ReachyError("le robot n'a pas répondu en SSH") from None
    if done.returncode != 0:
        reason = (done.stderr.strip().splitlines() or ["échec de la connexion SSH"])[-1]
        raise ReachyError(reason)
    try:
        size, used, avail = (int(x) for x in done.stdout.split("\n")[1].split())
    except (IndexError, ValueError):
        raise ReachyError(f"réponse inattendue de df : {done.stdout.strip()!r}") from None
    if size <= 0:
        raise ReachyError("taille du disque nulle")
    return {"size": size, "used": used, "avail": avail}


def robot_host() -> str:
    """Nom ou adresse du robot, tiré de REACHY_BASE_URL (par défaut `reachy-mini.local`)."""
    return urlparse(REACHY_BASE_URL).hostname or "reachy-mini.local"


def app_web_url(raw_url) -> str | None:
    """Adresse à ouvrir dans un navigateur pour l'interface web d'une application, ou None si elle n'en a pas.

    Le daemon donne l'adresse sur laquelle l'application écoute (`custom_app_url`, souvent `http://0.0.0.0:7860`) :
    un navigateur ne peut pas l'ouvrir telle quelle, on y met donc le nom du robot. Une adresse qui nomme déjà
    un autre hôte est conservée."""
    if not isinstance(raw_url, str) or not raw_url.strip():
        return None
    try:
        parts = urlparse(raw_url.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    if parts.hostname in ("0.0.0.0", "::", "127.0.0.1", "localhost", "::1"):
        host = robot_host()
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return parts._replace(netloc=host if port is None else f"{host}:{port}").geturl()
    return raw_url.strip()


def web_ui_ready(url: str, timeout: float = 1.0) -> bool:
    """Vrai si le serveur de l'interface web accepte une connexion (l'application a fini de démarrer)."""
    try:
        parts = urlparse(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
        with socket.create_connection((parts.hostname, port), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def current_app_status():
    """État de l'application en cours d'exécution."""
    return _request("GET", "/apps/current-app-status")


def start_app(app_name: str) -> dict:
    """Démarre une application du robot (elle prend la main sur le robot)."""
    return _request("POST", f"/apps/start-app/{quote(app_name)}", timeout=REACHY_APPS_TIMEOUT)


def stop_current_app() -> dict:
    """Arrête l'application en cours."""
    return _request("POST", "/apps/stop-current-app", timeout=REACHY_APPS_TIMEOUT)


def startup_app() -> str | None:
    """Application lancée automatiquement au premier réveil du robot (None si aucune)."""
    res = _request("GET", "/apps/startup-app")
    name = res.get("startup_app") if isinstance(res, dict) else None
    return str(name) if name else None


def set_startup_app(app_name: str | None) -> str | None:
    """Choisit l'application lancée au réveil (None : aucune). Elle doit être installée sur le robot."""
    res = _request("PUT", "/apps/startup-app", {"startup_app": app_name}, timeout=REACHY_APPS_TIMEOUT)
    name = res.get("startup_app") if isinstance(res, dict) else None
    return str(name) if name else None


def _job_id(res, action: str) -> str:
    job = res.get("job_id") if isinstance(res, dict) else None
    if not job:
        raise ReachyError(f"Réponse inattendue du daemon pour {action} (pas d'identifiant de tâche) : {res!r}")
    return str(job)


def install_app(app_info: dict) -> str:
    """Lance l'installation d'une application publiée en ligne (Space Hugging Face) ; renvoie l'identifiant
    de la tâche de fond (suivi : `job_status`). `app_info` est l'entrée telle que renvoyée par `list_apps`."""
    return _job_id(_request("POST", "/apps/install", app_info, timeout=REACHY_APPS_TIMEOUT), "l'installation")


def remove_app(app_name: str) -> str:
    """Lance la désinstallation d'une application installée ; renvoie l'identifiant de la tâche de fond."""
    return _job_id(_request("POST", f"/apps/remove/{quote(app_name)}", timeout=REACHY_APPS_TIMEOUT),
                   "la désinstallation")


def job_status(job_id: str) -> dict:
    """État d'une tâche de fond : {"command", "status" (pending / in_progress / done / failed), "logs": [...]}."""
    return _request("GET", f"/apps/job-status/{quote(job_id)}", timeout=REACHY_APPS_TIMEOUT)


# =============================================================================
#  VOLUME (POST /api/volume/...)
# =============================================================================

def _level(res) -> int | None:
    value = res.get("volume") if isinstance(res, dict) else None
    return int(value) if isinstance(value, (int, float)) else None


def get_volume() -> int | None:
    """Volume du haut-parleur en % (None si la réponse n'est pas reconnue)."""
    return _level(_request("GET", "/volume/current"))


def set_volume(percent: int) -> dict:
    return _request("POST", "/volume/set", {"volume": int(max(0, min(100, percent)))})


def get_mic_volume() -> int | None:
    """Volume du micro en % (None si la réponse n'est pas reconnue)."""
    return _level(_request("GET", "/volume/microphone/current"))


def set_mic_volume(percent: int) -> dict:
    return _request("POST", "/volume/microphone/set", {"volume": int(max(0, min(100, percent)))})


# =============================================================================
#  SON / VOIX (POST /api/media/...)
# =============================================================================

def list_sounds():
    """Liste les fichiers son déjà présents sur le robot."""
    return _request("GET", "/media/sounds")


def play_sound(filename: str) -> dict:
    """Joue un fichier son déjà uploadé sur le robot (haut-parleur)."""
    return _request("POST", "/media/play_sound", {"file": filename})


def stop_sound() -> dict:
    """Arrête le son en cours de lecture sur le robot."""
    return _request("POST", "/media/stop_sound")


def delete_sound(filename: str) -> dict:
    """Supprime un fichier son du robot."""
    return _request("DELETE", f"/media/sounds/{quote(filename)}")


def upload_sound(filepath: str) -> dict:
    """
    Envoie un fichier .wav local vers le robot (POST /api/media/sounds/upload,
    multipart/form-data — le seul endpoint qui n'est pas du JSON pur, donc pas
    géré par _request()).
    """
    if not os.path.isfile(filepath):
        raise FileNotFoundError(filepath)

    filename = os.path.basename(filepath)
    mime_type = mimetypes.guess_type(filepath)[0] or "audio/wav"
    boundary = uuid.uuid4().hex

    with open(filepath, "rb") as f:
        file_content = f.read()

    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: {mime_type}\r\n\r\n"
    ).encode("utf-8") + file_content + f"\r\n--{boundary}--\r\n".encode("utf-8")

    req = urllib.request.Request(
        f"{REACHY_BASE_URL}/media/sounds/upload", data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    return _send(req, REACHY_UPLOAD_TIMEOUT)
