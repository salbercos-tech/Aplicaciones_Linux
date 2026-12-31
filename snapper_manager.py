#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
snapper_manager.py - Gestor gráfico de snapshots de Snapper con integración en GRUB (grub-btrfs).

Fichero único portable: solo necesita la biblioteca estándar de Python 3 y
tkinter. La ventana de preparación inicial (solo si faltan herramientas) usa
PySide6 o PyQt6, igual que timeshift_manager.py. El icono de la aplicación va
incrustado en el propio archivo, así que no hace falta ningún recurso externo.
Compatible con Debian/Ubuntu y derivados, Fedora/RHEL y derivados, Arch y
derivados, y openSUSE.

Al arrancar comprueba si Snapper está instalado y configurado y si Grub-Btrfs
está listo. Si falta algo abre una ventana de preparación (parecida a la de
Timeshift Manager) que instala Snapper, crea su configuración, instala
Grub-Btrfs si hace falta y actualiza GRUB; al terminar abre automáticamente
la ventana principal. Si ya está todo listo, va directo a la ventana principal.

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
  - PySide6 o PyQt6 solo para la ventana de preparación inicial
  - grub-btrfs (opcional; sin él, la regeneración de GRUB sigue funcionando)

Uso:
  python3 snapper_manager.py
  python3 snapper_manager.py --setup   # fuerza la ventana de preparación
  python3 snapper_manager.py --dark    # fuerza el tema oscuro (--light: tema claro)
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
import traceback
import unicodedata
from datetime import datetime

try:
    import tkinter as tk
    from tkinter import ttk, messagebox, simpledialog
    from tkinter import font as tkfont
except ImportError:  # tkinter no instalado
    tk = None

# Qt solo se usa en la ventana de preparación inicial (igual que en
# timeshift_manager.py). Si no está disponible, la app principal sigue
# funcionando con tkinter cuando Snapper ya está instalado.
try:
    from PySide6 import QtCore, QtGui, QtWidgets
    QT_BINDING = "PySide6"
except Exception:
    try:
        from PyQt6 import QtCore, QtGui, QtWidgets
        QT_BINDING = "PyQt6"
    except Exception:
        QtCore = QtGui = QtWidgets = None
        QT_BINDING = None

if QtCore is not None:
    QtSignal = getattr(QtCore, "Signal", None) or getattr(QtCore, "pyqtSignal")
    QtSlot = getattr(QtCore, "Slot", None) or getattr(QtCore, "pyqtSlot")
else:
    QtSignal = QtSlot = None

SCRIPT_PATH = os.path.abspath(__file__)
APP_NAME = "Snapper Manager"
DEFAULT_DESCRIPTION = "Snapshot manual"
FONT_CANDIDATES = ("Inter", "Cantarell", "Noto Sans", "DejaVu Sans",
                   "Liberation Sans", "Ubuntu", "Roboto", "Open Sans")
GRUB_CFG_CANDIDATES = ("/boot/grub/grub.cfg", "/boot/grub2/grub.cfg")
SBIN_DIRS = ("/usr/local/sbin", "/usr/sbin", "/sbin")

SNAPPER_CONFIG_DIR = "/etc/snapper/configs"
GRUB_BTRFS_REPO = "https://github.com/Antynea/grub-btrfs"
GRUB_BTRFS_SETUP = "/usr/bin/grub-btrfs-setup"
GRUB_BTRFSD_DROPIN_DIR = "/etc/systemd/system/grub-btrfsd.service.d"
GRUB_BTRFS_REPO_DIR = os.path.join(
    os.path.expanduser("~"), ".local", "share", "snapper-manager", "grub-btrfs")
SUSE_NATIVE_GRUB_SCRIPT = "/etc/grub.d/80_suse_btrfs_snapshot"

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
    white = "#fff7ed"
    for y1, y2, color in (
        (0, 14, "#2b3f5c"),
        (14, 28, "#1f2d43"),
        (28, 44, "#172234"),
        (44, 64, "#0e1525"),
    ):
        image.put(color, to=(0, y1, 64, y2))
    image.put("#0f766e", to=(19, 12, 45, 27))
    image.put("#22d3ee", to=(15, 17, 49, 33))
    image.put("#fb923c", to=(11, 22, 53, 55))
    image.put("#ea580c", to=(11, 49, 53, 55))
    # Flecha circular de restaurar (aproximación con bloques)
    for x1, y1, x2, y2 in (
        (32, 31, 36, 35),
        (28, 35, 38, 39),
        (26, 39, 40, 47),
        (32, 47, 36, 51),
        (25, 38, 29, 42),
        (37, 36, 41, 40),
        (30, 41, 35, 46),
    ):
        image.put(white, to=(x1, y1, x2, y2))
    image.put("#fb923c", to=(31, 43, 34, 46))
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
    """True si grub-btrfs está instalado (script en /etc/grub.d o demonio)."""
    return (
        os.path.exists("/etc/grub.d/41_snapshots-btrfs")
        or bool(glob.glob("/etc/grub.d/*snapshots-btrfs*"))
        or os.path.exists(GRUB_BTRFS_SETUP)
        or have("grub-btrfsd")
    )


def suse_native_snapshots():
    """openSUSE trae su propia integración de snapshots en GRUB."""
    return is_opensuse() and os.path.exists(SUSE_NATIVE_GRUB_SCRIPT)


def grub_integration_ready():
    """Hay integración de snapshots en GRUB (grub-btrfs o la nativa de openSUSE)."""
    return grub_btrfs_installed() or suse_native_snapshots()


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


def snap_create(config, description, regenerate_grub=False):
    """Crea un snapshot manual (tipo single) con la descripción indicada.

    Si regenerate_grub es True, regenera GRUB en la misma elevación para que
    la contraseña de administrador se pida una sola vez.
    """
    desc = description.replace("\n", " ").strip() or DEFAULT_DESCRIPTION
    commands = [["snapper", "-c", config, "create", "-t", "single", "-d", desc]]
    if regenerate_grub:
        grub_cmd = grub_mkconfig_command()
        if grub_cmd is not None:
            commands.append(grub_cmd)
    if len(commands) == 1:
        run_cmd(commands[0], privileged=True)
    else:
        run_privileged_commands(commands)


def snap_init_and_create(description, config="root", subvolume="/",
                         regenerate_grub=False):
    """Crea la configuración inicial de Snapper, el primer snapshot y GRUB en una elevación."""
    desc = description.replace("\n", " ").strip() or DEFAULT_DESCRIPTION
    commands = [
        ["snapper", "-c", config, "create-config", subvolume],
        ["snapper", "-c", config, "create", "-t", "single", "-d", desc],
    ]
    if regenerate_grub:
        grub_cmd = grub_mkconfig_command()
        if grub_cmd is not None:
            commands.append(grub_cmd)
    return run_privileged_commands(commands)


def snap_delete(config, number, regenerate_grub=False):
    """Elimina un snapshot y, si se indica, regenera GRUB en la misma elevación."""
    commands = [["snapper", "-c", config, "delete", str(number)]]
    if regenerate_grub:
        grub_cmd = grub_mkconfig_command()
        if grub_cmd is not None:
            commands.append(grub_cmd)
    if len(commands) == 1:
        run_cmd(commands[0], privileged=True)
    else:
        run_privileged_commands(commands)


def snap_modify_description(config, number, description):
    """Cambia la etiqueta/descripción de un snapshot existente."""
    desc = description.replace("\n", " ").strip()
    run_cmd(
        ["snapper", "-c", config, "modify", "-d", desc, str(number)],
        privileged=True,
    )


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
# Preparación inicial: detección, instalación y configuración
# (mismo esquema que timeshift_manager.py)
# ---------------------------------------------------------------------------

