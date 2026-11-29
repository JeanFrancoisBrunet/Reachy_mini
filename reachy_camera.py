#!/usr/bin/env python3
"""
reachy_camera.py — capture l'image de la caméra du Reachy Mini via le SDK officiel (WebRTC)
et l'écrit en JPEG dans un fichier, relu par l'onglet Caméra de pilotage_reachy_Pi5.py.

À lancer avec l'interpréteur du venv qui contient le SDK `reachy_mini` (même version que le
daemon du robot) et GStreamer :

    <venv>/bin/python reachy_camera.py --once          # test : enregistre une seule image
    <venv>/bin/python reachy_camera.py --seconds 20    # test du flux : affiche le débit réel pendant 20 s
    <venv>/bin/python reachy_camera.py                 # flux continu (ce que fait l'onglet Caméra)

En flux continu, si plus aucune image n'arrive pendant STALL_S secondes (flux WebRTC figé), le
script se reconnecte tout seul. Un message « Flux : X images/s » est écrit toutes les 5 secondes.
Options : --fps, --width, --quality, --out, --backend (webrtc par défaut), --once, --seconds, --latency.
Le fichier est remplacé de façon atomique : le lecteur ne voit jamais une image à moitié écrite.
Codes de sortie : 0 ok, 2 SDK introuvable, 3 aucune image reçue en 20 s, 4 aucun encodeur JPEG (Pillow ou OpenCV),
5 plugin GStreamer webrtcsrc introuvable pour cet interpréteur/environnement,
6 une autre capture de la caméra est déjà en cours.
"""

import argparse
import io
import json
import os
import signal
import sys
import time

from reachy_client import CAMERA_FILE

# Tampon de réception WebRTC (ms). Le SDK n'en prévoit que 10 par défaut, trop peu sur un Wi-Fi 2,4 GHz
# qui perd ou retarde des paquets : la plupart des images sont alors abandonnées (≈ 0,5 image/s).
# Le SDK lit ce réglage dans ~/.config/reachy_mini/daemon_config.json de la machine qui reçoit l'image.
DEFAULT_LATENCY_MS = int(os.environ.get("REACHY_WEBRTC_LATENCY_MS", "150"))
LATENCY_KEY = "webrtc_latency_ms"

FIRST_FRAME_TIMEOUT_S = 20   # attente de la première image après connexion
STALL_S = 10                 # sans nouvelle image pendant ce délai : reconnexion (flux continu)
STATS_EVERY_S = 5


def to_jpeg(frame, max_width: int, quality: int) -> bytes:
    """Encode une image BGR (tableau numpy hauteur x largeur x 3) en JPEG, réduite à max_width."""
    try:
        import cv2
        h, w = frame.shape[:2]
        if w > max_width:
            frame = cv2.resize(frame, (max_width, int(h * max_width / w)))
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if ok:
            return buf.tobytes()
    except ImportError:
        pass
    from PIL import Image  # repli si OpenCV est absent du venv
    img = Image.fromarray(frame[:, :, ::-1])  # BGR -> RGB
    img.thumbnail((max_width, 100000))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=quality)
    return out.getvalue()


def latency_config_path() -> str:
    try:
        import platformdirs  # dépendance du SDK
        folder = platformdirs.user_config_dir("reachy_mini")
    except ImportError:
        folder = os.path.join(os.path.expanduser("~"), ".config", "reachy_mini")
    return os.path.join(folder, "daemon_config.json")


def ensure_latency(latency_ms: int) -> bool:
    """Écrit le tampon de réception dans la config du SDK, sans toucher aux autres réglages.
    Renvoie True si la valeur a été modifiée."""
    path = latency_config_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError):
        return False  # fichier illisible : on ne l'écrase pas
    if data.get(LATENCY_KEY) == int(latency_ms):
        return False
    data[LATENCY_KEY] = int(latency_ms)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_atomic(path, json.dumps(data, indent=2).encode("utf-8"))
    return True


