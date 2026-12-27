#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Desinstalador de aplicaciones del menú (Qt / PySide6)
=====================================================

Muestra las aplicaciones que aparecen en el menú del sistema (leyendo los
archivos .desktop) con una casilla al lado de cada una. Se pueden marcar
varias y desinstalarlas todas de golpe.

Cómo funciona:
  * Cada entrada .desktop se asocia al paquete que la instaló usando el
    gestor de paquetes de la distribución (zypper, apt, dnf o pacman) o,
    si es una app Flatpak o Snap, su identificador.
  * Antes de desinstalar se simula la operación y se muestra exactamente
    qué paquetes se eliminarán, separando los seleccionados de las
    dependencias adicionales. Con una casilla se decide si se eliminan
    también las dependencias que ya no se usen.
  * La lista muestra el icono de cada aplicación y su origen. Las apps
    locales que no pertenecen a ningún paquete se clasifican además como
    AppImage, script, binario local, enlace o entrada de menú.
  * Para obtener permisos de administrador se usa `pkexec`, que muestra
    la ventana de autenticación del sistema (polkit).
  * Al desinstalar Flatpak y Snap se puede eliminar también lo que dejan
    atrás: datos de usuario (~/.var/app y ~/snap), overrides, permisos
    dinámicos y restos del sistema. En Snap se usa `--purge` para no guardar
    una instantánea; así la desinstalación no deja residuos.
  * La limpieza, sin permisos de administrador, solo elimina archivos
    regulares de ~/.cache que tengan más de siete días y muestra el tamaño
    aproximado liberado. También puede retirar accesos .desktop del usuario
    cuyo ejecutable local ya no existe y comprueba que hayan desaparecido.

Distribuciones soportadas:
    openSUSE/SUSE (zypper), Debian/Ubuntu y derivados (apt),
    Fedora/RHEL y derivados (dnf), Arch/Manjaro y derivados (pacman).
    Flatpak y Snap funcionan en cualquier distribución.

Requisitos:
    PySide6 (paquete de tu distribución o `pip install --user
    PySide6-Essentials`) y `pkexec` (polkit) para pedir permisos.
    Opcionalmente `flatpak` y, en distribuciones que lo ofrezcan, `snapd`.

  Si Qt se queja de que falta libgthread-2.0.so.0, instala la librería
  GLib de tu distribución (en openSUSE, el paquete libgthread-2_0-0).
  El programa también funciona sin ese paquete: crea automáticamente un
  enlace compatible en ~/.local/lib y se reinicia una vez.

Uso:
    python3 desinstalador.py            # abre la interfaz gráfica
    python3 desinstalador.py --x11      # fuerza X11 si Wayland da problemas
    python3 desinstalador.py --listar   # lista apps y paquetes por consola