def snapper_configured():
    """True si existe al menos una configuración de Snapper (p. ej. 'root')."""
    try:
        return any(
            not name.startswith(".") for name in os.listdir(SNAPPER_CONFIG_DIR)
        )
    except OSError:
        return False


def setup_needed():
    """True si falta Snapper, su configuración, tkinter o la integración con GRUB."""
    return (
        not have("snapper")
        or not snapper_configured()
        or not grub_integration_ready()
        or tk is None
    )


def _shell_command(args):
    """Convierte una lista de argumentos en una orden de shell segura."""
    exe = find_cmd(args[0]) or args[0]
    return " ".join(shlex.quote(str(part)) for part in [exe, *args[1:]])


def run_privileged_commands(commands, timeout=900):
    """Ejecuta varias órdenes como root con una sola autenticación."""
    if not commands:
        return ""
    lines = ["#!/usr/bin/env bash", "set -euo pipefail"]
    lines.extend(_shell_command(args) for args in commands)
    return run_privileged_script("\n".join(lines) + "\n", timeout=timeout)


def run_privileged_script(script_text, timeout=900):
    """Ejecuta un script bash con pkexec/sudo (o directamente si ya somos root)."""
    tmp = tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False, encoding="utf-8")
    script_path = tmp.name
    try:
        tmp.write(script_text)
        tmp.close()
        os.chmod(script_path, 0o755)
        if os.geteuid() == 0:
            cmd = ["bash", script_path]
        else:
            cmd = privilege_prefix() + ["bash", script_path]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  check=False, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise SnapperError("Tiempo de espera agotado ejecutando tarea de administrador.")
        except OSError as exc:
            raise SnapperError(f"No se pudo ejecutar la tarea con privilegios: {exc}") from exc
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout
                      or f"código de salida {proc.returncode}").strip()
            raise SnapperError(detail)
        return proc.stdout
    finally:
        try:
            os.unlink(script_path)
        except OSError:
            pass


def is_btrfs_root():
    """True si la raíz (/) está montada en Btrfs."""
    try:
        out = run_cmd(["findmnt", "-n", "-o", "FSTYPE", "/"])
        if "btrfs" in out.lower():
            return True
    except Exception:
        pass
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 3 and parts[1] == "/" and parts[2] == "btrfs":
                    return True
    except OSError:
        pass
    return False


def detect_subvolumes():
    """Detecta los subvolúmenes Btrfs @ y @home leyendo /proc/mounts.

    Devuelve (btrfs_root, has_at, has_athome).
    """
    btrfs_root = False
    has_at = False
    has_athome = False
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 4:
                    continue
                _dev, mountpoint, fstype, options = parts[0], parts[1], parts[2], parts[3]
                if fstype.lower() != "btrfs":
                    continue
                if mountpoint == "/":
                    btrfs_root = True
                subvol = None
                for opt in options.split(","):
                    if opt.startswith("subvol="):
                        subvol = opt.split("=", 1)[1].strip("/")
                        break
                if not subvol:
                    continue
                if subvol == "@" or subvol.startswith("@/"):
                    has_at = True
                if (subvol == "@home" or subvol.startswith("@home/")
                        or subvol == "@/home" or subvol.startswith("@/home/")):
                    has_athome = True
                if mountpoint == "/home" and (subvol == "home" or subvol.startswith("@home")):
                    has_athome = True
    except Exception:
        pass
    return btrfs_root, has_at, has_athome


def packages_to_install():
    """Paquetes necesarios para Snapper + Grub-Btrfs según la distribución."""
    family = distro_family()
    if family == "debian":
        pkgs = ["snapper", "btrfs-progs", "grub-common", "make", "git", "inotify-tools"]
        tk_pkg = "python3-tk"
    elif family == "fedora":
        pkgs = ["snapper", "btrfs-progs", "grub2-tools", "make", "git", "inotify-tools"]
        tk_pkg = "python3-tkinter"
    elif family == "arch":
        pkgs = ["snapper", "btrfs-progs", "grub", "make", "git", "inotify-tools"]
        tk_pkg = "tk"
    elif family == "opensuse":
        pkgs = ["snapper", "btrfsprogs", "grub2", "make", "git", "inotify-tools"]
        tk_pkg = "python3-tk"
    else:
        raise SnapperError("Distribución no soportada para la instalación automática.")
    if tk is None:
        pkgs.append(tk_pkg)
    return pkgs


def install_packages(privileged=True):
    """Instala los paquetes de Snapper y dependencias con el gestor de la distro."""
    family = distro_family()
    pkgs = packages_to_install()
    pkg_str = " ".join(shlex.quote(p) for p in pkgs)
    lines = ["#!/usr/bin/env bash", "set -euo pipefail"]
    if family == "debian":
        lines.append("export DEBIAN_FRONTEND=noninteractive")
        lines.append("apt-get update")
        lines.append(f"apt-get install -y {pkg_str}")
    elif family == "fedora":
        lines.append(f"dnf install -y {pkg_str}")
    elif family == "arch":
        lines.append(f"pacman -Sy --needed --noconfirm {pkg_str}")
    elif family == "opensuse":
        lines.append(f"zypper --non-interactive install {pkg_str}")
    else:
        raise SnapperError("Distribución no soportada para la instalación automática.")
    script = "\n".join(lines) + "\n"
    if privileged:
        run_privileged_script(script, timeout=900)
    else:
        subprocess.run(["bash", "-c", "\n".join(lines[2:])], check=True)
    return pkgs


def install_grub_btrfs_from_github():
    """Clona e instala grub-btrfs desde GitHub (make install + GRUB + servicio)."""
    repo_dir = GRUB_BTRFS_REPO_DIR
    repo_q = shlex.quote(repo_dir)
    url_q = shlex.quote(GRUB_BTRFS_REPO)
    script = f"""#!/usr/bin/env bash
set -euo pipefail
REPO_DIR={repo_q}
REPO_URL={url_q}
mkdir -p "$(dirname "$REPO_DIR")"
if [ -d "$REPO_DIR/.git" ]; then
  git -c safe.directory="$REPO_DIR" -C "$REPO_DIR" pull --ff-only
else
  rm -rf "$REPO_DIR"
  git clone --depth 1 "$REPO_URL" "$REPO_DIR"
fi
if [ -n "${{PKEXEC_UID:-}}" ]; then
  chown -R "$PKEXEC_UID:$(id -g "$PKEXEC_UID")" "$REPO_DIR"
fi
cd "$REPO_DIR"
if [ -f "$REPO_DIR/config" ]; then
  if [ -d /boot/grub2 ] || command -v grub2-mkconfig >/dev/null 2>&1; then
    MKCFG_BIN="$(command -v grub2-mkconfig || echo /sbin/grub2-mkconfig)"
    sed -i "/^GRUB_BTRFS_GRUB_DIRNAME=/d;/^GRUB_BTRFS_MKCONFIG=/d;/^GRUB_BTRFS_SCRIPT_CHECK=/d" "$REPO_DIR/config"
    printf '\\nGRUB_BTRFS_GRUB_DIRNAME="/boot/grub2"\\nGRUB_BTRFS_MKCONFIG="%s"\\nGRUB_BTRFS_SCRIPT_CHECK="grub2-script-check"\\n' "$MKCFG_BIN" >> "$REPO_DIR/config"
  fi
fi
make install
if command -v update-grub >/dev/null 2>&1; then
  update-grub
elif command -v grub2-mkconfig >/dev/null 2>&1; then
  grub2-mkconfig -o /boot/grub2/grub.cfg
elif command -v grub-mkconfig >/dev/null 2>&1; then
  grub-mkconfig -o /boot/grub/grub.cfg
fi
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  systemctl daemon-reload || true
  systemctl enable --now grub-btrfsd.service || true
fi
"""
    run_privileged_script(script, timeout=600)