def acquire_single_instance(out_path: str):
    """Une seule capture à la fois pour un même fichier de sortie : deux flux simultanés se disputent
    la connexion au robot (images perdues) et s'écrasent mutuellement. Renvoie le verrou, ou None."""
    import fcntl
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    lock = open(out_path + ".lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return None
    return lock


class Recorder:
    """Enregistre un film (MP4 H.264) à partir des images du flux, via ffmpeg.

    Pilotage par fichier : l'appli crée `<out>.rec` contenant le chemin du film pour démarrer, et le
    supprime pour arrêter. Le film est écrit en MP4 fragmenté : il reste lisible même après un arrêt brutal.
    Si le démarrage échoue, le fichier de contrôle est supprimé et la raison est écrite dans le journal."""

    def __init__(self, control_path: str, fps: float):
        self.control = control_path
        self.fps = fps
        self.proc = None
        self.path = None

    def sync(self) -> None:
        """Démarre ou arrête l'enregistrement selon la présence du fichier de contrôle."""
        wanted = os.path.exists(self.control)
        if wanted and self.proc is None:
            self._start()
        elif not wanted and self.proc is not None:
            self.stop()

    def _start(self) -> None:
        try:
            with open(self.control, encoding="utf-8") as f:
                path = f.read().strip()
            if not path:
                return  # fichier en cours d'écriture : on réessaie au prochain passage
            import shutil
            import subprocess
            if not shutil.which("ffmpeg"):
                raise RuntimeError("ffmpeg est absent (sudo apt install ffmpeg)")
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            self.proc = subprocess.Popen(
                ["ffmpeg", "-loglevel", "error", "-y",
                 "-use_wallclock_as_timestamps", "1", "-f", "image2pipe", "-c:v", "mjpeg", "-i", "-",
                 "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p",
                 "-r", f"{self.fps:g}", "-movflags", "+frag_keyframe+empty_moov", path],
                stdin=subprocess.PIPE,
            )
            self.path = path
            print(f"Film : enregistrement démarré -> {path}", flush=True)
        except Exception as e:
            print(f"Film impossible : {e}", file=sys.stderr, flush=True)
            self.proc = None
            self.drop_control()

    def drop_control(self) -> None:
        try:
            os.remove(self.control)
        except OSError:
            pass

    def feed(self, jpeg: bytes) -> None:
        if self.proc is None:
            return
        try:
            self.proc.stdin.write(jpeg)
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            print("Film : ffmpeg s'est arrêté, enregistrement interrompu.", file=sys.stderr, flush=True)
            self.stop()
            self.drop_control()

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=20)
        except Exception:
            proc.kill()
        print(f"Film : enregistrement terminé -> {self.path}", flush=True)