"""

from __future__ import annotations

import argparse
import configparser
import glob
import locale
import os
import queue
import re
import select
import shlex
import shutil
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Optional

def _prepare_qt_runtime() -> None:
    """Compatibilidad con sistemas donde falta libgthread-2.0.so.0.

    Los wheels de Qt enlazan con esa librería, que en openSUSE viene en el
    paquete libgthread-2_0-0. Si no está, creamos un enlace a libglib en
    ~/.local/lib y reiniciamos el proceso con LD_LIBRARY_PATH para que Qt
    pueda cargarse. Si la librería ya existe, la función no hace nada.
    """
    import ctypes

    try:
        ctypes.CDLL("libgthread-2.0.so.0")
        return
    except OSError:
        pass

    if os.environ.get("_DESINSTALADOR_REEXEC") == "1":
        return

    glib = None
    candidates = [
        "/usr/lib64/libglib-2.0.so.0",
        "/lib64/libglib-2.0.so.0",
        "/usr/lib/libglib-2.0.so.0",
        "/lib/libglib-2.0.so.0",
    ]
    # Debian/Ubuntu y otros usan rutas multiarquitectura.
    candidates += sorted(glob.glob("/usr/lib/*-linux-gnu/libglib-2.0.so.0"))
    candidates += sorted(glob.glob("/lib/*-linux-gnu/libglib-2.0.so.0"))
    for candidate in candidates:
        if os.path.isfile(candidate):
            glib = candidate
            break
    if glib is None:
        return

    local_lib = os.path.join(os.path.expanduser("~"), ".local", "lib")
    link = os.path.join(local_lib, "libgthread-2.0.so.0")
    try:
        os.makedirs(local_lib, exist_ok=True)
        if os.path.islink(link):
            if not os.path.exists(os.path.realpath(link)):
                os.unlink(link)
                os.symlink(glib, link)
        elif not os.path.exists(link):
            os.symlink(glib, link)
    except OSError:
        return

    env = os.environ.copy()
    env["_DESINSTALADOR_REEXEC"] = "1"
    previous = env.get("LD_LIBRARY_PATH", "")
    env["LD_LIBRARY_PATH"] = local_lib + (":" + previous if previous else "")
    try:
        os.execve(sys.executable, [sys.executable] + sys.argv, env)
    except OSError:
        pass


_prepare_qt_runtime()

try:
    from PySide6.QtCore import QSize, Qt, QTimer, Signal
    from PySide6.QtGui import QColor, QFontDatabase, QIcon, QKeySequence, QShortcut
    from PySide6.QtWidgets import (
        QAbstractItemView,
        QApplication,
        QCheckBox,
        QComboBox,
        QDialog,
        QDialogButtonBox,
        QFrame,
        QHBoxLayout,
        QHeaderView,
        QLabel,
        QLineEdit,
        QMainWindow,
        QMessageBox,
        QPlainTextEdit,
        QProgressBar,
        QPushButton,
        QStyle,
        QTreeWidget,
        QTreeWidgetItem,
        QVBoxLayout,
        QWidget,
    )
except ImportError:  # pragma: no cover
    print(
        "Falta el módulo de Qt para Python (PySide6).\n\n"
        "Instálalo según tu distribución:\n"
        "    openSUSE:        sudo zypper install python313-pyside6\n"
        "    Debian/Ubuntu:   sudo apt install python3-pyside6.qtwidgets\n"
        "    Fedora/RHEL:     sudo dnf install python3-pyside6\n"
        "    Arch/Manjaro:    sudo pacman -S pyside6\n"
        "  o, sin permisos de root:\n"
        "    python3 -m pip install --user PySide6-Essentials\n\n"
        "Si el error menciona libgthread-2.0.so.0, instala la librería GLib\n"
        "de desarrollo de tu distribución (en openSUSE: libgthread-2_0-0).\n",
        file=sys.stderr,
    )
    raise SystemExit(1)


APP_TITLE = "Desinstalador de aplicaciones"

# Carpetas de donde se leen las entradas del menú, en orden de prioridad.
# La primera aparición de un mismo archivo .desktop gana (las del usuario
# sobrescriben a las del sistema).
SOURCE_DIRS = (
    ("flatpak-user", os.path.expanduser("~/.local/share/flatpak/exports/share/applications")),
    ("user", os.path.expanduser("~/.local/share/applications")),
    ("flatpak-system", "/var/lib/flatpak/exports/share/applications"),
    ("snap", "/var/lib/snapd/desktop/applications"),
    ("system-local", "/usr/local/share/applications"),
    ("system", "/usr/share/applications"),
)

# Etiquetas de origen que se muestran en la lista. El origen "system"
# se etiqueta con el nombre del gestor detectado (zypper, apt, dnf...).
ORIGIN_LABELS = {
    "flatpak": "Flatpak",
    "snap": "Snap",
    "local": "Local",
}

# Carpetas donde buscar iconos que no estén en el tema activo.
ICON_SEARCH_DIRS = (
    "/usr/share/icons",
    "/usr/local/share/icons",
    os.path.expanduser("~/.local/share/icons"),
    "/var/lib/flatpak/exports/share/icons",
    os.path.expanduser("~/.local/share/flatpak/exports/share/icons"),
    "/usr/share/pixmaps",
    "/var/lib/snapd/desktop/icons",
)

# Paquetes que nunca se deben desinstalar desde aquí: romperían el sistema.
PROTECTED_PACKAGES = re.compile(
    r"""^(
        glibc | glibc-[a-z0-9-]+ | libc6 | libc | systemd | systemd-[a-z0-9-]+ |
        rpm | rpm-[a-z0-9-]+ | zypper | libzypp[0-9]* |
        dnf | dnf-[a-z0-9-]+ | apt | apt-[a-z0-9-]+ | dpkg | dpkg-[a-z0-9-]+ |
        pacman | pacman-[a-z0-9-]+ | flatpak | snapd |
        bash | coreutils | filesystem | base | base-files | base-devel |
        sudo | polkit | init | sysvinit | sysvinit-utils |
        kernel | kernel-[a-z0-9-]+ | linux | linux-[a-z0-9-]+ |
        linux-image-[a-z0-9.-]+ |
        grub2? | grub-[a-z0-9-]+ | patterns-[a-z0-9-]+ |
        plasma6-workspace | plasma6-desktop | plasma6-session |
        plasma-desktop | plasma-workspace | kwin6? | kwin-[a-z0-9-]+ |
        sddm | gdm | gnome-shell | xdg-desktop-portal[a-z0-9-]* |
        python3 | python313-base | python313-pyside6 | libgtk-3-0 | gtk3
    )$""",
    re.IGNORECASE | re.VERBOSE,
)

# Nombres de ejecutables demasiado genéricos: no sirven para deducir el
# paquete de una aplicación (p. ej. Exec=sh -c ...).
GENERIC_EXECUTABLES = {
    "sh", "bash", "dash", "env", "python", "python3", "perl", "ruby",
    "java", "wine", "mono", "node", "xdg-open",
}

# Intérpretes que pueden aparecer en la línea Exec de una app local.
INTERPRETER_LABELS = {
    "sh": "Shell",
    "bash": "Shell",
    "dash": "Shell",
    "zsh": "Shell",
    "fish": "Shell",
    "python": "Python",
    "python3": "Python",
    "perl": "Perl",
    "ruby": "Ruby",
    "node": "Node.js",
    "java": "Java",
    "mono": "Mono",
    "wine": "Wine",
}

SYSTEM_PREFIXES = ("/usr/", "/opt/", "/bin/", "/sbin/", "/var/lib/flatpak/")


# ---------------------------------------------------------------------------
# Gestores de paquetes (multi-distribución)
# ---------------------------------------------------------------------------

class PackageBackend:
    """Interfaz común de los gestores de paquetes del sistema."""

    label = "sistema"
    preview_needs_root = False

    @property
    def origin_label(self) -> str:
        return f"Sistema ({self.label})"

    def owner(self, path: str) -> Optional[str]:
        """Paquete instalado que contiene el archivo indicado."""
        raise NotImplementedError

    def remove_command(self, packages: list, clean_deps: bool) -> list:
        raise NotImplementedError

    def preview_command(self, packages: list, clean_deps: bool) -> Optional[list]:
        """Comando que simula la desinstalación (sin cambios reales)."""
        return None

    def parse_preview(self, output: str) -> list:
        """Extrae los nombres de paquete de la salida de simulación."""
        return []


class RpmBackend(PackageBackend):
    """Base para sistemas basados en RPM (zypper y dnf)."""

    def owner(self, path: str) -> Optional[str]:
        environment = os.environ.copy()
        environment["LC_ALL"] = "C"
        try:
            proc = subprocess.run(
                ["rpm", "-qf", "--qf", "%{NAME}\n", path],
                capture_output=True,
                text=True,
                timeout=20,
                env=environment,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None
        for line in proc.stdout.splitlines():
            line = line.strip()
            if line and "not owned" not in line.lower():
                return line.split()[0]
        return None


class ZypperBackend(RpmBackend):
    label = "zypper"
    preview_needs_root = True

    def remove_command(self, packages: list, clean_deps: bool) -> list:
        command = ["zypper", "--non-interactive", "--no-color", "remove"]
        if clean_deps:
            command.append("--clean-deps")
        return command + packages

    def preview_command(self, packages: list, clean_deps: bool) -> Optional[list]:
        command = ["zypper", "--non-interactive", "--no-color", "remove", "--dry-run"]
        if clean_deps:
            command.append("--clean-deps")
        return command + packages

    def parse_preview(self, output: str) -> list:
        names = []
        lines = output.splitlines()
        for index, line in enumerate(lines):
            if re.search(
                r"The following .*\b(?:are|is) going to be REMOVED",
                line,
                re.IGNORECASE,
            ):
                for extra in lines[index + 1:]:
                    stripped = extra.strip()
                    if not stripped:
                        break
                    if re.match(r"^\d+ \w+ to remove", stripped, re.IGNORECASE):
                        break
                    names.extend(stripped.split())
                break
        return names


class DnfBackend(RpmBackend):
    label = "dnf"
    preview_needs_root = True

    def _clean_option(self, clean_deps: bool) -> str:
        return "--setopt=clean_requirements_on_remove=" + (
            "True" if clean_deps else "False"
        )

    def remove_command(self, packages: list, clean_deps: bool) -> list:
        return ["dnf", "remove", "-y", self._clean_option(clean_deps)] + packages

    def preview_command(self, packages: list, clean_deps: bool) -> Optional[list]:
        return (
            ["dnf", "-q", "remove", "--assumeno", self._clean_option(clean_deps)]
            + packages
        )

    def parse_preview(self, output: str) -> list:
        names = []
        in_section = False
        architectures = (
            "x86_64|i686|i586|noarch|aarch64|ppc64le|s390x|armv7hl|armv6hl"
        )
        for line in output.splitlines():
            stripped = line.strip()
            if stripped in (
                "Removing:",
                "Removing dependent packages:",
                "Removing unused dependencies:",
            ):
                in_section = True
                continue
            if not stripped:
                in_section = False
                continue
            if in_section:
                token = stripped.split()[0]
                if token == "Package":
                    continue
                match = re.match(rf"^(.+)\.({architectures})$", token)
                names.append(match.group(1) if match else token)
        return names


class AptBackend(PackageBackend):
    label = "apt"

    def owner(self, path: str) -> Optional[str]:
        environment = os.environ.copy()
        environment["LC_ALL"] = "C"
        try:
            proc = subprocess.run(
                ["dpkg-query", "-S", path],
                capture_output=True,
                text=True,
                timeout=20,
                env=environment,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None
        for line in proc.stdout.splitlines():
            owner_part, separator, file_part = line.partition(": ")
            if not separator or file_part.strip() != path:
                continue
            name = owner_part.split(",")[0].strip()
            # dpkg puede añadir la arquitectura (libfoo:amd64); apt la acepta,
            # pero la simulación devuelve el nombre sin arquitectura.
            return name.split(":")[0]
        return None

    def remove_command(self, packages: list, clean_deps: bool) -> list:
        command = ["apt-get", "remove"]
        if clean_deps:
            command.append("--auto-remove")
        return command + ["-y"] + packages

    def preview_command(self, packages: list, clean_deps: bool) -> Optional[list]:
        command = ["apt-get", "-s", "remove"]
        if clean_deps:
            command.append("--auto-remove")
        return command + ["-y"] + packages

    def parse_preview(self, output: str) -> list:
        names = []
        for line in output.splitlines():
            if line.startswith("Remv "):
                parts = line.split()
                if len(parts) > 1:
                    names.append(parts[1].split(":")[0])
        return names


class PacmanBackend(PackageBackend):
    label = "pacman"

    def owner(self, path: str) -> Optional[str]:
        environment = os.environ.copy()
        environment["LC_ALL"] = "C"
        try:
            proc = subprocess.run(
                ["pacman", "-Qoq", path],
                capture_output=True,
                text=True,
                timeout=20,
                env=environment,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None
        lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        return lines[0] if lines else None

    def remove_command(self, packages: list, clean_deps: bool) -> list:
        operation = "-Rs" if clean_deps else "-R"
        return ["pacman", operation, "--noconfirm"] + packages

    def preview_command(self, packages: list, clean_deps: bool) -> Optional[list]:
        operation = "-Rs" if clean_deps else "-R"
        return ["pacman", operation, "--print", "--noconfirm"] + packages

    def parse_preview(self, output: str) -> list:
        tokens = []
        collecting = False
        for line in output.splitlines():
            if line.startswith("Packages ("):
                collecting = True
                if ")" in line:
                    tokens.extend(line.split(")", 1)[1].split())
                continue
            if collecting:
                stripped = line.strip()
                if not stripped or stripped.startswith("Total "):
                    break
                tokens.extend(stripped.split())
        if not tokens:
            # Algunas versiones de pacman con --print escriben solo la lista
            # de objetivos, un nombre-version-release por línea.
            tokens = [
                line.strip()
                for line in output.splitlines()
                if re.match(r"^\S+-[^-]+-[^-]+$", line.strip())
            ]
        names = []
        for token in tokens:
            # Formato de pacman: nombre-version-release
            match = re.match(r"^(.+)-[^-]+-[^-]+$", token)
            names.append(match.group(1) if match else token)
        return names


def _os_release() -> dict:
    data = {}
    try:
        with open("/etc/os-release", "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if "=" in line:
                    key, value = line.rstrip("\n").split("=", 1)
                    data[key] = value.strip('"')
    except OSError:
        pass
    return data


def detect_backend() -> Optional[PackageBackend]:
    """Detecta el gestor de paquetes de la distribución."""
    info = _os_release()
    identifiers = f"{info.get('ID', '')} {info.get('ID_LIKE', '')}".lower()

    if ("opensuse" in identifiers or "suse" in identifiers) and shutil.which("zypper"):
        return ZypperBackend()
    if ("debian" in identifiers or "ubuntu" in identifiers) and shutil.which("apt-get"):
        return AptBackend()
    if ("fedora" in identifiers or "rhel" in identifiers or "centos" in identifiers) and shutil.which("dnf"):
        return DnfBackend()
    if ("arch" in identifiers or "manjaro" in identifiers) and shutil.which("pacman"):
        return PacmanBackend()

    # Respaldo: elegir por herramientas disponibles.
    candidates = (
        (ZypperBackend, ("zypper", "rpm")),
        (AptBackend, ("apt-get", "dpkg-query")),
        (DnfBackend, ("dnf", "rpm")),
        (PacmanBackend, ("pacman",)),
    )
    for backend_class, tools in candidates:
        if all(shutil.which(tool) for tool in tools):
            return backend_class()
    return None


BACKEND = detect_backend()


def system_origin_label() -> str:
    return BACKEND.origin_label if BACKEND else "Sistema"


@dataclass
class AppEntry:
    """Una aplicación visible en el menú."""

    name: str
    desktop_id: str
    path: str
    exec_line: str
    source: str                      # system | flatpak | snap | local
    package: Optional[str] = None
    scope: str = "system"            # system | user (solo Flatpak)
    icon: str = ""
    tags: list = field(default_factory=list)
    local_kind: str = ""             # AppImage | Script (Python) | Binario local...
    local_target: str = ""           # ejecutable de una aplicación local
    local_files: list = field(default_factory=list)  # archivos que se borrarían

    @property
    def search_blob(self) -> str:
        return (
            f"{self.name} {self.package or ''} {self.desktop_id} "
            f"{self.local_kind}"
        ).casefold()

    @property
    def origin_group(self) -> str:
        if self.source in ("flatpak", "snap"):
            return self.source
        if self.source == "system":
            return "system"
        return "local"

    @property
    def origin(self) -> str:
        if self.origin_group == "system":
            return system_origin_label()
        if self.origin_group == "local" and self.local_kind:
            return f"Local · {self.local_kind}"
        return ORIGIN_LABELS[self.origin_group]

    @property
    def origin_detail(self) -> str:
        if self.source == "flatpak":
            scope = "usuario" if self.scope == "user" else "sistema"
            return f"Flatpak ({scope})"
        return self.origin

    @property
    def detail(self) -> str:
        if self.package:
            return f"{self.origin_detail} · {self.package}"
        text = "Entrada local · no gestionada por el gestor de paquetes"
        if self.local_kind:
            text = (
                f"Local · {self.local_kind} · no gestionada por el gestor "
                "de paquetes"
            )
        if self.local_target:
            text += f"\nEjecutable: {self.local_target}"
        return text


# ---------------------------------------------------------------------------
# Lectura de archivos .desktop
# ---------------------------------------------------------------------------

def _localized(parser: configparser.RawConfigParser, key: str) -> str:
    """Devuelve el valor traducido si existe (Name[es], Name[es_ES]...)."""
    section = parser["Desktop Entry"]
    try:
        lang = (locale.getlocale()[0] or "").split(".")[0]
    except Exception:
        lang = ""
    candidates = []
    if lang:
        candidates.append(f"{key}[{lang}]")
        candidates.append(f"{key}[{lang.split('_')[0]}]")
    candidates.append(key)
    for candidate in candidates:
        value = section.get(candidate)
        if value and value.strip():
            return value.strip()
    return ""


def parse_desktop_file(path: str) -> Optional[AppEntry]:
    """Convierte un archivo .desktop en AppEntry, o None si no debe mostrarse."""
    parser = configparser.RawConfigParser(strict=False, delimiters=("=",))
    parser.optionxform = str  # conserva las mayúsculas de las claves
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            parser.read_file(handle)
    except (OSError, configparser.Error):
        return None

    if not parser.has_section("Desktop Entry"):
        return None
    section = parser["Desktop Entry"]

    def get(key: str) -> str:
        return (section.get(key) or "").strip()

    if get("Type") != "Application":
        return None
    if get("Hidden").casefold() == "true" or get("NoDisplay").casefold() == "true":
        return None

    try_exec = get("TryExec")
    if try_exec:
        try_exec_path = try_exec if os.path.isabs(try_exec) else shutil.which(try_exec)
        if not try_exec_path or not os.path.isfile(try_exec_path) or not os.access(
            try_exec_path, os.X_OK
        ):
            return None

    name = _localized(parser, "Name")
    exec_line = get("Exec")
    if not name or not exec_line:
        return None

    tags = []
    if get("X-AppImage-Version") or get("X-AppImage-Name"):
        tags.append("appimage")

    return AppEntry(
        name=name,
        desktop_id=os.path.basename(path),
        path=path,
        exec_line=exec_line,
        source="local",
        icon=get("Icon"),
        tags=tags,
    )


# ---------------------------------------------------------------------------
# Asociación con paquetes
# ---------------------------------------------------------------------------

def package_owner(path: str) -> Optional[str]:
    """Paquete del sistema que contiene `path`, según el gestor detectado."""
    return BACKEND.owner(path) if BACKEND else None


def binary_from_exec(exec_line: str) -> Optional[str]:
    """Extrae el ejecutable de la línea Exec y lo resuelve en el sistema."""
    try:
        parts = shlex.split(exec_line)
    except ValueError:
        parts = exec_line.split()
    if not parts:
        return None

    for token in parts:
        # Salta variables de entorno (FOO=bar) y opciones sueltas.
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", token):
            continue
        if token.startswith("-"):
            continue
        base = os.path.basename(token)
        if base in GENERIC_EXECUTABLES or re.fullmatch(r"python(\d+(\.\d+)?)?", base):
            return None
        candidate = token if os.path.isabs(token) else shutil.which(token)
        if not candidate:
            continue
        candidate = os.path.realpath(candidate)
        if candidate.startswith(SYSTEM_PREFIXES) and os.path.isfile(candidate):
            return candidate
        return None
    return None


def _exec_arguments(exec_line: str) -> list:
    """Tokens de Exec sin variables de entorno ni códigos de campo (%U...)."""
    try:
        parts = shlex.split(exec_line)
    except ValueError:
        parts = exec_line.split()
    tokens = []
    for token in parts:
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", token):
            continue
        if re.fullmatch(r"%[a-zA-Z]", token):
            continue
        tokens.append(token)
    return tokens


def _interpreter_label(name: str) -> str:
    """Etiqueta legible para un intérprete (Python, Java, Wine...)."""
    if name in ("Java", "Wine", "Mono", "Node.js"):
        return name
    return f"Script ({name})"


def _shebang_interpreter(line: str) -> str:
    """Intérprete de una línea #!, resolviendo el envoltorio /usr/bin/env."""
    parts = line[2:].strip().split()
    if not parts:
        return ""
    name = os.path.basename(parts[0])
    if name == "env":
        rest = [part for part in parts[1:] if not part.startswith("-")]
        name = os.path.basename(rest[0]) if rest else ""
    # python3.13, python3, python2... -> python
    return re.sub(r"[\d.]+$", "", name)