def setup_snapper_config():
    """Crea la configuración 'root' si falta y activa los temporizadores de Snapper."""
    snapper = find_cmd("snapper") or "snapper"
    root_config = os.path.join(SNAPPER_CONFIG_DIR, "root")
    script = f"""#!/usr/bin/env bash
set -euo pipefail
if [ ! -f {shlex.quote(root_config)} ]; then
  {shlex.quote(snapper)} -c root create-config /
fi
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  systemctl enable --now snapper-timeline.timer || true
  systemctl enable --now snapper-cleanup.timer || true
fi
"""
    run_privileged_script(script, timeout=300)


def configure_grub_btrfsd_for_snapper():
    """Ajusta grub-btrfsd para vigilar los snapshots de Snapper (/.snapshots)."""
    script = r"""#!/usr/bin/env bash
set -euo pipefail
if ! command -v systemctl >/dev/null 2>&1 || [ ! -d /run/systemd/system ]; then
  exit 0
fi
GRUBD="$(command -v grub-btrfsd || true)"
if [ -z "$GRUBD" ]; then
  exit 0
fi
install -d -m 755 /etc/systemd/system/grub-btrfsd.service.d
# zz- para que prevalezca sobre el drop-in --timeshift-auto si existiera.
cat > /etc/systemd/system/grub-btrfsd.service.d/zz-snapper.conf <<EOF
[Service]
ExecStart=
ExecStart=$GRUBD --syslog /.snapshots
EOF
systemctl daemon-reload || true
systemctl enable --now grub-btrfsd.service || true
systemctl restart grub-btrfsd.service || true
"""
    run_privileged_script(script, timeout=120)


# ---------------------------------------------------------------------------
# Ventana de preparación inicial en Qt (estilo timeshift_manager.py)
# ---------------------------------------------------------------------------

