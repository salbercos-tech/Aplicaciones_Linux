#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
snapper_manager.py - Gestor gráfico de snapshots de Snapper con integración en GRUB (grub-btrfs).

Fichero único portable: solo necesita la biblioteca estándar de Python 3 y
tkinter. El icono de la aplicación va incrustado en el propio archivo, así
que no hace falta ningún recurso externo. Compatible con Debian/Ubuntu y
derivados, Fedora/RHEL y derivados, Arch y derivados, y openSUSE.

Funciones:
  - Listar las configuraciones y los snapshots de Snapper
  - Crear snapshots manuales (tipo "single")
  - Ver los ficheros cambiados entre un snapshot y el sistema actual
  - Eliminar snapshots
  - Restaurar un snapshot (snapper rollback; requiere reinicio)
  - Revisar y ajustar la configuración de Snapper (frecuencia, retención y limpieza)
  - Regenerar la configuración de GRUB para que grub-btrfs muestre los snapshots

Requisitos:
  - snapper, con al menos una configuración creada (p. ej. "root")
  - python3 con tkinter
  - pkexec (polkit) o sudo para las operaciones privilegiadas
  - grub-btrfs (opcional; sin él, la regeneración de GRUB sigue funcionando)

Uso:
  python3 snapper_manager.py