def _describe_executable(path: str) -> str:
    """Tipo de archivo de un ejecutable local."""
    if path.lower().endswith(".appimage"):
        return "AppImage"
    real = os.path.realpath(path)
    if real.lower().endswith(".appimage"):
        return "AppImage"
    if not os.path.exists(real):
        return "Enlace roto" if os.path.islink(path) else "Ejecutable no encontrado"

    try:
        with open(real, "rb") as handle:
            head = handle.read(64)
    except OSError:
        return "Archivo local"

    # AppImage tipo 2: es un ELF con la firma "AI\x02" en el byte 8.
    if head[:4] == b"\x7fELF" and head[8:11] == b"AI\x02":
        return "AppImage"
    if head.startswith(b"#!"):
        line = head.split(b"\n", 1)[0].decode("utf-8", "replace").strip()
        label = INTERPRETER_LABELS.get(_shebang_interpreter(line))
        return _interpreter_label(label) if label else "Script"
    if head.startswith(b"\x7fELF"):
        return "Binario local"
    return "Archivo ejecutable"


def inspect_local(exec_line: str) -> tuple:
    """Clasifica una app local y devuelve (tipo, ruta del ejecutable)."""
    tokens = _exec_arguments(exec_line)
    interpreter = None
    target = ""

    for index, token in enumerate(tokens):
        if token.startswith("-"):
            continue
        name = os.path.basename(token)
        if name == "env":  # envoltorio: el programa real es el siguiente
            continue
        normalized = re.sub(r"[\d.]+$", "", name)
        if normalized in INTERPRETER_LABELS:
            interpreter = INTERPRETER_LABELS[normalized]
            # Busca el archivo que ejecuta el intérprete (script, .jar...).
            for extra in tokens[index + 1:]:
                if extra.startswith("-"):
                    continue
                candidate = extra if os.path.isabs(extra) else shutil.which(extra)
                if candidate and os.path.isfile(candidate):
                    target = candidate
                    break
            break
        if os.path.isabs(token):
            target = token
            break
        resolved = shutil.which(token) if token else None
        if resolved:
            target = resolved
        break

    if target:
        kind = _describe_executable(target)
        if interpreter and kind in ("Archivo ejecutable", "Archivo local", "Script"):
            kind = _interpreter_label(interpreter)
        return kind, target
    if interpreter:
        return _interpreter_label(interpreter), ""
    return "Entrada de menú", ""


def _is_inside(path: str, directory: str) -> bool:
    """True si `path` está dentro de `directory` (sin resolver enlaces)."""
    try:
        path = os.path.abspath(path)
        directory = os.path.abspath(directory)
        return os.path.commonpath([path, directory]) == directory
    except (ValueError, OSError):
        return False


def local_deletion_targets(entry) -> list:
    """Archivos que se pueden borrar de una app local.

    Devuelve el programa y, si está en la carpeta personal, la entrada del
    menú. Solo se permiten rutas dentro del HOME del usuario: así nunca se
    toca nada del sistema ni de otro usuario. Si el programa es un enlace,
    se borra el enlace, no su destino.
    """
    if entry.source != "local":
        return []

    if not entry.local_target:
        desktop = os.path.abspath(entry.path)
        user_apps = os.path.abspath(
            os.path.expanduser("~/.local/share/applications")
        )
        if _is_inside(desktop, user_apps) and os.path.lexists(desktop):
            return [desktop]
        return []

    home = os.path.expanduser("~")
    program = os.path.abspath(entry.local_target)
    targets = []

    if _is_inside(program, home):
        if os.path.islink(program):
            targets.append(program)
        elif os.path.isfile(program) and _is_inside(os.path.realpath(program), home):
            targets.append(program)
        elif not os.path.lexists(program):
            # Un lanzador del usuario cuyo ejecutable ya no existe es un
            # residuo seguro de retirar, aunque no quede programa que borrar.
            desktop = os.path.abspath(entry.path)
            user_apps = os.path.abspath(
                os.path.expanduser("~/.local/share/applications")
            )
            try:
                desktop_info = os.lstat(desktop)
            except OSError:
                return []
            if (
                _is_inside(desktop, user_apps)
                and stat.S_ISREG(desktop_info.st_mode)
                and desktop_info.st_uid == os.getuid()
            ):
                targets.append(desktop)
            return targets

    if not targets:
        # Sin un programa real que borrar no se ofrece la acción.
        return []

    desktop = os.path.abspath(entry.path)
    user_apps = os.path.abspath(os.path.expanduser("~/.local/share/applications"))
    try:
        desktop_info = os.lstat(desktop)
    except OSError:
        desktop_info = None
    if (
        desktop_info
        and _is_inside(desktop, user_apps)
        and stat.S_ISREG(desktop_info.st_mode)
        and desktop_info.st_uid == os.getuid()
    ):
        targets.append(desktop)

    unique = []
    for path in targets:
        if path not in unique:
            unique.append(path)
    return unique


def _detect_flatpak_or_snap_from_exec(entry: AppEntry) -> Optional[tuple]:
    """Detecta si una entrada .desktop (p. ej. editada en ~/.local/share/applications)
    lanza una aplicación Flatpak o Snap. Devuelve (source, package, scope) o None."""
    if not entry.exec_line:
        return None
    try:
        tokens = shlex.split(entry.exec_line)
    except ValueError:
        tokens = entry.exec_line.split()
    if not tokens:
        return None

    # Saltar `env VAR=val ...` si aparece al principio.
    idx = 0
    if os.path.basename(tokens[0]) == "env":
        idx = 1
        while idx < len(tokens) and "=" in tokens[idx] and not tokens[idx].startswith("-"):
            idx += 1
    if idx >= len(tokens):
        return None

    cmd = os.path.basename(tokens[idx])
    rest = tokens[idx + 1 :]

    if cmd == "flatpak" and "run" in rest:
        run_idx = rest.index("run")
        app_id = None
        for arg in rest[run_idx + 1 :]:
            if arg.startswith("-"):
                continue
            if _valid_flatpak_id(arg):
                app_id = arg
            break
        if not app_id and entry.desktop_id.endswith(".desktop"):
            candidate = entry.desktop_id[: -len(".desktop")]
            if _valid_flatpak_id(candidate):
                app_id = candidate
        if app_id:
            user_desktop = os.path.expanduser(
                f"~/.local/share/flatpak/exports/share/applications/{app_id}.desktop"
            )
            scope = "user" if os.path.exists(user_desktop) else "system"
            return ("flatpak", app_id, scope)

    if cmd == "snap" and "run" in rest:
        run_idx = rest.index("run")
        for arg in rest[run_idx + 1 :]:
            if arg.startswith("-"):
                continue
            snap_name = arg.split(".", 1)[0]
            if _valid_snap_name(snap_name):
                return ("snap", snap_name, "system")
            break

    if tokens[idx].startswith("/snap/bin/"):
        snap_bin = os.path.basename(tokens[idx])
        snap_name = snap_bin.split(".", 1)[0]
        if _valid_snap_name(snap_name):
            return ("snap", snap_name, "system")

    return None


def resolve_packages(entries: list) -> None:
    """Completa `package`/`source`/`scope` de cada entrada."""
    candidate_paths = [
        entry.path
        for entry in entries
        if entry.source in ("system", "system-local", "user")
    ]
    owners = {}

    unique_paths = sorted(set(candidate_paths))
    if unique_paths and BACKEND is not None:
        workers = min(16, max(4, (os.cpu_count() or 4) * 2))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for path, owner in zip(unique_paths, pool.map(package_owner, unique_paths)):
                owners[path] = owner

    fallback_cache = {}
    for entry in entries:
        if entry.source.startswith("flatpak"):
            entry.scope = "user" if entry.source == "flatpak-user" else "system"
            entry.source = "flatpak"
            entry.package = entry.desktop_id[: -len(".desktop")]
            continue

        if entry.source == "snap":
            # Los .desktop de Snap se llaman <snap>_<app>.desktop
            entry.package = entry.desktop_id.split("_", 1)[0]
            entry.scope = "system"
            continue

        detected = _detect_flatpak_or_snap_from_exec(entry)
        if detected is not None:
            entry.source, entry.package, entry.scope = detected
            continue

        package = owners.get(entry.path)
        if not package:
            # Segundo intento: paquete dueño del ejecutable.
            binary = binary_from_exec(entry.exec_line)
            if binary:
                if binary not in fallback_cache:
                    fallback_cache[binary] = package_owner(binary)
                package = fallback_cache[binary]

        if package:
            entry.package = package
            entry.source = "system"
        else:
            entry.package = None
            entry.source = "local"
            kind, target = inspect_local(entry.exec_line)
            if "appimage" in entry.tags:
                kind = "AppImage"
            entry.local_kind = kind
            entry.local_target = target
            entry.local_files = local_deletion_targets(entry)


def scan_applications() -> list:
    """Lee todos los menús y devuelve las aplicaciones ordenadas por nombre."""
    found = {}
    seen = set()
    for source, directory in SOURCE_DIRS:
        if not os.path.isdir(directory):
            continue
        try:
            filenames = sorted(os.listdir(directory))
        except OSError:
            continue
        for filename in filenames:
            if not filename.endswith(".desktop") or filename in seen:
                continue
            # Incluso un override oculto o inválido del usuario debe impedir
            # que reaparezca la entrada del sistema con el mismo ID.
            seen.add(filename)
            entry = parse_desktop_file(os.path.join(directory, filename))
            if entry is None:
                continue
            entry.source = source
            found[filename] = entry

    entries = list(found.values())
    resolve_packages(entries)
    entries.sort(key=lambda item: (item.name.casefold(), item.desktop_id))
    return entries


# ---------------------------------------------------------------------------
# Ejecución de comandos
# ---------------------------------------------------------------------------

def privileged(command: list) -> Optional[list]:
    """Prefija el comando con pkexec si no somos root."""
    if os.geteuid() == 0:
        return command
    pkexec = shutil.which("pkexec")
    if not pkexec:
        return None
    return [pkexec] + command


CACHE_CLEANUP_AGE_SECONDS = 7 * 24 * 60 * 60


def _cache_root() -> str:
    return os.path.abspath(os.path.expanduser("~/.cache"))


def _is_within(path: str, root: str) -> bool:
    try:
        return os.path.commonpath((os.path.abspath(path), root)) == root
    except (ValueError, OSError):
        return False


def find_cache_cleanup_candidates():
    """Encuentra archivos regulares antiguos en la caché del usuario."""
    root = _cache_root()
    errors = []
    candidates = []
    try:
        root_info = os.lstat(root)
    except FileNotFoundError:
        return candidates, errors
    except OSError as exc:
        return candidates, [f"{root}: {exc}"]
    if not stat.S_ISDIR(root_info.st_mode) or root_info.st_uid != os.getuid():
        return candidates, [f"No se limpiará la ruta de caché no segura: {root}"]

    uid = os.getuid()
    root_device = root_info.st_dev
    cutoff = time.time() - CACHE_CLEANUP_AGE_SECONDS

    def onerror(error):
        errors.append(str(error))

    for current, dirs, files in os.walk(root, topdown=True, followlinks=False, onerror=onerror):
        safe_dirs = []
        for name in dirs:
            path = os.path.join(current, name)
            try:
                info = os.lstat(path)
            except FileNotFoundError:
                continue
            except OSError as exc:
                errors.append(f"{path}: {exc}")
                continue
            if stat.S_ISDIR(info.st_mode) and info.st_dev == root_device:
                safe_dirs.append(name)
        dirs[:] = safe_dirs
        for name in files:
            path = os.path.join(current, name)
            if not _is_within(path, root):
                continue
            try:
                info = os.lstat(path)
            except FileNotFoundError:
                continue
            except OSError as exc:
                errors.append(f"{path}: {exc}")
                continue
            if (
                stat.S_ISREG(info.st_mode)
                and info.st_uid == uid
                and info.st_dev == root_device
                and info.st_mtime < cutoff
            ):
                candidates.append((path, info.st_size))
    return candidates, errors


