#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# =============================================================================
#  pilotage_reachy_Pi5.py
#  Raspberry Pi 5 (16 Go RAM, SSD NVMe 1 To, OS Bookworm)
#
#  Appli Tkinter de pilotage du Reachy Mini Wireless, (raccourci bureau / autostart).
#  Ne dépend pas d'agent_groq_ng.py et n'est jamais lancée par lui.
#
#  - Onglet État       : lecture batterie/pose/IMU/control_mode, actualisation auto facultative
#  - Onglet Tête       : boutons de direction + pilotage continu (curseurs, /move/set_target)
#  - Onglet Antennes   : positionnement manuel des antennes
#  - Onglet Mouvements : liste, lecture et répétition (en boucle, ordre fixe ou au hasard)
#                        des mouvements enregistrés du robot
#  - Onglet Caméra     : image du robot (script compagnon reachy_camera.py, SDK officiel en WebRTC)
#  - Onglet Apps       : démarrage / arrêt des applications du robot (conversation, danse…)
#  - Onglet Voix       : synthèse (Piper, ou espeak-ng en repli) → upload → lecture sur le haut-parleur du robot,
#                        volumes haut-parleur / micro
#                        (micro/écoute en direct : pas encore possible via l'API REST du daemon,
#                        passera par le pipeline WebRTC ~/gst-plugins-rs déjà validé pour la caméra)
#  - File de commandes JSON : lue toutes les 250 ms, alimentée par reachy_cmd.py
#    (lui-même appelé par agent_groq_ng.py via /tool shell) — voir reachy_mini.md
#
#  Tous les appels réseau passent par un thread de travail unique : la fenêtre ne se fige
#  jamais, et les ordres (interface ou agent) sont exécutés dans l'ordre d'arrivée.
#
#  Réveil auto au lancement : wake_up() + enable_motors()
#
#  Auteur : Jean-François BRUNET – JFBConseils – Aout 2026 
#  Rev.   : Décembre 2026 ; 
# =============================================================================

import glob
import json
import os
import re
import sys
import fcntl
import queue
import random
import shutil
import subprocess
import tempfile
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import ttk

import reachy_client as rc

QUEUE_FILE = rc.QUEUE_FILE  # partagé avec reachy_cmd.py
POLL_INTERVAL_MS = 250      # lecture de la file de commandes
PUMP_INTERVAL_MS = 40       # récupération des résultats du thread de travail
TARGET_INTERVAL_MS = 50     # cadence maximale d'envoi du pilotage continu
AUTO_STATE_MS = 2000        # actualisation automatique de l'onglet État
APPS_RUNNING_MS = 3000      # relecture de l'application en cours (onglet Apps affiché)
REPEAT_POLL_MS = 400        # cadence de surveillance d'un mouvement répété
REPEAT_MIN_GAP_S = 1.0      # délai minimal après un lancement avant de revérifier (le mouvement doit apparaître comme « en cours »)
CAMERA_POLL_MS = 120        # relecture de l'image écrite par reachy_camera.py
CONVERSATION_APP = "reachy_mini_conversation_app"  # nom de l'app de conversation du robot
HERE = os.path.dirname(os.path.abspath(__file__))
APPS_VALID_FILE = os.environ.get("REACHY_APPS_FILE", os.path.join(HERE, "reachy_apps_validees.json"))
WAKE_ATTEMPTS = 6           # tentatives de réveil (le daemon peut ne pas être prêt au lancement)
WAKE_RETRY_DELAY_S = 3      # secondes entre deux tentatives
STARTUP_APP_DELAY_MS = 6000  # après un réveil : délai avant de relancer l'application du réveil si le daemon ne l'a pas fait
CAMERA_AWAKE_WAIT_S = 8     # commande « camera on » : attente maximale que les moteurs soient actifs (réveil en cours)
LOOK_DURATION = 0.3         # secondes — mouvement de tête plus réactif qu'avant (était 0.8)
LOOK_COOLDOWN_MS = int(LOOK_DURATION * 1000) + 50  # désactive les boutons le temps du mouvement

# Amplitude maximale (±, en degrés) des curseurs de pilotage continu
SLIDER_LIMITS = {"pitch": 30, "yaw": 40, "roll": 30, "body": 90}

# ─── SPLASH / ICÔNE ───
SPLASH_DURATION_MS = 2500
ICON_DIR   = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")
SPLASH_IMG = os.path.join(ICON_DIR, "reachy-mini.png")

# ─── VOIX (Piper, ou espeak-ng en repli) ───
VOICES_DIR = os.environ.get("REACHY_VOICES_DIR") or os.path.join(HERE, "voices")  # modèles Piper (.onnx)
PIPER_DEFAULT_VOICE = "fr_FR-siwis-medium"
PRONUNCIATION_FILE = os.environ.get("REACHY_PRONUNCIATION_FILE") or os.path.join(HERE, "reachy_prononciations.json")
# Mots que la synthèse prononce mal → écriture phonétique à lui donner (complété par PRONUNCIATION_FILE)
DEFAULT_PRONUNCIATIONS = {"Reachy": "Ritchi"}
# Voix française par défaut ; remplace config MBROLA (ex. "-v mb-fr1").
ESPEAK_VOICE = "fr"
SPEAK_PREFIX = "reachy_speak_"
MAX_SPOKEN_KEPT = 30  # phrases gardées sur le robot (les plus anciennes sont supprimées au-delà)

# ─── COULEURS & STYLE ───

BG_MAIN      = "#0d0f14"
BG_PANEL     = "#13161e"
BG_HEADER    = "#1a1e2a"

COLOR_GOLD   = "#f0c040"
COLOR_BLUE   = "#4fc3f7"
COLOR_GREEN  = "#4ade80"
COLOR_RED    = "#f87171"
COLOR_WHITE  = "#e8eaf0"
COLOR_GRAY   = "#6b7280"
COLOR_ORANGE = "#fb923c"
COLOR_PLAYING_BG = "#4a4220"  # mouvement en cours de répétition, dans la liste

FONT_TITLE  = ("Courier New", 17, "bold")
FONT_HEADER = ("Courier New", 12, "bold")
FONT_DATA   = ("Courier New", 13)
FONT_SMALL  = ("Courier New", 11)
FONT_STATUS = ("Courier New", 11)

BTN_KW = dict(
    font=FONT_SMALL, fg=COLOR_GOLD, bg="#252a38",
    activeforeground=COLOR_WHITE, activebackground="#353a50",
    relief="flat", bd=0, padx=10, pady=4, cursor="hand2",
)

BTN_KW_DISABLED = dict(BTN_KW)
BTN_KW_DISABLED.update(fg=COLOR_GRAY)

SCALE_KW = dict(
    orient="horizontal", font=FONT_SMALL, fg=COLOR_WHITE, bg=BG_PANEL,
    troughcolor=BG_MAIN, activebackground="#353a50", highlightthickness=0, bd=0,
)

# =============================================================================
#  OUTILS
# =============================================================================

def wrap_to_width(label, margin: int = 16):
    """Le texte du label revient à la ligne selon la largeur réelle de la fenêtre (et non une largeur fixe).
    Le label doit être placé avec fill="x"."""
    label.bind("<Configure>", lambda e: label.configure(wraplength=max(200, e.width - margin)))
    return label


def describe_error(e: Exception) -> str:
    """Message lisible pour une erreur survenue dans le thread de travail."""
    if isinstance(e, rc.ReachyError):
        return str(e)
    if isinstance(e, subprocess.CalledProcessError):
        err = (e.stderr or b"").decode("utf-8", "replace").strip()
        err = " ".join(l for l in err.splitlines() if "onnxruntime" not in l).strip()[-300:]
        return f"La synthèse vocale a échoué ({err or 'code ' + str(e.returncode)})"
    if isinstance(e, subprocess.TimeoutExpired):
        return "La synthèse vocale a dépassé le délai."
    if isinstance(e, FileNotFoundError):
        return f"Fichier ou programme introuvable ({e.filename or e})"
    return f"{type(e).__name__} : {e}"


class BackendWorker(threading.Thread):
    """Exécute les appels réseau un par un, hors du thread Tk.

    Les résultats sont déposés dans `results` ; l'interface les récupère à cadence
    régulière (Tkinter n'est pas sûr vis-à-vis des threads).
    """

    def __init__(self):
        super().__init__(daemon=True)
        self._tasks = queue.Queue()
        self.results = queue.Queue()

    def submit(self, fn, on_ok=None, on_err=None):
        self._tasks.put((fn, on_ok, on_err))

    def run(self):
        while True:
            fn, on_ok, on_err = self._tasks.get()
            try:
                result = fn()
            except Exception as e:  # tout échec est renvoyé à l'interface, jamais perdu
                self.results.put((on_err, e))
            else:
                self.results.put((on_ok, result))


# =============================================================================
#  SPLASH SCREEN
# =============================================================================

