#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
timeshift_restore_manager.py - Asistente de preparación de snapshots

Fichero único portable: solo necesita Python 3 con PySide6 o PyQt6 (Qt6).
Instala y deja listo Timeshift + Grub-Btrfs para crear snapshots automáticos
de la raiz (/) y del home (/home) en sistemas Btrfs.

La interfaz se ejecuta SIN privilegios. Las operaciones de sistema se lanzan
con pkexec ejecutando este mismo script en modo "--root-run".

Requisitos:
  - Subvolumen Btrfs "@" (raiz) y "@home" (home) recomendados
  - pkexec o sudo para operaciones de root
  - git y make (para instalar grub-btrfs desde GitHub si no esta en repos)

Distribuciones: Debian/Ubuntu, Fedora, Arch y derivados, openSUSE.

Uso:
  python3 timeshift_restore_manager.py
"""

import argparse
import glob
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import traceback
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------------------
# Qt (PySide6 preferido, fallback a PyQt6)
# ---------------------------------------------------------------------------
QT_BINDING = None
QtCore = QtGui = QtWidgets = None

try:
    from PySide6 import QtCore, QtGui, QtWidgets
    QT_BINDING = "PySide6"
except Exception:
    try:
        from PyQt6 import QtCore, QtGui, QtWidgets
        QT_BINDING = "PyQt6"
    except Exception:
        QtCore = QtGui = QtWidgets = None

# Señales compatibles con PySide6 y PyQt6
if QtCore is not None:
    QtSignal = getattr(QtCore, "Signal", None) or getattr(QtCore, "pyqtSignal")
    QtSlot = getattr(QtCore, "Slot", None) or getattr(QtCore, "pyqtSlot")
else:
    QtSignal = QtSlot = None

# ---------------------------------------------------------------------------
# Rutas y constantes
# ---------------------------------------------------------------------------
SCRIPT_PATH = os.path.abspath(__file__)
APP_NAME = "Timeshift - Asistente de Snapshots"
CONFIG_DIR = Path.home() / ".config" / "timeshift-restore-manager"
CONFIG_FILE = CONFIG_DIR / "config.json"
TIMESHIFT_CONFIG = Path("/etc/timeshift/timeshift.json")
TIMESHIFT_CONFIG_LEGACY = Path("/etc/timeshift.json")
CRON_FILE = Path("/etc/cron.d/timeshift-hourly")
LEGACY_CRON_FILE = Path("/etc/cron.d/timeshift-manager")
LEGACY_WRAPPER_PATH = Path("/usr/local/bin/timeshift-auto-snapshot")
GRUB_UPDATE_CRON = Path("/etc/cron.d/timeshift-grub-update")
GRUB_UPDATE_SCRIPT = Path("/usr/local/sbin/timeshift-grub-update")

GRUB_BTRFS_REPO = "https://github.com/Antynea/grub-btrfs"
GRUB_BTRFS_SETUP = "/usr/bin/grub-btrfs-setup"

SBIN_DIRS = ("/usr/local/sbin", "/usr/sbin", "/sbin")

DEFAULTS = {
    # Tipo Btrfs (subvolumen @ en /) e inclusion de @home en backup/restauracion
    "btrfs_mode": True,
    "include_btrfs_home_for_backup": True,
    "include_btrfs_home_for_restore": True,
    # Programacion: 2 instantaneas por hora y 1 diaria
    "schedule_hourly": True,
    "count_hourly": 2,
    "schedule_daily": True,
    "count_daily": 1,
    "schedule_weekly": False,
    "count_weekly": 1,
    "schedule_monthly": False,
    "count_monthly": 1,
    "schedule_boot": False,
    "count_boot": 1,
    "stop_cron_emails": True,
}

# ---------------------------------------------------------------------------
# Utilidades del sistema (estilo optimizer_distro)
# ---------------------------------------------------------------------------

def _read_os_release(path="/etc/os-release"):
    info = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                info[key] = value.strip("\"'")
    except OSError:
        pass
    return info


def distro_family():
    info = _read_os_release()
    ids = set((info.get("ID", "") + " " + info.get("ID_LIKE", "")).lower().split())
    if ids & {"debian", "ubuntu", "linuxmint", "pop", "raspbian", "kali", "elementary", "zorin", "neon", "mx"}:
        return "debian"
    if ids & {"fedora", "rhel", "centos", "rocky", "almalinux", "nobara"}:
        return "fedora"
    if ids & {"arch", "manjaro", "endeavouros", "garuda", "cachyos", "artix"}:
        return "arch"
    if ids & {"opensuse", "opensuse-leap", "opensuse-tumbleweed", "sles"}:
        return "opensuse"
    return "unknown"


def find_cmd(name):
    return shutil.which(name) or shutil.which(name, path=os.pathsep.join(SBIN_DIRS))


def have(name):
    return find_cmd(name) is not None


def privilege_prefix():
    if os.geteuid() == 0:
        return []
    if have("pkexec"):
        return ["pkexec"]
    if have("sudo"):
        return ["sudo"]
    raise RuntimeError("Se necesitan permisos de administrador y no hay pkexec ni sudo.")


def run_cmd(args, privileged=False, timeout=300, cwd=None):
    exe = find_cmd(args[0]) or args[0]
    cmd = [exe, *args[1:]]
    if privileged:
        cmd = privilege_prefix() + cmd
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False,
                              timeout=timeout, cwd=cwd)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"Tiempo de espera agotado: {' '.join(args)}")
    except OSError as exc:
        raise RuntimeError(f"No se pudo ejecutar {args[0]}: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or f"codigo de salida {proc.returncode}"
        raise RuntimeError(f"{' '.join(args)}\n\n{detail}")
    return proc.stdout


def run_privileged_script(script_text, timeout=900):
    """Ejecuta un script bash con privilegios (pkexec bash), como en
    external_apps_installer.py. Si ya somos root, lo ejecuta directamente."""
    tmp = tempfile.NamedTemporaryFile(
        "w", suffix=".sh", delete=False, encoding="utf-8")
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
            proc = subprocess.run(
                cmd, capture_output=True, text=True, check=False, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError("Tiempo de espera agotado ejecutando tarea de administrador.")
        except OSError as exc:
            raise RuntimeError(f"No se pudo ejecutar la tarea con privilegios: {exc}") from exc
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or
                      f"codigo de salida {proc.returncode}").strip()
            raise RuntimeError(detail)
        return proc.stdout
    finally:
        try:
            os.unlink(script_path)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Deteccion de Btrfs y subvolumenes
# ---------------------------------------------------------------------------

def root_filesystem_fstype():
    """Devuelve el tipo de sistema de archivos montado en / (minusculas)."""
    try:
        out = run_cmd(["findmnt", "-n", "-o", "FSTYPE", "/"], timeout=15)
        for line in out.splitlines():
            value = line.strip().lower()
            if value:
                return value
    except Exception:
        pass
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 3 and parts[1] == "/":
                    return parts[2].strip().lower()
    except Exception:
        pass
    return ""


def is_btrfs_root():
    return root_filesystem_fstype() == "btrfs"


def detect_subvolumes():
    """Detecta subvolúmenes Btrfs @ y @home leyendo /proc/mounts.

    Acepta rutas con o sin barra inicial (subvol=@, subvol=/@, subvol=@home,
    subvol=/@home) y montajes dentro del árbol (@/home, @/.snapshots/...).

    Returns (btrfs_root, has_at, has_athome).
    """
    btrfs_root = False
    has_at = False
    has_athome = False

    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 4:
                    continue
                _dev, mountpoint, fstype = parts[0], parts[1], parts[2]
                options = parts[3]

                if fstype.lower() != "btrfs":
                    continue

                if mountpoint == "/":
                    btrfs_root = True

                # Extraer la opción subvol= (puede venir en cualquier posición)
                subvol = None
                for opt in options.split(","):
                    if opt.startswith("subvol="):
                        subvol = opt.split("=", 1)[1].strip("/")
                        break

                if not subvol:
                    continue

                # Normalizar: "@" o "@home" o "@home/..." o "@/home" ...
                if subvol == "@" or subvol.startswith("@/"):
                    has_at = True
                if subvol == "@home" or subvol.startswith("@home/") \
                        or subvol == "@/home" or subvol.startswith("@/home/"):
                    has_athome = True
                # Algunos montajes usan directamente el nombre "home" o "@home"
                if mountpoint == "/home" and (subvol == "home" or subvol.startswith("@home")):
                    has_athome = True
    except Exception:
        pass

    return btrfs_root, has_at, has_athome


def detect_storage():
    """Detecta el tipo de sistema de archivos raiz y los subvolumenes Btrfs.

    Returns (kind, btrfs_root, has_at, has_athome), donde kind es:
      - "btrfs": raiz Btrfs (requiere subvolumenes @ y @home)
      - "ext4": raiz ext4 (se usara el modo RSYNC de Timeshift)
      - "other": sistema no soportado por el asistente
    """
    fstype = root_filesystem_fstype()
    btrfs_root, has_at, has_athome = detect_subvolumes()
    if fstype == "btrfs":
        kind = "btrfs"
    elif fstype == "ext4":
        kind = "ext4"
    else:
        kind = "other"
    return kind, btrfs_root, has_at, has_athome


def storage_requirements_ok(kind, has_at, has_athome):
    """Btrfs exige @ y @home; ext4 no necesita subvolumenes (RSYNC)."""
    if kind == "btrfs":
        return bool(has_at and has_athome)
    if kind == "ext4":
        return True
    return False


# ---------------------------------------------------------------------------
# Configuracion local
# ---------------------------------------------------------------------------

def config_load():
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if not CONFIG_FILE.exists():
        config_save(DEFAULTS)
        return dict(DEFAULTS)
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        merged = dict(DEFAULTS)
        # Conserva solo claves conocidas (descarta claves antiguas del asistente)
        for key in DEFAULTS:
            if key in data:
                merged[key] = data[key]
        return merged
    except Exception:
        return dict(DEFAULTS)


def config_save(data):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = str(CONFIG_FILE) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, str(CONFIG_FILE))


# ---------------------------------------------------------------------------
# Instalacion de paquetes
# ---------------------------------------------------------------------------

def packages_to_install():
    """Paquetes necesarios (mismo criterio que external_apps_installer.py).

    No se incluye 'pkexec' como paquete: el binario ya debe existir para
    elevar privilegios, y su nombre de paquete varia segun distribucion.
    """
    family = distro_family()
    if family == "debian":
        return ["timeshift", "btrfs-progs", "grub-common", "make", "git", "inotify-tools"]
    if family == "fedora":
        return ["timeshift", "btrfs-progs", "grub2-tools", "make", "git", "inotify-tools"]
    if family == "arch":
        return ["timeshift", "btrfs-progs", "grub", "make", "git", "inotify-tools"]
    if family == "opensuse":
        return ["timeshift", "btrfsprogs", "grub2", "make", "git", "inotify-tools"]
    return ["timeshift", "btrfs-progs", "make", "git", "inotify-tools"]


def install_packages(privileged=True):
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
        raise RuntimeError("Distribucion no soportada para instalacion automatica.")
    script = "\n".join(lines) + "\n"
    if privileged:
        run_privileged_script(script, timeout=900)
    else:
        subprocess.run(["bash", "-c", "\n".join(lines[2:])], check=True)
    return pkgs


# ---------------------------------------------------------------------------
# grub-btrfs (repositorio oficial: https://github.com/Antynea/grub-btrfs)
# ---------------------------------------------------------------------------

def grub_btrfs_installed():
    return (Path("/etc/grub.d/41_snapshots-btrfs").exists()
            or os.path.exists(GRUB_BTRFS_SETUP)
            or have("grub-btrfsd")
            or bool(glob.glob("/etc/grub.d/*btrfs*")))


def install_grub_btrfs_from_github():
    """Clona e instala grub-btrfs siguiendo el mismo script que
    external_apps_installer.py: make install, actualiza GRUB y habilita
    grub-btrfsd.service, todo en una sola ejecución privilegiada."""
    repo_dir = Path.home() / ".local" / "share" / "timeshift-restore-manager" / "grub-btrfs"
    repo_q = shlex.quote(str(repo_dir))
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


def regenerate_grub(privileged=True):
    family = distro_family()
    if family == "debian" and have("update-grub"):
        run_cmd(["update-grub"], privileged=privileged, timeout=120)
    elif family in ("fedora", "opensuse") and have("grub2-mkconfig"):
        run_cmd(["grub2-mkconfig", "-o", "/boot/grub2/grub.cfg"], privileged=privileged, timeout=120)
    elif have("grub-mkconfig"):
        run_cmd(["grub-mkconfig", "-o", "/boot/grub/grub.cfg"], privileged=privileged, timeout=120)
    else:
        raise RuntimeError("No se encontro update-grub, grub-mkconfig ni grub2-mkconfig.")


# ---------------------------------------------------------------------------
# Timeshift y cron
# ---------------------------------------------------------------------------

def _bool_str(value):
    """Timeshift guarda los booleanos como cadenas 'true'/'false'."""
    if isinstance(value, str):
        return "true" if value.strip().lower() in (
            "1", "true", "yes", "si", "sí", "on") else "false"
    return "true" if bool(value) else "false"


def _int_str(value, default):
    try:
        return str(max(1, int(value)))
    except (TypeError, ValueError):
        return str(default)


def root_filesystem_uuid():
    """UUID del sistema de archivos Btrfs montado en / (backup_device_uuid)."""
    for args in (["findmnt", "-n", "-o", "UUID", "/"],
                 ["blkid", "-s", "UUID", "-o", "value", "/"]):
        try:
            out = run_cmd(args, timeout=15)
        except Exception:
            continue
        for line in out.splitlines():
            value = line.strip()
            if value and value != "-":
                return value
    return ""


def write_timeshift_config(values):
    merged = dict(DEFAULTS)
    merged.update(values or {})

    def setting(key, default_key=None):
        if key in merged:
            return merged[key]
        return DEFAULTS.get(default_key or key)

    backup_uuid = root_filesystem_uuid()
    # El modo de Timeshift depende del sistema de archivos real de la raiz:
    # Btrfs -> BTRFS; ext4 -> RSYNC (misma programacion, home y fecha).
    kind, _btrfs_root, _has_at, _has_athome = detect_storage()
    if kind == "btrfs":
        btrfs_mode = True
    elif kind == "ext4":
        btrfs_mode = False
    else:
        btrfs_mode = _bool_str(setting("btrfs_mode")) == "true"

    # Formato real de /etc/timeshift/timeshift.json: todos los valores son
    # cadenas ("true"/"false" y numeros como texto).
    config = {
        "backup_device_uuid": backup_uuid,
        "parent_device_uuid": "",
        "do_first_run": "false",
        "btrfs_mode": _bool_str(btrfs_mode),
        "include_btrfs_home_for_backup": _bool_str(
            setting("include_btrfs_home_for_backup")),
        # Compatibilidad con versiones antiguas de Timeshift
        "include_btrfs_home": _bool_str(
            setting("include_btrfs_home_for_backup")),
        "include_btrfs_home_for_restore": _bool_str(
            setting("include_btrfs_home_for_restore")),
        "stop_cron_emails": _bool_str(setting("stop_cron_emails")),
        "schedule_monthly": _bool_str(setting("schedule_monthly")),
        "schedule_weekly": _bool_str(setting("schedule_weekly")),
        "schedule_daily": _bool_str(setting("schedule_daily")),
        "schedule_hourly": _bool_str(setting("schedule_hourly")),
        "schedule_boot": _bool_str(setting("schedule_boot")),
        "count_monthly": _int_str(
            setting("count_monthly"), DEFAULTS["count_monthly"]),
        "count_weekly": _int_str(
            setting("count_weekly"), DEFAULTS["count_weekly"]),
        "count_daily": _int_str(
            setting("count_daily"), DEFAULTS["count_daily"]),
        "count_hourly": _int_str(
            setting("count_hourly"), DEFAULTS["count_hourly"]),
        "count_boot": _int_str(
            setting("count_boot"), DEFAULTS["count_boot"]),
        "date_format": "yyyy-MM-dd HH:mm:ss",
        "exclude": [],
        "exclude-apps": [],
    }
    tmp = "/tmp/timeshift.json.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2, ensure_ascii=False)
    script = f"""#!/usr/bin/env bash