def clean_cache_candidates(candidates):
    """Elimina solo los archivos candidatos que sigan siendo seguros."""
    root = _cache_root()
    uid = os.getuid()
    try:
        root_info = os.lstat(root)
    except FileNotFoundError:
        return 0, 0, []
    except OSError as exc:
        return 0, 0, [f"{root}: {exc}"]
    if not stat.S_ISDIR(root_info.st_mode) or root_info.st_uid != uid:
        return 0, 0, [f"No se limpiará la ruta de caché no segura: {root}"]
    cutoff = time.time() - CACHE_CLEANUP_AGE_SECONDS
    removed_bytes = 0
    removed_count = 0
    errors = []
    for path, _scanned_size in candidates:
        if not _is_within(path, root):
            errors.append(f"Ruta fuera de la caché omitida: {path}")
            continue
        try:
            info = os.lstat(path)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != uid
                or info.st_dev != root_info.st_dev
                or info.st_mtime >= cutoff
            ):
                continue
            os.unlink(path)
            removed_bytes += info.st_size
            removed_count += 1
        except FileNotFoundError:
            continue
        except OSError as exc:
            errors.append(f"{path}: {exc}")
    return removed_bytes, removed_count, errors


def find_orphaned_launcher_candidates():
    """Encuentra lanzadores del usuario cuyo ejecutable local ya no existe."""
    user_apps = os.path.abspath(os.path.expanduser("~/.local/share/applications"))
    try:
        root_info = os.lstat(user_apps)
    except FileNotFoundError:
        return [], []
    except OSError as exc:
        return [], [f"{user_apps}: {exc}"]
    if not stat.S_ISDIR(root_info.st_mode) or root_info.st_uid != os.getuid():
        return [], [f"No se revisará la carpeta de lanzadores no segura: {user_apps}"]

    candidates = []
    errors = []
    for entry in scan_applications():
        desktop = os.path.abspath(entry.path)
        if (
            entry.source != "local"
            or not entry.local_target
            or os.path.exists(entry.local_target)
            or not _is_within(desktop, user_apps)
        ):
            continue
        try:
            info = os.lstat(desktop)
        except FileNotFoundError:
            continue
        except OSError as exc:
            errors.append(f"{desktop}: {exc}")
            continue
        if (
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and info.st_dev == root_info.st_dev
        ):
            candidates.append((entry.name, desktop, entry.local_target))
    return candidates, errors


def remove_orphaned_launchers(paths):
    """Borra solo lanzadores confirmados bajo ~/.local/share/applications."""
    user_apps = os.path.abspath(os.path.expanduser("~/.local/share/applications"))
    try:
        root_info = os.lstat(user_apps)
    except FileNotFoundError:
        return 0, [], []
    except OSError as exc:
        return 0, [str(exc)], []
    if not stat.S_ISDIR(root_info.st_mode) or root_info.st_uid != os.getuid():
        return 0, [f"No se limpiará la carpeta de lanzadores no segura: {user_apps}"], []

    removed = 0
    errors = []
    for path in paths:
        path = os.path.abspath(path)
        if not _is_within(path, user_apps):
            errors.append(f"Ruta fuera de la carpeta de lanzadores omitida: {path}")
            continue
        try:
            info = os.lstat(path)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_dev != root_info.st_dev
            ):
                errors.append(f"No se eliminó una ruta que dejó de ser segura: {path}")
                continue
            os.unlink(path)
            if os.path.lexists(path):
                errors.append(f"El lanzador sigue presente tras borrarlo: {path}")
            else:
                removed += 1
        except FileNotFoundError:
            continue
        except OSError as exc:
            errors.append(f"{path}: {exc}")

    remaining, scan_errors = find_orphaned_launcher_candidates()
    errors.extend(scan_errors)
    return removed, errors, remaining


def format_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024


def describe_return_code(code: int) -> str:
    if code == 0:
        return "correctamente"
    if code in (126, 127):
        return "cancelado o sin autorización (autenticación no concedida)"
    if code == -1:
        return "cancelado por el usuario"
    return f"con errores (código {code})"


_FLATPAK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SNAP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


def _valid_flatpak_id(app_id: str) -> bool:
    return bool(app_id and app_id not in (".", "..") and _FLATPAK_ID_RE.match(app_id))


def _valid_snap_name(name: str) -> bool:
    return bool(name and name not in (".", "..") and _SNAP_NAME_RE.match(name))


