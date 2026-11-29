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
Options : --fps, --width, --quality, --out, --backend (webrtc par défaut), --once, --seconds.
Le fichier est remplacé de façon atomique : le lecteur ne voit jamais une image à moitié écrite.
Codes de sortie : 0 ok, 2 SDK introuvable, 3 aucune image reçue en 20 s, 4 aucun encodeur JPEG (Pillow ou OpenCV).
"""

import argparse
import io
import os
import signal
import sys
import time

from reachy_client import CAMERA_FILE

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


def write_atomic(path: str, data: bytes) -> None:
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def capture(args, should_stop, reachy_mini_cls) -> str:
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
            frame = mini.media.get_frame()
            if frame is None:
                limit = FIRST_FRAME_TIMEOUT_S if total == 0 else STALL_S
                if t0 - last_frame > limit:
                    return "timeout" if args.once else "stalled"
                time.sleep(0.05)
                continue
            last_frame = time.monotonic()
            wait_get += last_frame - t0
            write_atomic(args.out, to_jpeg(frame, args.width, args.quality))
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
    ap.add_argument("--fps", type=float, default=8.0)
    ap.add_argument("--width", type=int, default=960)
    ap.add_argument("--quality", type=int, default=80)
    ap.add_argument("--out", default=CAMERA_FILE)
    ap.add_argument("--backend", default="webrtc")
    args = ap.parse_args()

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

    stop = [False]

    def request_stop(*_):
        stop[0] = True

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    while not stop[0]:
        try:
            result = capture(args, lambda: stop[0], ReachyMini)
        except Exception as e:  # connexion perdue, robot éteint… : on retente, sauf en mode test
            if args.once or args.seconds:
                raise
            print(f"Erreur de capture : {e}", file=sys.stderr, flush=True)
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