set -euo pipefail
install -d -m 755 {shlex.quote(str(TIMESHIFT_CONFIG.parent))}
install -m 644 {shlex.quote(tmp)} {shlex.quote(str(TIMESHIFT_CONFIG))}
# Ruta antigua usada por versiones anteriores de Timeshift
install -m 644 {shlex.quote(tmp)} {shlex.quote(str(TIMESHIFT_CONFIG_LEGACY))}
"""
    run_privileged_script(script, timeout=120)


def setup_cron_snapshot(values, privileged=True, grub_btrfs=True):
    """Instala los cron de Timeshift y (en Btrfs) de actualizacion de GRUB.

    Timeshift crea /etc/cron.d/timeshift-hourly con esta misma linea y decide
    que snapshot toca crear (por defecto: 2 por hora y 1 diaria) al ejecutar
    'timeshift --check --scripted'. Se escribe el mismo formato para que
    Timeshift no duplique la tarea al cerrarse.

    En Btrfs tambien crea /etc/cron.d/timeshift-grub-update, que cada 15
    minutos regenera grub.cfg para que los snapshots recien creados aparezcan
    en el menu de GRUB. En ext4 (RSYNC) no se instala grub-btrfs ni esa tarea.
    """
    merged = dict(DEFAULTS)
    merged.update(values or {})
    stop_emails = merged.get("stop_cron_emails", True)
    cron_lines = [
        "SHELL=/bin/bash",
        "PATH=/usr/local/sbin:/usr/local/bin:/sbin:/bin:/usr/sbin:/usr/bin",
    ]
    if stop_emails:
        cron_lines.append('MAILTO=""')
    cron_lines.extend([
        "",
        "0 * * * * root timeshift --check --scripted",
    ])
    tmp_cron = Path("/tmp/timeshift-hourly.cron")
    tmp_cron.write_text("\n".join(cron_lines) + "\n", encoding="utf-8")
    os.chmod(tmp_cron, 0o644)

    if not grub_btrfs:
        script = f"""#!/usr/bin/env bash