def _flatpak_installed_apps(scope: str) -> Optional[set]:
    """IDs de apps Flatpak instaladas en el ámbito indicado, o None si falla."""
    environment = os.environ.copy()
    environment["LC_ALL"] = "C"
    flag = "--user" if scope == "user" else "--system"
    try:
        proc = subprocess.run(
            ["flatpak", "list", "--app", "--columns=application", flag],
            capture_output=True,
            text=True,
            timeout=60,
            env=environment,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return {line.strip() for line in proc.stdout.splitlines() if line.strip()}


def _snap_installed_names() -> Optional[set]:
    """Nombres de snaps instalados, o None si no se puede comprobar."""
    environment = os.environ.copy()
    environment["LC_ALL"] = "C"
    try:
        proc = subprocess.run(
            ["snap", "list"],
            capture_output=True,
            text=True,
            timeout=60,
            env=environment,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    output = f"{proc.stdout}\n{proc.stderr}"
    if proc.returncode != 0:
        if "no snaps" in output.casefold():
            return set()
        return None
    names = set()
    for line in proc.stdout.splitlines()[1:]:
        parts = line.split()
        if parts and not line.casefold().startswith("no snaps"):
            names.add(parts[0])
    return names


def _remove_user_path(root: str, target: str) -> tuple:
    """Elimina una ruta propiedad del usuario sin salir de `root`.

    Devuelve (correcto, error). Si la ruta no existe se considera correcto.
    No sigue enlaces simbólicos y exige que la carpeta raíz sea del usuario.
    """
    root = os.path.abspath(root)
    target = os.path.abspath(target)
    if target == root or not _is_within(target, root):
        return False, f"ruta fuera de {root}"
    try:
        root_info = os.lstat(root)
    except FileNotFoundError:
        return True, None
    except OSError as exc:
        return False, f"{root}: {exc}"
    if not stat.S_ISDIR(root_info.st_mode) or root_info.st_uid != os.getuid():
        return False, f"carpeta no segura: {root}"
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        return True, None
    except OSError as exc:
        return False, f"{target}: {exc}"

    if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
        if info.st_uid != os.getuid():
            return False, f"no pertenece al usuario: {target}"
        try:
            shutil.rmtree(target)
        except OSError as exc:
            return False, f"{target}: {exc}"
    else:
        if info.st_uid != os.getuid():
            return False, f"no pertenece al usuario: {target}"
        try:
            os.unlink(target)
        except OSError as exc:
            return False, f"{target}: {exc}"

    if os.path.lexists(target):
        return False, f"sigue existiendo: {target}"
    return True, None


def _remove_privileged_paths(paths: list, recursive: bool, emit, cancelled) -> int:
    if not paths:
        return 0
    command = ["rm", "-rf" if recursive else "-f", "--"] + paths
    command = privileged(command)
    if command is None:
        emit("Falta pkexec para borrar residuos del sistema.\n")
        return 127
    return run_command(command, emit, cancelled)


def _reset_flatpak_permissions(app_id: str, emit) -> list:
    """Borra los permisos dinámicos del usuario asociados a una app Flatpak."""
    environment = os.environ.copy()
    environment["LC_ALL"] = "C"
    errors = []
    try:
        proc = subprocess.run(
            ["flatpak", "permission-show", app_id],
            capture_output=True,
            text=True,
            timeout=30,
            env=environment,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [f"no se pudieron consultar los permisos de {app_id}: {exc}"]
    if proc.returncode != 0:
        return [f"no se pudieron consultar los permisos de {app_id}"]

    for line in proc.stdout.splitlines():
        columns = line.split("\t") if "\t" in line else line.split()
        if len(columns) < 3 or columns[2] != app_id:
            continue
        table, permission_id = columns[0], columns[1]
        try:
            result = subprocess.run(
                ["flatpak", "permission-remove", table, permission_id, app_id],
                capture_output=True,
                text=True,
                timeout=30,
                env=environment,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            errors.append(f"{table}/{permission_id}: {exc}")
            continue
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip().splitlines()
            errors.append(
                f"{table}/{permission_id}: "
                f"{detail[-1] if detail else 'error al eliminar'}"
            )
        else:
            emit(f"Permiso dinámico eliminado: {table} · {permission_id}\n")
    return errors


def _remove_user_desktop_overrides(targets: set, kind: str, emit) -> int:
    """Elimina accesos .desktop del usuario en ~/.local/share/applications
    que correspondan a apps Flatpak o Snap ya desinstaladas."""
    user_apps_dir = os.path.expanduser("~/.local/share/applications")
    if not os.path.isdir(user_apps_dir):
        return 0
    problems = 0
    try:
        names = sorted(os.listdir(user_apps_dir))
    except OSError:
        return 0
    for filename in names:
        if not filename.endswith(".desktop"):
            continue
        full_path = os.path.join(user_apps_dir, filename)
        if not os.path.lexists(full_path):
            continue
        matched = False
        if kind == "flatpak":
            stem = filename[: -len(".desktop")]
            if stem in targets:
                matched = True
        elif kind == "snap":
            snap_prefix = filename.split("_", 1)[0]
            if snap_prefix in targets:
                matched = True
        if not matched:
            entry = parse_desktop_file(full_path)
            if entry is not None:
                detected = _detect_flatpak_or_snap_from_exec(entry)
                if detected is not None and detected[0] == kind and detected[1] in targets:
                    matched = True
        if matched:
            ok, error = _remove_user_path(user_apps_dir, full_path)
            if ok:
                emit(f"Acceso .desktop de usuario eliminado: {full_path}\n")
            else:
                emit(f"No se pudo borrar el acceso {full_path}: {error}\n")
                problems += 1
    return problems


def cleanup_flatpak_residues(app_ids: list, scope: str, emit, cancelled) -> int:
    """Limpia datos, overrides y permisos de apps Flatpak ya desinstaladas."""
    installed = _flatpak_installed_apps(scope)
    if installed is None:
        emit(
            "No se pudo comprobar qué aplicaciones Flatpak siguen instaladas; "
            "no se borrarán datos para evitar daños.\n"
        )
        return 1

    home = os.path.expanduser("~")
    data_root = os.path.join(home, ".var", "app")
    override_root = os.path.join(home, ".local", "share", "flatpak", "overrides")
    system_overrides = []
    problems = 0

    for app_id in sorted(set(app_ids)):
        if cancelled():
            return -1
        if not _valid_flatpak_id(app_id):
            emit(f"ID de Flatpak no válido; se omite su limpieza: {app_id}\n")
            problems += 1
            continue
        if app_id in installed:
            emit(
                f"{app_id} sigue instalada; se conservan sus datos y residuos.\n"
            )
            problems += 1
            continue

        data_path = os.path.join(data_root, app_id)
        if os.path.lexists(data_path):
            ok, error = _remove_user_path(data_root, data_path)
            if ok:
                emit(f"Datos de usuario eliminados: {data_path}\n")
            else:
                emit(f"No se pudieron borrar los datos de {app_id}: {error}\n")
                problems += 1

        override_path = os.path.join(override_root, app_id)
        if os.path.lexists(override_path):
            ok, error = _remove_user_path(override_root, override_path)
            if ok:
                emit(f"Override de usuario eliminado: {override_path}\n")
            else:
                emit(f"No se pudo borrar el override de {app_id}: {error}\n")
                problems += 1

        for error in _reset_flatpak_permissions(app_id, emit):
            emit(f"No se pudo limpiar un permiso de {app_id}: {error}\n")
            problems += 1

        if scope == "system":
            system_override = os.path.join(
                "/var/lib/flatpak/overrides", app_id
            )
            if os.path.lexists(system_override):
                system_overrides.append(system_override)

    if system_overrides and not cancelled():
        code = _remove_privileged_paths(
            system_overrides, False, emit, cancelled
        )
        if code == -1:
            return -1
        if code != 0:
            emit("No se pudieron eliminar los overrides del sistema.\n")
            problems += 1
        else:
            for path in system_overrides:
                emit(f"Override del sistema eliminado: {path}\n")

    cleaned_ids = {
        app_id for app_id in set(app_ids)
        if _valid_flatpak_id(app_id) and app_id not in installed
    }
    if cleaned_ids and not cancelled():
        problems += _remove_user_desktop_overrides(cleaned_ids, "flatpak", emit)

    if problems:
        emit(
            f"Limpieza de residuos Flatpak terminada con {problems} incidencia(s).\n"
        )
        return 1
    emit("Residuos Flatpak eliminados y verificados.\n")
    return 0


def cleanup_snap_residues(snaps: list, emit, cancelled) -> int:
    """Borra restos de datos de usuario y del sistema de snaps ya eliminados."""
    installed = _snap_installed_names()
    if installed is None:
        emit(
            "No se pudo comprobar qué snaps siguen instalados; no se borrarán "
            "datos para evitar daños.\n"
        )
        return 1

    home_snap_root = os.path.join(os.path.expanduser("~"), "snap")
    system_paths = []
    problems = 0

    for name in sorted(set(snaps)):
        if cancelled():
            return -1
        if not _valid_snap_name(name):
            emit(f"Nombre de Snap no válido; se omite su limpieza: {name}\n")
            problems += 1
            continue
        if name in installed:
            emit(f"{name} sigue instalado; se conservan sus datos y residuos.\n")
            problems += 1
            continue

        user_path = os.path.join(home_snap_root, name)
        if os.path.lexists(user_path):
            ok, error = _remove_user_path(home_snap_root, user_path)
            if ok:
                emit(f"Datos de usuario del snap eliminados: {user_path}\n")
            else:
                emit(f"No se pudieron borrar los datos de {name}: {error}\n")
                problems += 1

        system_path = os.path.join("/var/snap", name)
        if os.path.lexists(system_path):
            system_paths.append(system_path)

    if system_paths and not cancelled():
        code = _remove_privileged_paths(system_paths, True, emit, cancelled)
        if code == -1:
            return -1
        if code != 0:
            emit("No se pudieron eliminar los restos del sistema de Snap.\n")
            problems += 1
        else:
            for path in system_paths:
                if os.path.lexists(path):
                    emit(f"El resto del sistema sigue existiendo: {path}\n")
                    problems += 1
                else:
                    emit(f"Restos del sistema eliminados: {path}\n")

    cleaned_snaps = {
        name for name in set(snaps)
        if _valid_snap_name(name) and name not in installed
    }
    if cleaned_snaps and not cancelled():
        problems += _remove_user_desktop_overrides(cleaned_snaps, "snap", emit)

    if problems:
        emit(
            f"Limpieza de residuos Snap terminada con {problems} incidencia(s).\n"
        )
        return 1
    emit("Residuos Snap eliminados y verificados.\n")
    return 0


def build_jobs(selected: list, clean_deps: bool, remove_residues: bool = True) -> list:
    """Agrupa las apps seleccionadas en comandos de desinstalación.

    Cada trabajo es (título, comando, limpieza). La limpieza es una función
    opcional que solo se ejecuta si el comando termina correctamente.
    """
    system_packages = sorted(
        {entry.package for entry in selected if entry.source == "system" and entry.package}
    )
    flatpak_system = sorted(
        {entry.package for entry in selected if entry.source == "flatpak" and entry.scope == "system"}
    )
    flatpak_user = sorted(
        {entry.package for entry in selected if entry.source == "flatpak" and entry.scope == "user"}
    )
    snaps = sorted(
        {entry.package for entry in selected if entry.source == "snap" and entry.package}
    )
    local_files = sorted(
        {
            path
            for entry in selected
            if entry.source == "local" and entry.local_files
            for path in local_deletion_targets(entry)
            if os.path.lexists(path)
        }
    )

    jobs = []
    if system_packages and BACKEND is not None:
        command = BACKEND.remove_command(system_packages, clean_deps)
        jobs.append(
            (
                f"Paquetes del sistema ({BACKEND.label}, {len(system_packages)})",
                privileged(command),
                None,
            )
        )
    if flatpak_system:
        installed_sys = _flatpak_installed_apps("system")
        to_uninstall = (
            [i for i in flatpak_system if i in installed_sys]
            if installed_sys is not None
            else list(flatpak_system)
        )
        command = (
            privileged(["flatpak", "uninstall", "-y", "--system"] + to_uninstall)
            if to_uninstall
            else ["true"]
        )
        after = None
        if remove_residues and command is not None:
            ids = list(flatpak_system)
            after = lambda emit, cancelled, ids=ids: cleanup_flatpak_residues(
                ids, "system", emit, cancelled
            )
        jobs.append(
            (
                f"Flatpak del sistema ({len(flatpak_system)})",
                command,
                after,
            )
        )
    if flatpak_user:
        installed_usr = _flatpak_installed_apps("user")
        to_uninstall = (
            [i for i in flatpak_user if i in installed_usr]
            if installed_usr is not None
            else list(flatpak_user)
        )
        if to_uninstall:
            command = ["flatpak", "uninstall", "-y", "--user"]
            if remove_residues:
                # flatpak elimina ~/.var/app/<id> y resetea permisos como usuario.
                command.append("--delete-data")
            command += to_uninstall
        else:
            command = ["true"]
        after = None
        if remove_residues:
            ids = list(flatpak_user)
            after = lambda emit, cancelled, ids=ids: cleanup_flatpak_residues(
                ids, "user", emit, cancelled
            )
        jobs.append(
            (
                f"Flatpak del usuario ({len(flatpak_user)})",
                command,
                after,
            )
        )
    if clean_deps and flatpak_system:
        # Elimina los runtimes que queden sin uso tras desinstalar la app.
        jobs.append(
            (
                "Runtimes Flatpak sin usar (sistema)",
                privileged(["flatpak", "uninstall", "-y", "--unused", "--system"]),
                None,
            )
        )
    if clean_deps and flatpak_user:
        jobs.append(
            (
                "Runtimes Flatpak sin usar (usuario)",
                ["flatpak", "uninstall", "-y", "--unused", "--user"],
                None,
            )
        )
    if snaps:
        command = ["snap", "remove"]
        if remove_residues:
            # Sin --purge, snapd guarda una instantánea y datos residuales.
            command.append("--purge")
        command += snaps
        after = None
        if remove_residues:
            names = list(snaps)
            after = lambda emit, cancelled, names=names: cleanup_snap_residues(
                names, emit, cancelled
            )
        jobs.append(
            (
                f"Snap ({len(snaps)})",
                privileged(command),
                after,
            )
        )
    if local_files:
        # Archivos propios del usuario: no hace falta elevación.
        jobs.append(
            (
                f"Archivos locales ({len(local_files)})",
                ["rm", "-f", "--"] + local_files,
                None,
            )
        )
    return jobs


def compute_preview(packages: list, clean_deps: bool) -> tuple:
    """Simula la desinstalación y devuelve (paquetes, error).

    El resultado incluye tanto los paquetes indicados como cualquier otro
    que el gestor elimine para mantener el sistema coherente. Si hay error,
    el primer elemento puede estar vacío y el segundo explica el motivo.
    """
    if not packages:
        return [], None
    if BACKEND is None:
        return [], "No se detectó un gestor de paquetes compatible."
    command = BACKEND.preview_command(packages, clean_deps)
    if not command:
        return [], "Este gestor de paquetes no permite simular la operación."
    if BACKEND.preview_needs_root:
        command = privileged(command)
        if command is None:
            return [], "Falta pkexec para calcular el plan (se necesitan permisos)."

    environment = os.environ.copy()
    environment["LC_ALL"] = "C"
    environment["LANG"] = "C"
    try:
        proc = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=300,
            env=environment,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [], f"No se pudo ejecutar la simulación: {exc}"

    output = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if proc.returncode not in (0, 1):
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        detail = lines[-1] if lines else f"código {proc.returncode}"
        return [], f"El gestor devolvió un error: {detail}"

    names = []
    seen = set()
    for name in BACKEND.parse_preview(output):
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names, None


def run_command(command: list, emit, cancelled) -> int:
    """Ejecuta un comando mostrando su salida en tiempo real."""
    emit(f"$ {shlex.join(command)}\n\n")
    try:
        proc = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
    except OSError as exc:
        emit(f"No se pudo ejecutar el comando: {exc}\n")
        return 127

    assert proc.stdout is not None
    fd = proc.stdout.fileno()
    try:
        while True:
            if cancelled():
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                emit("\n[Cancelado por el usuario]\n")
                return -1
            ready, _, _ = select.select([fd], [], [], 0.25)
            if not ready:
                continue
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            emit(chunk.decode("utf-8", "replace"))
    finally:
        proc.stdout.close()
    return proc.wait()


# ---------------------------------------------------------------------------
# Iconos de las aplicaciones
# ---------------------------------------------------------------------------

_icon_cache = {}
_icon_index = None


def _icon_file_score(path: str) -> int:
    """Prefiere SVG y, si no, el PNG de mayor tamaño."""
    extension = os.path.splitext(path)[1].lower()
    if extension in (".svg", ".svgz"):
        return 10000
    match = re.search(r"(\d+)x(\d+)", path)
    if match:
        return int(match.group(1))
    return 1


def _build_icon_index() -> None:
    """Indexa una sola vez los iconos disponibles en el sistema."""
    global _icon_index
    if _icon_index is not None:
        return
    index = {}
    for directory in ICON_SEARCH_DIRS:
        if not os.path.isdir(directory):
            continue
        for root, _dirs, files in os.walk(directory):
            for filename in files:
                stem, extension = os.path.splitext(filename)
                if extension.lower() not in (".png", ".svg", ".svgz", ".xpm"):
                    continue
                path = os.path.join(root, filename)
                previous = index.get(stem)
                if previous is None or _icon_file_score(path) > _icon_file_score(previous):
                    index[stem] = path
    _icon_index = index


def _find_icon_file(name: str) -> Optional[str]:
    """Busca un archivo de icono por nombre en las carpetas habituales."""
    if not name:
        return None
    _build_icon_index()
    return _icon_index.get(name) or _icon_index.get(os.path.splitext(name)[0])


def load_icon(icon_name: str) -> QIcon:
    """Devuelve el QIcon de una app a partir del campo Icon= del .desktop."""
    if icon_name in _icon_cache:
        return _icon_cache[icon_name]

    icon = QIcon()
    if icon_name:
        if os.path.isabs(icon_name) and os.path.exists(icon_name):
            icon = QIcon(icon_name)
        else:
            icon = QIcon.fromTheme(icon_name)
            if icon.isNull():
                stem = os.path.splitext(icon_name)[0]
                if stem != icon_name:
                    icon = QIcon.fromTheme(stem)
            if icon.isNull():
                path = _find_icon_file(icon_name) or _find_icon_file(
                    os.path.splitext(icon_name)[0]
                )
                if path:
                    icon = QIcon(path)
    if icon.isNull():
        icon = QIcon.fromTheme("application-x-executable")
    _icon_cache[icon_name] = icon
    return icon


# ---------------------------------------------------------------------------
# Ventana principal
# ---------------------------------------------------------------------------

class UninstallerWindow(QMainWindow):
    scan_finished = Signal(list)
    scan_failed = Signal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.resize(880, 680)
        self.setWindowIcon(QIcon.fromTheme("system-software-install"))

        self._scanning = False
        self._populating = False
        self._progress_dialog = None
        self._entries = []

        self.scan_finished.connect(self._on_scan_finished)
        self.scan_failed.connect(self._on_scan_failed)

        self._build_ui()
        self._start_scan()

    # -- construcción de la interfaz ---------------------------------------

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)

        # Buscador y botón de actualizar
        top_row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Buscar aplicación o paquete…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)
        top_row.addWidget(self.search, 1)

        self.origin_combo = QComboBox()
        self.origin_combo.setToolTip("Filtrar por origen de la aplicación")
        self.origin_combo.addItem("Todos los orígenes", "all")
        self.origin_combo.currentIndexChanged.connect(self._apply_filter)
        top_row.addWidget(self.origin_combo)

        self.refresh_button = QPushButton("Actualizar")
        self.refresh_button.setIcon(
            self.style().standardIcon(QStyle.StandardPixmap.SP_BrowserReload)
        )
        self.refresh_button.setToolTip("Volver a analizar el menú (F5)")
        self.refresh_button.clicked.connect(self._start_scan)
        top_row.addWidget(self.refresh_button)
        layout.addLayout(top_row)

        info = QLabel(
            (
                f"Gestor de paquetes detectado: {BACKEND.label}. "
                if BACKEND
                else "No se detectó un gestor de paquetes compatible "
                "(zypper, apt, dnf o pacman). "
            )
            + "Se muestran las aplicaciones del menú. Al desinstalar un paquete "
            "pueden desaparecer varias entradas a la vez. Las apps locales "
            "(AppImage, scripts…) indican su tipo y se pueden borrar con su casilla."
        )
        info.setWordWrap(True)
        info.setStyleSheet("color: gray;")
        layout.addWidget(info)

        # Selección rápida y estado
        tools_row = QHBoxLayout()
        self.select_all_button = QPushButton("Seleccionar todo")
        self.select_all_button.clicked.connect(lambda: self._set_all_visible(True))
        self.clear_button = QPushButton("Quitar selección")
        self.clear_button.clicked.connect(lambda: self._set_all_visible(False))
        tools_row.addWidget(self.select_all_button)
        tools_row.addWidget(self.clear_button)
        self.cleanup_button = QPushButton("Limpiar")
        self.cleanup_button.setToolTip(
            "Limpiar caché antigua y revisar accesos locales sin ejecutable"
        )
        self.cleanup_button.clicked.connect(self._on_cleanup_clicked)
        tools_row.addWidget(self.cleanup_button)
        tools_row.addStretch(1)

        self.status_label = QLabel("Analizando el menú…")
        self.status_label.setStyleSheet("color: gray;")
        tools_row.addWidget(self.status_label)
        layout.addLayout(tools_row)

        # Lista de aplicaciones
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Aplicación", "Origen", "Paquete"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setIconSize(QSize(26, 26))
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tree.headerItem().setToolTip(
            1,
            "Origen de la aplicación: gestor del sistema, Flatpak, Snap o "
            "Local. En las locales se indica su tipo: AppImage, script, "
            "binario, enlace o entrada de menú.",
        )
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(False)
        self.tree.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self.tree, 1)

        # Barra inferior
        bottom = QFrame()
        bottom.setFrameShape(QFrame.Shape.HLine)
        bottom.setStyleSheet("color: palette(mid);")
        layout.addWidget(bottom)

        bottom_row = QHBoxLayout()
        self.selection_label = QLabel("Ninguna aplicación seleccionada")
        bottom_row.addWidget(self.selection_label, 1)

        self.uninstall_button = QPushButton("Desinstalar seleccionados")
        self.uninstall_button.setEnabled(False)
        self.uninstall_button.setMinimumHeight(34)
        self.uninstall_button.setStyleSheet(
            "QPushButton { background-color: #c0392b; color: white; font-weight: bold;"
            " padding: 4px 16px; border-radius: 5px; }"
            "QPushButton:disabled { background-color: #9aa0a6; color: #eeeeee; }"
            "QPushButton:hover:!disabled { background-color: #a93226; }"
        )
        self.uninstall_button.clicked.connect(self._on_uninstall_clicked)
        bottom_row.addWidget(self.uninstall_button)
        layout.addLayout(bottom_row)

        # Atajos de teclado
        for sequence, slot in (
            (QKeySequence.StandardKey.Find, self.search.setFocus),
            (QKeySequence.StandardKey.Refresh, self._start_scan),
            (QKeySequence.StandardKey.Quit, self.close),
        ):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(slot)

    # -- análisis del menú -------------------------------------------------

    def _start_scan(self):
        if self._scanning:
            return
        self._scanning = True
        self.refresh_button.setEnabled(False)
        self.status_label.setText("Analizando el menú…")
        threading.Thread(target=self._scan_thread, daemon=True).start()

    def _scan_thread(self):
        try:
            entries = scan_applications()
        except Exception as exc:  # noqa: BLE001
            self.scan_failed.emit(str(exc))
            return
        self.scan_finished.emit(entries)

    def _on_scan_failed(self, message: str):
        self._scanning = False
        self.refresh_button.setEnabled(True)
        self.status_label.setText("No se pudo analizar el menú")
        QMessageBox.critical(self, "Error al leer las aplicaciones", message)

    def _on_scan_finished(self, entries: list):
        self._entries = entries

        self._populating = True
        self.tree.clear()
        for entry in entries:
            item = QTreeWidgetItem([entry.name, entry.origin, entry.package or "—"])
            item.setData(0, Qt.ItemDataRole.UserRole, entry)
            item.setIcon(0, load_icon(entry.icon))
            item.setToolTip(0, f"{entry.name}\n{entry.detail}\n{entry.path}")
            item.setToolTip(1, entry.origin_detail)
            package_tip = entry.path
            if entry.local_target and not entry.package:
                package_tip = (
                    f"{entry.local_target}\nNo pertenece a ningún paquete instalado."
                )
            item.setToolTip(2, package_tip)
            font = item.font(0)
            font.setBold(True)
            item.setFont(0, font)
            if entry.package or entry.local_files:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(0, Qt.CheckState.Unchecked)
                if entry.local_files and not entry.package:
                    item.setToolTip(
                        0,
                        f"{entry.name}\n{entry.detail}\n"
                        "Marca la casilla para borrar el archivo local.",
                    )
                    if entry.local_kind in ("Ejecutable no encontrado", "Enlace roto"):
                        item.setToolTip(
                            0,
                            f"{entry.name}\n{entry.detail}\n"
                            "El ejecutable ya no existe. Solo se puede borrar "
                            "el acceso .desktop local.",
                        )
                elif (
                    entry.source == "local"
                    and entry.local_target
                    and not entry.local_files
                ):
                    item.setToolTip(
                        0,
                        f"{entry.name}\n{entry.detail}\n"
                        "No se puede borrar desde aquí: el archivo está fuera "
                        "de tu carpeta personal o ya no existe.",
                    )
            else:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                item.setText(2, "Error · Sin desinstalador")
                item.setForeground(1, QColor("gray"))
                item.setForeground(2, QColor("#d9534f"))
                item.setToolTip(
                    0,
                    f"{entry.name}\n{entry.detail}\n"
                    "Error: no se localizó su paquete ni archivos locales borrables.\n"
                    "Usa «Limpiar» para eliminar residuos huérfanos o accesos rotos.",
                )
            self.tree.addTopLevelItem(item)
        self._populating = False

        self._populate_origin_filter()
        # La lista ya está completa: se marca el análisis como terminado antes
        # de refrescar el texto de estado (si no, seguiría diciendo "Analizando").
        self._scanning = False
        self.refresh_button.setEnabled(True)
        self._apply_filter()
        self.update_selection()

    def _populate_origin_filter(self):
        """Rellena el filtro de origen con los grupos presentes y sus totales."""
        current = self.origin_combo.currentData() or "all"
        counts = {}
        for entry in self._entries:
            counts[entry.origin_group] = counts.get(entry.origin_group, 0) + 1

        self.origin_combo.blockSignals(True)
        self.origin_combo.clear()
        self.origin_combo.addItem(f"Todos los orígenes ({len(self._entries)})", "all")
        for key in ("system", "flatpak", "snap", "local"):
            if counts.get(key):
                label = system_origin_label() if key == "system" else ORIGIN_LABELS[key]
                self.origin_combo.addItem(f"{label} ({counts[key]})", key)
        index = self.origin_combo.findData(current)
        self.origin_combo.setCurrentIndex(index if index >= 0 else 0)
        self.origin_combo.blockSignals(False)

    def _apply_filter(self, *_args):
        needle = self.search.text().strip().casefold()
        group = self.origin_combo.currentData() or "all"
        visible = 0
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            entry = item.data(0, Qt.ItemDataRole.UserRole)
            if entry is None:
                continue
            matches = (not needle or needle in entry.search_blob) and (
                group == "all" or entry.origin_group == group
            )
            item.setHidden(not matches)
            visible += 1 if matches else 0

        if self._scanning:
            return
        total = self.tree.topLevelItemCount()
        if needle or group != "all":
            self.status_label.setText(f"{visible} de {total} aplicaciones")
        else:
            self.status_label.setText(f"{total} aplicaciones en el menú")

    # -- selección ---------------------------------------------------------

    def _set_all_visible(self, checked: bool):
        self._populating = True
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            entry = item.data(0, Qt.ItemDataRole.UserRole)
            if item.isHidden() or (entry.package is None and not entry.local_files):
                continue
            item.setCheckState(
                0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            )
        self._populating = False
        self.update_selection()

    def _on_item_changed(self, item, column):
        if column == 0 and not self._populating:
            self.update_selection()

    def selected_entries(self) -> list:
        selected = []
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            entry = item.data(0, Qt.ItemDataRole.UserRole)
            checked = item.checkState(0) == Qt.CheckState.Checked
            if checked and (entry.package or entry.local_files):
                selected.append(entry)
        return selected

    def update_selection(self):
        selected = self.selected_entries()
        count = len(selected)
        packages = {entry.package for entry in selected if entry.package}
        local_files = sum(
            len(entry.local_files) for entry in selected if entry.source == "local"
        )
        if count == 0:
            self.selection_label.setText("Ninguna aplicación seleccionada")
        else:
            plural = "aplicación" if count == 1 else "aplicaciones"
            suffix = "seleccionada" if count == 1 else "seleccionadas"
            details = []
            if packages and (local_files or len(packages) != count):
                details.append(f"{len(packages)} paquete{'s' if len(packages) != 1 else ''}")
            if local_files:
                details.append(
                    f"{local_files} archivo{'s' if local_files != 1 else ''} "
                    f"local{'es' if local_files != 1 else ''}"
                )
            extra = f" ({', '.join(details)})" if details else ""
            self.selection_label.setText(f"{count} {plural} {suffix}{extra}")

        has_packages = bool(packages)
        has_local = local_files > 0
        if selected and has_local and not has_packages:
            self.uninstall_button.setText("Eliminar archivos")
        else:
            self.uninstall_button.setText("Desinstalar seleccionados")
        self.uninstall_button.setEnabled(count > 0)

    # -- desinstalación ----------------------------------------------------

    def _on_uninstall_clicked(self):
        selected = self.selected_entries()
        if not selected:
            return

        packages = {}
        for entry in selected:
            if not entry.package:
                continue
            packages.setdefault((entry.origin_detail, entry.package), []).append(entry.name)

        protected = sorted(
            package for (_origin, package) in packages
            if package and PROTECTED_PACKAGES.match(package)
        )
        if protected:
            QMessageBox.critical(
                self,
                "Paquetes protegidos",
                "Estos paquetes son parte esencial del sistema y no se pueden "
                "desinstalar desde aquí:\n\n" + "\n".join(f"• {name}" for name in protected),
            )
            return

        plan = PlanDialog(selected, self)
        if not plan.exec():
            plan.deleteLater()
            return
        clean_deps = plan.clean_deps
        remove_residues = plan.remove_residues
        plan.deleteLater()

        jobs = build_jobs(selected, clean_deps, remove_residues)
        if not jobs:
            QMessageBox.information(
                self,
                "Nada que eliminar",
                "Las aplicaciones seleccionadas no están asociadas a ningún "
                "paquete instalado ni tienen archivos locales que borrar.",
            )
            return
        if any(job[1] is None for job in jobs):
            QMessageBox.critical(
                self,
                "Falta pkexec",
                "No se encontró el programa 'pkexec', necesario para pedir "
                "permisos de administrador.",
            )
            return

        dialog = ProgressDialog(jobs, self)
        self._progress_dialog = dialog
        dialog.finished.connect(self._on_progress_closed)
        dialog.show()

    def _on_progress_closed(self, _result):
        if self._progress_dialog is not None:
            self._progress_dialog.deleteLater()
        self._progress_dialog = None
        self._start_scan()

    def _on_cleanup_clicked(self):
        dialog = CleanupDialog(self)
        dialog.exec()
        if dialog.cleaned:
            self._start_scan()


# ---------------------------------------------------------------------------
# Diálogo con el plan de desinstalación
# ---------------------------------------------------------------------------

class PlanDialog(QDialog):
    """Muestra qué se eliminará y permite incluir las dependencias."""

    preview_ready = Signal(int, object, str)

    def __init__(self, selected, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Confirmar desinstalación")
        self.resize(680, 540)
        self.setModal(True)
        self.clean_deps = False
        self.remove_residues = True
        self._preview_id = 0
        self._preview_cache = {}
        self._dependency_items = []
        self._closed = False

        self.system_packages = sorted(
            {entry.package for entry in selected if entry.source == "system" and entry.package}
        )
        self.flatpak_packages = sorted(
            {entry.package for entry in selected if entry.source == "flatpak" and entry.package}
        )
        self.snap_packages = sorted(
            {entry.package for entry in selected if entry.source == "snap" and entry.package}
        )
        self.local_entries = [
            entry for entry in selected if entry.source == "local" and entry.local_files
        ]
        self.local_file_count = sum(
            len(entry.local_files) for entry in self.local_entries
        )
        self.only_local = bool(self.local_entries) and not (
            self.system_packages or self.flatpak_packages or self.snap_packages
        )
        if self.only_local:
            self.setWindowTitle("Confirmar borrado de archivos")

        layout = QVBoxLayout(self)

        title = QLabel(
            (
                "Se va a eliminar 1 aplicación. "
                if len(selected) == 1
                else f"Se van a eliminar {len(selected)} aplicaciones. "
            )
            + "Revisa exactamente qué se eliminará:"
        )
        title.setWordWrap(True)
        layout.addWidget(title)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Elemento", "Motivo", "Ruta"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.tree, 1)

        self.clean_check = QCheckBox(
            "Eliminar también las dependencias que ya no se usen"
        )
        self.clean_check.toggled.connect(self._on_clean_toggled)
        layout.addWidget(self.clean_check)

        self.residues_check = QCheckBox(
            "Quitar también residuos de Flatpak/Snap (requiere pkexec)"
        )
        self.residues_check.setChecked(self.remove_residues)
        self.residues_check.toggled.connect(self._on_residues_toggled)
        layout.addWidget(self.residues_check)

        note_text = ""
        if self.local_entries:
            note_text = (
                "Los archivos marcados como «Programa local» o «Entrada del "
                "menú» se borrarán del disco y no se pueden recuperar."
            )
        if self.system_packages or self.flatpak_packages or self.snap_packages:
            if note_text:
                note_text += " "
            note_text += (
                "«Se elimina también»: el gestor los quita para no dejar "
                "dependencias rotas. «Dependencia sin usar»: se añaden al marcar "
                "la casilla. Cierra antes las aplicaciones afectadas."
            )
        note = QLabel(note_text)
        note.setWordWrap(True)
        note.setStyleSheet("color: gray;")
        layout.addWidget(note)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.Ok
        )
        self.ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_button.setText(
            "Eliminar archivos" if self.only_local else "Desinstalar"
        )
        self.ok_button.setStyleSheet(
            "QPushButton { background-color: #c0392b; color: white; font-weight: bold;"
            " padding: 4px 16px; border-radius: 5px; }"
            "QPushButton:disabled { background-color: #9aa0a6; color: #eeeeee; }"
        )
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.preview_ready.connect(self._on_preview_ready)
        self._fill_selected()

        if self.system_packages:
            self._refresh_preview()
        elif self.flatpak_packages:
            self.clean_check.setToolTip(
                "Elimina también los runtimes de Flatpak que ya no use "
                "ninguna aplicación."
            )
            self._show_flatpak_status()
        else:
            self.clean_check.setEnabled(False)
            text = ""
            if self.local_entries:
                text = self._local_status_text()
                text += (
                    " El programa y su entrada del menú se borrarán del "
                    "disco; esta acción no se puede deshacer."
                )
            if self.snap_packages:
                snap_text = (
                    "Las aplicaciones Snap no tienen dependencias separadas: "
                    "se eliminarán solo las seleccionadas."
                )
                text = f"{text} {snap_text}".strip()
            self.status.setStyleSheet("color: gray;")
            self.status.setText(text)

    def _add_row(self, name, reason, color=None, detail=""):
        item = QTreeWidgetItem([name, reason, detail])
        if color is not None:
            item.setForeground(1, QColor(color))
        if detail:
            item.setToolTip(2, detail)
        self.tree.addTopLevelItem(item)
        return item

    def _fill_selected(self):
        for name in self.system_packages:
            self._add_row(name, "Seleccionado")
        for name in self.flatpak_packages:
            self._add_row(name, "Flatpak")
        for name in self.snap_packages:
            self._add_row(name, "Snap")
        for entry in self.local_entries:
            program = os.path.abspath(entry.local_target) if entry.local_target else ""
            for path in entry.local_files:
                if program and os.path.abspath(path) == program:
                    self._add_row(
                        os.path.basename(path), "Programa local", detail=path
                    )
                else:
                    self._add_row(
                        os.path.basename(path), "Entrada del menú", detail=path
                    )

    def _local_status_text(self) -> str:
        count = self.local_file_count
        if count == 1:
            return "Se eliminará 1 archivo local."
        return f"Se eliminarán {count} archivos locales."

    def _show_local_status(self):
        self.status.setStyleSheet("color: gray;")
        self.status.setText(
            self._local_status_text()
            + " El programa y su entrada del menú se borrarán del disco; "
            "esta acción no se puede deshacer."
        )

    def _append_local_note(self):
        if not self.local_entries:
            return
        count = self.local_file_count
        if count == 1:
            note = " También se eliminará 1 archivo local."
        else:
            note = f" También se eliminarán {count} archivos locales."
        self.status.setText(self.status.text() + note)

    def _on_clean_toggled(self, checked):
        self.clean_deps = checked
        self._refresh_preview()

    def _on_residues_toggled(self, checked):
        self.remove_residues = checked
        self._refresh_preview()

    def _show_flatpak_status(self):
        count = len(self.flatpak_packages)
        verb = "Se desinstalará" if count == 1 else "Se desinstalarán"
        apps = (
            "1 aplicación Flatpak" if count == 1 else f"{count} aplicaciones Flatpak"
        )
        if self.clean_check.isChecked():
            self.status.setStyleSheet("color: gray;")
            self.status.setText(
                f"{verb} {apps} y, después, los runtimes de Flatpak "
                "que queden sin uso."
            )
        else:
            self.status.setStyleSheet("color: gray;")
            self.status.setText(
                f"{verb} {apps}. Marca la casilla para eliminar también "
                "los runtimes que queden sin uso."
            )
        self._append_local_note()

    def _remove_dependency_rows(self):
        for item in self._dependency_items:
            index = self.tree.indexOfTopLevelItem(item)
            if index >= 0:
                self.tree.takeTopLevelItem(index)
        self._dependency_items.clear()

    def _refresh_preview(self):
        if not self.system_packages:
            if self.flatpak_packages:
                self._show_flatpak_status()
            elif self.local_entries:
                self._show_local_status()
            return

        cached = self._preview_cache.get(self.clean_check.isChecked())
        if cached is not None:
            # Invalida cualquier simulación en curso y reutiliza el resultado.
            self._preview_id += 1
            self._remove_dependency_rows()
            self._apply_preview(*cached)
            return

        self._preview_id += 1
        token = self._preview_id
        self._remove_dependency_rows()

        self.clean_check.setEnabled(False)
        self.ok_button.setEnabled(False)
        self.status.setStyleSheet("color: gray;")
        self.status.setText(
            "Calculando qué se eliminará… (puede pedir la contraseña de administrador)"
        )
        threading.Thread(
            target=self._preview_thread,
            args=(token, self.clean_check.isChecked()),
            daemon=True,
        ).start()

    def _preview_thread(self, token, clean_deps):
        packages, error = compute_preview(self.system_packages, clean_deps)
        self.preview_ready.emit(token, packages, error or "")

    def _on_preview_ready(self, token, packages, error):
        if token != self._preview_id or self._closed:
            return
        if not error:
            self._preview_cache[self.clean_check.isChecked()] = (packages, error)
        self._apply_preview(packages, error)

    def _apply_preview(self, packages, error):
        self._remove_dependency_rows()
        self.clean_check.setEnabled(True)

        if error:
            self.status.setStyleSheet("color: #b9770e;")
            self.status.setText(
                f"No se pudo verificar el plan: {error}\n"
                "Se eliminarán al menos los paquetes seleccionados; el gestor "
                "puede eliminar también dependencias."
            )
            self._append_local_note()
            self.ok_button.setEnabled(True)
            return

        selected = set(self.system_packages)
        extras = [name for name in packages if name not in selected]
        protected = sorted(name for name in packages if PROTECTED_PACKAGES.match(name))
        if protected:
            self.status.setStyleSheet("color: #c0392b;")
            self.status.setText(
                "El plan incluye paquetes esenciales del sistema y no se puede "
                "continuar: " + ", ".join(protected)
            )
            self.ok_button.setEnabled(False)
            return

        reason = "Dependencia sin usar" if self.clean_deps else "Se elimina también"
        for name in extras:
            item = self._add_row(name, reason, "#b9770e")
            self._dependency_items.append(item)

        self.status.setStyleSheet("color: gray;")
        if not packages:
            self.status.setText(
                "El gestor no reporta paquetes que eliminar. Revisa la selección."
            )
        elif extras:
            selected_text = f"{len(selected)} seleccionado{'s' if len(selected) != 1 else ''}"
            extras_text = f"{len(extras)} adicional{'es' if len(extras) != 1 else ''}"
            self.status.setText(
                f"Se eliminarán {len(packages)} paquetes: "
                f"{selected_text} y {extras_text}."
            )
        else:
            self.status.setText(
                f"Se eliminará{'n' if len(selected) != 1 else ''} {len(selected)} "
                f"paquete{'s' if len(selected) != 1 else ''}, "
                "sin dependencias adicionales."
            )
        if self.clean_deps and self.flatpak_packages:
            self.status.setText(
                self.status.text()
                + " También se eliminarán los runtimes de Flatpak sin usar."
            )
        self._append_local_note()
        self.ok_button.setEnabled(True)

    def accept(self):
        self._closed = True
        super().accept()

    def reject(self):
        self._closed = True
        super().reject()

    def closeEvent(self, event):
        self._closed = True
        super().closeEvent(event)


# ---------------------------------------------------------------------------
# Diálogo de progreso
# ---------------------------------------------------------------------------

class ProgressDialog(QDialog):
    log_line = Signal(str)
    status_line = Signal(str)
    finished_jobs = Signal(list)

    def __init__(self, jobs, parent=None):
        super().__init__(parent)
        self.jobs = jobs
        self.cancelled = False
        self.running = True
        self._queue = queue.Queue()

        self.setWindowTitle("Desinstalando aplicaciones")
        self.resize(800, 500)
        self.setModal(True)

        layout = QVBoxLayout(self)

        header = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)  # modo indeterminado
        self.progress.setTextVisible(False)
        self.progress.setFixedWidth(180)
        header.addWidget(self.progress)

        self.status = QLabel("Iniciando…")
        header.addWidget(self.status, 1)
        layout.addLayout(header)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(50000)
        self.log.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        layout.addWidget(self.log, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.close_button = QPushButton("Cancelar")
        self.close_button.clicked.connect(self._on_button_clicked)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)

        self.log_line.connect(self._append_log)
        self.status_line.connect(self.status.setText)
        self.finished_jobs.connect(self._on_finished)

        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._drain_queue)
        self._timer.start()

        self._worker = threading.Thread(target=self._work, daemon=True)
        self._worker.start()

    # -- ejecución en segundo plano ---------------------------------------

    def _emit_log(self, text: str):
        self._queue.put(("log", text))

    def _run_after(self, title, after):
        """Ejecuta la limpieza de residuos posterior a una desinstalación."""
        self._queue.put(("log", f"\n--- Limpieza de residuos: {title} ---\n"))
        self._queue.put(("status", f"Limpiando residuos: {title}"))
        try:
            result = after(self._emit_log, lambda: self.cancelled)
        except Exception as exc:  # noqa: BLE001
            self._emit_log(f"No se pudo completar la limpieza: {exc}\n")
            return 1
        return 0 if result is None else result

    def _work(self):
        results = []
        for job in self.jobs:
            if self.cancelled:
                break
            title, command = job[0], job[1]
            after = job[2] if len(job) > 2 else None
            self._queue.put(("log", f"\n=== {title} ===\n"))
            self._queue.put(("status", f"Desinstalando: {title}"))
            code = run_command(command, self._emit_log, lambda: self.cancelled)
            if code == 0 and after is not None and not self.cancelled:
                after_code = self._run_after(title, after)
                if after_code:
                    code = after_code
            results.append((title, code))
            if code in (-1, 126, 127):
                self._queue.put(
                    (
                        "log",
                        "\n[Se detienen las acciones restantes: autenticación "
                        "cancelada o comando no disponible]\n",
                    )
                )
                break
        self._queue.put(("done", results))

    def _drain_queue(self):
        try:
            while True:
                kind, payload = self._queue.get_nowait()
                if kind == "log":
                    self.log_line.emit(payload)
                elif kind == "status":
                    self.status_line.emit(payload)
                elif kind == "done":
                    self._timer.stop()
                    self.finished_jobs.emit(payload)
                    return
        except queue.Empty:
            pass

    # -- interfaz ----------------------------------------------------------

    def _append_log(self, text: str):
        cursor = self.log.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText(text)
        self.log.setTextCursor(cursor)
        self.log.ensureCursorVisible()

    def _on_finished(self, results):
        self.running = False
        self.progress.setRange(0, 1)
        self.progress.setValue(1)

        self._append_log("\n=== Resumen ===\n")
        for title, code in results:
            self._append_log(f"{title}: {describe_return_code(code)}\n")
        if not results:
            self._append_log("No se ejecutó ninguna acción.\n")

        ok = bool(results) and all(code == 0 for _title, code in results)
        if ok:
            self.status.setText("Desinstalación completada")
        elif self.cancelled:
            self.status.setText("Desinstalación cancelada")
        else:
            self.status.setText("La desinstalación terminó con errores")

        self.close_button.setText("Cerrar")
        self.close_button.setEnabled(True)

    def _on_button_clicked(self):
        if self.running:
            self.cancelled = True
            self.status.setText("Cancelando…")
            self.close_button.setEnabled(False)
        else:
            self.accept()

    def closeEvent(self, event):
        if self.running:
            event.ignore()
            self.cancelled = True
            self.status.setText("Cancelando…")
            self.close_button.setEnabled(False)
            return
        super().closeEvent(event)