class SplashScreen(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.overrideredirect(True)
        self.configure(bg=BG_HEADER)
        self.attributes("-topmost", True)
        self._img_ref = None
        try:
            from PIL import Image, ImageTk
            img = Image.open(SPLASH_IMG)
            img.thumbnail((600, 400), Image.LANCZOS)
            self._img_ref = ImageTk.PhotoImage(img)
            tk.Label(self, image=self._img_ref, bg=BG_HEADER).pack()
        except Exception:
            tk.Label(self, text="🤖  Reachy-Mini  ◆  Pilotage",
                     font=("Courier New", 28, "bold"),
                     fg=COLOR_GOLD, bg=BG_HEADER, pady=30, padx=60).pack()
        tk.Label(self, text="Pilotage Reachy Mini",
                 font=("Courier New", 15, "bold"),
                 fg=COLOR_BLUE, bg=BG_HEADER).pack(pady=(4, 2))
        tk.Label(self, text="Tête · Antennes · Mouvements · Caméra · Apps · Voix",
                 font=FONT_SMALL, fg=COLOR_GRAY, bg=BG_HEADER).pack(pady=(0, 8))
        tk.Label(self, text="Réveil du robot en cours…",
                 font=FONT_SMALL, fg=COLOR_GRAY, bg=BG_HEADER).pack(pady=(0, 12))
        self._center()

    def _center(self):
        self.update_idletasks()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h   = self.winfo_width(), self.winfo_height()
        self.geometry(f"+{(sw - w)//2}+{(sh - h)//2}")

# =============================================================================
#  FENÊTRE PRINCIPALE
# =============================================================================

class PilotageReachyApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.withdraw()
        self.title("Pilotage Reachy Mini — Pi5")
        self.geometry("1060x780")      # largeur x hauteur de la fenêtre (assez large pour les boutons et textes longs)
        self.minsize(980, 680)
        self.configure(bg=BG_MAIN)
        self._set_window_icon()

        self._worker = BackendWorker()
        self._worker.start()

        self._head_buttons = []          # remplis dans _build_tab_tete, pour le cooldown
        self._spoken = []                # [(nom de fichier sur le robot, texte)] ; modifié seulement par le thread de travail
        self._target_dirty = False       # un curseur a bougé : une cible est à envoyer
        self._target_inflight = False    # une cible est en cours d'envoi
        self._state_inflight = False     # une lecture d'état est en cours
        self._status_ok = True           # dernier statut affiché : succès ou erreur
        self._repeat_active = False      # répétition de mouvement en cours
        self._repeat_busy = False        # une vérification / un lancement est en cours
        self._repeat_pause_until = None  # fin de la pause entre deux répétitions
        self._repeat_next_at = 0.0       # horodatage (monotonic) de la prochaine vérification
        self._repeat_last = None         # dernier mouvement lancé
        self._cam_proc = None            # processus reachy_camera.py
        self._film_active = False        # enregistrement d'un film en cours
        self._film_path = ""
        self._cam_log = None
        self._cam_mtime = 0.0
        self._cam_last_update = 0.0      # dernière image nouvelle reçue (monotonic)
        self._cam_ticks = 0
        self._cam_photo = None           # référence à l'image affichée (sinon Tk la perd)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        splash = SplashScreen(self)
        self.after(SPLASH_DURATION_MS, lambda: self._start(splash))

    def _set_window_icon(self):
        # tk.PhotoImage seul est trop limité pour certains PNG (palette/alpha) ;
        # on réutilise PIL comme pour le splash, qui lui fonctionne déjà.
        try:
            from PIL import Image, ImageTk
            img = Image.open(SPLASH_IMG)
            self._icon_ref = ImageTk.PhotoImage(img)  # garder une référence, sinon Tk la perd
            self.iconphoto(True, self._icon_ref)
        except Exception:
            pass  # pas bloquant si le fichier n'existe pas ou PIL absent

    # ── Démarrage (après le splash) ──
    def _start(self, splash):
        splash.destroy()
        self.deiconify()
        self._build_ui()
        self._ensure_queue_file()
        self._wake_and_enable()
        self._read_volumes()
        self.after(PUMP_INTERVAL_MS, self._pump_results)
        self.after(TARGET_INTERVAL_MS, self._target_tick)
        self.after(AUTO_STATE_MS, self._auto_state_tick)
        self.after(POLL_INTERVAL_MS, self._check_queue)

    # ── Thread de travail : envoi des tâches et récupération des résultats ──
    def _submit(self, fn, on_ok=None, on_err=None):
        """Exécute fn() dans le thread de travail ; on_ok(résultat) ou on_err(erreur) s'exécutent ici."""
        self._worker.submit(fn, on_ok, on_err or self._show_error)

    def _pump_results(self):
        try:
            while True:
                callback, value = self._worker.results.get_nowait()
                if callback is None:
                    continue
                try:
                    callback(value)
                except Exception as e:
                    self._set_status(f"Erreur interne : {describe_error(e)}", ok=False)
        except queue.Empty:
            pass
        finally:
            self.after(PUMP_INTERVAL_MS, self._pump_results)

    def _show_error(self, e: Exception):
        self._set_status(describe_error(e), ok=False)

    # ── Réveil / veille ──
    def _wake_and_enable(self):
        """Réveille le robot et active le contrôle moteur — sans ça les mouvements
        sont acceptés par l'API mais n'ont aucun effet physique."""
        def job():
            daemon_started = False
            for attempt in range(WAKE_ATTEMPTS):
                last = attempt == WAKE_ATTEMPTS - 1
                try:
                    rc.wake_up()
                    rc.enable_motors()
                    return
                except rc.ReachyApiError as e:
                    # 503 : le daemon répond mais son pilote du robot est arrêté — on le relance une fois
                    if e.status != 503 or last:
                        raise
                    if not daemon_started:
                        rc.start_daemon()
                        daemon_started = True
                    time.sleep(WAKE_RETRY_DELAY_S)
                except rc.ReachyUnavailable:
                    if last:
                        raise
                    time.sleep(WAKE_RETRY_DELAY_S)
        self._set_status("Réveil du robot…", ok=True)
        self._submit(
            job,
            on_ok=lambda _: (self._set_status("Robot réveillé, moteurs activés.", ok=True),
                             self.after(STARTUP_APP_DELAY_MS, self._launch_startup_app)),
            on_err=lambda e: self._set_status(f"Réveil impossible : {describe_error(e)}", ok=False),
        )

    def _launch_startup_app(self):
        """Après un réveil, relance l'application choisie « au réveil » (onglet Apps) si aucune ne tourne.
        Le daemon la lance lui-même au premier réveil ; ce passage couvre les réveils suivants (après une veille)."""
        def job():
            name = rc.startup_app()
            if not name or self._running_app_name(rc.current_app_status()):
                return None
            try:
                rc.start_app(name)
            except rc.ReachyApiError as e:
                if e.status == 400 and "already running" in (e.detail or "").lower():
                    return None     # le daemon venait de la lancer
                raise
            return name

        self._submit(
            job,
            on_ok=lambda name: self._set_status(f"Application du réveil lancée : {name}.", ok=True) if name else None,
            on_err=lambda e: self._set_status(f"Application du réveil non lancée : {describe_error(e)}", ok=False),
        )

    def _do_sleep(self):
        # Important : on rejoue d'abord le mouvement de repli (goto_sleep),
        # qui a besoin des moteurs actifs pour bouger — puis on coupe seulement après, une fois le mouvement terminé.
        # L'application en cours (conversation, radio…) est arrêtée avant le repli, sinon elle garde la main
        # sur le robot et continue de tourner pendant la veille.
        self._set_status("Arrêt de l'application en cours, puis position de repli…", ok=True)
        self._submit(self._stop_app_then_sleep, on_ok=lambda _: self.after(2000, self._finish_sleep))

    @staticmethod
    def _stop_app_then_sleep():
        try:
            rc.stop_current_app()
            time.sleep(1.5)     # laisse l'application rendre la main
        except rc.ReachyApiError as e:
            if not (e.status == 400 and "no app" in (e.detail or "").lower()):
                raise
        return rc.goto_sleep()

    def _finish_sleep(self):
        self._submit(
            rc.disable_motors,
            on_ok=lambda _: self._set_status("Robot en veille, moteurs désactivés.", ok=True),
        )

    def _build_ui(self):
        top = tk.Frame(self, bg=BG_HEADER)
        top.pack(fill="x")
        tk.Label(top, text="🤖 Reachy-Mini — Pilotage", font=FONT_TITLE,
                 fg=COLOR_GOLD, bg=BG_HEADER, pady=8, padx=10).pack(side="left")
        tk.Button(top, text="⟳ Statut", command=self._refresh_state, **BTN_KW).pack(
            side="right", padx=(0, 10), pady=6
        )
        tk.Button(top, text="😴 Off", command=self._do_sleep, **BTN_KW).pack(
            side="right", padx=4, pady=6
        )
        tk.Button(top, text="⏻ Réveiller", command=self._wake_and_enable, **BTN_KW).pack(
            side="right", padx=4, pady=6
        )

        style = ttk.Style()
        style.theme_use("default")
        style.configure("TNotebook", background=BG_MAIN, borderwidth=0)
        style.configure("TNotebook.Tab", background=BG_HEADER, foreground=COLOR_WHITE,
                         padding=[14, 6], font=FONT_HEADER)
        style.map("TNotebook.Tab", background=[("selected", BG_PANEL)],
                   foreground=[("selected", COLOR_GOLD)])
        style.configure("Reachy.Horizontal.TScale", background=BG_PANEL)

        notebook = ttk.Notebook(self)
        self._notebook = notebook
        notebook.pack(fill="both", expand=True)

        self.tab_etat = tk.Frame(notebook, bg=BG_PANEL)
        self.tab_tete = tk.Frame(notebook, bg=BG_PANEL)
        self.tab_antennes = tk.Frame(notebook, bg=BG_PANEL)
        self.tab_mouvements = tk.Frame(notebook, bg=BG_PANEL)
        self.tab_camera = tk.Frame(notebook, bg=BG_PANEL)
        self.tab_apps = tk.Frame(notebook, bg=BG_PANEL)
        self.tab_voix = tk.Frame(notebook, bg=BG_PANEL)
        for tab, label in [
            (self.tab_etat, "État"),
            (self.tab_tete, "Tête"),
            (self.tab_antennes, "Antennes"),
            (self.tab_mouvements, "Mouvements"),
            (self.tab_camera, "Caméra"),
            (self.tab_apps, "Apps"),
            (self.tab_voix, "Voix"),
        ]:
            notebook.add(tab, text=label)

        self._build_tab_etat()
        self._build_tab_tete()
        self._build_tab_antennes()
        self._build_tab_mouvements()
        self._build_tab_camera()
        self._build_tab_apps()
        self._build_tab_voix()
        notebook.select(self.tab_apps)  # l'onglet Apps s'ouvre en premier

        self.status_var = tk.StringVar(value="Prêt.")
        self._status_label = tk.Label(
            self, textvariable=self.status_var, anchor="w",
            font=FONT_STATUS, fg=COLOR_GRAY, bg=BG_HEADER, padx=10, pady=4,
        )
        self._status_label.pack(fill="x")

    # ---------- Onglet État ----------
    def _build_tab_etat(self):
        self.etat_text = tk.Text(
            self.tab_etat, height=14, wrap="word", state="disabled",
            bg=BG_MAIN, fg=COLOR_WHITE, insertbackground=COLOR_WHITE,
            font=FONT_DATA, relief="flat", bd=0,
        )
        self.etat_text.pack(fill="both", expand=True, padx=8, pady=8)
        row = tk.Frame(self.tab_etat, bg=BG_PANEL)
        row.pack(pady=(0, 8))
        tk.Button(row, text="Rafraîchir", command=self._refresh_state, **BTN_KW).pack(side="left", padx=4)
        self.auto_state_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            row, text="Actualisation auto (2 s)", variable=self.auto_state_var,
            font=FONT_SMALL, fg=COLOR_WHITE, bg=BG_PANEL, selectcolor=BG_MAIN,
            activebackground=BG_PANEL, activeforeground=COLOR_GOLD,
        ).pack(side="left", padx=8)

    def _refresh_state(self, quiet: bool = False):
        if self._state_inflight:
            return
        self._state_inflight = True

        def done(state):
            self._state_inflight = False
            self._show_state(state, quiet)

        def fail(e):
            self._state_inflight = False
            self._show_state({"erreur": describe_error(e)}, quiet=False, error=True)

        self._submit(rc.get_state, done, fail)

    def _show_state(self, state, quiet: bool = False, error: bool = False):
        if error:
            self._set_status(state["erreur"], ok=False)
        elif not quiet or not self._status_ok:
            mode = state.get("control_mode", "?") if isinstance(state, dict) else "?"
            self._set_status(f"État lu avec succès (control_mode: {mode}).", ok=True)
        self.etat_text.configure(state="normal")
        self.etat_text.delete("1.0", "end")
        self.etat_text.insert("1.0", json.dumps(state, indent=2, ensure_ascii=False))
        self.etat_text.configure(state="disabled")

    def _auto_state_tick(self):
        try:
            if self.auto_state_var.get():
                self._refresh_state(quiet=True)
        finally:
            self.after(AUTO_STATE_MS, self._auto_state_tick)

    # ---------- Onglet Tête ----------
    def _build_tab_tete(self):
        left = tk.Frame(self.tab_tete, bg=BG_PANEL)
        left.pack(side="left", padx=24, pady=12)
        grid = [
            (None, "up", None),
            ("left", "center", "right"),
            (None, "down", None),
        ]
        labels = {"up": "▲", "down": "▼", "left": "◀", "right": "▶", "center": "●"}
        self._head_buttons = []
        for r, row in enumerate(grid):
            for c, direction in enumerate(row):
                if direction is None:
                    continue
                btn = tk.Button(
                    left, text=labels[direction], width=6,
                    command=lambda d=direction: self._do_look(d),
                    font=FONT_HEADER, fg=COLOR_BLUE, bg="#252a38",
                    activeforeground=COLOR_WHITE, activebackground="#353a50",
                    relief="flat", bd=0, cursor="hand2", highlightthickness=0,
                )
                btn.grid(row=r, column=c, padx=6, pady=6)
                self._head_buttons.append(btn)

        right = tk.Frame(self.tab_tete, bg=BG_PANEL)
        right.pack(side="left", fill="both", expand=True, padx=(0, 24), pady=12)
        tk.Label(right, text="Pilotage continu — la cible suit le curseur (sans interpolation).",
                 font=FONT_SMALL, fg=COLOR_GRAY, bg=BG_PANEL, anchor="w").pack(fill="x")

        self.var_pitch = tk.DoubleVar(value=0)
        self.var_yaw = tk.DoubleVar(value=0)
        self.var_roll = tk.DoubleVar(value=0)
        self.var_body = tk.DoubleVar(value=0)
        for key, label, var in (
            ("pitch", "Inclinaison tête (− haut / + bas) °", self.var_pitch),
            ("yaw",   "Rotation tête (− gauche / + droite) °", self.var_yaw),
            ("roll",  "Roulis tête °", self.var_roll),
            ("body",  "Rotation du corps °", self.var_body),
        ):
            limit = SLIDER_LIMITS[key]
            scale = tk.Scale(right, from_=-limit, to=limit, resolution=1, variable=var,
                             label=label, **SCALE_KW)
            scale.pack(fill="x", pady=2)
            for seq in ("<ButtonPress-1>", "<B1-Motion>", "<ButtonRelease-1>", "<KeyRelease>"):
                scale.bind(seq, self._mark_target_dirty, add="+")

        btn_row = tk.Frame(right, bg=BG_PANEL)
        btn_row.pack(pady=(8, 0))
        tk.Button(btn_row, text="Centrer tout", command=self._center_all, **BTN_KW).pack(side="left", padx=4)
        tk.Button(btn_row, text="⏹ Stop mouvements", command=self._do_stop_moves, **BTN_KW).pack(
            side="left", padx=4
        )

    def _do_look(self, direction: str):
        self._set_head_buttons_enabled(False)
        self.after(LOOK_COOLDOWN_MS, lambda: self._set_head_buttons_enabled(True))
        self._submit(
            lambda: rc.look(direction, duration=LOOK_DURATION),
            on_ok=lambda _: self._set_status(f"Tête → {direction}", ok=True),
        )

    def _set_head_buttons_enabled(self, enabled: bool):
        state = "normal" if enabled else "disabled"
        for btn in self._head_buttons:
            btn.configure(state=state)

    def _mark_target_dirty(self, _event=None):
        self._target_dirty = True

    def _target_tick(self):
        """Envoie au plus une cible à la fois, la plus récente (les valeurs intermédiaires sont ignorées)."""
        try:
            if self._target_dirty and not self._target_inflight:
                self._target_dirty = False
                self._target_inflight = True
                head = (self.var_pitch.get(), self.var_yaw.get(), self.var_roll.get())
                body = self.var_body.get()

                def done(_):
                    self._target_inflight = False

                def fail(e):
                    self._target_inflight = False
                    self._show_error(e)

                self._submit(lambda: rc.set_target(head_deg=head, body_yaw_deg=body), done, fail)
        finally:
            self.after(TARGET_INTERVAL_MS, self._target_tick)

    def _center_all(self):
        for var in (self.var_pitch, self.var_yaw, self.var_roll, self.var_body):
            var.set(0)
        self._target_dirty = False
        self._submit(
            lambda: rc.move_head(0, 0, 0, duration=0.8, body_yaw_deg=0),
            on_ok=lambda _: self._set_status("Tête et corps recentrés.", ok=True),
        )

    def _do_stop_moves(self):
        self._stop_repeat()
        self._submit(
            rc.stop_all_moves,
            on_ok=lambda n: self._set_status(f"{n} mouvement(s) arrêté(s).", ok=True),
        )

    # ---------- Onglet Antennes ----------
    def _build_tab_antennes(self):
        frame = tk.Frame(self.tab_antennes, bg=BG_PANEL)
        frame.pack(expand=True, fill="both", padx=12, pady=12)

        tk.Label(frame, text="Antenne gauche (°)", font=FONT_SMALL,
                 fg=COLOR_WHITE, bg=BG_PANEL).grid(row=0, column=0, sticky="w")
        self.antenna_left = tk.DoubleVar(value=0)
        ttk.Scale(frame, from_=-90, to=90, variable=self.antenna_left,
                  orient="horizontal", style="Reachy.Horizontal.TScale").grid(
            row=0, column=1, sticky="ew", padx=8
        )

        tk.Label(frame, text="Antenne droite (°)", font=FONT_SMALL,
                 fg=COLOR_WHITE, bg=BG_PANEL).grid(row=1, column=0, sticky="w")
        self.antenna_right = tk.DoubleVar(value=0)
        ttk.Scale(frame, from_=-90, to=90, variable=self.antenna_right,
                  orient="horizontal", style="Reachy.Horizontal.TScale").grid(
            row=1, column=1, sticky="ew", padx=8
        )
        frame.columnconfigure(1, weight=1)

        btn_row = tk.Frame(frame, bg=BG_PANEL)
        btn_row.grid(row=2, column=0, columnspan=2, pady=12)
        tk.Button(btn_row, text="Appliquer", command=self._do_antennas, **BTN_KW).pack(
            side="left", padx=4
        )
        tk.Button(btn_row, text="Centrer (0° / 0°)", command=self._center_antennas, **BTN_KW).pack(
            side="left", padx=4
        )

    def _do_antennas(self):
        left, right = self.antenna_left.get(), self.antenna_right.get()
        self._submit(
            lambda: rc.antennas(left, right),
            on_ok=lambda _: self._set_status("Antennes mises à jour.", ok=True),
        )

    def _center_antennas(self):
        self.antenna_left.set(0)
        self.antenna_right.set(0)
        self._do_antennas()

    # ---------- Onglet Mouvements ----------
    def _build_tab_mouvements(self):
        frame = tk.Frame(self.tab_mouvements, bg=BG_PANEL)
        frame.pack(fill="both", expand=True, padx=12, pady=12)

        tk.Label(frame, text="Jeu de mouvements enregistrés :", font=FONT_SMALL,
                 fg=COLOR_WHITE, bg=BG_PANEL).pack(anchor="w")
        self.dataset_var = tk.StringVar(value=rc.DEFAULT_DATASET)
        tk.Entry(frame, textvariable=self.dataset_var, bg=BG_MAIN, fg=COLOR_WHITE,
                 insertbackground=COLOR_WHITE, font=FONT_DATA, relief="flat", bd=4).pack(fill="x", pady=(4, 8))

        btn_row = tk.Frame(frame, bg=BG_PANEL)
        btn_row.pack(fill="x", pady=(0, 8))
        tk.Button(btn_row, text="⟳ Lister", command=self._list_moves, **BTN_KW).pack(side="left", padx=4)
        tk.Button(btn_row, text="▶ Jouer", command=self._play_selected, **BTN_KW).pack(side="left", padx=4)
        tk.Button(btn_row, text="⏹ Stop", command=self._do_stop_moves, **BTN_KW).pack(side="left", padx=4)
        self.btn_repeat = tk.Button(btn_row, text="🔁 Répéter", command=self._toggle_repeat, **BTN_KW)
        self.btn_repeat.pack(side="left", padx=4)

        opts = tk.Frame(frame, bg=BG_PANEL)
        opts.pack(fill="x", pady=(0, 8))
        self.random_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            opts, text="Au hasard dans la liste", variable=self.random_var,
            command=self._on_random_toggle,
            font=FONT_SMALL, fg=COLOR_WHITE, bg=BG_PANEL, selectcolor=BG_MAIN,
            activebackground=BG_PANEL, activeforeground=COLOR_GOLD,
        ).pack(side="left", padx=4)
        tk.Label(opts, text="Pause entre deux (s) :", font=FONT_SMALL,
                 fg=COLOR_WHITE, bg=BG_PANEL).pack(side="left", padx=(16, 4))
        self.pause_var = tk.IntVar(value=1)
        tk.Spinbox(opts, from_=0, to=30, width=3, textvariable=self.pause_var, font=FONT_SMALL,
                   bg=BG_MAIN, fg=COLOR_WHITE, insertbackground=COLOR_WHITE,
                   buttonbackground="#252a38", relief="flat").pack(side="left")

        self.moves_list = tk.Listbox(
            frame, bg=BG_MAIN, fg=COLOR_WHITE, font=FONT_SMALL,
            relief="flat", bd=0, selectbackground="#353a50",
        )
        self.moves_list.pack(fill="both", expand=True)
        self.moves_list.bind("<Double-Button-1>", lambda _e: self._play_selected(explicit=True))

    def _list_moves(self):
        dataset = self.dataset_var.get().strip()
        self._submit(lambda: rc.list_recorded_moves(dataset), on_ok=self._fill_moves)

    def _fill_moves(self, result):
        names = self._names(result)
        self.moves_list.delete(0, "end")
        for name in names:
            self.moves_list.insert("end", name)
        self._set_status(f"{len(names)} mouvement(s) disponible(s).", ok=True)

    def _random_name(self, exclude=None):
        """Mouvement tiré au hasard dans la liste, en évitant `exclude` quand c'est possible."""
        names = list(self.moves_list.get(0, "end"))
        choices = [n for n in names if n != exclude] or names
        return random.choice(choices) if choices else None

    def _play_selected(self, explicit: bool = False):
        """Joue le mouvement sélectionné ; en mode « Au hasard », un mouvement tiré au hasard
        (sauf double-clic, qui joue toujours l'élément visé)."""
        selection = self.moves_list.curselection()
        if self.random_var.get() and not explicit:
            if not self.moves_list.size():
                self._set_status("Listez d'abord les mouvements (bouton « Lister »).", ok=False)
                return
            name = self._random_name(getattr(self, "_last_played", None))
            self.moves_list.selection_clear(0, "end")
        elif selection:
            name = self.moves_list.get(selection[0])
        else:
            self._set_status("Sélectionnez d'abord un mouvement dans la liste, ou cochez « Au hasard ».", ok=False)
            return
        self._last_played = name
        dataset = self.dataset_var.get().strip()
        self._submit(
            lambda: rc.play_recorded_move(name, dataset),
            on_ok=lambda _: self._set_status(f"Mouvement lancé : {name}", ok=True),
        )

    # ---------- Répétition d'un mouvement enregistré ----------
    def _on_random_toggle(self):
        """Cocher « Au hasard » efface la sélection : plus d'ambiguïté sur le mouvement choisi."""
        if self.random_var.get():
            self.moves_list.selection_clear(0, "end")

    def _mark_playing(self, name):
        """Surligne dans la liste le mouvement en cours de répétition (indépendamment de la sélection)."""
        for i, item in enumerate(self.moves_list.get(0, "end")):
            if item == name:
                self.moves_list.itemconfig(i, bg=COLOR_PLAYING_BG, fg=COLOR_GOLD)
            else:
                self.moves_list.itemconfig(i, bg=BG_MAIN, fg=COLOR_WHITE)

    def _repeat_pause(self) -> float:
        try:
            return max(0.0, float(self.pause_var.get()))
        except (ValueError, tk.TclError):
            return 1.0

    def _next_repeat_name(self):
        names = list(self.moves_list.get(0, "end"))
        if not names:
            return None
        if self.random_var.get():
            return self._random_name(self._repeat_last)
        selection = self.moves_list.curselection()
        return self.moves_list.get(selection[0]) if selection else names[0]

    def _toggle_repeat(self):
        if self._repeat_active:
            self._stop_repeat()
            self._set_status("Répétition arrêtée.", ok=True)
            return
        if not self.moves_list.size():
            self._set_status("Listez d'abord les mouvements (bouton « Lister »).", ok=False)
            return
        if not self.random_var.get() and not self.moves_list.curselection():
            self._set_status("Sélectionnez un mouvement, ou cochez « Au hasard ».", ok=False)
            return
        self._repeat_active = True
        self._repeat_busy = False
        self._repeat_pause_until = None
        self._repeat_next_at = 0.0
        self._repeat_last = None
        if self.random_var.get():
            previous = self.moves_list.curselection()
            if previous:  # l'ancienne sélection est exclue du premier tirage, puis effacée
                self._repeat_last = self.moves_list.get(previous[0])
            self.moves_list.selection_clear(0, "end")
        self.btn_repeat.configure(text="⏹ Arrêter la répétition")
        self._repeat_tick()

    def _stop_repeat(self):
        self._repeat_active = False
        self._repeat_busy = False
        if hasattr(self, "btn_repeat"):
            self.btn_repeat.configure(text="🔁 Répéter")
        if hasattr(self, "moves_list"):
            self._mark_playing(None)

    def _repeat_tick(self):
        """Relance le mouvement dès que le précédent est terminé, après la pause choisie."""
        if not self._repeat_active:
            return
        try:
            if not self._repeat_busy and time.monotonic() >= self._repeat_next_at:
                self._repeat_busy = True
                self._submit(rc.running_moves, self._repeat_checked, self._repeat_failed)
        finally:
            self.after(REPEAT_POLL_MS, self._repeat_tick)

    def _repeat_checked(self, running):
        if not self._repeat_active:
            self._repeat_busy = False
            return
        if running:                      # un mouvement est encore en cours
            self._repeat_pause_until = None
            self._repeat_busy = False
            return
        now = time.monotonic()
        if self._repeat_pause_until is None:
            self._repeat_pause_until = now + self._repeat_pause()
        if now < self._repeat_pause_until:
            self._repeat_busy = False
            return
        name = self._next_repeat_name()
        if name is None:
            self._stop_repeat()
            return
        dataset = self.dataset_var.get().strip()

        def played(_):
            self._repeat_last = name
            self._mark_playing(name)
            self._repeat_pause_until = None
            self._repeat_next_at = time.monotonic() + REPEAT_MIN_GAP_S
            self._repeat_busy = False
            self._set_status(f"Répétition : {name}", ok=True)

        self._submit(lambda: rc.play_recorded_move(name, dataset), played, self._repeat_failed)

    def _repeat_failed(self, e):
        self._stop_repeat()
        self._show_error(e)

    @staticmethod
    def _names(items) -> list:
        """Extrait une liste de noms d'une réponse de l'API (liste simple ou objet contenant la liste)."""
        if isinstance(items, dict):
            items = items.get("sounds", items.get("files", items.get("moves", [])))
        names = []
        for item in items or []:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict):
                names.append(str(item.get("filename", item.get("name", ""))))
        return [n for n in names if n]

    # ---------- Onglet Caméra ----------
    def _build_tab_camera(self):
        frame = tk.Frame(self.tab_camera, bg=BG_PANEL)
        frame.pack(fill="both", expand=True, padx=12, pady=12)
        btn_row = tk.Frame(frame, bg=BG_PANEL)
        btn_row.pack(fill="x")
        self.btn_cam = tk.Button(btn_row, text="▶ Démarrer", command=self._toggle_camera, **BTN_KW)
        self.btn_cam.pack(side="left", padx=4)
        tk.Button(btn_row, text="📷 Enregistrer une photo", command=self._save_photo, **BTN_KW).pack(
            side="left", padx=4
        )
        self.btn_film = tk.Button(btn_row, text="⏺ Enregistrer un film", command=self._toggle_film, **BTN_KW)
        self.btn_film.pack(side="left", padx=4)
        self.camera_label = tk.Label(
            frame, text="Caméra arrêtée.", font=FONT_SMALL, fg=COLOR_GRAY, bg=BG_MAIN,
            wraplength=600, justify="center",
        )
        self.camera_label.pack(fill="both", expand=True, pady=(8, 0))
        self.camera_info = tk.Label(frame, text="", font=FONT_SMALL, fg=COLOR_GRAY, bg=BG_PANEL, anchor="w")
        self.camera_info.pack(fill="x", pady=(4, 0))

    def _toggle_camera(self):
        if self._cam_proc is not None:
            self._stop_camera()
            return
        script = os.path.join(HERE, "reachy_camera.py")
        for path in (rc.CAMERA_FILE,):
            try:
                os.remove(path)  # ne pas afficher une ancienne image
            except OSError:
                pass
        try:
            os.makedirs(os.path.dirname(rc.CAMERA_FILE), exist_ok=True)
            self._cam_log = open(rc.CAMERA_FILE + ".log", "w", encoding="utf-8")
            self._cam_proc = subprocess.Popen(
                [rc.SDK_PYTHON, script], stdout=self._cam_log, stderr=subprocess.STDOUT, cwd=HERE,
                env=rc.camera_env(),
            )
        except OSError as e:
            self._close_camera_log()
            self._set_status(f"Lancement de la caméra impossible : {describe_error(e)}", ok=False)
            return
        self._cam_mtime = 0.0
        self._cam_last_update = time.monotonic()
        self._cam_ticks = 0
        self.btn_cam.configure(text="⏹ Arrêter")
        self.camera_label.configure(image="", text="Connexion à la caméra… (quelques secondes)", fg=COLOR_GRAY)
        self._set_status("Caméra : démarrage du flux…", ok=True)
        self.after(CAMERA_POLL_MS, self._camera_tick)

    def _camera_command(self, mode: str):
        """Commande « camera on|off » venue de l'agent : mêmes actions que le bouton de l'onglet Caméra."""
        if mode == "off":
            if self._cam_proc is None:
                self._set_status("Caméra déjà arrêtée.", ok=True)
            else:
                self._stop_camera()
                self._set_status("Caméra arrêtée (commande agent_groq_ng).", ok=True)
            return
        if self._cam_proc is not None:
            self._set_status("Caméra déjà en marche.", ok=True)
            return

        def check_awake():
            deadline = time.monotonic() + CAMERA_AWAKE_WAIT_S
            while True:
                state = rc.get_state()
                mode_now = str(state.get("control_mode", "")) if isinstance(state, dict) else ""
                if mode_now.lower() == "enabled":
                    return True
                if time.monotonic() >= deadline:
                    raise rc.ReachyError(f"caméra non démarrée : le robot n'est pas réveillé "
                                         f"(control_mode : {mode_now or 'inconnu'}) — faites d'abord « wake »")
                time.sleep(1.0)

        def start(_):
            if self._cam_proc is None:
                try:
                    self._notebook.select(self.tab_camera)
                except tk.TclError:
                    pass
                self._toggle_camera()

        self._set_status("Caméra : vérification du réveil du robot…", ok=True)
        self._submit(check_awake, on_ok=start,
                     on_err=lambda e: self._set_status(describe_error(e), ok=False))

    def _camera_tick(self):
        if self._cam_proc is None:
            return
        if self._film_active and not os.path.exists(self._film_control()):
            # le script a abandonné l'enregistrement (ffmpeg absent ou arrêté)
            self._film_reset()
            self._set_status(f"Film interrompu. {self._camera_log_tail()}".strip(), ok=False)
        code = self._cam_proc.poll()
        if code is not None:
            tail = self._camera_log_tail()
            self._stop_camera()
            message = f"Caméra arrêtée (code {code}). {tail}".strip()
            self.camera_label.configure(image="", text=message, fg=COLOR_RED)
            self._set_status(message, ok=False)
            return
        try:
            mtime = os.path.getmtime(rc.CAMERA_FILE)
        except OSError:
            mtime = 0.0
        if mtime and mtime != self._cam_mtime:
            self._cam_mtime = mtime
            self._cam_last_update = time.monotonic()
            self._show_camera_frame()
        self._cam_ticks += 1
        if self._cam_ticks % 8 == 0:  # environ une fois par seconde
            idle = time.monotonic() - self._cam_last_update
            tail = self._camera_log_tail()
            if idle > 5:
                self.camera_info.configure(text=f"⚠ Aucune nouvelle image depuis {int(idle)} s. {tail}", fg=COLOR_RED)
            else:
                self.camera_info.configure(text=tail, fg=COLOR_GRAY)
        self.after(CAMERA_POLL_MS, self._camera_tick)

    def _show_camera_frame(self):
        try:
            from PIL import Image, ImageTk
            img = Image.open(rc.CAMERA_FILE)
            img.load()
            width = max(self.camera_label.winfo_width(), 320)
            height = max(self.camera_label.winfo_height(), 240)
            img.thumbnail((width, height))
            self._cam_photo = ImageTk.PhotoImage(img)
            self.camera_label.configure(image=self._cam_photo, text="")
        except ImportError:
            self._set_status("Pillow est requis pour afficher l'image (pip install pillow).", ok=False)
        except OSError:
            pass  # image illisible à cet instant : la suivante conviendra

    def _camera_log_tail(self) -> str:
        try:
            with open(rc.CAMERA_FILE + ".log", encoding="utf-8", errors="replace") as f:
                lines = [ln.strip() for ln in f if ln.strip()]
        except OSError:
            return ""
        return lines[-1][:300] if lines else ""

    def _close_camera_log(self):
        if self._cam_log is not None:
            try:
                self._cam_log.close()
            except OSError:
                pass
            self._cam_log = None

    # ---------- Film ----------
    def _film_control(self) -> str:
        return rc.CAMERA_FILE + ".rec"

    def _film_reset(self):
        self._film_active = False
        self.btn_film.configure(text="⏺ Enregistrer un film")

    def _toggle_film(self):
        """Démarre ou arrête l'enregistrement d'un film (dans le dossier des images)."""
        if self._film_active:
            try:
                os.remove(self._film_control())
            except OSError:
                pass
            self._film_reset()
            self._set_status(f"Film enregistré : {self._film_path}", ok=True)
            return
        if self._cam_proc is None:
            self._set_status("Démarrez d'abord la caméra pour enregistrer un film.", ok=False)
            return
        try:
            os.makedirs(rc.IMAGES_DIR, exist_ok=True)
            self._film_path = os.path.join(rc.IMAGES_DIR, time.strftime("reachy_film_%Y%m%d_%H%M%S.mp4"))
            with open(self._film_control(), "w", encoding="utf-8") as f:
                f.write(self._film_path)
        except OSError as e:
            self._set_status(f"Enregistrement impossible : {describe_error(e)}", ok=False)
            return
        self._film_active = True
        self.btn_film.configure(text="⏹ Arrêter le film")
        self._set_status(f"Film en cours : {self._film_path}", ok=True)

    def _stop_camera(self):
        if self._film_active:
            try:
                os.remove(self._film_control())
            except OSError:
                pass
            self._film_reset()
        proc, self._cam_proc = self._cam_proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
        self._close_camera_log()
        self.btn_cam.configure(text="▶ Démarrer")
        self.camera_label.configure(image="", text="Caméra arrêtée.", fg=COLOR_GRAY)
        self.camera_info.configure(text="")
        self._cam_photo = None

    def _save_photo(self):
        if not os.path.exists(rc.CAMERA_FILE):
            self._set_status("Aucune image à enregistrer : démarrez d'abord la caméra.", ok=False)
            return
        folder = rc.IMAGES_DIR
        try:
            os.makedirs(folder, exist_ok=True)
            target = os.path.join(folder, time.strftime("reachy_%Y%m%d_%H%M%S.jpg"))
            shutil.copyfile(rc.CAMERA_FILE, target)
        except OSError as e:
            self._set_status(f"Enregistrement impossible : {describe_error(e)}", ok=False)
            return
        self._set_status(f"Photo enregistrée : {target}", ok=True)

    def _on_close(self):
        self._stop_repeat()
        self._stop_camera()
        self.destroy()

    # ---------- Onglet Apps ----------
    def _build_tab_apps(self):
        frame = tk.Frame(self.tab_apps, bg=BG_PANEL)
        frame.pack(fill="both", expand=True, padx=12, pady=12)
        tk.Label(frame, text="Applications du robot (conversation, danse…) :", font=FONT_SMALL,
                 fg=COLOR_WHITE, bg=BG_PANEL).pack(anchor="w")
        btn_row = tk.Frame(frame, bg=BG_PANEL)
        btn_row.pack(fill="x", pady=(6, 8))
        tk.Button(btn_row, text="⟳ Lister", command=self._list_apps, **BTN_KW).pack(side="left", padx=4)
        tk.Button(btn_row, text="▶ Démarrer", command=self._start_selected_app, **BTN_KW).pack(side="left", padx=4)
        tk.Button(btn_row, text="⏹ Arrêter l'app en cours", command=self._stop_app, **BTN_KW).pack(
            side="left", padx=4
        )
        tk.Button(btn_row, text="💬 Conversation", command=self._start_conversation, **BTN_KW).pack(
            side="left", padx=4
        )
        tk.Button(btn_row, text="🌐 Interface web", command=self._open_web_ui, **BTN_KW).pack(
            side="left", padx=4
        )

        # Liste courte : seules les applications validées par l'utilisateur sont proposées par défaut
        self._apps_all = []
        self._apps_view = [] 
        self._apps_installed = None    # noms installés sur le robot (None tant que la liste n'a pas été lue)
        self._apps_entries = {}        # nom -> entrées complètes de la liste en ligne (nécessaires pour installer)
        self._apps_job_active = False  # une installation / désinstallation est en cours
        self._apps_web = {}            # nom -> adresse de l'interface web (applications qui en proposent une)
        self._apps_startup = None      # application lancée au réveil du robot (None : aucune)
        self._apps_space = {}          # nom -> page Hugging Face de l'application (interface hébergée ou description)
        self._web_wait_id = 0          # numéro de l'attente en cours de l'interface web (annule la précédente)
        self._apps_valid = self._load_valid_apps()
        self._apps_websites = self._load_websites()  # applications qui sont des sites web : « 🌐 Interface web » seulement
        filt = tk.Frame(frame, bg=BG_PANEL)
        filt.pack(fill="x", pady=(0, 6))
        self.apps_only_valid = tk.BooleanVar(value=bool(self._apps_valid))
        tk.Checkbutton(
            filt, text="Validées seulement", variable=self.apps_only_valid, command=self._on_apps_filter_toggle,
            font=FONT_SMALL, fg=COLOR_WHITE, bg=BG_PANEL, selectcolor=BG_MAIN,
            activebackground=BG_PANEL, activeforeground=COLOR_GOLD,
        ).pack(side="left", padx=4)
        self.apps_installed_only = tk.BooleanVar(value=True)
        tk.Checkbutton(
            filt, text="Installées seulement", variable=self.apps_installed_only, command=self._on_apps_filter_toggle,
            font=FONT_SMALL, fg=COLOR_WHITE, bg=BG_PANEL, selectcolor=BG_MAIN,
            activebackground=BG_PANEL, activeforeground=COLOR_GOLD,
        ).pack(side="left", padx=4)
        tk.Button(filt, text="★ Valider", command=self._validate_selected_app, **BTN_KW).pack(side="left", padx=4)
        tk.Button(filt, text="✖ Retirer", command=self._unvalidate_selected_app, **BTN_KW).pack(side="left", padx=4)
        tk.Label(filt, text="Filtre :", font=FONT_SMALL, fg=COLOR_WHITE, bg=BG_PANEL).pack(
            side="left", padx=(12, 4)
        )
        self.apps_filter = tk.StringVar()
        self.apps_filter.trace_add("write", lambda *_: self._refresh_apps_view())
        tk.Entry(filt, textvariable=self.apps_filter, width=18, font=FONT_SMALL, bg=BG_MAIN, fg=COLOR_WHITE,
                 insertbackground=COLOR_WHITE, relief="flat").pack(side="left")

        self._running_inflight = False  # une lecture de l'application en cours est en cours
        self.apps_running = tk.Label(frame, text="Application en cours : lecture…", font=FONT_SMALL, fg=COLOR_GRAY,
                                     bg=BG_PANEL, anchor="w")
        self.apps_running.pack(fill="x", padx=4, pady=(0, 6))

        manage = tk.Frame(frame, bg=BG_PANEL)
        manage.pack(fill="x", pady=(0, 6))
        tk.Button(manage, text="⬇ Installer sur le robot", command=self._install_selected_app, **BTN_KW).pack(
            side="left", padx=4)
        tk.Button(manage, text="🗑 Désinstaller", command=self._uninstall_selected_app, **BTN_KW).pack(
            side="left", padx=4)
        tk.Button(manage, text="⏰ Au réveil", command=self._toggle_startup_app, **BTN_KW).pack(
            side="left", padx=(12, 4))
        wrap_to_width(tk.Label(
            frame, text="Installer : décochez « Validées seulement » et « Installées seulement », puis choisissez une "
                        "application grisée.\n"
                        "🌐 Interface web : ouvre la page de n'importe quelle application, pour s'informer sur elle.\n"
                        "Une application grisée marquée 🌐 n'est qu'un site web : elle ne s'installe pas sur le robot.",
            font=FONT_SMALL, fg=COLOR_GRAY, bg=BG_PANEL, justify="left", anchor="w",
        )).pack(fill="x", padx=4, pady=(0, 4))
        self.apps_disk = tk.Label(frame, text="Espace du robot : lecture…", font=FONT_SMALL, fg=COLOR_GRAY,
                                  bg=BG_PANEL, anchor="w")
        self.apps_disk.pack(fill="x", padx=4, pady=(0, 6))

        self.apps_list = tk.Listbox(
            frame, height=8, bg=BG_MAIN, fg=COLOR_WHITE, font=FONT_SMALL,
            relief="flat", bd=0, selectbackground="#353a50",
        )
        self.apps_list.pack(fill="both", expand=True)
        self.apps_list.bind("<Double-Button-1>", lambda _e: self._start_selected_app())
        self._refresh_apps_view()
        tk.Label(frame, text="Messages et état de l'application :", font=FONT_SMALL,
                 fg=COLOR_GRAY, bg=BG_PANEL).pack(anchor="w", pady=(8, 2))
        self.apps_text = tk.Text(frame, height=7, wrap="word", state="disabled", bg=BG_MAIN, fg=COLOR_WHITE,
                                 font=FONT_SMALL, relief="flat", bd=0)
        self.apps_text.pack(fill="x")
        self.after(1000, self._running_tick)
        self.after(1500, self._list_apps)  # liste lue dès l'ouverture : installer, désinstaller et démarrer en ont besoin

    @staticmethod
    def _app_items(result) -> list:
        """Éléments bruts de la réponse de l'API (liste, ou objet contenant une liste)."""
        if isinstance(result, dict):
            lists = [v for v in result.values() if isinstance(v, list)]
            result = lists[0] if lists else []
        return list(result or [])

    @classmethod
    def _app_entries(cls, result) -> dict:
        """Entrées complètes regroupées par nom : plusieurs auteurs publient sous le même nom."""
        entries = {}
        for item in cls._app_items(result):
            if isinstance(item, dict):
                name = item.get("name") or item.get("id") or item.get("app_name")
                if name:
                    entries.setdefault(str(name), []).append(item)
        return entries

    @classmethod
    def _app_names(cls, result) -> list:
        """Noms d'applications extraits de la réponse de l'API (liste, ou objet contenant une liste)."""
        names = []
        for item in cls._app_items(result):
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict):
                name = item.get("name") or item.get("id") or item.get("app_name")
                if name:
                    names.append(str(name))
        return names

    def _list_apps(self):
        self._apps_info("Lecture de la liste des applications…", ok=True)
        installed_only = self.apps_installed_only.get()
        self._submit(lambda: self._read_apps(installed_only), on_ok=self._fill_apps, on_err=self._apps_error)
        self._submit(rc.startup_app, on_ok=self._set_startup_view, on_err=lambda e: None)
        self._submit(rc.robot_disk, on_ok=self._show_disk, on_err=self._disk_unavailable)

    def _read_apps(self, installed_only: bool):
        """Thread de travail : (applications à afficher, noms des applications installées, entrées complètes)."""
        installed_list = rc.list_apps("installed")
        installed = self._app_names(installed_list)
        web = self._web_addresses(installed_list)
        space = self._space_pages(installed_list)
        if installed_only:
            return installed, installed, {}, web, space
        everything = rc.list_apps()
        space = {**self._space_pages(everything), **space}
        return self._app_names(everything), installed, self._app_entries(everything), web, space

    @classmethod
    def _web_addresses(cls, installed_list) -> dict:
        """Nom -> adresse web, pour les applications installées qui annoncent une interface web."""
        found = {}
        for name, items in cls._app_entries(installed_list).items():
            for item in items:
                extra = item.get("extra")
                url = rc.app_web_url(extra.get("custom_app_url") if isinstance(extra, dict) else None)
                if url:
                    found[name] = url
                    break
        return found

    @classmethod
    def _space_pages(cls, apps_list) -> dict:
        """Nom -> page Hugging Face de l'application (Space), quand la liste la donne."""
        found = {}
        for name, items in cls._app_entries(apps_list).items():
            for item in items:
                url = str(item.get("url") or "")
                extra = item.get("extra")
                space_id = extra.get("id") if isinstance(extra, dict) else None
                if not url.startswith("https://huggingface.co/spaces/") and isinstance(space_id, str) and "/" in space_id:
                    url = "https://huggingface.co/spaces/" + space_id
                if url.startswith("https://huggingface.co/spaces/"):
                    found[name] = url
                    break
        return found

    def _fill_apps(self, result):
        names, installed, entries, web, space = result
        self._apps_web = web
        self._apps_space = space
        self._apps_installed = set(installed)
        self._apps_entries = entries
        self._apps_all = sorted(set(names), key=str.lower)  # plusieurs auteurs publient sous le même nom
        self._refresh_apps_view()
        not_installed = sum(1 for n in self._apps_all if n not in self._apps_installed)
        self._apps_info(
            f"{len(self._apps_all)} application(s) distincte(s) ({len(names)} entrées), "
            f"{len(self._apps_installed)} installée(s), {len(self._apps_valid)} validée(s)"
            + (f" ; {not_installed} non installée(s), en gris." if not_installed else "."), ok=True)

    # ---------- Liste courte des applications validées ----------
    @staticmethod
    def _load_valid_apps() -> list:
        try:
            with open(APPS_VALID_FILE, encoding="utf-8") as f:
                data = json.load(f)
            items = data.get("validees", []) if isinstance(data, dict) else data
            return [str(n) for n in items if n]
        except (OSError, ValueError):
            return []

    @staticmethod
    def _load_websites() -> list:
        """Applications à ouvrir par leur page web (clé « web » du fichier ; télé-présence par défaut)."""
        try:
            with open(APPS_VALID_FILE, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and "web" in data:
                return [str(n) for n in data["web"] if n]
        except (OSError, ValueError):
            pass
        return ["telepresence"]

    def _save_valid_apps(self):
        tmp = APPS_VALID_FILE + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"validees": self._apps_valid, "web": self._apps_websites}, f, ensure_ascii=False, indent=2)
            os.replace(tmp, APPS_VALID_FILE)
        except OSError as e:
            self._apps_info(f"Liste validée non enregistrée : {e}", ok=False)

    def _on_apps_filter_toggle(self):
        """Cocher ou décocher une case relit tout de suite la liste, sans clic sur « Lister »."""
        self._refresh_apps_view()
        self._list_apps()

    @staticmethod
    def _go(octets: int) -> str:
        """Octets -> « 4,4 Go » (comme `df -h`, base 1024), sans décimale à partir de 10 Go."""
        value = octets / 2 ** 30
        return (f"{value:.0f}" if value >= 10 else f"{value:.1f}").replace(".", ",") + " Go"

    def _show_disk(self, disk: dict):
        free = disk["avail"] / disk["size"] * 100
        text = (f"Espace du robot pour les applications : {self._go(disk['avail'])} libres sur "
                f"{self._go(disk['size'])} ({free:.0f} % libre)")
        self.apps_disk.configure(text=text, fg=COLOR_RED if free < 10 else COLOR_ORANGE if free < 25 else COLOR_GREEN)

    def _disk_unavailable(self, e: Exception):
        self.apps_disk.configure(
            text=f"Espace du robot : non lu ({describe_error(e)}). SSH sans mot de passe requis, voir le ReadMe.",
            fg=COLOR_GRAY)

    def _set_startup_view(self, name):
        self._apps_startup = name
        self._refresh_apps_view()

    def _toggle_startup_app(self):
        """Choisit l'application lancée au réveil du robot ; un second clic sur la même l'enlève."""
        name = self._selected_app_name()
        if not name:
            self._apps_info("Sélectionnez d'abord l'application à lancer au réveil du robot.")
            return
        if self._apps_installed is not None and name not in self._apps_installed:
            self._apps_info(f"« {name} » n'est pas installée sur le robot : elle ne peut pas se lancer au réveil.")
            return
        target = None if name == self._apps_startup else name

        def done(result):
            self._set_startup_view(result)
            self._apps_info(f"« {result} » se lancera au réveil du robot." if result
                            else "Plus aucune application ne se lance au réveil du robot.", ok=True)

        self._submit(lambda: rc.set_startup_app(target), on_ok=done, on_err=self._apps_error)

    def _refresh_apps_view(self):
        """Affiche les applications validées (ou toutes), filtrées par le texte saisi."""
        only = self.apps_only_valid.get()
        base = self._apps_valid if only else self._apps_all
        query = self.apps_filter.get().strip().lower()
        self._apps_view = [n for n in base if query in n.lower()]
        self.apps_list.delete(0, "end")
        for i, name in enumerate(self._apps_view):
            mark = "★ " if name in self._apps_valid else "  "
            self.apps_list.insert("end", mark + name + ("   🌐" if name in self._apps_websites else "")
                                 + ("   ⏰ au réveil" if name == self._apps_startup else ""))
            if self._apps_installed is not None and name not in self._apps_installed:
                self.apps_list.itemconfig(i, fg=COLOR_GRAY)  # publiée en ligne, pas installée : ne démarrera pas

    def _selected_app_name(self):
        selection = self.apps_list.curselection()
        if not selection or selection[0] >= len(self._apps_view):
            return None
        return self._apps_view[selection[0]]

    def _validate_selected_app(self):
        name = self._selected_app_name()
        if not name:
            self._apps_info("Sélectionnez d'abord une application (décochez « Validées seulement » pour voir toutes).",
                             ok=False)
            return
        if name not in self._apps_valid:
            self._apps_valid.append(name)
            self._apps_valid.sort(key=str.lower)
            self._save_valid_apps()
        self._refresh_apps_view()
        self._apps_info(f"« {name} » ajoutée à la liste validée.", ok=True)

    def _unvalidate_selected_app(self):
        name = self._selected_app_name()
        if not name or name not in self._apps_valid:
            self._apps_info("Sélectionnez une application validée (★) à retirer.", ok=False)
            return
        self._apps_valid.remove(name)
        self._save_valid_apps()
        self._refresh_apps_view()
        self._apps_info(f"« {name} » retirée de la liste validée.", ok=True)

    def _start_app(self, name: str, tries: int = 0):
        if self._apps_installed is not None and name not in self._apps_installed:
            message = (f"« {name} » n'est pas installée sur le robot : démarrage non envoyé (le daemon répondrait "
                       "par une erreur 500). Les applications grisées sont seulement publiées en ligne ; "
                       "l'installation se fait depuis le tableau de bord du robot, puis « Lister ».")
            self._apps_info(message, ok=False)
            return
        self._apps_info(f"Démarrage de {name}…", ok=True)
        self._web_wait_id += 1  # annule l'attente d'une interface web demandée pour une autre application
        self._submit(
            lambda: rc.start_app(name),
            on_err=lambda e: self._start_app_error(name, e, tries),
            on_ok=lambda _: (self._apps_info(f"Application démarrée : {name}", ok=True),
                             self.after(1500, self._app_status),
                             self._after_start(name)),
        )

    def _start_app_error(self, name: str, e: Exception, tries: int):
        """Le daemon n'accepte qu'une application à la fois : on dit laquelle tourne et on bascule si besoin."""
        if not (isinstance(e, rc.ReachyApiError) and e.status == 400 and "already running" in (e.detail or "").lower()):
            self._apps_error(e, hint_not_installed=True)
            return
        self._submit(rc.current_app_status, on_err=self._apps_error,
                     on_ok=lambda st: self._switch_app(name, self._running_app_name(st), e, tries))

    def _switch_app(self, name: str, running, error: Exception, tries: int):
        if running == name:
            self._apps_info(f"« {name} » tourne déjà.", ok=True)
            self.after(500, lambda: self._after_start(name))
        elif running and tries < 3:
            self._apps_info(f"« {running} » est en cours : arrêt, puis démarrage de « {name} »…", ok=True)
            self._submit(rc.stop_current_app, on_err=self._apps_error,
                         on_ok=lambda _: self.after(2000, lambda: self._start_app(name, tries + 1)))
        else:
            self._apps_error(error)

    # ---------- Interface web des applications ----------
    def _after_start(self, name: str):
        """Une application qui a une interface web la sert sur un port du robot : on l'ouvre quand elle répond."""
        url = self._apps_web.get(name)
        if not url:
            if self._apps_installed is None:  # liste jamais lue : on ne sait pas encore si l'appli a une interface web
                self._submit(lambda: self._web_addresses(rc.list_apps("installed")),
                             on_ok=lambda web: (self._apps_web.update(web), self._after_start(name))
                             if web.get(name) else None)
            return
        self._web_wait_id += 1
        self._wait_web_ui(name, url, self._web_wait_id, 0)

    def _wait_web_ui(self, name: str, url: str, wait_id: int, tries: int):
        """Interroge le port toutes les 1,5 s (30 s au plus) sans bloquer : ouvre le navigateur dès qu'il répond."""
        if wait_id != self._web_wait_id:
            return
        if tries == 0:
            self._apps_info(f"« {name} » démarre : ouverture de son interface web dès qu'elle répond…", ok=True)

        def on_ready(ready):
            if wait_id != self._web_wait_id:
                return
            if ready:
                self._browse(name, url)
            elif tries >= 20:
                self._apps_info(f"« {name} » ne répond pas encore sur {url}. Réessayez avec « 🌐 Interface web » "
                                "dans quelques secondes, ou ouvrez cette adresse dans un navigateur.")
            else:
                self.after(1500, lambda: self._wait_web_ui(name, url, wait_id, tries + 1))

        self._submit(lambda: rc.web_ui_ready(url), on_ok=on_ready, on_err=lambda e: on_ready(False))

    def _browse(self, name: str, url: str, hosted: bool = False):
        try:
            opened = webbrowser.open(url)
        except Exception:  # navigateur introuvable : l'adresse reste affichée
            opened = False
        if opened and hosted:
            self._apps_info(
                f"Page Hugging Face de « {name} » demandée au navigateur : {url}\n"
                "Si elle propose une interface, connectez-vous avec votre compte Hugging Face.", ok=True)
        elif opened:
            self._apps_info(f"Interface web de « {name} » demandée au navigateur : {url}", ok=True)
        else:
            self._apps_info(f"Impossible d'ouvrir le navigateur. Interface web de « {name} » : {url}")

    def _open_web_ui(self):
        """Ouvre l'interface web de l'application sélectionnée, sinon de celle qui tourne."""
        name = self._selected_app_name()
        if name:
            self._open_web_ui_of(name)
            return
        self._submit(rc.current_app_status, on_ok=self._open_running_web_ui, on_err=self._apps_error)

    def _open_running_web_ui(self, status):
        name = self._running_app_name(status)
        if not name:
            self._apps_info("Aucune application en cours, et aucune sélectionnée dans la liste.")
            return
        self._open_web_ui_of(name)

    def _open_web_ui_of(self, name: str):
        """Page du robot si l'application tourne (et en a une), sinon sa page Hugging Face."""
        local = self._apps_web.get(name)
        if self._apps_installed is None:
            self._apps_info("Cliquez d'abord sur « Lister ».")
        elif local:
            # La page du robot n'existe que pendant que l'application tourne : on vérifie laquelle est en cours.
            self._submit(rc.current_app_status, on_ok=lambda st: self._open_local_if_running(name, local, st),
                         on_err=self._apps_error)
        elif name in self._apps_space:
            self._browse(name, self._apps_space[name], hosted=True)
        else:
            self._apps_info(f"« {name} » : aucune page web connue pour cette application.")

    @staticmethod
    def _running_app_name(status):
        info = status.get("info") if isinstance(status, dict) else None
        name = info.get("name") if isinstance(info, dict) else None
        return str(name) if name else None

    def _open_local_if_running(self, name: str, url: str, status):
        if self._running_app_name(status) == name:
            self._web_wait_id += 1
            self._wait_web_ui(name, url, self._web_wait_id, 0)
        elif name in self._apps_space:  # pas démarrée : sa page du robot n'existe pas encore
            self._browse(name, self._apps_space[name], hosted=True)
        else:
            self._apps_info(f"« {name} » n'est pas démarrée : sa page web s'ouvre toute seule au démarrage.")

    def _start_selected_app(self):
        name = self._selected_app_name()
        if not name:
            self._apps_info("Sélectionnez une application dans la liste.", ok=False)
            return
        self._start_app(name)

    def _start_conversation(self):
        self._start_app(CONVERSATION_APP)

    # ---------- Installation / désinstallation (tâches de fond du daemon) ----------
    @staticmethod
    def _confirm(title: str, text: str) -> bool:
        from tkinter import messagebox  # import tardif : la boîte de dialogue n'est utile qu'à ce moment-là
        return bool(messagebox.askyesno(title, text))

    def _apps_info(self, message: str, ok: bool = False):
        """Message de l'onglet Apps : affiché une seule fois, dans la zone de l'onglet (vert si tout va bien)."""
        self._show_app_text(message, ok)

    def _install_selected_app(self):
        name = self._selected_app_name()
        if not name:
            self._apps_info("Sélectionnez d'abord une application dans la liste.")
            return
        if self._apps_job_active:
            self._apps_info("Une installation ou une désinstallation est déjà en cours : attendez sa fin.")
            return
        if self._apps_installed is not None and name in self._apps_installed:
            self._apps_info(f"« {name} » est déjà installée sur le robot.", ok=True)
            return
        if name in self._apps_websites:
            self._apps_info(f"« {name} » est un site web (🌐) : rien à installer, utilisez « 🌐 Interface web ».", ok=True)
            return
        entries = [e for e in self._apps_entries.get(name, []) if str(e.get("source_kind", "")) == "hf_space"]
        if not entries:
            self._apps_info(
                f"« {name} » : aucune entrée installable. Décochez « Installées seulement », cliquez sur « Lister », "
                "puis choisissez une application grise (seuls les Spaces Hugging Face s'installent depuis ici).")
            return
        if len(entries) == 1:
            self._confirm_install(name, entries[0])
        else:
            self._choose_entry(name, entries, lambda entry: self._confirm_install(name, entry))

    @staticmethod
    def _entry_label(entry: dict) -> str:
        """Libellé court d'une publication : « auteur/application » et le début de sa description."""
        url = str(entry.get("url") or "")
        for prefix in ("https://huggingface.co/spaces/", "http://huggingface.co/spaces/", "https://hf.co/spaces/"):
            if url.startswith(prefix):
                url = url[len(prefix):]
        desc = " ".join(str(entry.get("description") or "").split())
        if len(desc) > 60:
            desc = desc[:57] + "…"
        return (url + ("   —   " + desc if desc else "")).strip() or str(entry.get("name"))

    def _choose_entry(self, name: str, entries: list, on_choice):
        """Plusieurs auteurs publient une application sous le même nom : on choisit laquelle installer."""
        win = tk.Toplevel(self)
        win.title(f"Installer « {name} »")
        win.configure(bg=BG_PANEL)
        win.transient(self)
        rows = min(10, len(entries))
        win.geometry(f"900x{150 + 20 * rows}+{self.winfo_rootx() + 60}+{self.winfo_rooty() + 80}")
        win.minsize(700, 200)
        tk.Label(win, text="Plusieurs auteurs publient sous ce nom. Choisissez la version à installer :",
                 font=FONT_SMALL, fg=COLOR_WHITE, bg=BG_PANEL, anchor="w").pack(fill="x", padx=14, pady=(14, 6))
        box = tk.Listbox(win, height=rows, bg=BG_MAIN, fg=COLOR_WHITE, font=FONT_SMALL, relief="flat",
                         exportselection=False, selectbackground="#353a50")
        for entry in entries:
            box.insert("end", "  " + self._entry_label(entry))
        box.selection_set(0)
        box.pack(padx=14, pady=4, fill="both", expand=True)

        def ok():
            picked = box.curselection()
            win.destroy()
            if picked:
                on_choice(entries[picked[0]])

        row = tk.Frame(win, bg=BG_PANEL)
        row.pack(pady=(8, 14))
        tk.Button(row, text="Installer", command=ok, **BTN_KW).pack(side="left", padx=8)
        tk.Button(row, text="Annuler", command=win.destroy, **BTN_KW).pack(side="left", padx=8)

    def _confirm_install(self, name: str, entry: dict):
        text = (f"Installer « {name} » sur le robot ?\n\n{self._entry_label(entry)}\n\n"
                "Cela modifie l'environnement partagé des applications et peut prendre quelques minutes.")
        if not self._confirm("Installer une application", text):
            self._apps_info("Installation annulée.", ok=True)
            return
        self._apps_job_active = True
        self._apps_info(f"Installation de « {name} » demandée au robot…", ok=True)
        self._submit(lambda: rc.install_app(entry),
                     on_ok=lambda job: self._poll_job(job, "installation", name),
                     on_err=self._job_failed)

    def _uninstall_selected_app(self):
        name = self._selected_app_name()
        if not name:
            self._apps_info("Sélectionnez d'abord une application dans la liste.")
            return
        if self._apps_job_active:
            self._apps_info("Une installation ou une désinstallation est déjà en cours : attendez sa fin.")
            return
        if self._apps_installed is None:
            self._apps_info("Cliquez d'abord sur « Lister » pour connaître les applications installées.")
            return
        if name not in self._apps_installed:
            self._apps_info(f"« {name} » n'est pas installée sur le robot.", ok=True)
            return
        if not self._confirm("Désinstaller une application",
                             f"Désinstaller « {name} » du robot ?\n\nArrêtez-la d'abord si elle tourne."):
            self._apps_info("Désinstallation annulée.", ok=True)
            return
        self._apps_job_active = True
        self._apps_info(f"Désinstallation de « {name} » demandée au robot…", ok=True)
        self._submit(lambda: rc.remove_app(name),
                     on_ok=lambda job: self._poll_job(job, "désinstallation", name),
                     on_err=self._job_failed)

    def _job_failed(self, e: Exception):
        self._apps_job_active = False
        self._apps_error(e)

    def _poll_job(self, job_id: str, what: str, name: str, tries: int = 0):
        """Interroge la tâche de fond toutes les 2 s jusqu'à sa fin (15 min au plus)."""
        if tries > 450:
            self._apps_job_active = False
            self._apps_info(f"{what.capitalize()} de « {name} » : toujours en cours après 15 minutes. Elle continue "
                            "sur le robot ; cliquez sur « Lister » plus tard pour vérifier.")
            return
        self._submit(
            lambda: rc.job_status(job_id),
            on_ok=lambda info: self._job_progress(info, job_id, what, name, tries),
            on_err=self._job_failed,
        )

    def _job_progress(self, info, job_id: str, what: str, name: str, tries: int):
        info = info if isinstance(info, dict) else {}
        status = str(info.get("status", "")).lower()
        logs = [str(line) for line in (info.get("logs") or [])]
        tail = "\n".join(logs[-15:])
        if status == "done":
            self._apps_job_active = False
            self._show_app_text(f"{what.capitalize()} de « {name} » terminée.\n\n{tail}", True)
            self._list_apps()  # met à jour la liste des applications installées
        elif status == "failed":
            self._apps_job_active = False
            if what == "installation" and "does not appear to be a python project" in tail.lower():
                if name not in self._apps_websites:  # pas un paquet Python : c'est un site web, on s'en souvient
                    self._apps_websites.append(name)
                    self._save_valid_apps()
                    self._refresh_apps_view()
                self._show_app_text(f"« {name} » est un site web, pas une application à installer (🌐). Utilisez "
                                    "« 🌐 Interface web » pour l'ouvrir.\n\n" + tail, False)
                return
            self._show_app_text(f"{what.capitalize()} de « {name} » échouée.\n\n{tail}", False)
        else:
            self._show_app_text(f"{what.capitalize()} de « {name} » en cours…\n\n{tail}", True)
            self.after(2000, lambda: self._poll_job(job_id, what, name, tries + 1))

    def _stop_app(self):
        self._submit(
            rc.stop_current_app,
            on_err=self._stop_app_error,
            on_ok=lambda _: (self._apps_info("Application arrêtée.", ok=True), self.after(1000, self._app_status)),
        )

    def _stop_app_error(self, e: Exception):
        """Arrêter alors qu'aucune application ne tourne n'est pas une panne : simple information."""
        if isinstance(e, rc.ReachyApiError) and e.status == 400 and "no app" in (e.detail or "").lower():
            message = "Aucune application en cours."
            self._apps_info(message, ok=True)
            return
        self._apps_error(e)

    def _app_status(self):
        self._refresh_running()
        self._submit(rc.current_app_status, on_ok=self._show_app_status, on_err=self._apps_error)

    def _running_tick(self):
        """Tant que l'onglet Apps est affiché, relit toutes les 3 s quelle application tourne."""
        try:
            if str(self._notebook.select()) == str(self.tab_apps):
                self._refresh_running()
        finally:
            self.after(APPS_RUNNING_MS, self._running_tick)

    def _refresh_running(self):
        if self._running_inflight:
            return
        self._running_inflight = True

        def done(status):
            self._running_inflight = False
            self._show_running(status)

        def fail(_e):
            self._running_inflight = False
            self.apps_running.configure(text="Application en cours : inconnue (robot injoignable)", fg=COLOR_GRAY)

        self._submit(rc.current_app_status, done, fail)

    def _show_running(self, status):
        name = self._running_app_name(status)
        state = str(status.get("state", "")) if isinstance(status, dict) else ""
        if not name:
            self.apps_running.configure(text="Application en cours : aucune", fg=COLOR_GRAY)
        elif status.get("error"):
            self.apps_running.configure(text=f"Application en cours : {name} (erreur)", fg=COLOR_RED)
        elif state and state.lower() != "running":
            self.apps_running.configure(text=f"Application en cours : {name} ({state})", fg=COLOR_ORANGE)
        else:
            self.apps_running.configure(text=f"Application en cours : ● {name}", fg=COLOR_GREEN)

    def _show_app_status(self, status):
        name = self._running_app_name(status)
        state = str(status.get("state", "")) if isinstance(status, dict) else ""
        error = status.get("error") if isinstance(status, dict) else None
        if not name:
            self._apps_info("Aucune application en cours.", ok=True)
        elif error:
            self._apps_info(f"« {name} » : {state or 'erreur'}\n{error}", ok=False)
        else:
            self._apps_info(f"« {name} » : {state or 'en cours'}", ok=True)

    def _show_app_text(self, text: str, ok=None):
        self.apps_text.configure(state="normal", fg=COLOR_WHITE if ok is None else COLOR_GREEN if ok else COLOR_RED)
        self.apps_text.delete("1.0", "end")
        self.apps_text.insert("1.0", text)
        self.apps_text.configure(state="disabled")

    def _apps_error(self, e: Exception, hint_not_installed: bool = False):
        """Affiche l'erreur complète dans la zone d'état de l'onglet (le détail du daemon est utile au diagnostic)."""
        message = describe_error(e)
        if hint_not_installed and isinstance(e, rc.ReachyApiError) and e.status in (400, 404, 500):
            message += ("\n\nCause fréquente : l'application figure dans la liste en ligne mais n'est pas installée "
                        "sur le robot. Cochez « Installées seulement » puis « Lister » pour ne voir que celles "
                        "qui peuvent démarrer ; l'installation se fait depuis le tableau de bord du robot.")
        self._apps_info(message, ok=False)

    # ---------- Onglet Voix ----------
    def _build_tab_voix(self):
        frame = tk.Frame(self.tab_voix, bg=BG_PANEL)
        frame.pack(fill="both", expand=True, padx=12, pady=12)

        tk.Label(frame, text="Texte à faire dire au robot :", font=FONT_SMALL,
                 fg=COLOR_WHITE, bg=BG_PANEL).pack(anchor="w")

        self.voix_text = tk.Text(
            frame, height=3, wrap="word",
            bg=BG_MAIN, fg=COLOR_WHITE, insertbackground=COLOR_WHITE,
            font=FONT_DATA, relief="flat", bd=0,
        )
        self.voix_text.pack(fill="x", pady=(4, 8))

        engine_row = tk.Frame(frame, bg=BG_PANEL)
        engine_row.pack(fill="x", pady=(0, 8))
        voices = self._piper_voices()
        ready = bool(voices) and self._piper_importable()
        self.engine_var = tk.StringVar(value="piper" if ready else "espeak")
        self.voice_var = tk.StringVar(value=PIPER_DEFAULT_VOICE if PIPER_DEFAULT_VOICE in voices
                                      else (voices[0] if voices else ""))
        tk.Label(engine_row, text="Voix :", font=FONT_SMALL, fg=COLOR_WHITE, bg=BG_PANEL).pack(side="left", padx=4)
        for text, value in (("Piper (naturelle)", "piper"), ("eSpeak (robotique)", "espeak")):
            tk.Radiobutton(
                engine_row, text=text, value=value, variable=self.engine_var,
                state="normal" if (value == "espeak" or ready) else "disabled",
                font=FONT_SMALL, fg=COLOR_WHITE, bg=BG_PANEL, selectcolor=BG_MAIN,
                activebackground=BG_PANEL, activeforeground=COLOR_GOLD,
            ).pack(side="left", padx=6)
        self.voice_combo = ttk.Combobox(engine_row, textvariable=self.voice_var, values=voices,
                                        state="readonly" if voices else "disabled", width=26, font=FONT_SMALL)
        self.voice_combo.pack(side="left", padx=6)
        if not ready:
            if voices:
                why = "Piper introuvable dans " + os.path.dirname(os.path.dirname(rc.SDK_PYTHON))
            else:
                why = "Aucune voix dans " + VOICES_DIR
            tk.Label(engine_row, text=why + " (voir ReadMe)", font=FONT_SMALL,
                     fg=COLOR_GRAY, bg=BG_PANEL).pack(side="left", padx=6)
        # Copie lisible par le thread de travail (les variables Tk ne se lisent que dans le thread de l'interface)
        self._voice_cfg = (self.engine_var.get(), self.voice_var.get())
        for var in (self.engine_var, self.voice_var):
            var.trace_add("write", lambda *_: self._update_voice_cfg())

        btn_row = tk.Frame(frame, bg=BG_PANEL)
        btn_row.pack(fill="x", pady=(0, 8))
        tk.Button(btn_row, text="🗣️ Parler", command=self._do_speak, **BTN_KW).pack(side="left", padx=4)
        tk.Button(btn_row, text="▶ Rejouer", command=self._replay_selected, **BTN_KW).pack(side="left", padx=4)
        tk.Button(btn_row, text="🧹 Effacer le texte", command=self._clear_voice_text, **BTN_KW).pack(
            side="left", padx=4
        )
        tk.Button(btn_row, text="⏹ Stop", command=self._do_stop_sound, **BTN_KW).pack(side="left", padx=4)
        tk.Button(btn_row, text="⟳ Sons sur le robot", command=self._refresh_sounds, **BTN_KW).pack(
            side="left", padx=4
        )
        tk.Button(btn_row, text="🗑️ Nettoyer les sons", command=self._cleanup_all_sounds, **BTN_KW).pack(
            side="left", padx=4
        )

        self.var_vol = tk.IntVar(value=50)
        self.var_mic = tk.IntVar(value=50)
        for label, var, kind in (
            ("Volume haut-parleur (%)", self.var_vol, "speaker"),
            ("Volume micro (%)", self.var_mic, "mic"),
        ):
            scale = tk.Scale(frame, from_=0, to=100, resolution=1, variable=var, label=label, **SCALE_KW)
            scale.pack(fill="x")
            for seq in ("<ButtonRelease-1>", "<KeyRelease>"):
                scale.bind(seq, lambda _e, k=kind: self._apply_volume(k), add="+")

        tk.Label(frame, text="Phrases gardées (double-clic pour rejouer sans nouvelle synthèse) :",
                 font=FONT_SMALL, fg=COLOR_GRAY, bg=BG_PANEL).pack(anchor="w", pady=(8, 2))
        self.spoken_list = tk.Listbox(
            frame, height=5, bg=BG_MAIN, fg=COLOR_WHITE,
            font=FONT_SMALL, relief="flat", bd=0, selectbackground="#353a50",
        )
        self.spoken_list.pack(fill="both", expand=True)
        self.spoken_list.bind("<Double-Button-1>", lambda _e: self._replay_selected())

        tk.Label(frame, text="Sons présents sur le robot (double-clic pour jouer) :", font=FONT_SMALL,
                 fg=COLOR_GRAY, bg=BG_PANEL).pack(anchor="w", pady=(8, 2))
        self.sounds_list = tk.Listbox(
            frame, height=5, bg=BG_MAIN, fg=COLOR_WHITE,
            font=FONT_SMALL, relief="flat", bd=0, selectbackground="#353a50",
        )
        self.sounds_list.pack(fill="both", expand=True)
        self.sounds_list.bind("<Double-Button-1>", lambda _e: self._play_listed_sound())

        wrap_to_width(tk.Label(
            frame,
            text=("Micro (écoute en direct) : pas encore disponible via l'API REST du daemon. "
                  "Passera par le pipeline WebRTC (webrtcsink + alsasrc) déjà validé pour la caméra."),
            font=FONT_SMALL, fg=COLOR_GRAY, bg=BG_PANEL, justify="left", anchor="w",
        )).pack(fill="x", pady=(10, 0))

    def _read_volumes(self):
        def applier(var):
            def apply(value):
                if value is not None:
                    var.set(value)
            return apply

        # Lecture silencieuse : une erreur ici ne doit pas masquer le statut du réveil
        self._submit(rc.get_volume, applier(self.var_vol), lambda e: None)
        self._submit(rc.get_mic_volume, applier(self.var_mic), lambda e: None)

    def _apply_volume(self, kind: str):
        if kind == "speaker":
            value, setter, label = self.var_vol.get(), rc.set_volume, "haut-parleur"
        else:
            value, setter, label = self.var_mic.get(), rc.set_mic_volume, "micro"
        self._submit(
            lambda: setter(value),
            on_ok=lambda _: self._set_status(f"Volume {label} : {value} %", ok=True),
        )

    def _do_speak(self):
        text = self.voix_text.get("1.0", "end").strip()
        if not text:
            self._set_status("Rien à dire : le champ de texte est vide.", ok=False)
            return
        self._set_status("Synthèse vocale en cours…", ok=True)
        cfg = self._voice_cfg
        self._submit(
            lambda: self._speak_job(text, cfg),
            on_ok=lambda _: (self._fill_spoken(), self._set_status("Le robot parle.", ok=True)),
            on_err=lambda e: self._set_status(f"Échec de la parole : {describe_error(e)}", ok=False),
        )

    @staticmethod
    def _piper_voices() -> list:
        """Voix Piper présentes dans le dossier des modèles."""
        return sorted(os.path.basename(p)[:-5] for p in glob.glob(os.path.join(VOICES_DIR, "*.onnx")))

    @staticmethod
    def _piper_importable() -> bool:
        """Piper est-il installé dans l'environnement qui sert à le lancer (celui du SDK) ?
        On interroge cet interpréteur lui-même : comparer des chemins ne suffit pas, car l'interpréteur
        d'un venv est un lien vers le même Python système que celui de l'appli."""
        try:
            done = subprocess.run(
                [rc.SDK_PYTHON, "-c",
                 "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('piper') else 1)"],
                capture_output=True, timeout=20,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return done.returncode == 0

    def _update_voice_cfg(self):
        self._voice_cfg = (self.engine_var.get(), self.voice_var.get())

    @staticmethod
    def _apply_pronunciations(text: str) -> str:
        """Remplace les mots mal prononcés par leur écriture phonétique (mots entiers, casse ignorée)."""
        table = dict(DEFAULT_PRONUNCIATIONS)
        try:
            with open(PRONUNCIATION_FILE, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                table.update({str(k): str(v) for k, v in data.items() if k})
        except (OSError, ValueError):
            pass
        for word, spoken in table.items():
            text = re.sub(rf"\b{re.escape(word)}\b", lambda _m, s=spoken: s, text, flags=re.IGNORECASE)
        return text

    def _speak_job(self, text: str, cfg=None):
        """Synthèse, envoi et lecture — exécuté dans le thread de travail."""
        tmp_path = self._synthesize_to_wav(text, cfg or getattr(self, "_voice_cfg", ("espeak", "")))
        try:
            filename = os.path.basename(tmp_path)
            rc.upload_sound(tmp_path)
            self._spoken.append((filename, text))  # le fichier est gardé : il pourra être rejoué
            rc.play_sound(filename)
        finally:
            shutil.rmtree(os.path.dirname(tmp_path), ignore_errors=True)
        self._purge_old_spoken()

    def _purge_old_spoken(self):
        """Garde les MAX_SPOKEN_KEPT dernières phrases sur le robot, supprime les plus anciennes."""
        while len(self._spoken) > MAX_SPOKEN_KEPT:
            old, _text = self._spoken.pop(0)
            try:
                rc.delete_sound(old)
            except rc.ReachyError:
                pass  # nettoyage manuel possible

    def _synthesize_to_wav(self, text: str, cfg=("espeak", "")) -> str:
        """Génère un .wav horodaté dans un dossier temporaire (Piper ou espeak-ng) ; renvoie son chemin.
        Chaque phrase a son propre nom, donc aucun fichier n'en écrase un autre sur le robot."""
        engine, voice = cfg
        folder = tempfile.mkdtemp(prefix="reachy_tts_")
        stamp = time.strftime("%Y%m%d_%H%M%S") + f"_{int(time.time() * 1000) % 1000:03d}"
        tmp_path = os.path.join(folder, f"{SPEAK_PREFIX}{stamp}.wav")
        try:
            if engine == "piper" and voice:
                subprocess.run(
                    [rc.SDK_PYTHON, "-m", "piper", "-m", voice, "--data-dir", VOICES_DIR, "-f", tmp_path,
                     "--", self._apply_pronunciations(text)],
                    check=True, capture_output=True, timeout=90,
                )
                if not os.path.isfile(tmp_path) or os.path.getsize(tmp_path) < 100:
                    raise RuntimeError("Piper n'a produit aucun son")
            else:
                subprocess.run(
                    ["espeak-ng", "-v", ESPEAK_VOICE, "-w", tmp_path, text],
                    check=True, capture_output=True, timeout=15,
                )
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return tmp_path

    def _clear_voice_text(self):
        self.voix_text.delete("1.0", "end")
        self.voix_text.focus_set()

    def _fill_spoken(self):
        """Affiche les phrases gardées, la plus récente en haut."""
        self.spoken_list.delete(0, "end")
        for _filename, text in reversed(list(self._spoken)):
            self.spoken_list.insert("end", " ".join(text.split())[:90])

    def _replay_selected(self):
        """Rejoue la phrase sélectionnée dans « Phrases gardées » (ou, à défaut, le son sélectionné)."""
        selection = self.spoken_list.curselection()
        if selection:
            history = list(reversed(list(self._spoken)))
            if selection[0] < len(history):
                filename = history[selection[0]][0]
                self._submit(
                    lambda: rc.play_sound(filename),
                    on_ok=lambda _: self._set_status("Phrase rejouée.", ok=True),
                    on_err=lambda e: self._set_status(f"Impossible de rejouer : {describe_error(e)}", ok=False),
                )
                return
        if self.sounds_list.curselection():
            self._play_listed_sound()
            return
        self._set_status("Sélectionnez d'abord une phrase gardée ou un son.", ok=False)

    def _play_listed_sound(self):
        selection = self.sounds_list.curselection()
        if not selection:
            return
        filename = self.sounds_list.get(selection[0])
        self._submit(
            lambda: rc.play_sound(filename),
            on_ok=lambda _: self._set_status(f"Son joué : {filename}", ok=True),
            on_err=lambda e: self._set_status(f"Impossible de jouer le son : {describe_error(e)}", ok=False),
        )

    def _do_stop_sound(self):
        self._submit(rc.stop_sound, on_ok=lambda _: self._set_status("Son arrêté.", ok=True))

    def _refresh_sounds(self):
        self._submit(rc.list_sounds, on_ok=self._fill_sounds)

    def _fill_sounds(self, sounds):
        self.sounds_list.delete(0, "end")
        for name in self._names(sounds):
            self.sounds_list.insert("end", name)
        self._set_status("Liste des sons rafraîchie.", ok=True)

    def _cleanup_all_sounds(self):
        """Supprime du robot tous les fichiers reachy_speak_*.wav accumulés et vide l'historique."""
        def job():
            names = self._names(rc.list_sounds())
            to_delete = [n for n in names if n.startswith(SPEAK_PREFIX)]
            errors = 0
            for name in to_delete:
                try:
                    rc.delete_sound(name)
                except rc.ReachyError:
                    errors += 1
            self._spoken.clear()
            return len(to_delete), errors

        def done(result):
            total, errors = result
            self._fill_spoken()
            if errors:
                self._set_status(f"{total - errors}/{total} sons supprimés (échecs: {errors}).", ok=False)
            else:
                self._set_status(f"{total} son(s) supprimé(s) du robot.", ok=True)
            self._refresh_sounds()

        self._submit(job, done)

    # ---------- File de commandes (venant de agent_groq_ng.py via reachy_cmd.py) ----------
    def _ensure_queue_file(self):
        if not os.path.exists(QUEUE_FILE):
            with open(QUEUE_FILE, "w") as f:
                json.dump([], f)

    def _check_queue(self):
        try:
            cmds = []
            with open(QUEUE_FILE, "r+") as f:
                fcntl.flock(f, fcntl.LOCK_EX)
                try:
                    f.seek(0)
                    raw = f.read()
                    cmds = json.loads(raw) if raw.strip() else []
                    if cmds:
                        f.seek(0)
                        f.truncate()
                        json.dump([], f)
                finally:
                    fcntl.flock(f, fcntl.LOCK_UN)
            for cmd in cmds:
                try:
                    self._dispatch(cmd)
                except Exception as e:  # une commande défaillante ne doit pas faire perdre les suivantes
                    self._set_status(f"Commande ignorée : {describe_error(e)}", ok=False)
        except (OSError, json.JSONDecodeError):
            pass
        finally:
            self.after(POLL_INTERVAL_MS, self._check_queue)

    def _dispatch(self, cmd: dict):
        """Transmet la commande au thread de travail : l'exécution ne bloque jamais la fenêtre."""
        action = cmd.get("action") if isinstance(cmd, dict) else None
        args = str(cmd.get("args", "")).strip() if isinstance(cmd, dict) else ""
        label = f"{action} {args}".strip()

        if action == "look":
            job = lambda: rc.look(args or "center", duration=LOOK_DURATION)
        elif action == "state":
            self._refresh_state()
            return
        elif action == "wake":          # mêmes séquences que le réveil au lancement et le bouton « Off »
            self._wake_and_enable()
            return
        elif action == "sleep":
            self._do_sleep()
            return
        elif action == "camera":
            self._camera_command(args)
            return
        elif action == "gesture":
            name, _, dataset = args.partition(" ")
            job = lambda: rc.play_recorded_move(name, dataset.strip() or rc.DEFAULT_DATASET)
        elif action == "antennas":
            def job():
                left, _, right = args.partition(" ")
                return rc.antennas(float(left), float(right or left))
        elif action == "body":
            job = lambda: rc.body_yaw(float(args))
        elif action == "volume":
            job = lambda: rc.set_volume(int(float(args)))
        elif action == "stop":
            self._stop_repeat()
            job = rc.stop_all_moves
        elif action == "speak":
            cfg = self._voice_cfg
            job = lambda: self._speak_job(args, cfg)
        else:
            self._set_status(f"Commande inconnue reçue : {action}", ok=False)
            return

        self._submit(
            job,
            on_ok=lambda _: (self._fill_spoken(), self._set_status(f"Commande exécutée depuis agent_groq_ng : {label}", ok=True)),
            on_err=lambda e: self._set_status(f"Échec commande '{action}': {describe_error(e)}", ok=False),
        )

    # ---------- Divers ----------
    def _set_status(self, text: str, ok: bool = True):
        prefix = "✅ " if ok else "⚠️ "
        self._status_ok = ok
        text = " ".join(text.split())
        if len(text) > 220:
            text = text[:217] + "…"
        self.status_var.set(prefix + text)
        self._status_label.configure(fg=COLOR_GREEN if ok else COLOR_RED)

def main():
    app = PilotageReachyApp()
    app.mainloop()

if __name__ == "__main__":
    main()