if QtCore is not None:

    def _qt_is_dark(widget):
        """True si el tema activo tiene un fondo oscuro."""
        palette = widget.palette()
        return palette.color(QtGui.QPalette.ColorRole.Window).lightness() < 128

    def _qt_secondary_text(widget):
        """Color de texto secundario legible sobre el fondo actual (claro u oscuro)."""
        palette = widget.palette()
        text = palette.color(QtGui.QPalette.ColorRole.WindowText)
        window = palette.color(QtGui.QPalette.ColorRole.Window)
        r = round(text.red() * 0.72 + window.red() * 0.28)
        g = round(text.green() * 0.72 + window.green() * 0.28)
        b = round(text.blue() * 0.72 + window.blue() * 0.28)
        return QtGui.QColor(r, g, b).name()

    class SetupStepWidget(QtWidgets.QFrame):
        """Fila de un paso: punto circular + título/nota + estado."""

        def __init__(self, label, note):
            super().__init__()
            self.setObjectName("setupStepRow")
            self.ui_state = "pending"
            layout = QtWidgets.QHBoxLayout(self)
            layout.setContentsMargins(10, 8, 10, 8)
            layout.setSpacing(12)

            self.dot = QtWidgets.QLabel()
            self.dot.setFixedSize(20, 20)
            self._effect = QtWidgets.QGraphicsDropShadowEffect(self.dot)
            self._effect.setBlurRadius(16)
            self._effect.setOffset(0, 0)
            self.dot.setGraphicsEffect(self._effect)

            text_layout = QtWidgets.QVBoxLayout()
            text_layout.setSpacing(2)
            self.label = QtWidgets.QLabel(f"<b>{label}</b>")
            self.note = QtWidgets.QLabel(note)
            self.note.setStyleSheet(
                f"color: {_qt_secondary_text(self)}; font-size: 11px;")
            self.note.setWordWrap(True)
            self.status = QtWidgets.QLabel("Pendiente")
            self.status.setStyleSheet(
                f"color: {_qt_secondary_text(self)}; font-size: 11px;")

            text_layout.addWidget(self.label)
            text_layout.addWidget(self.status)

            layout.addWidget(self.dot)
            layout.addLayout(text_layout, 1)
            self.set_state("pending")

        def set_state(self, state):
            dark = _qt_is_dark(self)
            secondary = _qt_secondary_text(self)
            warning_text = "#ffc857" if dark else "#b8860b"
            success_text = "#34c759" if dark else "#1e8449"
            error_text = "#ff6b6b" if dark else "#c0392b"
            styles = {
                "pending": ("#b8bec6", "#e3e7ec", QtGui.QColor(184, 190, 198, 120),
                            "Pendiente", "palette(mid)", secondary),
                "running": ("#f5c542", "#ffe9a3", QtGui.QColor(245, 197, 66, 200),
                            "En curso…", "#f5c542", warning_text),
                "done": ("#34c759", "#b7f0c8", QtGui.QColor(52, 199, 89, 190),
                         "Completado", "#34c759", success_text),
                "error": ("#e74c3c", "#ffb3aa", QtGui.QColor(231, 76, 60, 190),
                          "Error", "#e74c3c", error_text),
            }
            background, border, glow, text, frame_border, text_color = styles[state]
            self.ui_state = state
            self.dot.setStyleSheet(
                f"background-color: {background}; border: 2px solid {border}; border-radius: 10px;")
            self._effect.setColor(glow)
            self.status.setText(text)
            self.status.setStyleSheet(
                f"color: {text_color}; font-size: 11px; font-weight: 600;")
            self.setStyleSheet(
                f"QFrame#setupStepRow {{ background-color: transparent; "
                f"border: 1px solid {frame_border}; border-radius: 10px; }}")

    class SnapperSetupAssistant(QtWidgets.QDialog):
        """Ventana de comprobación/preparación inicial de Snapper + Grub-Btrfs."""

        _ui_call = QtSignal(object)

        def __init__(self):
            super().__init__()
            self.setWindowTitle("Snapper Manager - Preparación inicial")
            self.resize(720, 580)
            self.setMinimumWidth(620)
            self._ui_call.connect(
                self._run_ui_call, QtCore.Qt.ConnectionType.QueuedConnection)
            self.busy = False
            self.completed = False
            self._warning_message = None
            self.requirements_ok = False

            self.steps = [
                ("requisitos", "Requisitos del sistema",
                 "Detecta distribución, Btrfs, subvolúmenes @ y @home, Snapper y Grub-Btrfs."),
                ("instalacion", "Instalar aplicaciones",
                 "Instala Snapper, dependencias Btrfs, git y make; y Grub-Btrfs si falta."),
                ("config_snapper", "Configurar Snapper",
                 "Crea la configuración 'root' si falta y activa los temporizadores de snapshots."),
                ("config_grub", "Configurar Grub-Btrfs",
                 "Instala Grub-Btrfs desde GitHub si falta, lo conecta con Snapper y actualiza GRUB."),
                ("final", "Finalizado",
                 "Snapper listo. Se abrirá automáticamente la ventana principal de Snapper Manager."),
            ]

            self._build_ui()
            self._detect_and_show()

        def _build_ui(self):
            root = QtWidgets.QVBoxLayout(self)
            root.setContentsMargins(24, 24, 24, 18)
            root.setSpacing(10)

            self.title = QtWidgets.QLabel("Snapper Manager · Preparación inicial")
            title_font = self.title.font()
            title_font.setPointSize(18)
            title_font.setBold(True)
            self.title.setFont(title_font)
            root.addWidget(self.title)

            self.subtitle = QtWidgets.QLabel(
                "Prepara el sistema para crear y restaurar snapshots con Snapper y Grub-Btrfs. "
                "Pulsa «Iniciar» y se pedirá la contraseña de administrador. "
                "Al terminar se abrirá la ventana principal de Snapper Manager.")
            self.subtitle.setWordWrap(True)
            self.subtitle.setStyleSheet(f"color: {_qt_secondary_text(self)};")
            root.addWidget(self.subtitle)

            self.headline = QtWidgets.QLabel("Comprobando el sistema…")
            self.headline.setWordWrap(True)
            self.headline.setStyleSheet(f"color: {_qt_secondary_text(self)};")
            root.addWidget(self.headline)

            self.card = QtWidgets.QFrame()
            self.card.setObjectName("setupCard")
            self.card.setStyleSheet(
                "QFrame#setupCard { border: 1px solid palette(mid); border-radius: 14px; }")
            card_layout = QtWidgets.QVBoxLayout(self.card)
            card_layout.setContentsMargins(14, 14, 14, 14)
            card_layout.setSpacing(6)

            self.rows = {}
            for step_id, label, note in self.steps:
                row = SetupStepWidget(label, note)
                card_layout.addWidget(row)
                self.rows[step_id] = row

            card_layout.addStretch(1)
            root.addWidget(self.card, 1)

            self.progress = QtWidgets.QProgressBar()
            self.progress.setRange(0, max(1, len(self.steps)))
            self.progress.setValue(0)
            self.progress.setTextVisible(False)
            self.progress.setFixedHeight(6)
            self.progress.setStyleSheet(
                "QProgressBar { border: none; background-color: palette(midlight); border-radius: 3px; }"
                "QProgressBar::chunk { background-color: #34c759; border-radius: 3px; }")
            root.addWidget(self.progress)

            self.footer = QtWidgets.QWidget()
            footer_layout = QtWidgets.QHBoxLayout(self.footer)
            footer_layout.setContentsMargins(0, 0, 0, 0)
            self.footer_label = QtWidgets.QLabel("")
            self.footer_label.setWordWrap(True)
            self.footer_label.setStyleSheet("font-size: 14px; font-weight: 600;")
            footer_layout.addWidget(self.footer_label, 1)

            self.btn_start = QtWidgets.QPushButton("Iniciar")
            self.btn_start.setDefault(True)
            self.btn_start.clicked.connect(self.start_assistant)
            self.btn_start.setStyleSheet(
                "QPushButton { border: 2px solid #3498db; border-radius: 8px; "
                "padding: 6px 16px; font-weight: bold; }"
                f"QPushButton:disabled {{ border-color: #95a5a6; "
                f"color: {_qt_secondary_text(self)}; font-weight: normal; }}")
            footer_layout.addWidget(self.btn_start)

            self.btn_details = QtWidgets.QPushButton("Detalles")
            self.btn_details.clicked.connect(self.show_details)
            self.btn_details.hide()
            footer_layout.addWidget(self.btn_details)

            self.btn_close = QtWidgets.QPushButton("Cerrar")
            self.btn_close.clicked.connect(self.reject)
            self.btn_close.hide()
            footer_layout.addWidget(self.btn_close)

            root.addWidget(self.footer)
            self._center()

        def _center(self):
            screen = QtWidgets.QApplication.primaryScreen()
            if not screen:
                return
            frame = self.frameGeometry()
            frame.moveCenter(screen.availableGeometry().center())
            self.move(frame.topLeft())

        def _detect_and_show(self):
            family = distro_family()
            btrfs_root, has_at, has_athome = detect_subvolumes()
            snapper_ok = have("snapper")
            config_ok = snapper_configured()
            grub_ok = grub_integration_ready()

            dark = _qt_is_dark(self)
            ok_color = "#34c759" if dark else "#27ae60"
            no_color = "#ff6b6b" if dark else "#c0392b"

            def si_no(ok):
                if ok:
                    return f"<span style='color:{ok_color};'>SI</span>"
                return f"<span style='color:{no_color};'>NO</span>"

            info = (
                f"Distribución: {family}  |  Btrfs en raíz: {si_no(btrfs_root)}  |  "
                f"Subvolumen @: {si_no(has_at)}  |  Subvolumen @home: {si_no(has_athome)}<br>"
                f"Snapper instalado: {si_no(snapper_ok)}  |  "
                f"Configuración de Snapper: {si_no(config_ok)}  |  "
                f"Grub-Btrfs: {si_no(grub_ok)}"
            )
            self.headline.setText(info)
            self.headline.setTextFormat(QtCore.Qt.TextFormat.RichText)

            self.requirements_ok = btrfs_root and family != "unknown"
            self.set_step_state("requisitos",
                                "done" if self.requirements_ok else "error")
            self.btn_start.setEnabled(self.requirements_ok)

            if not self.requirements_ok:
                if family == "unknown":
                    self._warning_message = (
                        "No se reconoció la distribución del sistema.\n\n"
                        "El asistente necesita una distribución soportada "
                        "(Debian/Ubuntu, Fedora, Arch u openSUSE).")
                else:
                    self._warning_message = (
                        "No se detectó Btrfs montado en la raíz (/).\n\n"
                        "El asistente necesita Btrfs para configurar Snapper y "
                        "Grub-Btrfs. Revisa el particionado del sistema o ejecuta "
                        "el asistente en un sistema con Btrfs en la raíz.")
                QtCore.QTimer.singleShot(0, self._show_startup_warning)

        def _show_startup_warning(self):
            if self._warning_message:
                QtWidgets.QMessageBox.warning(
                    self, "Requisitos del sistema", self._warning_message)

        def set_step_state(self, step_id, state):
            row = self.rows.get(step_id)
            if row:
                row.set_state(state)

        def start_assistant(self):
            if self.busy or not self.requirements_ok:
                return
            self.busy = True
            self.btn_start.hide()
            self.btn_close.hide()
            self.btn_details.hide()
            self.worker = threading.Thread(target=self._run_all, daemon=True)
            self.worker.start()

        def _run_all(self):
            current = "requisitos"
            try:
                self._ui(lambda: self.set_step_state("requisitos", "done"))
                self._ui(lambda: self.progress.setValue(1))

                current = "instalacion"
                self._ui(lambda: self.set_step_state("instalacion", "running"))
                if have("snapper") and grub_integration_ready() and tk is not None:
                    self._ui(lambda: self.headline.setText(
                        "Paso 1 de 4 · Snapper y Grub-Btrfs ya están instalados; "
                        "se omiten los paquetes."))
                else:
                    self._ui(lambda: self.headline.setText(
                        "Paso 1 de 4 · Instalando aplicaciones necesarias…"))
                    install_packages(privileged=True)
                self._ui(lambda: self.headline.setText(
                    "Paquetes y herramientas necesarios listos."))
                self._ui(lambda: self.set_step_state("instalacion", "done"))
                self._ui(lambda: self.progress.setValue(2))

                current = "config_snapper"
                self._ui(lambda: self.set_step_state("config_snapper", "running"))
                self._ui(lambda: self.headline.setText(
                    "Paso 2 de 4 · Configurando Snapper…"))
                setup_snapper_config()
                self._ui(lambda: self.set_step_state("config_snapper", "done"))
                self._ui(lambda: self.progress.setValue(3))

                current = "config_grub"
                self._ui(lambda: self.set_step_state("config_grub", "running"))
                self._ui(lambda: self.headline.setText(
                    "Paso 3 de 4 · Configurando Grub-Btrfs…"))
                if not grub_integration_ready():
                    self._ui(lambda: self.headline.setText(
                        "Paso 3 de 4 · Instalando Grub-Btrfs desde GitHub…"))
                    install_grub_btrfs_from_github()
                if grub_btrfs_installed():
                    configure_grub_btrfsd_for_snapper()
                regenerate_grub_config()
                self._ui(lambda: self.set_step_state("config_grub", "done"))
                self._ui(lambda: self.progress.setValue(4))

                current = "final"
                self._ui(lambda: self.set_step_state("final", "done"))
                self._ui(lambda: self.progress.setValue(5))
                self._ui(self._finish_success)
            except Exception as exc:  # noqa: BLE001
                failed = current
                message = str(exc)
                self._ui(lambda: self._finish_error(message, failed))

        def _ui(self, func):
            self._ui_call.emit(func)

        @QtSlot(object)
        def _run_ui_call(self, func):
            try:
                func()
            except Exception:
                traceback.print_exc()

        def _finish_success(self):
            self.completed = True
            self.busy = False
            dark = _qt_is_dark(self)
            success_color = "#34c759" if dark else "#1e8449"
            self.headline.setText("● Asistente completado")
            self.headline.setStyleSheet(
                f"color: {success_color}; font-weight: 600;")
            self.footer_label.setText(
                "<span style='color:#34c759;'>●</span> "
                "Sistema listo. Abriendo Snapper Manager…")
            self.btn_start.hide()
            self.btn_details.show()
            self.btn_close.hide()
            # Paso automático a la ventana principal (cierra con resultado aceptado).
            QtCore.QTimer.singleShot(1200, self.accept)

        def _finish_error(self, message, failed_step=None):
            if failed_step:
                self.set_step_state(failed_step, "error")
            dark = _qt_is_dark(self)
            error_color = "#ff6b6b" if dark else "#c0392b"
            footer_dot = "#ff6b6b" if dark else "#e74c3c"
            self.headline.setText("● No se pudo completar")
            self.headline.setStyleSheet(
                f"color: {error_color}; font-weight: 600;")
            self.footer_label.setText(
                f"<span style='color:{footer_dot};'>●</span> {message}")
            self.btn_start.hide()
            self.btn_details.show()
            self.btn_close.show()
            self.btn_close.setFocus()
            self.busy = False

        def show_details(self):
            done = [sid for sid, row in self.rows.items() if row.ui_state == "done"]
            errors = [sid for sid, row in self.rows.items() if row.ui_state == "error"]
            pending = [sid for sid, row in self.rows.items()
                       if sid not in done and sid not in errors]
            dark = _qt_is_dark(self)
            secondary = _qt_secondary_text(self)
            success_color = "#34c759" if dark else "#1e8449"
            error_color = "#ff6b6b" if dark else "#e74c3c"
            warning_color = "#ffc857" if dark else "#b8860b"

            if errors:
                headline = f"El asistente terminó, pero {len(errors)} parte(s) no se pudo completar."
                color = error_color
            elif pending:
                headline = "El asistente no llegó a completarse."
                color = warning_color
            else:
                headline = "¡Todo ha ido bien!"
                color = success_color

            parts = [
                f"<h2 style='color:{color};'>{headline}</h2>",
                f"<p>Se completaron <b>{len(done)} de {len(self.steps)}</b> tareas.</p>",
            ]
            if pending:
                parts.append("<p>Algunas tareas no llegaron a ejecutarse.</p>")
            parts.append("<hr>")
            for step_id, label, _note in self.steps:
                state = self.rows[step_id].ui_state
                if state == "done":
                    status, status_color = "Correcto", success_color
                    explanation = "Esta tarea terminó correctamente."
                elif state == "error":
                    status, status_color = "No se pudo completar", error_color
                    explanation = "Esta tarea no se pudo completar."
                else:
                    status, status_color = "No se ejecutó", secondary
                    explanation = "Esta tarea no llegó a ejecutarse."
                parts.append(
                    "<p style='margin-bottom:2px;'>"
                    f"<span style='color:{status_color};'>●</span> <b>{label}</b> "
                    f"<span style='color:{status_color};'>— {status}</span></p>"
                    f"<p style='margin-top:0px; color:{secondary};'>{explanation}</p>"
                )
            parts.append("<hr>")
            parts.append(
                f"<p style='color:{secondary};'>Recomendación: si restauras un snapshot con "
                "Snapper, reinicia el equipo para arrancar el sistema restaurado. "
                "Comprueba que GRUB muestra las entradas de snapshots.</p>")

            dialog = QtWidgets.QDialog(self)
            dialog.setWindowTitle("Detalles del asistente")
            dialog.resize(680, 620)
            layout = QtWidgets.QVBoxLayout(dialog)
            text = QtWidgets.QTextBrowser()
            text.setOpenExternalLinks(False)
            text.setHtml("".join(parts))
            layout.addWidget(text, 1)
            buttons = QtWidgets.QHBoxLayout()
            buttons.addStretch(1)
            close = QtWidgets.QPushButton("Cerrar")
            close.clicked.connect(dialog.accept)
            close.setDefault(True)
            buttons.addWidget(close)
            layout.addLayout(buttons)
            dialog.exec()

        def closeEvent(self, event):
            if self.busy:
                QtWidgets.QMessageBox.warning(
                    self, "Asistente en curso",
                    "Espera a que termine antes de cerrar la ventana.")
                event.ignore()
            else:
                event.accept()