set -euo pipefail
install -m 644 {shlex.quote(str(tmp_cron))} {shlex.quote(str(CRON_FILE))}
# En ext4 (RSYNC) los snapshots no se integran en GRUB: retira tareas antiguas
rm -f {shlex.quote(str(GRUB_UPDATE_CRON))} {shlex.quote(str(GRUB_UPDATE_SCRIPT))}
rm -f {shlex.quote(str(LEGACY_CRON_FILE))} {shlex.quote(str(LEGACY_WRAPPER_PATH))}
if command -v systemctl >/dev/null 2>&1; then
  systemctl enable --now cron >/dev/null 2>&1 || systemctl enable --now crond >/dev/null 2>&1 || true
  systemctl reload cron >/dev/null 2>&1 || systemctl reload crond >/dev/null 2>&1 || true
fi
"""
        if privileged:
            run_privileged_script(script, timeout=120)
        else:
            subprocess.run(["bash", "-c", script], check=True)
        return

    # Script que regenera GRUB según la distribución para que los snapshots
    # nuevos aparezcan automáticamente en el menú de arranque. Usa flock para
    # no solaparse con una actualización lanzada por grub-btrfsd.
    grub_script = """#!/bin/bash
# Auto-generado por el asistente Timeshift: actualiza GRUB con los snapshots.
set -u
if command -v flock >/dev/null 2>&1 && [ -w /run/lock ] 2>/dev/null; then
  exec 9>/run/lock/timeshift-grub-update.lock
  flock -n 9 || exit 0