def find_orphaned_sandbox_residues() -> list:
    """Busca carpetas de datos en ~/.var/app y ~/snap de apps ya desinstaladas."""
    residues = []
    home = os.path.expanduser("~")

    var_app = os.path.join(home, ".var", "app")
    if os.path.isdir(var_app):
        sys_apps = _flatpak_installed_apps("system") or set()
        usr_apps = _flatpak_installed_apps("user") or set()
        installed_fp = sys_apps | usr_apps
        if installed_fp or sys_apps is not None:
            try:
                for name in sorted(os.listdir(var_app)):
                    full = os.path.join(var_app, name)
                    if os.path.isdir(full) and _valid_flatpak_id(name) and name not in installed_fp:
                        residues.append((f"Residuo Flatpak: {name}", full))
            except OSError:
                pass

    snap_dir = os.path.join(home, "snap")
    if os.path.isdir(snap_dir):
        installed_snap = _snap_installed_names()
        if installed_snap is not None:
            try:
                for name in sorted(os.listdir(snap_dir)):
                    full = os.path.join(snap_dir, name)
                    if os.path.isdir(full) and _valid_snap_name(name) and name not in installed_snap:
                        residues.append((f"Residuo Snap: {name}", full))
            except OSError:
                pass

    return residues


class CleanupDialog(QDialog):
    scan_ready = Signal(object, object, object, object)
    clean_done = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Limpiar residuos")
        self.resize(700, 420)
        self.setModal(True)
        self._cache_candidates = []
        self._launcher_candidates = []
        self._working = True
        self.cleaned = False

        layout = QVBoxLayout(self)
        self.status = QLabel(
            "Buscando caché antigua y accesos de menú cuyo ejecutable ya no existe…"
        )
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Residuo", "Ruta"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.tree, 1)

        note = QLabel(
            "Se pueden limpiar archivos regulares de ~/.cache con más de 7 días. "
            "Los accesos rotos solo se borran de ~/.local/share/applications; "
            "no se eliminan programas ni archivos del sistema."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: gray;")
        layout.addWidget(note)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.clean_button = QPushButton("Limpiar seleccionados")
        self.clean_button.setEnabled(False)
        self.clean_button.clicked.connect(self._start_clean)
        buttons.addWidget(self.clean_button)
        self.close_button = QPushButton("Cancelar")
        self.close_button.setEnabled(False)
        self.close_button.clicked.connect(self._close_or_cancel)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)

        self.scan_ready.connect(self._on_scan_ready)
        self.clean_done.connect(self._on_clean_done)
        threading.Thread(target=self._scan, daemon=True).start()

    def _scan(self):
        cache_candidates, cache_errors = find_cache_cleanup_candidates()
        launcher_candidates, launcher_errors = find_orphaned_launcher_candidates()
        # La limpieza de este diálogo admite caché y accesos .desktop.
        # Los residuos de Flatpak/Snap tienen otro formato y no son lanzadores.
        self.scan_ready.emit(
            cache_candidates, cache_errors, launcher_candidates, launcher_errors
        )

    def _on_scan_ready(self, cache_candidates, cache_errors, launchers, launcher_errors):
        self._working = False
        self._cache_candidates = cache_candidates
        self._launcher_candidates = launchers
        self.tree.clear()

        if cache_candidates:
            total = sum(size for _path, size in cache_candidates)
            item = QTreeWidgetItem(
                [
                    f"Caché antigua · {len(cache_candidates)} archivos · {format_size(total)}",
                    "~/.cache",
                ]
            )
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Checked)
            item.setData(0, Qt.ItemDataRole.UserRole, "cache")
            self.tree.addTopLevelItem(item)

        for name, path, executable in launchers:
            item = QTreeWidgetItem(
                [f"{name} · ejecutable ausente", f"{path}\nEjecutable: {executable}"]
            )
            item.setToolTip(0, "Solo se quitará el acceso .desktop, no se borrará ningún programa.")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Checked)
            item.setData(0, Qt.ItemDataRole.UserRole, path)
            self.tree.addTopLevelItem(item)

        cache_count = len(cache_candidates)
        cache_bytes = sum(size for _path, size in cache_candidates)
        launcher_count = len(launchers)
        self.status.setText(
            f"Análisis: {cache_count} archivos de caché antiguos "
            f"({format_size(cache_bytes)}) y {launcher_count} accesos rotos. "
            "Revisa la lista y desmarca lo que quieras conservar."
        )
        self.clean_button.setEnabled(bool(cache_candidates or launchers))
        self._append_errors(cache_errors + launcher_errors)
        self.close_button.setEnabled(True)
        self.close_button.setText("Cerrar")

    def _start_clean(self):
        if self._working:
            return
        selected_launchers = [
            item.data(0, Qt.ItemDataRole.UserRole)
            for index in range(self.tree.topLevelItemCount())
            for item in [self.tree.topLevelItem(index)]
            if item.checkState(0) == Qt.CheckState.Checked
            and item.data(0, Qt.ItemDataRole.UserRole) != "cache"
        ]
        cache_checked = any(
            self.tree.topLevelItem(index).data(0, Qt.ItemDataRole.UserRole) == "cache"
            and self.tree.topLevelItem(index).checkState(0) == Qt.CheckState.Checked
            for index in range(self.tree.topLevelItemCount())
        )
        if not cache_checked and not selected_launchers:
            return
        self._working = True
        self.clean_button.setEnabled(False)
        self.close_button.setEnabled(False)
        self.status.setText("Limpiando y verificando los elementos seleccionados…")
        cache_candidates = self._cache_candidates if cache_checked else []
        threading.Thread(
            target=self._clean,
            args=(cache_candidates, selected_launchers),
            daemon=True,
        ).start()

    def _clean(self, cache_candidates, launchers):
        cache_bytes, cache_count, cache_errors = clean_cache_candidates(cache_candidates)
        launcher_count, launcher_errors, remaining = remove_orphaned_launchers(launchers)
        self.clean_done.emit(
            {
                "cache_bytes": cache_bytes,
                "cache_count": cache_count,
                "cache_errors": cache_errors,
                "launcher_count": launcher_count,
                "launcher_errors": launcher_errors,
                "remaining": remaining,
            }
        )

    def _on_clean_done(self, result):
        self._working = False
        self.cleaned = True
        self.status.setText(
            f"Verificación terminada. Caché: {format_size(result['cache_bytes'])} "
            f"liberados al borrar {result['cache_count']} archivos. "
            f"Accesos rotos eliminados: {result['launcher_count']}."
        )
        remaining = result["remaining"]
        if remaining:
            paths = "\n".join(path for _name, path, _exe in remaining[:8])
            more = f"\n… y {len(remaining) - 8} más." if len(remaining) > 8 else ""
            self.status.setText(
                self.status.text()
                + f"\n\nSiguen quedando {len(remaining)} accesos rotos "
                f"(no seleccionados o no eliminables):\n{paths}{more}"
            )
        else:
            self.status.setText(
                self.status.text() + "\nNo quedan accesos locales rotos en el menú."
            )
        self._append_errors(result["cache_errors"] + result["launcher_errors"])
        self.close_button.setEnabled(True)
        self.close_button.setText("Cerrar")

    def _append_errors(self, errors):
        if errors:
            details = "\n".join(errors[:5])
            if len(errors) > 5:
                details += f"\n… y {len(errors) - 5} errores más."
            self.status.setText(
                self.status.text() + f"\n\nNo se pudieron procesar algunos elementos:\n{details}"
            )

    def _close_or_cancel(self):
        if self._working:
            return
        self.accept()

    def closeEvent(self, event):
        if self._working:
            event.ignore()
            return
        super().closeEvent(event)


# ---------------------------------------------------------------------------
# Modo consola y punto de entrada
# ---------------------------------------------------------------------------

def print_listing() -> int:
    entries = scan_applications()
    managed = [entry for entry in entries if entry.package]
    print(f"{len(entries)} aplicaciones en el menú, {len(managed)} gestionadas por paquetes.\n")
    for entry in entries:
        package = entry.package or "—"
        print(f"{entry.name[:40]:40}  {entry.origin_detail:26}  {package}")
    return 0


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Desinstalador gráfico de aplicaciones del menú "
        "(sistema, Flatpak y Snap)."
    )
    parser.add_argument(
        "--listar",
        action="store_true",
        help="muestra por consola las aplicaciones y sus paquetes, sin abrir la ventana",
    )
    parser.add_argument(
        "--x11",
        action="store_true",
        help="fuerza el backend X11 de Qt (útil si la ventana sale en negro en Wayland)",
    )
    args = parser.parse_args(argv)

    if args.listar:
        return print_listing()

    if args.x11:
        os.environ["QT_QPA_PLATFORM"] = "xcb"

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Desinstalador")
    app.setApplicationDisplayName(APP_TITLE)
    app.setWindowIcon(QIcon.fromTheme("system-software-install"))

    window = UninstallerWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