"""

import glob
import os
import queue
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import unicodedata
from datetime import datetime

try:
    import tkinter as tk
    from tkinter import ttk, messagebox, simpledialog
    from tkinter import font as tkfont
except ImportError:  # tkinter no instalado
    tk = None

APP_NAME = "Snapper Manager"
DEFAULT_DESCRIPTION = "Snapshot manual"
FONT_CANDIDATES = ("Inter", "Cantarell", "Noto Sans", "DejaVu Sans",
                   "Liberation Sans", "Ubuntu", "Roboto", "Open Sans")
GRUB_CFG_CANDIDATES = ("/boot/grub/grub.cfg", "/boot/grub2/grub.cfg")
SBIN_DIRS = ("/usr/local/sbin", "/usr/sbin", "/sbin")

SNAPPER_TIMELINE_TIMER = "snapper-timeline.timer"
TIMELINE_TIMER_DROPIN = "/etc/systemd/system/snapper-timeline.timer.d/override.conf"

# La frecuencia de las copias automáticas la marca el temporizador de systemd.
# Snapper no tiene un intervalo propio: los TIMELINE_LIMIT_* solo definen retención.
FREQUENCY_CHOICES = (
    ("Cada 15 minutos", "*-*-* *:00/15:00"),
    ("Cada 30 minutos", "*-*-* *:00/30:00"),
    ("Cada hora", "hourly"),
    ("Cada 6 horas", "*-*-* 00,06,12,18:00:00"),
    ("Cada 12 horas", "*-*-* 00,12:00:00"),
    ("Una vez al día", "daily"),
)
# systemd normaliza algunas expresiones al leer el temporizador.
_CALENDAR_ALIASES = {
    "hourly": "*-*-* *:00:00",
    "daily": "*-*-* 00:00:00",
}
_CALENDAR_TO_CHOICE = {
    "*-*-* *:00/15:00": "*-*-* *:00/15:00",
    "*-*-* *:00/30:00": "*-*-* *:00/30:00",
    "*-*-* *:00:00": "hourly",
    "*-*-* 00,06,12,18:00:00": "*-*-* 00,06,12,18:00:00",
    "*-*-* 00,12:00:00": "*-*-* 00,12:00:00",
    "*-*-* 00:00:00": "daily",
}
_CHOICE_LABELS = {choice: label for label, choice in FREQUENCY_CHOICES}

TK_HINTS = {
    "debian": "sudo apt install python3-tk",
    "fedora": "sudo dnf install python3-tkinter",
    "arch": "sudo pacman -S tk",
    "opensuse": "sudo zypper install python313-tk",
}
SNAPPER_HINTS = {
    "debian": "sudo apt install snapper",
    "fedora": "sudo dnf install snapper",
    "arch": "sudo pacman -S snapper",
    "opensuse": "sudo zypper install snapper",
}


class SnapperError(RuntimeError):
    """Error al ejecutar un comando del sistema."""


# ---------------------------------------------------------------------------
# Distribución y comandos del sistema
# ---------------------------------------------------------------------------

def _read_os_release(os_release_path="/etc/os-release"):
    info = {}
    try:
        with open(os_release_path, encoding="utf-8") as fh:
            for line in fh:
                if "=" in line and not line.lstrip().startswith("#"):
                    key, value = line.strip().split("=", 1)
                    info[key] = value.strip("\"'")
    except OSError:
        pass
    return info


def distro_family(os_release_path="/etc/os-release"):
    """Devuelve la familia de paquetes detectada en /etc/os-release."""
    info = _read_os_release(os_release_path)
    ids = set((info.get("ID", "") + " " + info.get("ID_LIKE", "")).lower().split())
    if ids & {"debian", "ubuntu", "linuxmint", "pop", "raspbian", "kali", "elementary", "zorin"}:
        return "debian"
    if ids & {"fedora", "rhel", "centos", "rocky", "almalinux", "nobara"}:
        return "fedora"
    if ids & {"arch", "manjaro", "endeavouros", "garuda", "cachyos", "artix"}:
        return "arch"
    if ids & {"opensuse", "opensuse-leap", "opensuse-tumbleweed", "sles"}:
        return "opensuse"
    return "unknown"


def is_opensuse(os_release_path="/etc/os-release"):
    """Detecta openSUSE por su ID; no infiere la integración nativa por parentesco."""
    return _read_os_release(os_release_path).get("ID", "").lower().startswith("opensuse")


# Icono de 64x64 incrustado en base64 para que este .py sea autosuficiente.
APP_ICON_PNG_B64 = (
    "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"
)


def make_app_icon(master):
    """Carga el icono incrustado o dibuja uno minimalista si falla."""
    try:
        return tk.PhotoImage(master=master, data=APP_ICON_PNG_B64)
    except tk.TclError:
        pass
    image = tk.PhotoImage(master=master, width=64, height=64)
    orange = "#f97316"
    white = "#fff7ed"
    for x1, y1, x2, y2 in (
        (12, 4, 52, 8),
        (8, 8, 56, 12),
        (4, 12, 60, 52),
        (8, 52, 56, 56),
        (12, 56, 52, 60),
    ):
        image.put(orange, to=(x1, y1, x2, y2))
    for bounds in (
        (18, 15, 46, 19),
        (18, 15, 22, 49),
        (42, 15, 46, 49),
        (18, 45, 46, 49),
        (25, 25, 39, 28),
        (25, 33, 39, 36),
    ):
        image.put(white, to=bounds)
    return image


def find_cmd(name):
    """Busca un ejecutable en el PATH y también en los directorios sbin.

    Algunas herramientas (grub-mkconfig, grub2-mkconfig, update-grub) viven en
    /usr/sbin, que no siempre está en el PATH de un usuario normal.
    """
    return shutil.which(name) or shutil.which(name, path=os.pathsep.join(SBIN_DIRS))


def have(name):
    return find_cmd(name) is not None


def grub_btrfs_installed():
    """grub-btrfs instala un script en /etc/grub.d (p. ej. 41_snapshots-btrfs)."""
    return bool(glob.glob("/etc/grub.d/*btrfs*"))


def grub_mkconfig_command():
    """Orden que regenera grub.cfg según la distribución, o None si no existe."""
    family = distro_family()
    if family == "debian" and have("update-grub"):
        return [find_cmd("update-grub")]
    if family == "fedora":
        out = "/boot/grub2/grub.cfg"
        tools = ("grub2-mkconfig", "grub-mkconfig")
    elif family == "debian":
        out = "/boot/grub/grub.cfg"
        tools = ("grub-mkconfig", "grub2-mkconfig")
    elif family == "opensuse":
        out = "/boot/grub2/grub.cfg"
        tools = ("grub2-mkconfig", "grub-mkconfig")
    else:
        out = next(
            (path for path in GRUB_CFG_CANDIDATES if os.path.exists(path)),
            GRUB_CFG_CANDIDATES[0],
        )
        tools = ("grub-mkconfig", "grub2-mkconfig")
    for tool in tools:
        if have(tool):
            return [find_cmd(tool), "-o", out]
    return None


def privilege_prefix():
    """Prefijo para ejecutar como root: nada si ya somos root, pkexec o sudo en otro caso."""
    if os.geteuid() == 0:
        return []
    if have("pkexec"):
        return ["pkexec"]
    if have("sudo"):
        return ["sudo"]
    raise SnapperError("Se necesitan permisos de administrador y no hay pkexec ni sudo.")


def run_cmd(args, privileged=False, stable_locale=False):
    """Ejecuta un comando sin shell. Con privileged=True lo lanza como root.

    stable_locale fuerza a inglés los mensajes de Snapper (LC_MESSAGES=C) para
    interpretar sus tablas sea cual sea el idioma, manteniendo las fechas en
    el idioma del sistema.
    """
    exe = find_cmd(args[0]) or args[0]
    cmd = [exe, *args[1:]]
    if privileged:
        cmd = privilege_prefix() + cmd
    env = None
    if stable_locale:
        env = dict(os.environ)
        env.pop("LC_ALL", None)
        env["LC_MESSAGES"] = "C"
        env["LANGUAGE"] = "C"
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, env=env)
    except OSError as exc:
        raise SnapperError(f"No se pudo ejecutar {args[0]}: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or f"código de salida {proc.returncode}"
        raise SnapperError(f"{' '.join(args)}\n\n{detail}")
    return proc.stdout


# ---------------------------------------------------------------------------
# Snapper
# ---------------------------------------------------------------------------

def _normalize_header(text):
    """Normaliza una cabecera de tabla: minúsculas, sin acentos y traducida al inglés."""
    text = text.strip().lower()
    text = "".join(
        ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)
    )
    return _HEADER_ALIASES.get(text, text)


_HEADER_ALIASES = {
    # list-configs
    "config": "config",
    "configurar": "config",
    "subvolume": "subvolume",
    "subvolumen": "subvolume",
    # list
    "type": "type",
    "tipo": "type",
    "pre #": "pre #",
    "pre numero": "pre #",
    "date": "date",
    "fecha": "date",
    "user": "user",
    "usuario": "user",
    "cleanup": "cleanup",
    "limpieza": "cleanup",
    "description": "description",
    "descripcion": "description",
    "userdata": "userdata",
    "informacion del usuario": "userdata",
    # get-config
    "clave": "key",
    "key": "key",
    "valor": "value",
    "value": "value",
}


# Snapper usa bordes ASCII ('|') o Unicode ('│', '┼', '─') según la configuración
# regional y la versión. Hay que aceptar ambos: si solo se reconoce '|', la app
# devuelve listas vacías en sistemas que dibujan la tabla con Unicode.
_TABLE_SEPARATOR = re.compile(r"[|│]")
_TABLE_BORDER_CHARS = " \t-+|│┼─┌┐└┘├┤┬┴"


def _is_table_separator(line):
    """True para líneas tipo '----+----' o '───┼───' (solo bordes y espacios)."""
    stripped = line.strip()
    return bool(stripped) and not stripped.strip(_TABLE_BORDER_CHARS)


def parse_table(text):
    """Convierte la salida tabular de snapper ('a | b | c') en una lista de diccionarios.

    Las claves son las cabeceras en inglés ('#', 'type', 'pre #', 'date', ...),
    también cuando Snapper está configurado en español u otro idioma.
    Acepta los bordes ASCII ('|') y Unicode ('│') que emite Snapper.
    Las líneas de separación ('----+----', '───┼───') se ignoran.
    """
    lines = [
        line for line in text.splitlines()
        if _TABLE_SEPARATOR.search(line) and not _is_table_separator(line)
    ]
    if not lines:
        return []
    header = [_normalize_header(h) for h in _TABLE_SEPARATOR.split(lines[0])]
    # Algunas tablas dibujan un borde exterior ('│ a │ b │'); quita esas columnas.
    drop_first = bool(header) and header[0] == ""
    if drop_first:
        header = header[1:]
    while header and header[-1] == "":
        header = header[:-1]
    rows = []
    for line in lines[1:]:
        cells = [c.strip() for c in _TABLE_SEPARATOR.split(line)]
        if drop_first and cells:
            cells = cells[1:]
        cells = cells[: len(header)]
        cells += [""] * (len(header) - len(cells))
        rows.append(dict(zip(header, cells)))
    return rows


def _snapper_read(args):
    """Lectura: primero sin privilegios y, si Snapper lo exige, con pkexec."""
    try:
        return run_cmd(["snapper", *args], stable_locale=True)
    except SnapperError:
        return run_cmd(["snapper", *args], privileged=True, stable_locale=True)


def snap_configs():
    """Devuelve [(nombre_config, subvolumen), ...]."""
    rows = parse_table(_snapper_read(["list-configs"]))
    return [(r["config"], r.get("subvolume", "")) for r in rows if r.get("config")]


def snap_list(config):
    """Devuelve la lista de snapshots de una configuración (el 0 es el sistema actual)."""
    rows = parse_table(_snapper_read(["-c", config, "list"]))
    snaps = []
    for r in rows:
        number = r.get("#", "")
        if not number.isdigit():
            continue
        snaps.append({
            "number": int(number),
            "type": r.get("type", ""),
            "pre": r.get("pre #", ""),
            "date": r.get("date", ""),
            "user": r.get("user", ""),
            "cleanup": r.get("cleanup", ""),
            "description": r.get("description", ""),
            "userdata": r.get("userdata", ""),
        })
    return snaps


def snap_create(config, description):
    """Crea un snapshot manual (tipo single) con la descripción indicada."""
    desc = description.replace("\n", " ").strip() or DEFAULT_DESCRIPTION
    run_cmd(
        ["snapper", "-c", config, "create", "-t", "single", "-d", desc],
        privileged=True,
    )


def snap_init_and_create(description, config="root", subvolume="/"):
    """Crea la configuración inicial de Snapper y el primer snapshot en una sola elevación."""
    snapper = find_cmd("snapper") or "snapper"
    desc = description.replace("\n", " ").strip() or DEFAULT_DESCRIPTION
    script = "\n".join([
        "#!/bin/sh",
        "set -e",
        f"{shlex.quote(snapper)} -c {shlex.quote(config)} create-config {shlex.quote(subvolume)}",
        f"{shlex.quote(snapper)} -c {shlex.quote(config)} create -t single -d {shlex.quote(desc)}",
        "",
    ])
    path = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False,
                                         encoding="utf-8") as fh:
            fh.write(script)
            path = fh.name
        os.chmod(path, 0o700)
        return run_cmd(["/bin/sh", path], privileged=True)
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


def snap_delete(config, number):
    run_cmd(["snapper", "-c", config, "delete", str(number)], privileged=True)


def snap_rollback(config, number):
    run_cmd(["snapper", "-c", config, "rollback", str(number)], privileged=True)


def snap_status(config, number):
    """Ficheros modificados entre el snapshot indicado y el sistema actual (0)."""
    return _snapper_read(["-c", config, "status", f"{number}..0"])


def snap_get_config(config):
    """Devuelve la configuración de Snapper como un diccionario clave -> valor."""
    rows = parse_table(_snapper_read(["-c", config, "get-config"]))
    result = {}
    for row in rows:
        key = row.get("key", "")
        if key:
            result[key] = row.get("value", "")
    return result


def timeline_timer_state():
    """Estado de snapper-timeline.timer. Nunca lanza: devuelve datos vacíos si falla."""
    state = {"calendar": "", "next": "", "active": False,
             "enabled": False, "available": False}
    try:
        output = run_cmd([
            "systemctl", "show", SNAPPER_TIMELINE_TIMER,
            "-p", "TimersCalendar",
            "-p", "NextElapseUSecRealtime",
            "-p", "ActiveState",
            "-p", "UnitFileState",
        ])
    except (SnapperError, OSError):
        return state

    props = {}
    for line in output.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            props[key.strip()] = value.strip()

    state["available"] = bool(props)
    match = re.search(r"OnCalendar=([^;}]+)", props.get("TimersCalendar", ""))
    if match:
        state["calendar"] = match.group(1).strip()
    state["next"] = props.get("NextElapseUSecRealtime", "")
    state["active"] = props.get("ActiveState", "") == "active"
    state["enabled"] = props.get("UnitFileState", "") in ("enabled", "enabled-runtime")
    return state


def _canonical_calendar(calendar):
    return _CALENDAR_ALIASES.get(calendar, calendar)


def frequency_label(calendar):
    """Etiqueta legible de una expresión OnCalendar."""
    choice = _CALENDAR_TO_CHOICE.get(calendar, calendar)
    return _CHOICE_LABELS.get(choice, calendar or "desconocida")


def short_next_run(value):
    """Acorta 'Sun 2026-12-06 19:00:00 CET' a '06/12 19:00' cuando es posible."""
    text = (value or "").strip()
    for fmt in ("%a %Y-%m-%d %H:%M:%S %Z", "%a %Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).strftime("%d/%m %H:%M")
        except ValueError:
            continue
    return text


def apply_snapper_settings(config, values, calendar=None):
    """Aplica ajustes de Snapper y la frecuencia del temporizador.

    Todo se ejecuta en un único script con pkexec para pedir la contraseña una
    sola vez. values es un diccionario {CLAVE: valor} con los cambios de Snapper
    y calendar, si no es None, la expresión OnCalendar que se escribe como
    drop-in de snapper-timeline.timer.
    """
    snapper = find_cmd("snapper") or "snapper"
    systemctl = find_cmd("systemctl") or "systemctl"
    lines = ["#!/bin/sh", "set -e"]

    if values:
        args = " ".join(shlex.quote(f"{key}={value}") for key, value in values.items())
        lines.append(f"{shlex.quote(snapper)} -c {shlex.quote(config)} set-config {args}")

    if calendar:
        dropin_dir = os.path.dirname(TIMELINE_TIMER_DROPIN)
        lines.extend([
            f"mkdir -p {shlex.quote(dropin_dir)}",
            f"cat > {shlex.quote(TIMELINE_TIMER_DROPIN)} <<'SNAPPER_EOF'",
            "[Timer]",
            "OnCalendar=",
            f"OnCalendar={calendar}",
            "SNAPPER_EOF",
            f"{shlex.quote(systemctl)} daemon-reload",
            f"{shlex.quote(systemctl)} restart {SNAPPER_TIMELINE_TIMER}",
        ])

    script = "\n".join(lines) + "\n"
    path = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False,
                                         encoding="utf-8") as fh:
            fh.write(script)
            path = fh.name
        os.chmod(path, 0o700)
        return run_cmd(["/bin/sh", path], privileged=True)
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


def regenerate_grub_config():
    cmd = grub_mkconfig_command()
    if cmd is None:
        raise SnapperError("No se encontró update-grub, grub-mkconfig ni grub2-mkconfig.")
    return run_cmd(cmd, privileged=True)


# ---------------------------------------------------------------------------
# Interfaz gráfica
# ---------------------------------------------------------------------------

class SnapperManagerApp(tk.Tk if tk is not None else object):
    def __init__(self):
        super().__init__(className="SnapperManager")
        self.title(APP_NAME)
        self._icon_image = make_app_icon(self)
        self.iconphoto(True, self._icon_image)
        self.is_opensuse = is_opensuse()
        self.geometry("1040x620")
        self.minsize(840, 500)
        self._setup_style()

        self._configs = {}          # nombre de configuración -> subvolumen
        self.snapshots = []
        self.config_var = tk.StringVar()

        self._build_ui()
        self.refresh_configs()

    def _setup_style(self):
        """Tipografía y espaciado modernos, usando las fuentes del sistema."""
        style = ttk.Style(self)
        for theme in ("clam", "alt"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break

        try:
            available = {name.lower(): name for name in tkfont.families(self)}
        except tk.TclError:
            available = {}
        family = next((available[c.lower()] for c in FONT_CANDIDATES
                       if c.lower() in available), None)
        if family:
            for name, size, weight in (
                ("TkDefaultFont", 10, "normal"),
                ("TkTextFont", 10, "normal"),
                ("TkHeadingFont", 10, "bold"),
                ("TkMenuFont", 10, "normal"),
                ("TkCaptionFont", 11, "bold"),
                ("TkSmallCaptionFont", 9, "normal"),
                ("TkTooltipFont", 9, "normal"),
            ):
                try:
                    tkfont.nametofont(name).configure(family=family, size=size,
                                                      weight=weight)
                except tk.TclError:
                    pass

        bg = "#f6f7f9"
        style.configure("TFrame", background=bg)
        style.configure("TLabel", background=bg)
        style.configure("TLabelframe", background=bg)
        style.configure("TLabelframe.Label", background=bg, foreground="#374151")
        style.configure("TCheckbutton", background=bg)
        style.map("TCheckbutton", background=[("active", bg)])
        style.configure("TButton", padding=(14, 7), background="#ffffff",
                        bordercolor="#d5d9e0", lightcolor="#ffffff",
                        darkcolor="#ffffff")
        style.map("TButton",
                  background=[("pressed", "#e2e8f0"), ("active", "#eef2f7")],
                  bordercolor=[("active", "#0d7490")])
        style.configure("TCombobox", padding=(6, 4), fieldbackground="#ffffff",
                        background="#ffffff", foreground="#1f2937",
                        arrowcolor="#4b5563")
        style.map("TCombobox",
                  fieldbackground=[("readonly", "#ffffff")],
                  background=[("readonly", "#ffffff")],
                  selectbackground=[("readonly", "#ffffff")],
                  selectforeground=[("readonly", "#1f2937")])
        style.configure("TSpinbox", fieldbackground="#ffffff", background="#ffffff",
                        arrowcolor="#4b5563", padding=(4, 3))
        style.map("TSpinbox",
                  fieldbackground=[("!disabled", "#ffffff")],
                  background=[("!disabled", "#ffffff")])
        style.configure("Treeview", rowheight=28, background="#ffffff",
                        fieldbackground="#ffffff", borderwidth=0)
        style.configure("Treeview.Heading", padding=(8, 7), background="#eef1f5",
                        relief="flat")
        style.map("Treeview.Heading", background=[("active", "#e2e8f0")])
        style.map("Treeview", background=[("selected", "#0d7490")],
                  foreground=[("selected", "#ffffff")])
        style.configure("Status.TFrame", background="#eef1f5")
        style.configure("Status.TLabel", background="#eef1f5",
                        foreground="#4b5563", padding=(12, 7))
        style.configure("OpenSUSE.TLabel", background="#fff4e5",
                        foreground="#7c2d12", padding=(10, 8))

    # ----- construcción de la interfaz -----

    def _build_ui(self):
        self.status = tk.StringVar(value="Listo")
        status_bar = ttk.Frame(self, style="Status.TFrame")
        status_bar.pack(side="bottom", fill="x")
        ttk.Separator(status_bar, orient="horizontal").pack(fill="x")
        ttk.Label(status_bar, textvariable=self.status, anchor="w",
                  style="Status.TLabel").pack(fill="x")

        top = ttk.Frame(self, padding=(14, 12, 14, 6))
        top.pack(side="top", fill="x")
        ttk.Label(top, text="Configuración:").pack(side="left")
        self.cfg_combo = ttk.Combobox(top, textvariable=self.config_var, state="readonly", width=18)
        self.cfg_combo.pack(side="left", padx=(8, 10))
        self.cfg_combo.bind("<<ComboboxSelected>>", lambda _e: self.refresh_snapshots())
        ttk.Button(top, text="Refrescar", command=self.refresh_snapshots).pack(side="left")
        ttk.Button(top, text="Ajustes…", command=self.open_settings).pack(
            side="left", padx=(8, 0))
        self.subvol_label = ttk.Label(top, text="")
        self.subvol_label.pack(side="left", padx=14)
        self.schedule_label = ttk.Label(top, text="", foreground="#4b5563")
        self.schedule_label.pack(side="right")
        self.distro_notice = None
        if self.is_opensuse:
            self.distro_notice = ttk.Label(
                self,
                text=(
                    "openSUSE incluye su propia integración de snapshots de Snapper "
                    "en GRUB («Bootable snapshots»). Snapper Manager puede abrirse "
                    "aquí; para ese flujo nativo no hace falta grub-btrfs."
                ),
                style="OpenSUSE.TLabel",
                wraplength=980,
                justify="left",
            )
            self.distro_notice.pack(side="top", fill="x", padx=14, pady=(0, 6))

        bottom = ttk.Frame(self, padding=(14, 8, 14, 10))
        bottom.pack(side="bottom", fill="x")
        for text, cmd in (
            ("Crear snapshot", self.create_snapshot),
            ("Ver cambios", self.show_changes),
            ("Eliminar", self.delete_snapshot),
            ("Restaurar", self.rollback_snapshot),
            ("Regenerar GRUB", self.regenerate_grub),
        ):
            ttk.Button(bottom, text=text, command=cmd).pack(side="left", padx=4)

        body = ttk.Frame(self, padding=(14, 0))
        body.pack(side="top", fill="both", expand=True)
        cols = ("num", "type", "date", "user", "cleanup", "desc")
        self.tree = ttk.Treeview(body, columns=cols, show="headings", selectmode="browse")
        headings = {
            "num": ("Nº", 60, "center"),
            "type": ("Tipo", 80, "w"),
            "date": ("Fecha", 180, "w"),
            "user": ("Usuario", 90, "w"),
            "cleanup": ("Limpieza", 110, "w"),
            "desc": ("Descripción", 400, "w"),
        }
        for col, (text, width, anchor) in headings.items():
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor=anchor, stretch=(col == "desc"))
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.tag_configure("current", foreground="#9ca3af")
        self.tree.tag_configure("odd", background="#f7f9fb")
        self.tree.bind("<Double-1>", lambda _e: self.show_changes())

    # ----- utilidades de la interfaz -----

    def run_bg(self, message, func, on_done, on_error=None):
        """Ejecuta func en un hilo para no bloquear la ventana; on_done(resultado) al terminar."""
        self.status.set(message)
        self.configure(cursor="watch")
        results = queue.Queue()

        def worker():
            try:
                results.put((True, func()))
            except Exception as exc:  # noqa: BLE001 - se muestra al usuario
                results.put((False, exc))

        threading.Thread(target=worker, daemon=True).start()

        def poll():
            try:
                ok, value = results.get_nowait()
            except queue.Empty:
                self.after(100, poll)
                return
            self.configure(cursor="")
            if ok:
                on_done(value)
            else:
                self.status.set("Error")
                messagebox.showerror(APP_NAME, str(value), parent=self)
                if on_error is not None:
                    on_error(value)

        poll()

    def selected(self):
        """Devuelve el snapshot seleccionado o None."""
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo(APP_NAME, "Selecciona un snapshot en la lista.", parent=self)
            return None
        number = int(sel[0])
        return next((s for s in self.snapshots if s["number"] == number), None)

    def _after_change(self, message):
        """Tras crear o eliminar: refresca la lista y actualiza GRUB si es posible."""
        if grub_btrfs_installed() and grub_mkconfig_command() is not None:
            self.regenerate_grub(
                then=lambda _r: self.refresh_snapshots(note=f"{message} · GRUB actualizado"),
                on_error=lambda _e: self.refresh_snapshots(
                    note=f"{message} · GRUB no actualizado"
                ),
            )
        else:
            self.refresh_snapshots(note=message)

    # ----- carga de datos -----

    def refresh_configs(self):
        def done(configs):
            self._configs = dict(configs)
            names = [name for name, _ in configs]
            self.cfg_combo["values"] = names
            if names:
                if self.config_var.get() not in names:
                    self.config_var.set(names[0])
                self.refresh_snapshots()
            else:
                self.status.set("No hay configuraciones de Snapper. "
                                "Crea una con: sudo snapper -c root create-config /")

        self.run_bg("Leyendo configuraciones de Snapper…", snap_configs, done)

    def refresh_snapshots(self, note=""):
        cfg = self.config_var.get()
        if not cfg:
            return

        def work():
            return snap_list(cfg), timeline_timer_state()

        def done(result):
            snaps, timer = result
            self.snapshots = snaps
            for iid in self.tree.get_children():
                self.tree.delete(iid)
            for i, s in enumerate(reversed(snaps)):  # los más recientes arriba
                if s["number"] == 0:
                    tags = ("current",)
                elif i % 2:
                    tags = ("odd",)
                else:
                    tags = ()
                self.tree.insert(
                    "", "end", iid=str(s["number"]),
                    values=(s["number"], s["type"], s["date"], s["user"],
                            s["cleanup"], s["description"]),
                    tags=tags,
                )
            self.subvol_label.configure(text=f"Subvolumen: {self._configs.get(cfg, '?')}")
            self._update_schedule(timer)
            suffix = f" · {note}" if note else ""
            self.status.set(f"{len(snaps)} entradas en la configuración '{cfg}'{suffix}")

        self.run_bg(f"Leyendo snapshots de '{cfg}'…", work, done)

    def _update_schedule(self, timer):
        """Muestra en la cabecera cuándo se hará la próxima copia automática."""
        if not timer.get("available"):
            self.schedule_label.configure(text="Copias automáticas: sin datos")
            return
        if not timer.get("active"):
            self.schedule_label.configure(text="Copias automáticas: timer inactivo")
            return
        text = f"Copias: {frequency_label(timer.get('calendar', ''))}"
        next_run = short_next_run(timer.get("next", ""))
        if next_run:
            text += f" · próxima {next_run}"
        self.schedule_label.configure(text=text)

    def open_settings(self):
        """Lee la configuración y el temporizador, y abre el diálogo de ajustes."""
        cfg = self.config_var.get()
        if not cfg:
            return
        self.run_bg(
            f"Leyendo configuración de '{cfg}'…",
            lambda: (snap_get_config(cfg), timeline_timer_state()),
            lambda result: SettingsDialog(self, cfg, result[0], result[1]),
        )

    def apply_settings(self, config, changes, calendar, summary):
        """Guarda los cambios con una sola autenticación y refresca la vista."""
        def done(_result):
            self.refresh_snapshots(note=summary)

        self.run_bg("Guardando configuración de Snapper…",
                    lambda: apply_snapper_settings(config, changes, calendar),
                    done)

    # ----- acciones -----

    def create_snapshot(self):
        """Pide el nombre y después crea el snapshot (e inicializa Snapper si hace falta)."""
        cfg = self.config_var.get()
        if not cfg:
            if not messagebox.askyesno(
                APP_NAME,
                "No hay ninguna configuración de Snapper.\n\n"
                "¿Deseas crear la configuración inicial 'root' para '/' "
                "(requiere permisos de administrador) y crear el primer snapshot?",
                parent=self,
            ):
                return
        default_name = "Manual " + datetime.now().strftime("%Y-%m-%d %H:%M")
        desc = simpledialog.askstring(APP_NAME, "Nombre identificativo del snapshot:",
                                      initialvalue=default_name, parent=self)
        if desc is None:
            self.status.set("Creación de snapshot cancelada")
            return
        desc = desc.strip() or default_name
        if not cfg:
            def on_init_done(_r):
                self.refresh_configs()
                self._after_change(f"Configuración 'root' creada y snapshot creado: {desc}")

            self.run_bg("Creando configuración inicial 'root' y snapshot…",
                        lambda: snap_init_and_create(desc),
                        on_init_done)
            return
        self.run_bg("Creando snapshot…",
                    lambda: snap_create(cfg, desc),
                    lambda _r: self._after_change(f"Snapshot creado en '{cfg}': {desc}"))

    def show_changes(self):
        s = self.selected()
        if not s:
            return
        if s["number"] == 0:
            messagebox.showinfo(APP_NAME, "Selecciona un snapshot anterior al sistema actual.",
                                parent=self)
            return
        cfg, number = self.config_var.get(), s["number"]

        def done(text):
            win = tk.Toplevel(self)
            win.title(f"Cambios desde el snapshot #{number} hasta el sistema actual")
            win.geometry("820x520")
            txt = tk.Text(win, wrap="none", font=("monospace", 10))
            ys = ttk.Scrollbar(win, orient="vertical", command=txt.yview)
            xs = ttk.Scrollbar(win, orient="horizontal", command=txt.xview)
            txt.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
            xs.pack(side="bottom", fill="x")
            ys.pack(side="right", fill="y")
            txt.pack(side="left", fill="both", expand=True)
            txt.insert("1.0", text.strip() or "No hay diferencias.")
            txt.configure(state="disabled")
            self.status.set(f"Cambios del snapshot #{number} cargados")

        self.run_bg(f"Calculando cambios del snapshot #{number}…",
                    lambda: snap_status(cfg, number), done)

    def delete_snapshot(self):
        s = self.selected()
        if not s:
            return
        if s["number"] == 0:
            messagebox.showwarning(APP_NAME, "No se puede eliminar el sistema actual (0).",
                                   parent=self)
            return
        cfg, number = self.config_var.get(), s["number"]
        if not messagebox.askyesno(
                APP_NAME,
                f"¿Eliminar el snapshot #{number}?\n\n{s['description']}\n\n"
                "Esta acción no se puede deshacer.",
                parent=self, icon="warning"):
            return
        self.run_bg(f"Eliminando snapshot #{number}…",
                    lambda: snap_delete(cfg, number),
                    lambda _r: self._after_change(f"Snapshot #{number} eliminado"))

    def rollback_snapshot(self):
        s = self.selected()
        if not s:
            return
        if s["number"] == 0:
            messagebox.showwarning(APP_NAME, "El sistema actual no se puede restaurar.",
                                   parent=self)
            return
        cfg, number = self.config_var.get(), s["number"]
        if not messagebox.askyesno(
                APP_NAME,
                f"¿Restaurar la configuración '{cfg}' al snapshot #{number}?\n\n"
                "Snapper creará un nuevo snapshot y cambiará el subvolumen por defecto. "
                "Los cambios posteriores al snapshot dejarán de estar activos tras reiniciar.\n\n"
                "Guarda tu trabajo antes de continuar.",
                parent=self, icon="warning"):
            return

        def done(_r):
            self.status.set(f"Rollback al snapshot #{number} completado")
            messagebox.showinfo(APP_NAME,
                                "Rollback completado. Reinicia el equipo para usar el "
                                "sistema restaurado.", parent=self)
            self.refresh_snapshots()

        self.run_bg(f"Restaurando snapshot #{number}…",
                    lambda: snap_rollback(cfg, number), done)

    def regenerate_grub(self, then=None, on_error=None):
        def done(_r):
            self.status.set("GRUB actualizado correctamente")
            if then:
                then()

        self.run_bg("Actualizando GRUB…", regenerate_grub_config, done, on_error=on_error)


class SettingsDialog(tk.Toplevel if tk is not None else object):
    """Diálogo para revisar y ajustar la configuración de Snapper."""

    LIMIT_FIELDS = (
        ("TIMELINE_LIMIT_HOURLY", "Por hora"),
        ("TIMELINE_LIMIT_DAILY", "Diarias"),
        ("TIMELINE_LIMIT_WEEKLY", "Semanales"),
        ("TIMELINE_LIMIT_MONTHLY", "Mensuales"),
        ("TIMELINE_LIMIT_YEARLY", "Anuales"),
    )

    def __init__(self, app, config, values, timer):
        super().__init__(app)
        self.app = app
        self.config_name = config
        self.values = values
        self.timer = timer

        self.title(f"Configuración de Snapper — {config}")
        self.resizable(False, False)
        self.transient(app)

        self.timeline_create = tk.BooleanVar(value=self._is_yes("TIMELINE_CREATE"))
        self.timeline_cleanup = tk.BooleanVar(value=self._is_yes("TIMELINE_CLEANUP"))
        self.number_cleanup = tk.BooleanVar(value=self._is_yes("NUMBER_CLEANUP"))
        self.limit_vars = {
            key: tk.StringVar(value=values.get(key, "0"))
            for key, _label in self.LIMIT_FIELDS
        }
        self.number_limit = tk.StringVar(value=values.get("NUMBER_LIMIT", "0"))
        self.number_limit_important = tk.StringVar(
            value=values.get("NUMBER_LIMIT_IMPORTANT", "0"))

        self._build()
        self.update_idletasks()
        self._center()
        self.grab_set()
        self.bind("<Escape>", lambda _event: self.destroy())
        self.focus_set()

    def _is_yes(self, key):
        return self.values.get(key, "").strip().lower() in ("yes", "true", "1", "on")

    # ----- construcción -----

    def _build(self):
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)

        schedule = ttk.LabelFrame(outer, text="Programación de las copias automáticas",
                                  padding=10)
        schedule.pack(fill="x")
        schedule.columnconfigure(1, weight=1)

        ttk.Label(schedule, text="Frecuencia:").grid(row=0, column=0, sticky="w")
        self._freq_map = {label: calendar for label, calendar in FREQUENCY_CHOICES}
        current_calendar = self.timer.get("calendar", "")
        current_choice = _CALENDAR_TO_CHOICE.get(current_calendar)
        current_label = _CHOICE_LABELS.get(current_choice)
        self._custom_label = None
        if current_label is None:
            if current_calendar:
                self._custom_label = f"Personalizada ({current_calendar})"
            else:
                self._custom_label = "Sin temporizador detectado"
            self._freq_map[self._custom_label] = None
            current_label = self._custom_label
        self.frequency = tk.StringVar(value=current_label)
        ttk.Combobox(schedule, textvariable=self.frequency,
                     values=list(self._freq_map), state="readonly",
                     width=32).grid(row=0, column=1, sticky="ew", padx=(10, 0))

        ttk.Label(schedule, text=self._timer_status_text(), foreground="#4b5563",
                  wraplength=500, justify="left").grid(
                      row=1, column=0, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Label(schedule,
                  text="El temporizador de systemd decide cada cuánto se crea la copia. "
                       "Los límites de retención solo deciden cuántas se conservan.",
                  foreground="#6b7280", wraplength=500, justify="left").grid(
                      row=2, column=0, columnspan=2, sticky="w", pady=(4, 0))

        options = ttk.LabelFrame(outer, text="Copias automáticas", padding=10)
        options.pack(fill="x", pady=(8, 0))
        ttk.Checkbutton(options, text="Crear copias automáticas (timeline)",
                        variable=self.timeline_create).pack(anchor="w")
        ttk.Checkbutton(options, text="Limpiar copias antiguas de la línea de tiempo",
                        variable=self.timeline_cleanup).pack(anchor="w", pady=(4, 0))
        ttk.Checkbutton(options, text="Aplicar límites a las copias numeradas",
                        variable=self.number_cleanup).pack(anchor="w", pady=(4, 0))

        retention = ttk.LabelFrame(outer, text="Retención de copias automáticas",
                                   padding=10)
        retention.pack(fill="x", pady=(8, 0))
        for index, (key, label) in enumerate(self.LIMIT_FIELDS):
            row, column = divmod(index, 2)
            ttk.Label(retention, text=label + ":").grid(
                row=row, column=column * 2, sticky="w", pady=2)
            ttk.Spinbox(retention, from_=0, to=9999, width=6,
                        textvariable=self.limit_vars[key]).grid(
                            row=row, column=column * 2 + 1, sticky="w",
                            padx=(8, 28), pady=2)
        ttk.Label(retention, text="0 significa no conservar copias de ese periodo.",
                  foreground="#6b7280").grid(
                      row=3, column=0, columnspan=4, sticky="w", pady=(6, 0))

        numbered = ttk.LabelFrame(outer, text="Copias numeradas (manuales y pre/post)",
                                  padding=10)
        numbered.pack(fill="x", pady=(8, 0))
        ttk.Label(numbered, text="Límite total:").grid(row=0, column=0, sticky="w", pady=2)
        ttk.Spinbox(numbered, from_=0, to=9999, width=6,
                    textvariable=self.number_limit).grid(
                        row=0, column=1, sticky="w", padx=(8, 28), pady=2)
        ttk.Label(numbered, text="Límite de importantes:").grid(
            row=0, column=2, sticky="w", pady=2)
        ttk.Spinbox(numbered, from_=0, to=9999, width=6,
                    textvariable=self.number_limit_important).grid(
                        row=0, column=3, sticky="w", padx=(8, 0), pady=2)
        ttk.Label(numbered, text="0 significa no conservar copias numeradas.",
                  foreground="#6b7280").grid(
                      row=1, column=0, columnspan=4, sticky="w", pady=(6, 0))

        buttons = ttk.Frame(outer)
        buttons.pack(fill="x", pady=(10, 0))
        ttk.Button(buttons, text="Guardar cambios", command=self._save).pack(side="right")
        ttk.Button(buttons, text="Cancelar", command=self.destroy).pack(
            side="right", padx=(0, 8))

    def _timer_status_text(self):
        if not self.timer.get("available"):
            return "No se pudo leer snapper-timeline.timer en este sistema."
        parts = ["timer activo" if self.timer.get("active") else "timer inactivo",
                 "habilitado al arrancar" if self.timer.get("enabled")
                 else "no habilitado al arrancar"]
        text = "Estado: " + ", ".join(parts)
        next_run = short_next_run(self.timer.get("next", ""))
        if next_run:
            text += f" · próxima copia: {next_run}"
        return text

    def _center(self):
        width, height = self.winfo_reqwidth(), self.winfo_reqheight()
        parent = self.app
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - width) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - height) // 2)
        x = max(20, min(x, self.winfo_screenwidth() - width - 20))
        y = max(20, min(y, self.winfo_screenheight() - height - 20))
        self.geometry(f"+{x}+{y}")

    # ----- guardado -----

    @staticmethod
    def _parse_limit(value, label):
        text = str(value).strip() or "0"
        match = re.fullmatch(r"(\d+)(?:-(\d+))?", text)
        if not match:
            raise ValueError(
                f"El valor de «{label}» debe ser un número entero o un rango "
                "(por ejemplo, 10-20).")
        numbers = [int(part) for part in match.groups() if part is not None]
        if any(number > 9999 for number in numbers):
            raise ValueError(
                f"El valor de «{label}» es demasiado grande (máximo 9999).")
        if len(numbers) == 2 and numbers[0] > numbers[1]:
            raise ValueError(
                f"El rango de «{label}» debe ir de menor a mayor.")
        return text if len(numbers) == 2 else str(numbers[0])

    def _read_limits(self):
        limits = {key: self._parse_limit(self.limit_vars[key].get(), label)
                  for key, label in self.LIMIT_FIELDS}
        limits["NUMBER_LIMIT"] = self._parse_limit(self.number_limit.get(), "límite total")
        limits["NUMBER_LIMIT_IMPORTANT"] = self._parse_limit(
            self.number_limit_important.get(), "límite de importantes")
        return limits

    def _save(self):
        try:
            limits = self._read_limits()
        except ValueError as exc:
            messagebox.showerror(APP_NAME, str(exc), parent=self)
            return

        changes = {}
        for key, value in (
            ("TIMELINE_CREATE", "yes" if self.timeline_create.get() else "no"),
            ("TIMELINE_CLEANUP", "yes" if self.timeline_cleanup.get() else "no"),
            ("NUMBER_CLEANUP", "yes" if self.number_cleanup.get() else "no"),
        ):
            if self.values.get(key, "").strip().lower() != value:
                changes[key] = value
        for key, value in limits.items():
            if self.values.get(key, "").strip() != value:
                changes[key] = value

        calendar = self._freq_map.get(self.frequency.get())
        timer_changed = False
        if calendar is not None:
            current = _canonical_calendar(self.timer.get("calendar", ""))
            timer_changed = _canonical_calendar(calendar) != current

        if not changes and not timer_changed:
            messagebox.showinfo(APP_NAME, "No hay cambios que guardar.", parent=self)
            return

        parts = []
        if changes:
            parts.append(f"{len(changes)} ajuste(s) de Snapper")
        if timer_changed:
            parts.append(f"frecuencia: {frequency_label(calendar)}")
        summary = "Configuración guardada (" + ", ".join(parts) + ")"

        # Se cierra el diálogo antes de lanzar pkexec: así la ventana de
        # autenticación no convive con diálogos Tk modales.
        self.grab_release()
        self.destroy()
        self.app.apply_settings(self.config_name, changes,
                                calendar if timer_changed else None, summary)


# ---------------------------------------------------------------------------
# Punto de entrada
# ---------------------------------------------------------------------------

LOG_FILE = os.path.join(os.path.expanduser("~"), ".cache", "snapper-manager.log")


def log(message):
    """Anota un mensaje en el registro (útil cuando la app se lanza sin terminal)."""
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(message + "\n")
    except OSError:
        pass


def show_fatal(message):
    """Muestra un error en una ventana aunque no haya terminal (doble clic desde el gestor de ficheros)."""
    log("ERROR: " + message)
    print(message, file=sys.stderr)
    if tk is not None:
        try:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror(APP_NAME, message, parent=root)
            root.destroy()
            return
        except tk.TclError:
            pass
    for dialog in (["zenity", "--error", "--title", APP_NAME, "--text", message],
                   ["kdialog", "--error", message]):
        if have(dialog[0]):
            subprocess.run(dialog, check=False)
            return


def main():
    family = distro_family()
    if tk is None:
        show_fatal("Falta tkinter. Instálalo con: "
                   + TK_HINTS.get(family, "el paquete tkinter de tu distribución"))
        return 1
    if not have("snapper"):
        show_fatal("No se encontró 'snapper'. Instálalo con: "
                   + SNAPPER_HINTS.get(family, "el gestor de paquetes de tu distribución"))
        return 1
    try:
        app = SnapperManagerApp()
    except tk.TclError as exc:
        show_fatal(f"No se pudo abrir la interfaz gráfica (¿hay pantalla?): {exc}")
        return 1
    log("Inicio correcto de la aplicación")
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