def run_setup_assistant():
    """Ejecuta la ventana de preparación inicial y devuelve 0 si terminó bien."""
    if QtCore is None:
        show_fatal(
            "La ventana de preparación inicial necesita PySide6 o PyQt6.\n\n"
            "Instálalo con el gestor de paquetes de tu distribución "
            "(por ejemplo: python3-pyqt6 / python3-pyside6) y vuelve a intentarlo.")
        return 1
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([sys.argv[0]])
    app.setApplicationName(APP_NAME)
    window = SnapperSetupAssistant()
    window.show()
    app.exec()
    return 0 if window.completed else 2


# ---------------------------------------------------------------------------
# Tema claro / oscuro para la interfaz Tk
# ---------------------------------------------------------------------------

LIGHT_THEME = {
    "bg": "#f6f7f9",
    "surface": "#ffffff",
    "surface_alt": "#eef1f5",
    "surface_odd": "#f7f9fb",
    "border": "#d5d9e0",
    "text": "#1f2937",
    "text_muted": "#4b5563",
    "text_faint": "#6b7280",
    "text_disabled": "#6b7280",
    "heading_bg": "#eef1f5",
    "heading_active": "#e2e8f0",
    "button_bg": "#ffffff",
    "button_active": "#eef2f7",
    "button_pressed": "#e2e8f0",
    "input_bg": "#ffffff",
    "input_fg": "#1f2937",
    "select_bg": "#0d7490",
    "select_fg": "#ffffff",
    "status_bg": "#eef1f5",
    "status_fg": "#4b5563",
    "notice_bg": "#fff4e5",
    "notice_fg": "#7c2d12",
    "scroll_trough": "#eef1f5",
    "scroll_thumb": "#c3c9d2",
    "scroll_active": "#a9b1bd",
    "arrow": "#4b5563",
    "text_bg": "#ffffff",
    "text_fg": "#1f2937",
}