fi
if command -v update-grub >/dev/null 2>&1; then
  exec update-grub
elif command -v grub2-mkconfig >/dev/null 2>&1; then
  exec grub2-mkconfig -o /boot/grub2/grub.cfg
elif command -v grub-mkconfig >/dev/null 2>&1; then
  exec grub-mkconfig -o /boot/grub/grub.cfg
fi
exit 0
"""
    tmp_grub_script = Path("/tmp/timeshift-grub-update")
    tmp_grub_script.write_text(grub_script, encoding="utf-8")
    os.chmod(tmp_grub_script, 0o755)

    grub_cron_lines = [
        "SHELL=/bin/bash",
        "PATH=/usr/local/sbin:/usr/local/bin:/sbin:/bin:/usr/sbin:/usr/bin",
        'MAILTO=""',
        "",
        f"*/15 * * * * root {GRUB_UPDATE_SCRIPT} >/dev/null 2>&1",
    ]
    tmp_grub_cron = Path("/tmp/timeshift-grub-update.cron")
    tmp_grub_cron.write_text(
        "\n".join(grub_cron_lines) + "\n", encoding="utf-8")
    os.chmod(tmp_grub_cron, 0o644)

    # Red de seguridad: grub-btrfsd (deteccion instantanea via inotify) como
    # mecanismo principal y cron cada 15 min como respaldo. El drop-in
    # configura grub-btrfsd para vigilar snapshots de Timeshift.
    daemon_config = r"""
configure_grub_btrfsd() {
  if ! command -v systemctl >/dev/null 2>&1 || [ ! -d /run/systemd/system ]; then
    return 0
  fi
  GRUBD="$(command -v grub-btrfsd || true)"
  if [ -z "$GRUBD" ]; then
    return 0
  fi
  TS_ARGS="--syslog --timeshift-auto"
  TS_VER="$(timeshift --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+' | head -n1 || true)"
  if [ -n "$TS_VER" ] && [ "$TS_VER" != "22.06" ] && \
     [ "$(printf '%s\n%s\n' "$TS_VER" "22.06" | sort -V | head -n1)" = "$TS_VER" ]; then
    TS_ARGS="$TS_ARGS --timeshift-old"
  fi
  install -d -m 755 /etc/systemd/system/grub-btrfsd.service.d
  cat > /etc/systemd/system/grub-btrfsd.service.d/timeshift-auto.conf <<EOF
[Service]
ExecStart=
ExecStart=$GRUBD $TS_ARGS
EOF
  systemctl daemon-reload || true
  systemctl enable --now grub-btrfsd.service || true
  systemctl restart grub-btrfsd.service || true
}
configure_grub_btrfsd
"""

    script = f"""#!/usr/bin/env bash
set -euo pipefail
install -m 644 {shlex.quote(str(tmp_cron))} {shlex.quote(str(CRON_FILE))}
install -m 755 {shlex.quote(str(tmp_grub_script))} {shlex.quote(str(GRUB_UPDATE_SCRIPT))}
install -m 644 {shlex.quote(str(tmp_grub_cron))} {shlex.quote(str(GRUB_UPDATE_CRON))}
# Limpia la tarea cron/wrapper de versiones anteriores del asistente
rm -f {shlex.quote(str(LEGACY_CRON_FILE))} {shlex.quote(str(LEGACY_WRAPPER_PATH))}
if command -v systemctl >/dev/null 2>&1; then
  systemctl enable --now cron >/dev/null 2>&1 || systemctl enable --now crond >/dev/null 2>&1 || true
  systemctl reload cron >/dev/null 2>&1 || systemctl reload crond >/dev/null 2>&1 || true