def write_atomic(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"  # propre à ce processus : jamais partagé avec un autre écrivain
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def capture(args, should_stop, reachy_mini_cls, recorder=None) -> str:
    """Une session de capture. Renvoie « done », « stop », « timeout » ou « stalled »."""
    period = 1.0 / max(args.fps, 0.5)
    with reachy_mini_cls(connection_mode="network", media_backend=args.backend) as mini:
        print("Connecté au robot, attente de l'image…", flush=True)
        started = last_frame = last_stats = time.monotonic()
        end = started + args.seconds if args.seconds else None
        total = window = 0
        wait_get = wait_enc = 0.0  # temps cumulés (s) sur la fenêtre de mesure
        while not should_stop():
            t0 = time.monotonic()
            if end and t0 >= end:
                return "done"
            if recorder:
                recorder.sync()
            frame = mini.media.get_frame()
            if frame is None:
                limit = FIRST_FRAME_TIMEOUT_S if total == 0 else STALL_S
                if t0 - last_frame > limit:
                    return "timeout" if args.once else "stalled"
                time.sleep(0.05)
                continue
            last_frame = time.monotonic()
            wait_get += last_frame - t0
            jpeg = to_jpeg(frame, args.width, args.quality)
            write_atomic(args.out, jpeg)
            if recorder:
                recorder.feed(jpeg)
            wait_enc += time.monotonic() - last_frame
            total += 1
            window += 1
            if total == 1:
                print(f"Première image : {frame.shape[1]}x{frame.shape[0]} -> {args.out}", flush=True)
            if args.once:
                return "done"
            now = time.monotonic()
            if now - last_stats >= STATS_EVERY_S:
                per = max(window, 1)
                print(f"Flux : {window / (now - last_stats):.1f} images/s ({total} au total) — "
                      f"attente image {1000 * wait_get / per:.0f} ms, encodage {1000 * wait_enc / per:.0f} ms par image",
                      flush=True)
                last_stats, window, wait_get, wait_enc = now, 0, 0.0, 0.0
            time.sleep(max(0.0, period - (time.monotonic() - t0)))
    return "stop"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--once", action="store_true", help="enregistre une image puis s'arrête")
    ap.add_argument("--seconds", type=float, default=0, help="s'arrête après N secondes (test du débit)")
    ap.add_argument("--fps", type=float, default=15.0)
    ap.add_argument("--width", type=int, default=960)
    ap.add_argument("--quality", type=int, default=80)
    ap.add_argument("--out", default=CAMERA_FILE)
    ap.add_argument("--backend", default="webrtc")
    ap.add_argument("--latency", type=int, default=None,
                    help="tampon de réception WebRTC en ms (défaut 150 ; baisser pour moins de latence, "
                         "augmenter si le flux saccade, 0 à 10000)")
    args = ap.parse_args()

    lock = acquire_single_instance(args.out)  # conservé ouvert jusqu'à la fin du processus
    if lock is None:
        print("Une autre capture de la caméra est déjà en cours (appli Reachy ouverte, ou autre terminal) : "
              "fermez-la avant de relancer.", file=sys.stderr)
        return 6
    if ensure_latency(args.latency if args.latency is not None else DEFAULT_LATENCY_MS):
        print(f"Tampon WebRTC réglé à {args.latency if args.latency is not None else DEFAULT_LATENCY_MS} ms "
              f"({latency_config_path()}).", flush=True)

    try:
        from reachy_mini import ReachyMini
    except ImportError as e:
        print(f"SDK reachy_mini introuvable ({e}). Lancez ce script avec l'interpréteur du venv du SDK.",
              file=sys.stderr)
        return 2

    import importlib.util
    if not (importlib.util.find_spec("cv2") or importlib.util.find_spec("PIL")):
        print("Aucun encodeur JPEG dans cet environnement : installez Pillow "
              "(`<venv>/bin/pip install pillow`) ou OpenCV.", file=sys.stderr)
        return 4

    print(f"Interpréteur : {sys.executable} — GST_PLUGIN_PATH={os.environ.get('GST_PLUGIN_PATH', '(non défini)')}",
          flush=True)
    stop = [False]

    def request_stop(*_):
        stop[0] = True

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    recorder = Recorder(args.out + ".rec", args.fps)
    recorder.drop_control()  # pas de film fantôme issu d'un lancement précédent
    try:
        return run(args, stop, recorder, ReachyMini)
    finally:
        recorder.stop()
        recorder.drop_control()


def run(args, stop, recorder, ReachyMini) -> int:
    plugin_failures = 0
    while not stop[0]:
        try:
            result = capture(args, lambda: stop[0], ReachyMini, recorder)
        except Exception as e:  # connexion perdue, robot éteint… : on retente, sauf en mode test
            if args.once or args.seconds:
                raise
            print(f"Erreur de capture : {e}", file=sys.stderr, flush=True)
            if "webrtcsrc" in str(e):
                plugin_failures += 1
                if plugin_failures >= 3:
                    print("Le plugin GStreamer webrtcsrc reste introuvable pour cet interpréteur : vérifier "
                          "`gst-inspect-1.0 webrtcsrc` et la variable GST_PLUGIN_PATH dans l'environnement "
                          "qui lance l'appli (un lancement depuis le bureau n'hérite pas des réglages du terminal).",
                          file=sys.stderr, flush=True)
                    return 5
            result = "stalled"
        if result == "timeout":
            print(f"Aucune image reçue en {FIRST_FRAME_TIMEOUT_S} s.", file=sys.stderr, flush=True)
            return 3
        if result in ("done", "stop"):
            return 0
        print("Flux interrompu : nouvelle connexion…", flush=True)
        time.sleep(2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