DARK_THEME = {
    "bg": "#1e2024",
    "surface": "#24272e",
    "surface_alt": "#2b2f37",
    "surface_odd": "#23262d",
    "border": "#3a3f4a",
    "text": "#e6e8ec",
    "text_muted": "#b9bfca",
    "text_faint": "#9ba3b0",
    "text_disabled": "#8b93a1",
    "heading_bg": "#2b2f37",
    "heading_active": "#363b46",
    "button_bg": "#2a2e36",
    "button_active": "#343943",
    "button_pressed": "#3d424e",
    "input_bg": "#262a31",
    "input_fg": "#e6e8ec",
    "select_bg": "#1f7a96",
    "select_fg": "#ffffff",
    "status_bg": "#181a1f",
    "status_fg": "#c3c8d2",
    "notice_bg": "#3a2a16",
    "notice_fg": "#ffd7a8",
    "scroll_trough": "#23262d",
    "scroll_thumb": "#4a505c",
    "scroll_active": "#5d6472",
    "arrow": "#c3c8d2",
    "text_bg": "#181a1f",
    "text_fg": "#e6e8ec",
}


def _color_luminance(rgb):
    r, g, b = rgb
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _parse_color_rgb(value):
    """Convierte '#rrggbb' o 'r,g,b' / 'r g b' en una tupla RGB."""
    value = value.strip().strip("\"'")
    if value.startswith("#") and len(value) == 7:
        try:
            return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))
        except ValueError:
            return None
    parts = [part for part in re.split(r"[,\s]+", value) if part]
    if len(parts) == 3:
        try:
            return tuple(int(part) for part in parts)
        except ValueError:
            return None
    return None


def _kde_prefers_dark():
    """Lee kdeglobals: True/False según el fondo de ventana, None si no hay datos."""
    config_home = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    path = os.path.join(config_home, "kdeglobals")
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            section = ""
            for raw in fh:
                line = raw.strip()
                if line.startswith("[") and line.endswith("]"):
                    section = line[1:-1]
                    continue
                if "=" not in line or line.startswith("#"):
                    continue
                key, value = line.split("=", 1)
                key, value = key.strip(), value.strip()
                if section == "General" and key == "ColorScheme":
                    if "dark" in value.lower():
                        return True
                if (section in ("Colors:Window", "Colors:View")
                        and key == "BackgroundNormal"):
                    rgb = _parse_color_rgb(value)
                    if rgb is not None:
                        return _color_luminance(rgb) < 128
    except OSError:
        pass
    return None


def _gtk_settings_prefer_dark():
    """Lee settings.ini de GTK 3/4; None si no hay una preferencia clara."""
    config_home = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    result = None
    for folder in ("gtk-3.0", "gtk-4.0"):
        path = os.path.join(config_home, folder, "settings.ini")
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                for raw in fh:
                    line = raw.strip()
                    if line.startswith("[") or "=" not in line or line.startswith("#"):
                        continue
                    key, value = line.split("=", 1)
                    key, value = key.strip(), value.strip().lower()
                    if key == "gtk-application-prefer-dark-theme":
                        if value in ("1", "true", "yes", "on"):
                            return True
                        if value in ("0", "false", "no", "off"):
                            result = False
                    elif key == "gtk-theme-name" and value:
                        if "dark" in value:
                            return True
                        if result is None:
                            result = False
        except OSError:
            continue
    return result