fi
{daemon_config}
"""
    if privileged:
        run_privileged_script(script, timeout=120)
    else:
        subprocess.run(["bash", "-c", script], check=True)


# ---------------------------------------------------------------------------
# Clase de ejecucion como root (modo --root-run, igual que optimizer_distro)
# ---------------------------------------------------------------------------

def root_run(values, dry=False):
    """Ejecuta todos los pasos del asistente como root."""
    if not dry and os.geteuid() != 0:
        sys.exit("Este modo requiere privilegios de root (usa pkexec).")

    family = distro_family()
    if family == "unknown":
        sys.exit("Distribucion no soportada.")

    kind, _btrfs_root, has_at, has_athome = detect_storage()
    if not storage_requirements_ok(kind, has_at, has_athome):
        if kind == "btrfs":
            print("@@ERROR La raiz es Btrfs pero faltan los subvolumenes @ y @home.", flush=True)
        else:
            print("@@ERROR Sistema de archivos raiz no compatible (solo Btrfs con @ y @home, o ext4).", flush=True)
        return 1
    use_btrfs = kind == "btrfs"
    values = dict(values or {})
    values["btrfs_mode"] = use_btrfs

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    print(f"@@STEP 0 Requisitos del sistema", flush=True)
    print(f"@@INFO Sistema: {distro_family()} | Familia: {family} | "
          f"Modo Timeshift: {'BTRFS' if use_btrfs else 'RSYNC'}", flush=True)

    # Paso 1: Instalacion
    print(f"@@STEP 1 Instalar aplicaciones", flush=True)
    try:
        print("@@LOG Instalando paquetes del sistema (timeshift, dependencias, git, make)...", flush=True)
        install_packages(privileged=True)
        print("@@OK Paquetes instalados correctamente.", flush=True)
        if use_btrfs:
            if not grub_btrfs_installed():
                print("@@LOG grub-btrfs no encontrado. Descargando desde GitHub...", flush=True)
                install_grub_btrfs_from_github()
                print(f"@@OK grub-btrfs instalado desde {GRUB_BTRFS_REPO}", flush=True)
            else:
                print("@@OK grub-btrfs ya esta instalado.", flush=True)
        else:
            print("@@LOG ext4 detectado: no se instala grub-btrfs (solo aplica a Btrfs).", flush=True)
    except Exception as exc:
        print(f"@@ERROR {exc}", flush=True)
        return 1

    # Paso 2: Config Timeshift
    print(f"@@STEP 2 Configurar Timeshift", flush=True)
    try:
        write_timeshift_config(values)
        setup_cron_snapshot(values, privileged=True, grub_btrfs=use_btrfs)
        config_save(values)
        print(f"@@OK Timeshift configurado correctamente en modo {'BTRFS' if use_btrfs else 'RSYNC'}.", flush=True)
    except Exception as exc:
        print(f"@@ERROR {exc}", flush=True)
        return 1

    # Paso 3: Config GRUB
    print(f"@@STEP 3 Configurar Grub-Btrfs", flush=True)
    try:
        if use_btrfs:
            if not grub_btrfs_installed():
                print("@@LOG Instalando grub-btrfs desde GitHub...", flush=True)
                install_grub_btrfs_from_github()
            regenerate_grub(privileged=True)
            print("@@OK GRUB regenerado correctamente con grub-btrfs.", flush=True)
        else:
            print("@@OK No aplica en ext4 (RSYNC): se omite grub-btrfs.", flush=True)
    except Exception as exc:
        print(f"@@ERROR {exc}", flush=True)
        return 1

    print(f"@@DONE 0", flush=True)
    print("=== RESUMEN ===", flush=True)
    print("Todos los pasos terminaron correctamente.", flush=True)
    return 0


# ---------------------------------------------------------------------------
# Interfaz grafica (estilo optimizer_distro.py, tema claro/oscuro)
# ---------------------------------------------------------------------------

def _is_dark_theme(widget):
    """True si el tema activo tiene un fondo oscuro."""
    palette = widget.palette()
    return palette.color(QtGui.QPalette.ColorRole.Window).lightness() < 128


def _secondary_text(widget):
    """Color de texto secundario legible sobre el fondo actual (claro u oscuro)."""
    palette = widget.palette()
    text = palette.color(QtGui.QPalette.ColorRole.WindowText)
    window = palette.color(QtGui.QPalette.ColorRole.Window)
    r = round(text.red() * 0.72 + window.red() * 0.28)
    g = round(text.green() * 0.72 + window.green() * 0.28)
    b = round(text.blue() * 0.72 + window.blue() * 0.28)
    return QtGui.QColor(r, g, b).name()


class StepWidget(QtWidgets.QFrame):
    """Fila de un paso: dot circular + label + estado."""
    def __init__(self, step_id, label, note):
        super().__init__()
        self.setObjectName("stepRow")
        self.step_id = step_id
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(12)

        self.dot = QtWidgets.QLabel()
        self.dot.setFixedSize(20, 20)
        effect = QtWidgets.QGraphicsDropShadowEffect(self.dot)
        effect.setBlurRadius(16)
        effect.setOffset(0, 0)
        self.dot.setGraphicsEffect(effect)

        text_layout = QtWidgets.QVBoxLayout()
        text_layout.setSpacing(2)
        self.label = QtWidgets.QLabel(f"<b>{label}</b>")
        self.note = QtWidgets.QLabel(note)
        self.note.setStyleSheet(
            f"color: {_secondary_text(self)}; font-size: 11px;")
        self.note.setWordWrap(True)
        self.status = QtWidgets.QLabel("Pendiente")
        self.status.setStyleSheet(
            f"color: {_secondary_text(self)}; font-size: 11px;")

        text_layout.addWidget(self.label)
        text_layout.addWidget(self.status)

        layout.addWidget(self.dot)
        layout.addLayout(text_layout, 1)

        self.set_state("pending")

    def set_state(self, state):
        # background, border, glow, texto, borde del marco, color del texto
        dark = _is_dark_theme(self)
        secondary = _secondary_text(self)
        warning_text = "#ffd166" if dark else "#b8860b"
        success_text = "#34c759" if dark else "#1e8449"
        error_text = "#ff6b6b" if dark else "#c0392b"
        styles = {
            "pending": ("#b8bec6", "#e3e7ec", QtGui.QColor(184, 190, 198, 120), "Pendiente", "palette(mid)", secondary),
            "running": ("#f5c542", "#ffe9a3", QtGui.QColor(245, 197, 66, 200), "En curso…", "#f5c542", warning_text),
            "done": ("#34c759", "#b7f0c8", QtGui.QColor(52, 199, 89, 190), "Completado", "#34c759", success_text),
            "error": ("#e74c3c", "#ffb3aa", QtGui.QColor(231, 76, 60, 190), "Error", "#e74c3c", error_text),
        }
        background, border, glow, text, frame_border, text_color = styles[state]
        self.dot.setStyleSheet(f"background-color: {background}; border: 2px solid {border}; border-radius: 10px;")
        self.dot.graphicsEffect().setColor(glow)
        self.status.setText(text)
        self.status.setStyleSheet(f"color: {text_color}; font-size: 11px; font-weight: 600;")
        self.setStyleSheet(f"QFrame#stepRow {{ background-color: transparent; border: 1px solid {frame_border}; border-radius: 10px; }}")


class AssistantWindow(QtWidgets.QWidget):
    # Señal para ejecutar funciones en el hilo principal desde el hilo de trabajo.
    _ui_call = QtSignal(object)

    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(700, 560)
        self.setMinimumWidth(600)

        self._ui_call.connect(
            self._run_ui_call, QtCore.Qt.ConnectionType.QueuedConnection)
        self.busy = False
        self.values = config_load()

        self.steps = [
            ("requisitos", "Requisitos del sistema",
             "Detecta distribucion y sistema de archivos raiz: Btrfs (con @ y @home) o ext4 (RSYNC)."),
            ("instalacion", "Instalar aplicaciones",
             "Instala Timeshift, git, make, pkexec y grub-btrfs (solo en Btrfs, desde GitHub si falta)."),
            ("config_timeshift", "Configurar Timeshift",
             "Escribe /etc/timeshift/timeshift.json (BTRFS con @ y @home, o RSYNC en ext4; 2 por hora y 1 diaria)."),
            ("config_grub", "Configurar Grub-Btrfs",
             "En Btrfs instala grub-btrfs, activa grub-btrfsd (--timeshift-auto) y actualiza GRUB cada 15 min; en ext4 no aplica."),
            ("final", "Finalizado",
             "Resumen y recomendaciones de uso."),
        ]

        self._build_ui()
        self._detect_and_show()

    def _build_ui(self):
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 18)
        root.setSpacing(12)

        # Titulo
        self.title = QtWidgets.QLabel(APP_NAME)
        title_font = self.title.font()
        title_font.setPointSize(18)
        title_font.setBold(True)
        self.title.setFont(title_font)
        root.addWidget(self.title)

        # Subtitulo
        self.subtitle = QtWidgets.QLabel(
            "Prepara el sistema para crear snapshots automaticos con Timeshift y Grub-Btrfs. "
            "Pulsa «Iniciar asistente» y se pedira la contraseña de administrador.")
        self.subtitle.setWordWrap(True)
        self.subtitle.setStyleSheet(f"color: {_secondary_text(self)};")
        root.addWidget(self.subtitle)

        # Headline
        self.headline = QtWidgets.QLabel("Listo para comenzar")
        self.headline.setStyleSheet(f"color: {_secondary_text(self)};")
        root.addWidget(self.headline)

        # Card con pasos
        self.card = QtWidgets.QFrame()
        self.card.setObjectName("card")
        self.card.setStyleSheet(
            "QFrame#card { border: 1px solid palette(mid); border-radius: 14px; }")
        card_layout = QtWidgets.QVBoxLayout(self.card)
        card_layout.setContentsMargins(14, 14, 14, 14)
        card_layout.setSpacing(6)

        self.rows = {}
        for step_id, label, note in self.steps:
            row = StepWidget(step_id, label, note)
            card_layout.addWidget(row)
            self.rows[step_id] = row

        card_layout.addStretch(1)
        root.addWidget(self.card, 1)

        # Progress bar
        self.progress = QtWidgets.QProgressBar()
        self.progress.setRange(0, max(1, len(self.steps)))
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.progress.setStyleSheet(
            "QProgressBar { border: none; background-color: palette(midlight); border-radius: 3px; }"
            "QProgressBar::chunk { background-color: #34c759; border-radius: 3px; }")
        root.addWidget(self.progress)

        # Footer
        self.footer = QtWidgets.QWidget()
        footer_layout = QtWidgets.QHBoxLayout(self.footer)
        footer_layout.setContentsMargins(0, 0, 0, 0)
        self.footer_label = QtWidgets.QLabel("")
        self.footer_label.setStyleSheet("font-size: 15px; font-weight: 600;")
        footer_layout.addWidget(self.footer_label, 1)

        self.btn_start = QtWidgets.QPushButton("Iniciar asistente")
        self.btn_start.setDefault(True)
        self.btn_start.clicked.connect(self.start_assistant)
        self.btn_start.setEnabled(False)
        self.btn_start.setStyleSheet(
            f"QPushButton:disabled {{ color: {_secondary_text(self)}; }}")
        footer_layout.addWidget(self.btn_start)

        self.btn_details = QtWidgets.QPushButton("Detalles")
        self.btn_details.clicked.connect(self.show_details)
        self.btn_details.hide()
        footer_layout.addWidget(self.btn_details)

        self.btn_close = QtWidgets.QPushButton("Cerrar")
        self.btn_close.clicked.connect(self.close)
        self.btn_close.hide()
        footer_layout.addWidget(self.btn_close)

        self.footer.hide()
        root.addWidget(self.footer)

        self.center()

    def center(self):
        screen = QtWidgets.QApplication.primaryScreen()
        if not screen:
            return
        frame = self.frameGeometry()
        frame.moveCenter(screen.availableGeometry().center())
        self.move(frame.topLeft())

    # ------------------------------------------------------------------ deteccion inicial
    def _detect_and_show(self):
        family = distro_family()
        kind, btrfs_root, has_at, has_athome = detect_storage()
        fstype = root_filesystem_fstype() or "desconocido"

        # Colores: SI en verde, NO en rojo (mas claros en tema oscuro)
        dark = _is_dark_theme(self)
        ok_color = "#34c759" if dark else "#27ae60"
        no_color = "#ff6b6b" if dark else "#c0392b"
        muted_color = _secondary_text(self)

        def color_si_no(ok):
            if ok:
                return f"<span style='color:{ok_color};'>SI</span>"
            return f"<span style='color:{no_color};'>NO</span>"

        def color_subvol(ok):
            if kind == "ext4":
                return f"<span style='color:{muted_color};'>No aplica (RSYNC)</span>"
            return color_si_no(ok)

        at_ok = has_at
        at_home_ok = has_athome
        if kind == "btrfs":
            mode_label = "BTRFS"
        elif kind == "ext4":
            mode_label = "RSYNC"
        else:
            mode_label = "No compatible"

        info = (
            f"Distribución: {family}  |  "
            f"Raíz: {fstype} (modo {mode_label})  |  "
            f"Subvolumen @: {color_subvol(at_ok)}  |  "
            f"Subvolumen @home: {color_subvol(at_home_ok)}"
        )
        self.headline.setText(info)
        self.headline.setTextFormat(QtCore.Qt.TextFormat.RichText)

        # Btrfs exige @ y @home; ext4 usa RSYNC y no necesita subvolumenes.
        self.requirements_ok = storage_requirements_ok(
            kind, has_at, has_athome)
        self._storage_kind = kind

        # Semáforo inicial del paso de requisitos: verde si cumple, rojo si no.
        self.set_step_state(
            "requisitos", "done" if self.requirements_ok else "error")

        # Botón: siempre visible con texto "Iniciar"
        self.btn_start.setText("Iniciar")
        self.btn_start.setEnabled(self.requirements_ok)
        # Estilo sencillo, apariencia del sistema por defecto, sin colores extraños
        self.btn_start.setStyleSheet(
            "QPushButton { border: 2px solid #3498db; border-radius: 8px; padding: 6px 16px; font-weight: bold; }"
            f"QPushButton:disabled {{ border-color: #95a5a6; color: {_secondary_text(self)}; font-weight: normal; }}"
        )
        # Footer siempre visible
        self.footer.show()
        self.footer_label.setText("")

        # Aviso no bloqueante: se muestra cuando la ventana ya es visible.
        self._warning_message = None
        if not self.requirements_ok:
            if kind == "btrfs":
                self._warning_message = (
                    "La raíz es Btrfs pero no se detectaron los subvolúmenes "
                    "@ y @home.\n\n"
                    "El asistente necesita los subvolúmenes @ (raíz) y @home "
                    "(home) para poder ejecutarse. Revisa el particionado o "
                    "monta los subvolúmenes correctamente."
                )
            else:
                self._warning_message = (
                    f"El sistema de archivos de la raíz ({fstype}) no es "
                    "compatible.\n\n"
                    "El asistente solo admite Btrfs (con subvolúmenes @ y "
                    "@home) o ext4 (con Timeshift en modo RSYNC). No se puede "
                    "ejecutar en este sistema."
                )
            QtCore.QTimer.singleShot(0, self._show_startup_warning)

    def _show_startup_warning(self):
        if self._warning_message:
            QtWidgets.QMessageBox.warning(
                self, "Requisitos del sistema", self._warning_message)

    # ------------------------------------------------------------------ estados de paso
    def set_step_state(self, step_id, state):
        row = self.rows.get(step_id)
        if row:
            row.set_state(state)

    # ------------------------------------------------------------------ iniciar asistente
    def start_assistant(self):
        if self.busy:
            return
        self.busy = True
        self.btn_start.hide()
        self.btn_close.hide()
        self.btn_details.hide()

        # Ejecutar en hilo para no bloquear la UI
        self.worker = threading.Thread(target=self._run_all, daemon=True)
        self.worker.start()

    def _run_all(self):
        current = "requisitos"
        try:
            # Verifica de nuevo el sistema de archivos raiz antes de empezar
            kind, _btrfs_root, has_at, has_athome = detect_storage()
            if not storage_requirements_ok(kind, has_at, has_athome):
                if kind == "btrfs":
                    raise RuntimeError(
                        "La raíz es Btrfs pero faltan los subvolúmenes @ y @home.")
                raise RuntimeError(
                    "Sistema de archivos raíz no compatible (solo Btrfs con @ y "
                    "@home, o ext4).")
            use_btrfs = kind == "btrfs"
            mode_label = "BTRFS" if use_btrfs else "RSYNC"
            values = dict(self.values)
            values["btrfs_mode"] = use_btrfs

            # Paso 0: requisitos (solo deteccion, ya hecho)
            self._ui(lambda: self.set_step_state("requisitos", "done"))
            self._ui(lambda: self.progress.setValue(1))
            self._ui(lambda: self.headline.setText("Paso 1 de 4 · Instalar aplicaciones"))

            # Paso 1: instalacion
            current = "instalacion"
            self._ui(lambda: self.set_step_state("instalacion", "running"))
            install_packages(privileged=True)
            self._ui(lambda: self._log_installed_ok())
            self._ui(lambda: self.set_step_state("instalacion", "done"))
            self._ui(lambda: self.progress.setValue(2))

            if use_btrfs and not grub_btrfs_installed():
                self._ui(lambda: self.headline.setText("Paso 1 de 4 · Instalando grub-btrfs desde GitHub..."))
                install_grub_btrfs_from_github()
            self._ui(lambda: self.headline.setText(
                f"Paso 2 de 4 · Configurar Timeshift ({mode_label})"))

            # Paso 2: config timeshift
            current = "config_timeshift"
            self._ui(lambda: self.set_step_state("config_timeshift", "running"))
            write_timeshift_config(values)
            setup_cron_snapshot(values, privileged=True, grub_btrfs=use_btrfs)
            config_save(values)
            self._ui(lambda: self.set_step_state("config_timeshift", "done"))
            self._ui(lambda: self.progress.setValue(3))

            # Paso 3: config grub
            current = "config_grub"
            self._ui(lambda: self.set_step_state("config_grub", "running"))
            if use_btrfs:
                if not grub_btrfs_installed():
                    install_grub_btrfs_from_github()
                regenerate_grub(privileged=True)
            self._ui(lambda: self.set_step_state("config_grub", "done"))
            self._ui(lambda: self.progress.setValue(4))

            # Paso 4: final
            current = "final"
            self._ui(lambda: self.set_step_state("final", "done"))
            self._ui(lambda: self.progress.setValue(5))
            self._ui(lambda: self._finish_success())

        except Exception as exc:  # noqa: BLE001
            failed = current
            message = str(exc)
            self._ui(lambda: self._finish_error(message, failed))

    def _ui(self, func):
        """Ejecuta func en el hilo principal de Qt (seguro desde otros hilos)."""
        self._ui_call.emit(func)

    @QtSlot(object)
    def _run_ui_call(self, func):
        try:
            func()
        except Exception:
            traceback.print_exc()

    def _log_installed_ok(self):
        self.headline.setText("Paquetes y grub-btrfs instalados correctamente.")

    def _finish_success(self):
        self.headline.setText("● Asistente completado")
        success_color = "#34c759" if _is_dark_theme(self) else "#1e8449"
        self.headline.setStyleSheet(f"color: {success_color}; font-weight: 600;")
        self.footer_label.setText(
            "<span style='color:#34c759;'>●</span> "
            "El sistema esta listo para crear snapshots automaticos.")
        self.btn_start.hide()
        self.btn_details.show()
        self.btn_close.show()
        self.btn_close.setFocus()
        self.footer.show()
        self.busy = False

    def _finish_error(self, message, failed_step=None):
        # Marcar en rojo el paso que falló (semáforo)
        if failed_step:
            self.set_step_state(failed_step, "error")
        self.headline.setText("● No se pudo completar")
        dark = _is_dark_theme(self)
        headline_color = "#ff6b6b" if dark else "#c0392b"
        self.headline.setStyleSheet(f"color: {headline_color}; font-weight: 600;")
        footer_dot = "#ff6b6b" if dark else "#e74c3c"
        self.footer_label.setText(
            f"<span style='color:{footer_dot};'>●</span> {message}")
        self.btn_start.hide()
        self.btn_details.show()
        self.btn_close.show()
        self.btn_close.setFocus()
        self.footer.show()
        self.busy = False

    # ------------------------------------------------------------------ detalles
    def show_details(self):
        done = [s for s in self.rows if "#34c759" in self.rows[s].dot.styleSheet()]
        error = [s for s in self.rows if "#e74c3c" in self.rows[s].dot.styleSheet()]
        pending = [s for s in self.rows if s not in done and s not in error]

        dark = _is_dark_theme(self)
        muted = _secondary_text(self)
        done_color = "#34c759"
        error_color = "#ff6b6b" if dark else "#e74c3c"
        pending_color = "#f5c542"

        if error:
            headline = f"El asistente termino, pero {len(error)} parte(s) no se pudo completar."
            color = error_color
        elif pending:
            headline = "El asistente no llego a completarse."
            color = pending_color
        else:
            headline = "¡Todo ha ido bien!"
            color = done_color

        parts = [
            f"<h2 style='color:{color};'>{headline}</h2>",
            f"<p>Se completaron <b>{len(done)} de {len(self.steps)}</b> tareas.</p>",
        ]
        if pending:
            parts.append("<p>Algunas tareas no llegaron a ejecutarse.</p>")
        parts.append("<hr>")

        step_labels = dict((sid, lbl) for sid, lbl, _ in self.steps)
        for step_id, label, note in self.steps:
            dot_style = self.rows[step_id].dot.styleSheet()
            if "#34c759" in dot_style:
                status = "Correcto"
                status_color = done_color
                explanation = "Esta tarea termino correctamente."
            elif "#e74c3c" in dot_style:
                status = "No se pudo completar"
                status_color = error_color
                explanation = "Esta tarea no se pudo completar."
            else:
                status = "No se ejecuto"
                status_color = "#b8bec6"
                explanation = "Esta tarea no llego a ejecutarse."
            parts.append(
                "<p style='margin-bottom:2px;'>"
                f"<span style='color:{status_color};'>●</span> <b>{label}</b> "
                f"<span style='color:{status_color};'>— {status}</span></p>"
                f"<p style='margin-top:0px; color:{muted};'>{explanation}</p>"
            )

        parts.append("<hr>")
        parts.append(
            f"<p style='color:{muted};'>Recomendacion: reinicie el equipo y verifique "
            "que GRUB muestre las entradas de snapshots. Para restaurar el sistema "
            "desde un snapshot de la raiz suele ser necesario arrancar desde un "
            "entorno Live o desde una entrada de GRUB.</p>")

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

    # ------------------------------------------------------------------
    def closeEvent(self, event):
        if self.busy:
            QtWidgets.QMessageBox.warning(
                self, "Asistente en curso",
                "Espera a que termine antes de cerrar la ventana.")
            event.ignore()
        else:
            event.accept()


# ---------------------------------------------------------------------------
# Modo --root-run (ejecutado por pkexec)
# ---------------------------------------------------------------------------

def run_root_mode(values, dry=False):
    return root_run(values, dry=dry)


# ---------------------------------------------------------------------------
# Punto de entrada
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Asistente de preparacion de snapshots (Timeshift + Grub-Btrfs).")
    parser.add_argument("--root-run", action="store_true",
                        help="uso interno: ejecuta los pasos como root")
    parser.add_argument("--dry-run", action="store_true",
                        help="simula sin cambiar el sistema")
    parser.add_argument("--values", default="",
                        help="valores de configuracion en JSON (uso interno)")
    args = parser.parse_args()

    if args.root_run:
        values = {}
        if args.values:
            try:
                values = json.loads(args.values)
            except Exception:
                values = {}
        sys.exit(run_root_mode(values, dry=args.dry_run))

    if QtCore is None:
        print("ERROR: No se encontro PySide6 ni PyQt6.")
        print("Instalalo en Debian con: sudo apt install python3-pyqt6")
        print("O en Fedora con: sudo dnf install python3-pyqt6")
        sys.exit(1)

    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("Timeshift Restore Manager")
    window = AssistantWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