def _gsettings_prefers_dark():
    """Consulta color-scheme de GNOME/GTK; None si no está definido."""
    if not have("gsettings"):
        return None
    try:
        proc = subprocess.run(
            ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
            capture_output=True, text=True, timeout=2, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    value = proc.stdout.strip().strip("\"'").lower()
    if value == "prefer-dark":
        return True
    if value == "prefer-light":
        return False
    return None


def system_prefers_dark():
    """Detecta si el escritorio está configurado en modo oscuro."""
    env_value = (os.environ.get("SNAPPER_MANAGER_THEME")
                 or os.environ.get("APP_THEME") or "").strip().lower()
    if env_value in ("dark", "oscuro"):
        return True
    if env_value in ("light", "claro"):
        return False
    gtk_theme = os.environ.get("GTK_THEME", "").lower()
    if "dark" in gtk_theme:
        return True
    gsettings_value = _gsettings_prefers_dark()
    if gsettings_value is not None:
        return gsettings_value
    kde_value = _kde_prefers_dark()
    if kde_value is not None:
        return kde_value
    gtk_value = _gtk_settings_prefer_dark()
    if gtk_value is not None:
        return gtk_value
    return False


def resolve_dark_mode(theme=None):
    """Resuelve el modo oscuro desde un valor explícito, el entorno o el sistema."""
    if theme is None:
        return system_prefers_dark()
    if isinstance(theme, bool):
        return theme
    return str(theme).strip().lower() in ("dark", "oscuro", "1", "true", "yes", "on")


# ---------------------------------------------------------------------------
# Interfaz gráfica (ventana principal en tkinter)
# ---------------------------------------------------------------------------

class SnapperManagerApp(tk.Tk if tk is not None else object):
    def __init__(self, theme=None):
        super().__init__(className="SnapperManager")
        self.title(APP_NAME)
        self._icon_image = make_app_icon(self)
        self.iconphoto(True, self._icon_image)
        self.is_opensuse = is_opensuse()
        self.geometry("1040x620")
        self.minsize(840, 500)
        self.dark_mode = resolve_dark_mode(theme)
        self.colors = DARK_THEME if self.dark_mode else LIGHT_THEME
        self._setup_style()

        self._configs = {}          # nombre de configuración -> subvolumen
        self.snapshots = []
        self.config_var = tk.StringVar()
        self.dark_var = tk.BooleanVar(value=self.dark_mode)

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

        self.colors = DARK_THEME if self.dark_mode else LIGHT_THEME
        self._apply_theme(style)

    def _apply_theme(self, style):
        """Aplica la paleta activa a estilos ttk, widgets clásicos y diálogos."""
        pal = self.colors
        bg = pal["bg"]
        self.configure(bg=bg)
        for pattern, value in (
            ("*Background", bg),
            ("*Foreground", pal["text"]),
            ("*activeBackground", pal["button_active"]),
            ("*activeForeground", pal["text"]),
            ("*highlightBackground", bg),
            ("*highlightColor", pal["select_bg"]),
            ("*selectBackground", pal["select_bg"]),
            ("*selectForeground", pal["select_fg"]),
            ("*insertBackground", pal["text"]),
            ("*disabledForeground", pal["text_disabled"]),
            ("*Entry.background", pal["input_bg"]),
            ("*Entry.foreground", pal["input_fg"]),
            ("*Entry.selectBackground", pal["select_bg"]),
            ("*Entry.selectForeground", pal["select_fg"]),
            ("*Text.background", pal["text_bg"]),
            ("*Text.foreground", pal["text_fg"]),
            ("*Listbox.background", pal["surface"]),
            ("*Listbox.foreground", pal["text"]),
            ("*Listbox.selectBackground", pal["select_bg"]),
            ("*Listbox.selectForeground", pal["select_fg"]),
            ("*TCombobox*Listbox.background", pal["surface"]),
            ("*TCombobox*Listbox.foreground", pal["text"]),
            ("*TCombobox*Listbox.selectBackground", pal["select_bg"]),
            ("*TCombobox*Listbox.selectForeground", pal["select_fg"]),
        ):
            self.option_add(pattern, value)

        style.configure(
            ".",
            background=bg,
            foreground=pal["text"],
            fieldbackground=pal["input_bg"],
            troughcolor=pal["scroll_trough"],
            bordercolor=pal["border"],
            selectbackground=pal["select_bg"],
            selectforeground=pal["select_fg"],
        )
        style.configure("TFrame", background=bg)
        style.configure("TLabel", background=bg, foreground=pal["text"])
        style.configure("Muted.TLabel", background=bg,
                        foreground=pal["text_muted"])
        style.configure("Faint.TLabel", background=bg,
                        foreground=pal["text_faint"])
        style.configure("TSeparator", background=pal["border"])
        style.configure("TLabelframe", background=bg,
                        bordercolor=pal["border"],
                        lightcolor=pal["border"], darkcolor=pal["border"])
        style.configure("TLabelframe.Label", background=bg,
                        foreground=pal["text"])
        style.configure("TCheckbutton", background=bg, foreground=pal["text"],
                        indicatorbackground=pal["input_bg"],
                        indicatorforeground=pal["text"],
                        upperbordercolor=pal["border"],
                        lowerbordercolor=pal["border"])
        style.map("TCheckbutton",
                  background=[("active", bg)],
                  foreground=[("active", pal["text"]),
                              ("disabled", pal["text_disabled"])],
                  indicatorbackground=[("selected", pal["select_bg"]),
                                       ("active", pal["input_bg"])],
                  indicatorforeground=[("selected", pal["select_fg"])])
        style.configure("TButton", padding=(14, 7), background=pal["button_bg"],
                        foreground=pal["text"], bordercolor=pal["border"],
                        lightcolor=pal["button_bg"],
                        darkcolor=pal["button_bg"])
        style.map("TButton",
                  background=[("pressed", pal["button_pressed"]),
                              ("active", pal["button_active"])],
                  foreground=[("disabled", pal["text_disabled"]),
                              ("!disabled", pal["text"])],
                  bordercolor=[("active", pal["select_bg"]),
                               ("focus", pal["select_bg"])],
                  lightcolor=[("pressed", pal["button_pressed"]),
                              ("active", pal["button_active"])],
                  darkcolor=[("pressed", pal["button_pressed"]),
                             ("active", pal["button_active"])])
        style.configure("TCombobox", padding=(6, 4),
                        fieldbackground=pal["input_bg"],
                        background=pal["button_bg"],
                        foreground=pal["input_fg"],
                        arrowcolor=pal["arrow"],
                        bordercolor=pal["border"],
                        lightcolor=pal["button_bg"],
                        darkcolor=pal["button_bg"])
        style.map("TCombobox",
                  fieldbackground=[("readonly", pal["input_bg"]),
                                   ("disabled", pal["surface_alt"])],
                  background=[("readonly", pal["button_bg"]),
                              ("active", pal["button_active"])],
                  foreground=[("readonly", pal["input_fg"]),
                              ("disabled", pal["text_disabled"])],
                  arrowcolor=[("disabled", pal["text_disabled"]),
                              ("!disabled", pal["arrow"])],
                  selectbackground=[("readonly", pal["select_bg"])],
                  selectforeground=[("readonly", pal["select_fg"])])
        style.configure("TSpinbox", fieldbackground=pal["input_bg"],
                        background=pal["button_bg"],
                        foreground=pal["input_fg"],
                        arrowcolor=pal["arrow"],
                        bordercolor=pal["border"],
                        lightcolor=pal["button_bg"],
                        darkcolor=pal["button_bg"],
                        padding=(4, 3))
        style.map("TSpinbox",
                  fieldbackground=[("!disabled", pal["input_bg"]),
                                   ("disabled", pal["surface_alt"])],
                  background=[("!disabled", pal["button_bg"])],
                  foreground=[("!disabled", pal["input_fg"]),
                              ("disabled", pal["text_disabled"])],
                  arrowcolor=[("!disabled", pal["arrow"]),
                              ("disabled", pal["text_disabled"])])
        style.configure("TEntry", fieldbackground=pal["input_bg"],
                        background=pal["button_bg"],
                        foreground=pal["input_fg"],
                        insertcolor=pal["input_fg"],
                        bordercolor=pal["border"],
                        lightcolor=pal["button_bg"],
                        darkcolor=pal["button_bg"],
                        selectbackground=pal["select_bg"],
                        selectforeground=pal["select_fg"],
                        padding=(6, 4))
        style.map("TEntry",
                  fieldbackground=[("disabled", pal["surface_alt"])],
                  foreground=[("disabled", pal["text_disabled"])],
                  bordercolor=[("focus", pal["select_bg"])])
        style.configure("Treeview", rowheight=28, background=pal["surface"],
                        fieldbackground=pal["surface"],
                        foreground=pal["text"], bordercolor=pal["border"],
                        lightcolor=pal["border"], darkcolor=pal["border"],
                        borderwidth=0)
        style.configure("Treeview.Heading", padding=(8, 7),
                        background=pal["heading_bg"],
                        foreground=pal["text"], relief="flat",
                        bordercolor=pal["border"],
                        lightcolor=pal["heading_bg"],
                        darkcolor=pal["heading_bg"])
        style.map("Treeview.Heading",
                  background=[("active", pal["heading_active"])],
                  foreground=[("active", pal["text"])])
        style.map("Treeview",
                  background=[("selected", pal["select_bg"])],
                  foreground=[("selected", pal["select_fg"])])
        for orient in ("Vertical", "Horizontal"):
            style.configure(
                f"{orient}.TScrollbar",
                background=pal["scroll_thumb"],
                troughcolor=pal["scroll_trough"],
                bordercolor=pal["scroll_trough"],
                arrowcolor=pal["arrow"],
                lightcolor=pal["scroll_thumb"],
                darkcolor=pal["scroll_thumb"],
                gripcount=0,
            )
            style.map(
                f"{orient}.TScrollbar",
                background=[("pressed", pal["scroll_active"]),
                            ("active", pal["scroll_active"])],
                arrowcolor=[("disabled", pal["text_disabled"]),
                            ("!disabled", pal["arrow"])],
            )
        style.configure("Status.TFrame", background=pal["status_bg"])
        style.configure("Status.TLabel", background=pal["status_bg"],
                        foreground=pal["status_fg"], padding=(12, 7))
        style.configure("OpenSUSE.TLabel", background=pal["notice_bg"],
                        foreground=pal["notice_fg"], padding=(10, 8))
        if hasattr(self, "tree"):
            self._apply_tree_tags()

    def _apply_tree_tags(self):
        pal = self.colors
        self.tree.tag_configure("current", foreground=pal["text_disabled"])
        self.tree.tag_configure("odd", background=pal["surface_odd"])

    def toggle_dark_mode(self):
        """Alterna entre tema claro y oscuro manteniendo el texto legible."""
        self.dark_mode = bool(self.dark_var.get())
        self._setup_style()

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
        self.dark_toggle = ttk.Checkbutton(
            top, text="Modo oscuro", variable=self.dark_var,
            command=self.toggle_dark_mode)
        self.dark_toggle.pack(side="right", padx=(10, 0))
        self.schedule_label = ttk.Label(top, text="", style="Muted.TLabel")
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
            ("Editar etiqueta", self.edit_snapshot_label),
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
        self._apply_tree_tags()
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

    def _grub_update_available(self):
        """True si tras crear/eliminar se puede regenerar GRUB en la misma elevación."""
        return grub_integration_ready() and grub_mkconfig_command() is not None

    # ----- carga de datos -----

    def refresh_configs(self, note=""):
        def done(configs):
            self._configs = dict(configs)
            names = [name for name, _ in configs]
            self.cfg_combo["values"] = names
            if names:
                if self.config_var.get() not in names:
                    self.config_var.set(names[0])
                self.refresh_snapshots(note=note)
            else:
                self.status.set("No hay configuraciones de Snapper. "
                                "Crea una con: sudo snapper -c root create-config /")

        self.run_bg("Leyendo configuraciones de Snapper…", snap_configs, done)

    def refresh_snapshots(self, note="", then=None):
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
            if then is not None:
                then()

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
        """Crea el snapshot; si el diálogo falla, lo crea con el nombre automático."""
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
        try:
            desc = LabelDialog(
                self,
                "Crear snapshot",
                "Nombre o etiqueta del snapshot:",
                default_name,
            ).show()
        except Exception:  # noqa: BLE001 - se sigue con el nombre automático
            traceback.print_exc()
            desc = default_name
        if desc is None:
            self.status.set("Creación de snapshot cancelada")
            return
        desc = desc.replace("\n", " ").strip() or default_name
        update_grub = self._grub_update_available()
        grub_note = " · GRUB actualizado" if update_grub else ""
        if not cfg:
            note = f"Configuración 'root' creada y snapshot creado: {desc}{grub_note}"

            def on_init_done(_r):
                self.refresh_configs(note=note)

            def on_init_error(_exc):
                self.refresh_configs(note="Revisa el estado tras el error")

            self.run_bg("Creando configuración inicial 'root' y snapshot…",
                        lambda: snap_init_and_create(
                            desc, regenerate_grub=update_grub),
                        on_init_done, on_error=on_init_error)
            return
        note = f"Snapshot creado en '{cfg}': {desc}{grub_note}"

        def on_created(_r):
            self.refresh_snapshots(note=note)

        def on_create_error(_exc):
            self.refresh_snapshots(note="Revisa el estado tras el error")

        self.run_bg("Creando snapshot…",
                    lambda: snap_create(cfg, desc, regenerate_grub=update_grub),
                    on_created, on_error=on_create_error)

    def edit_snapshot_label(self):
        """Edita la etiqueta/descripción de un snapshot ya creado."""
        s = self.selected()
        if not s:
            return
        if s["number"] == 0:
            messagebox.showwarning(
                APP_NAME, "El sistema actual (0) no se puede renombrar.",
                parent=self)
            return
        cfg, number = self.config_var.get(), s["number"]
        try:
            desc = LabelDialog(
                self,
                APP_NAME,
                f"Nueva etiqueta para el snapshot #{number}:",
                s.get("description", ""),
            ).show()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(
                APP_NAME, f"No se pudo abrir el editor de etiqueta: {exc}",
                parent=self)
            return
        if desc is None:
            return
        desc = desc.replace("\n", " ").strip()
        self.run_bg(
            f"Guardando etiqueta del snapshot #{number}…",
            lambda: snap_modify_description(cfg, number, desc),
            lambda _r: self.refresh_snapshots(
                note=f"Etiqueta del snapshot #{number} actualizada"),
        )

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
            pal = self.colors
            win = tk.Toplevel(self)
            win.title(f"Cambios desde el snapshot #{number} hasta el sistema actual")
            win.geometry("820x520")
            win.configure(bg=pal["bg"])
            txt = tk.Text(
                win, wrap="none", font=("monospace", 10),
                background=pal["text_bg"], foreground=pal["text_fg"],
                insertbackground=pal["text_fg"],
                selectbackground=pal["select_bg"],
                selectforeground=pal["select_fg"],
                highlightthickness=0, borderwidth=0,
            )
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
        update_grub = self._grub_update_available()
        grub_note = " · GRUB actualizado" if update_grub else ""
        note = f"Snapshot #{number} eliminado{grub_note}"

        def on_deleted(_r):
            self.refresh_snapshots(note=note)

        def on_delete_error(_exc):
            self.refresh_snapshots(note="Revisa el estado tras el error")

        self.run_bg(f"Eliminando snapshot #{number}…",
                    lambda: snap_delete(cfg, number, regenerate_grub=update_grub),
                    on_deleted, on_error=on_delete_error)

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


class LabelDialog(tk.Toplevel if tk is not None else object):
    """Diálogo propio y no bloqueante para escribir una etiqueta."""

    def __init__(self, app, title, prompt, initial=""):
        super().__init__(app)
        self.app = app
        self.result = None
        self.title(title)
        self.transient(app)
        self.resizable(False, False)
        self.configure(bg=app.colors["bg"])

        outer = ttk.Frame(self, padding=14)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)

        ttk.Label(outer, text=prompt, wraplength=440,
                  justify="left").grid(row=0, column=0, sticky="w", pady=(0, 8))

        self.entry_var = tk.StringVar(value=initial)
        self.entry = ttk.Entry(outer, textvariable=self.entry_var, width=52)
        self.entry.grid(row=1, column=0, sticky="ew", pady=(0, 12))

        buttons = ttk.Frame(outer)
        buttons.grid(row=2, column=0, sticky="e")
        ttk.Button(buttons, text="Cancelar",
                   command=self._cancel).pack(side="right", padx=(8, 0))
        ttk.Button(buttons, text="Aceptar",
                   command=self._accept).pack(side="right")

        self.bind("<Return>", lambda _event: self._accept())
        self.bind("<Escape>", lambda _event: self._cancel())
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        self.update_idletasks()
        self._center()
        self.deiconify()
        try:
            self.update()
        except tk.TclError:
            pass
        try:
            self.grab_set()
        except tk.TclError:
            pass
        try:
            self.lift()
            self.focus_force()
            self.entry.focus_set()
            self.entry.selection_range(0, "end")
            self.entry.icursor("end")
        except tk.TclError:
            pass

    def _center(self):
        width, height = self.winfo_reqwidth(), self.winfo_reqheight()
        parent = self.app
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - width) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - height) // 2)
        x = max(20, min(x, self.winfo_screenwidth() - width - 20))
        y = max(20, min(y, self.winfo_screenheight() - height - 20))
        self.geometry(f"+{x}+{y}")

    def _accept(self):
        self.result = self.entry_var.get()
        self.destroy()

    def _cancel(self):
        self.result = None
        self.destroy()

    def show(self):
        self.wait_window(self)
        return self.result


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
        self.configure(bg=app.colors["bg"])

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

        ttk.Label(schedule, text=self._timer_status_text(), style="Muted.TLabel",
                  wraplength=500, justify="left").grid(
                      row=1, column=0, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Label(schedule,
                  text="El temporizador de systemd decide cada cuánto se crea la copia. "
                       "Los límites de retención solo deciden cuántas se conservan.",
                  style="Faint.TLabel", wraplength=500, justify="left").grid(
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
                  style="Faint.TLabel").grid(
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
                  style="Faint.TLabel").grid(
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
    # La ventana de preparación inicial se ejecuta en un proceso propio para
    # no mezclar los bucles de eventos de Qt y tkinter en el mismo proceso.
    theme_pref = None
    for arg in sys.argv[1:]:
        if arg in ("--dark", "--oscuro"):
            theme_pref = "dark"
        elif arg in ("--light", "--claro"):
            theme_pref = "light"

    if "--setup" in sys.argv[1:]:
        return run_setup_assistant()

    if setup_needed():
        setup_cmd = [sys.executable, SCRIPT_PATH, "--setup"]
        if theme_pref:
            setup_cmd.append("--" + theme_pref)
        try:
            proc = subprocess.run(setup_cmd, check=False)
        except OSError as exc:
            show_fatal(f"No se pudo abrir la ventana de preparación: {exc}")
            return 1
        if proc.returncode != 0:
            # El usuario cerró el asistente o hubo un error (ya mostrado en él).
            return proc.returncode
        # Si tkinter se instaló durante la preparación, hay que recargar el
        # proceso para poder importarlo y abrir la ventana principal.
        if tk is None:
            os.execv(sys.executable, [sys.executable, SCRIPT_PATH])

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
        app = SnapperManagerApp(theme=theme_pref)
    except tk.TclError as exc:
        show_fatal(f"No se pudo abrir la interfaz gráfica (¿hay pantalla?): {exc}")
        return 1
    log("Inicio correcto de la aplicación")
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
