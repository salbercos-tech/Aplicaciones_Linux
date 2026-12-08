#!/usr/bin/env python3
"""Gestor portable de aplicaciones externas fuera de los repositorios (Debian/Fedora/Arch/openSUSE)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urljoin, urlparse

import requests
from PySide6 import QtCore, QtGui, QtSvg, QtWidgets

__version__ = "1.0.0"

JETBRAINS_TBA_API = (
    "https://data.services.jetbrains.com/products/releases"
    "?code=TBA&latest=true&type=release"
)
INFOMANIAK_KDRIVE_LATEST = "https://www.infomaniak.com/drive/latest"
GEARLEVER_FLATPAK_ID = "it.mijorus.gearlever"
FLATHUB_REPO_URL = "https://flathub.org/repo/flathub.flatpakrepo"
USER_AGENT = "ExternalAppsInstaller/1.0 (+https://localhost)"

ARCHIVE_EXTENSIONS = (
    ".tar.gz",
    ".tgz",
    ".tar.xz",
    ".txz",
    ".tar.bz2",
    ".tar.zst",
    ".zip",
    ".appimage",
)

DESKTOP_CATEGORY_BY_UI = {
    "Desarrollo": "Development",
    "Utilidades": "Utility",
    "Internet": "Network",
    "Oficina": "Office",
    "Multimedia": "AudioVideo",
    "Gráficos": "Graphics",
    "Sistema": "System",
}

_JETBRAINS_TOOLBOX_SVG = b"""<svg data-name="Layer 1" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" width="32" height="32">
  <defs>
    <linearGradient id="a" x1="2.18" y1="23.255" x2="30.041" y2="8.782" gradientUnits="userSpaceOnUse">
      <stop offset=".043" stop-color="#ff8618"/>
      <stop offset=".382" stop-color="#ff246e"/>
      <stop offset=".989" stop-color="#af1df5"/>
    </linearGradient>
  </defs>
  <title>JetBrains Toolbox</title>
  <path d="M26,22.4713l-6.83,3.8311V23.2578L26,19.4268v3.0445Z" fill="#fff"/>
  <path fill="#000001" d="M16 32.076L30 24.065 30 8.057 16 16.067 16 32.076"/>
  <path fill="#fff" d="M18.925 24.641L18.925 27.041 25.026 23.55 25.026 21.15 18.925 24.641"/>
  <path fill="url(#a)" d="M16 0.076L2 8.057 2 8.057 2 8.057 2 24.065 16 32.076 16 16.067 30 8.057 16 0.076"/>
</svg>
"""

_GRUB_BTRFS_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">
  <rect x="4" y="4" width="56" height="56" rx="12" fill="#27272a"/>
  <path d="M16 20h32M16 32h22M16 44h28" stroke="#e4e4e7" stroke-width="4" stroke-linecap="round"/>
  <circle cx="46" cy="32" r="6" fill="#22c55e"/>
  <path d="M43.5 32l1.8 1.8L49 30" stroke="#ffffff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" fill="none"/>
</svg>
"""

_APP_INSTALLER_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">
  <rect x="4" y="4" width="56" height="56" rx="14" fill="#3f3f46"/>
  <path d="M32 16v20m0 0l-9-9m9 9l9-9" stroke="#ffffff" stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round" fill="none"/>
  <path d="M18 44h28" stroke="#ffffff" stroke-width="4.5" stroke-linecap="round" fill="none"/>
</svg>
"""

_KDRIVE_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAABGdBTUEAALGPC/xhBQAAADhl"
    "WElmTU0AKgAAAAgAAYdpAAQAAAABAAAAGgAAAAAAAqACAAQAAAABAAAAQKADAAQAAAABAAAA"
    "QAAAAABlmWCKAAADf0lEQVR4Ae1bW2gTQRQ9szX2AWIp2uKTghWLINoiUgWhQouPPz8EFakP"
    "MBU/xC+VWj/Ex0dR1B9rFESwH2LxQ1ChEKpYqKhgkWItWkWLWhR8UKr4StY7qSUmZCYmnd3Z"
    "dGcgZHfuzZ1zzsydndndAKYYBYwCRgGjgH8VYDHqF+zZiKAFDLWwMUOJHIwiAYP0acMcHME6"
    "9kNJXMVBGDj5KB4T3BLFsePhGMIIYjUYi8YrvXFkxXreSfKcp406nMcOb1BORGHFhn1inTNn"
    "Ng4iZAecCZ59VEtZzqfHUE4uW9O7uethudqcB0eBuwIA5bDQ4KroaRpzWwDQpHuY5oLKNLhc"
    "MzOcs/n12j+FYYjmvTvIwz7sZG/8J8BYVzN8onRc7H4KjAHQ/c3XPrT69a8AvANo6e9vAWjf"
    "428BaBAYAXTPRbrbn+QEgKt1wIZ54sgNncDl52K7mxaTAm6q7cW2zAjwYq+4icmMADfV9mJb"
    "jlwGsyFakg+cXA7k58l/fWuQ7rMrvIR6QoAiQnFzLVBTJiff9gy4MiD3ydSqfQ4IEIJr9enJ"
    "n+kFGm4DvxXfvtEqAH8sdakWWDNX3m+HHgJ7u/njBfVFawqcXgFsni8mFSXGu7uA0FOxz3gt"
    "2gRorgb2LBLD/xkBttCeof2l2EeFRYsA2xcAq2aJ4Y/8AtZ3AOG3Yh9VFi1zgIw8J9b/Geh0"
    "gTxvS4sAvGFZWVoKNC6UeaizeVIATu/4MqCsUB1RUSTPClBMK8NTdJVwumgXQPZcalMFUC+Z"
    "LFWIo1WA9hdA8K6cxtmVQEGa/YE8gtyqTYBQH7AxDFzsB3o/ikFWTAWaqsT28Vq0CND6BNhF"
    "K7wooeefpgdyGvuXAJXFcp9srVoEuPc+Ee6NQaBrKLHu37PJlAKtlApOFC0CpCJy4H6q2nhd"
    "7UzaDUr2DXHPzI48I0A3jYrrr+TgT9ANE37jRGXxjACcVBONggifFARleiHQUiMwZlntyGYo"
    "OceTsb0eSa4ZPe/7AjTT3r96Wmo7r50SAEoLgA/fxT6ZWPz7hshflTyVApn0nCpfI4AqJXM1"
    "jhkBudpzqnDzt8W/qgqWc3GIO0+BnpwDrgqwjUd8BBxVFS/n4lg4ZiHIOkiEbQR+OOcIZA94"
    "OMaZuI/+aYoHCtlF9AJxFb0+SvuuCVzy8I449qCRfZvALA01o4BR4D8V+ANCrZ8Unvj2ZAAA"
    "AABJRU5ErkJggg=="
)

_SNAPPER_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="snapGrad" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#0ea5e9"/>
      <stop offset="100%" stop-color="#2563eb"/>
    </linearGradient>
  </defs>
  <rect width="128" height="128" rx="28" fill="url(#snapGrad)"/>
  <rect x="24" y="34" width="80" height="60" rx="12" fill="#0f172a" fill-opacity="0.25" stroke="#ffffff" stroke-width="4"/>
  <circle cx="64" cy="64" r="18" fill="none" stroke="#ffffff" stroke-width="5"/>
  <circle cx="64" cy="64" r="8" fill="#38bdf8"/>
  <rect x="48" y="24" width="32" height="10" rx="4" fill="#ffffff"/>
  <circle cx="90" cy="46" r="4" fill="#ffffff"/>
</svg>
"""

BUILTIN_ICONS: dict[str, tuple[bytes, str]] = {
    "jetbrains-toolbox.svg": (_JETBRAINS_TOOLBOX_SVG, ".svg"),
    "grub-btrfs.svg": (_GRUB_BTRFS_SVG, ".svg"),
    "snapper.svg": (_SNAPPER_SVG, ".svg"),
    "app-installer.svg": (_APP_INSTALLER_SVG, ".svg"),
    "kdrive.png": (base64.b64decode(_KDRIVE_PNG_B64), ".png"),
}

ProgressCallback = Callable[[str, int | None], None]


# ---------------------------------------------------------------------------
# Rutas y modelos
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AppPaths:
    """Agrupa las rutas de instalación, datos XDG y recursos locales."""

    data_dir: Path
    apps_dir: Path
    cache_dir: Path
    catalog_file: Path
    installed_file: Path
    applications_dir: Path
    icons_dir: Path
    bin_dir: Path


def get_default_paths(home: Path | None = None) -> AppPaths:
    """Construye las rutas XDG por defecto respetando variables de entorno."""
    base_home = home or Path.home()
    if home is not None:
        xdg_data_home = home / ".local" / "share"
        xdg_cache_home = home / ".cache"
    else:
        xdg_data_home = Path(os.environ.get("XDG_DATA_HOME", base_home / ".local" / "share"))
        xdg_cache_home = Path(os.environ.get("XDG_CACHE_HOME", base_home / ".cache"))

    data_dir = xdg_data_home / "external-apps-installer"
    return AppPaths(
        data_dir=data_dir,
        apps_dir=data_dir / "apps",
        cache_dir=xdg_cache_home / "external-apps-installer",
        catalog_file=data_dir / "catalog.json",
        installed_file=data_dir / "installed.json",
        applications_dir=xdg_data_home / "applications",
        icons_dir=xdg_data_home / "icons" / "hicolor",
        bin_dir=base_home / ".local" / "bin",
    )


@dataclass
class AppEntry:
    """Describe una aplicación externa instalable fuera de los repositorios."""

    id: str
    name: str
    url: str
    description: str = ""
    category: str = "Utilidades"
    desktop_category: str = "Utility"
    icon: str = ""
    exec_relpath: str = ""
    binary_name: str = ""
    desktop_id: str = ""
    startup_wm_class: str = ""
    resolver_hint: str = ""
    install_kind: str = "package"  # "package" | "git_make_system" | "system_package"
    fallback_url: str = ""
    builtin: bool = False
    extra_desktop_keys: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppEntry":
        """Crea una instancia desde un diccionario JSON."""
        return cls(
            id=str(data["id"]),
            name=str(data["name"]),
            url=str(data["url"]),
            description=str(data.get("description", "")),
            category=str(data.get("category", "Utilidades")),
            desktop_category=str(data.get("desktop_category", "Utility")),
            icon=str(data.get("icon", "")),
            exec_relpath=str(data.get("exec_relpath", "")),
            binary_name=str(data.get("binary_name", "")),
            desktop_id=str(data.get("desktop_id", "")),
            startup_wm_class=str(data.get("startup_wm_class", "")),
            resolver_hint=str(data.get("resolver_hint", "")),
            install_kind=str(data.get("install_kind", "package")),
            fallback_url=str(data.get("fallback_url", "")),
            builtin=bool(data.get("builtin", False)),
            extra_desktop_keys=dict(data.get("extra_desktop_keys", {})),
        )

    def to_dict(self) -> dict[str, Any]:
        """Convierte la entrada a un diccionario serializable."""
        return asdict(self)


@dataclass
class InstalledApp:
    """Registro persistente de una aplicación instalada por este gestor."""

    app_id: str
    name: str
    version: str
    source_url: str
    resolved_url: str
    install_dir: str
    exec_path: str
    desktop_file: str
    icon_file: str = ""
    bin_symlink: str = ""
    installed_at: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "InstalledApp":
        """Crea una instancia desde un diccionario JSON."""
        return cls(
            app_id=str(data["app_id"]),
            name=str(data["name"]),
            version=str(data.get("version", "")),
            source_url=str(data.get("source_url", "")),
            resolved_url=str(data.get("resolved_url", "")),
            install_dir=str(data["install_dir"]),
            exec_path=str(data["exec_path"]),
            desktop_file=str(data["desktop_file"]),
            icon_file=str(data.get("icon_file", "")),
            bin_symlink=str(data.get("bin_symlink", "")),
            installed_at=str(data.get("installed_at", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        """Convierte el registro a un diccionario serializable."""
        return asdict(self)


# ---------------------------------------------------------------------------
# Detección de distribución (Debian, Fedora, Arch, openSUSE)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DistroProfile:
    """Perfil de gestor de paquetes y rutas GRUB para la distribución actual."""

    family: str  # "debian" | "fedora" | "arch" | "suse" | "unknown"
    distro_id: str
    pkg_manager: str  # "apt-get" | "dnf" | "pacman" | "zypper" | ""
    grub_dir: str
    grub_cfg: str
    grub_mkconfig_cmd: str
    grub_script_check: str
    btrfs_deps_packages: tuple[str, ...]

    def build_install_deps_command(self) -> str:
        """Devuelve el comando de instalación de dependencias según la familia."""
        pkgs = " ".join(self.btrfs_deps_packages)
        if self.family == "debian":
            return f"apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y {pkgs}"
        if self.family == "fedora":
            return f"dnf install -y {pkgs}"
        if self.family == "arch":
            return f"pacman -S --needed --noconfirm {pkgs}"
        if self.family == "suse":
            return f"zypper --non-interactive install {pkgs}"
        return ""


def parse_os_release(path: Path | None = None) -> dict[str, str]:
    """Lee /etc/os-release y devuelve un diccionario clave-valor en minúsculas."""
    target = path or Path("/etc/os-release")
    if not target.is_file():
        return {}
    result: dict[str, str] = {}
    for line in target.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        result[key.strip()] = val.strip().strip('"').strip("'").lower()
    return result


def classify_distro_family(os_release: dict[str, str]) -> str:
    """Clasifica una distribución en debian, fedora, arch, suse o unknown."""
    distro_id = os_release.get("id") or os_release.get("ID", "")
    id_like = os_release.get("id_like") or os_release.get("ID_LIKE", "")
    tokens = {distro_id} | set(id_like.split())

    if tokens & {"debian", "ubuntu", "linuxmint", "pop", "neon"}:
        return "debian"
    if tokens & {"fedora", "rhel", "centos", "rocky", "almalinux"}:
        return "fedora"
    if tokens & {"arch", "manjaro", "endeavouros", "cachyos", "garuda"}:
        return "arch"
    if tokens & {"opensuse", "opensuse-leap", "opensuse-tumbleweed", "suse"}:
        return "suse"
    return "unknown"


def detect_distro(
    os_release_path: Path | None = None,
    boot_root: Path | None = None,
) -> DistroProfile:
    """Detecta la distribución y adapta rutas de GRUB y gestor de paquetes."""
    info = parse_os_release(os_release_path)
    distro_id = info.get("ID") or info.get("id") or "linux"
    family = classify_distro_family(
        {"id": distro_id, "id_like": info.get("ID_LIKE") or info.get("id_like") or ""}
    )

    boot = boot_root or Path("/boot")
    has_grub2_dir = (boot / "grub2").is_dir()
    has_grub2_mkconfig = bool(shutil.which("grub2-mkconfig"))

    if family == "debian":
        return DistroProfile(
            family="debian",
            distro_id=distro_id,
            pkg_manager="apt-get",
            grub_dir="/boot/grub",
            grub_cfg="/boot/grub/grub.cfg",
            grub_mkconfig_cmd="update-grub" if shutil.which("update-grub") else "grub-mkconfig -o /boot/grub/grub.cfg",
            grub_script_check="grub-script-check",
            btrfs_deps_packages=("btrfs-progs", "grub-common", "make", "git", "inotify-tools"),
        )
    if family == "fedora":
        return DistroProfile(
            family="fedora",
            distro_id=distro_id,
            pkg_manager="dnf",
            grub_dir="/boot/grub2",
            grub_cfg="/boot/grub2/grub.cfg",
            grub_mkconfig_cmd="grub2-mkconfig -o /boot/grub2/grub.cfg",
            grub_script_check="grub2-script-check",
            btrfs_deps_packages=("btrfs-progs", "grub2-tools", "make", "git", "inotify-tools"),
        )
    if family == "arch":
        return DistroProfile(
            family="arch",
            distro_id=distro_id,
            pkg_manager="pacman",
            grub_dir="/boot/grub",
            grub_cfg="/boot/grub/grub.cfg",
            grub_mkconfig_cmd="grub-mkconfig -o /boot/grub/grub.cfg",
            grub_script_check="grub-script-check",
            btrfs_deps_packages=("btrfs-progs", "grub", "make", "git", "inotify-tools"),
        )
    if family == "suse":
        return DistroProfile(
            family="suse",
            distro_id=distro_id,
            pkg_manager="zypper",
            grub_dir="/boot/grub2",
            grub_cfg="/boot/grub2/grub.cfg",
            grub_mkconfig_cmd="grub2-mkconfig -o /boot/grub2/grub.cfg",
            grub_script_check="grub2-script-check",
            btrfs_deps_packages=("btrfsprogs", "grub2", "make", "git", "inotify-tools"),
        )

    use_grub2 = has_grub2_dir or has_grub2_mkconfig
    return DistroProfile(
        family="unknown",
        distro_id=distro_id,
        pkg_manager="",
        grub_dir="/boot/grub2" if use_grub2 else "/boot/grub",
        grub_cfg="/boot/grub2/grub.cfg" if use_grub2 else "/boot/grub/grub.cfg",
        grub_mkconfig_cmd="grub2-mkconfig -o /boot/grub2/grub.cfg" if use_grub2 else "grub-mkconfig -o /boot/grub/grub.cfg",
        grub_script_check="grub2-script-check" if use_grub2 else "grub-script-check",
        btrfs_deps_packages=("btrfs-progs", "make", "git", "inotify-tools"),
    )


# ---------------------------------------------------------------------------
# Catálogo e iconos integrados
# ---------------------------------------------------------------------------


def get_builtin_apps() -> list[AppEntry]:
    """Devuelve las aplicaciones preconfiguradas con su logo y metadatos."""
    return [
        AppEntry(
            id="jetbrains-toolbox",
            name="JetBrains Toolbox",
            url="https://www.jetbrains.com/toolbox-app/download/download-thanks.html?platform=linux",
            description=(
                "Gestor oficial de IDEs y herramientas de JetBrains "
                "(IntelliJ IDEA, PyCharm, WebStorm, CLion, Rider, etc.)."
            ),
            category="Desarrollo",
            desktop_category="Development",
            icon="jetbrains-toolbox.svg",
            exec_relpath="bin/jetbrains-toolbox",
            binary_name="jetbrains-toolbox",
            desktop_id="jetbrains-toolbox.desktop",
            startup_wm_class="jetbrains-toolbox",
            resolver_hint="jetbrains_toolbox",
            builtin=True,
        ),
        AppEntry(
            id="kdrive",
            name="Infomaniak kDrive",
            url=INFOMANIAK_KDRIVE_LATEST,
            fallback_url="https://download.storage.infomaniak.com/drive/desktopclient/kDrive-3.8.9.2-amd64.AppImage",
            description=(
                "Cliente oficial de sincronización en la nube de Infomaniak kDrive "
                "(descarga automáticamente la última versión AppImage para tu arquitectura)."
            ),
            category="Utilidades",
            desktop_category="Utility",
            icon="kdrive.png",
            binary_name="kdrive",
            desktop_id="kdrive.desktop",
            startup_wm_class="kDrive",
            resolver_hint="infomaniak_kdrive",
            builtin=True,
        ),
        AppEntry(
            id="grub-btrfs",
            name="grub-btrfs",
            url="https://github.com/Antynea/grub-btrfs.git",
            description=(
                "Integra instantáneas Btrfs en el menú de arranque GRUB y activa el demonio "
                "grub-btrfsd. Genérico para Debian, Fedora, Arch y openSUSE."
            ),
            category="Sistema",
            desktop_category="System",
            icon="grub-btrfs.svg",
            binary_name="grub-btrfsd",
            desktop_id="grub-btrfs.desktop",
            install_kind="git_make_system",
            extra_desktop_keys={"Terminal": "true"},
            builtin=True,
        ),
        AppEntry(
            id="snapper",
            name="Snapper",
            url="http://snapper.io/",
            description=(
                "Herramienta de gestión de instantáneas Btrfs y LVM con soporte para "
                "Debian, Fedora, Arch y derivados."
            ),
            category="Sistema",
            desktop_category="System",
            icon="snapper.svg",
            binary_name="snapper",
            desktop_id="snapper.desktop",
            install_kind="system_package",
            extra_desktop_keys={"Terminal": "true"},
            builtin=True,
        ),
        AppEntry(
            id="github-copilot",
            name="GitHub Copilot",
            url="https://gh.io/copilot-app-linux",
            fallback_url="https://github.com/github/app/releases/latest/download/GitHub-Copilot-linux-x64.AppImage",
            description=(
                "Aplicación de escritorio de GitHub Copilot para Linux "
                "(AppImage integrado mediante Gear Lever)."
            ),
            category="Desarrollo",
            desktop_category="Development",
            icon="github-copilot.png",
            binary_name="github-copilot",
            desktop_id="github_copilot.desktop",
            startup_wm_class="github",
            resolver_hint="github_copilot_appimage",
            builtin=True,
        ),
        AppEntry(
            id="opencode",
            name="OpenCode",
            url="https://opencode.ai/update/api/latest/desktop/opencode/opencode-desktop-linux-x86_64.AppImage",
            description="Agente de programación open source para escritorio de OpenCode.",
            category="Desarrollo",
            desktop_category="Development",
            icon="opencode.png",
            binary_name="opencode",
            desktop_id="opencode.desktop",
            startup_wm_class="opencode",
            builtin=True,
        ),
        AppEntry(
            id="antigravity",
            name="Antigravity",
            url="https://storage.googleapis.com/antigravity-public/antigravity-hub/2.36.0-5596661662220288/linux-x64/Antigravity.tar.gz",
            description="Aplicación de escritorio de Google con agentes de IA para desarrollo.",
            category="Desarrollo",
            desktop_category="Development",
            icon="antigravity.png",
            exec_relpath="antigravity",
            binary_name="antigravity",
            desktop_id="antigravity.desktop",
            builtin=True,
        ),
        AppEntry(
            id="visual-studio-code",
            name="Visual Studio Code",
            url="https://update.code.visualstudio.com/latest/linux-x64/stable",
            description="Editor de código fuente de Microsoft para desarrollo.",
            category="Desarrollo",
            desktop_category="Development",
            icon="visual-studio-code.png",
            exec_relpath="code",
            binary_name="code",
            desktop_id="code.desktop",
            startup_wm_class="Code",
            builtin=True,
        ),
    ]


def get_icon_bytes(icon_spec: str, data_dir: Path | None = None) -> tuple[bytes, str] | None:
    """Obtiene los bytes y la extensión del logotipo desde archivo local o icono embebido."""
    if not icon_spec:
        return None
    candidate = Path(icon_spec).expanduser()
    if candidate.is_file():
        return candidate.read_bytes(), candidate.suffix.lower() or ".png"
    if data_dir is not None:
        user_icon = data_dir / "icons" / icon_spec
        if user_icon.is_file():
            return user_icon.read_bytes(), user_icon.suffix.lower() or ".png"
    if icon_spec in {"github-copilot.png", "antigravity.png", "visual-studio-code.png", "opencode.png"}:
        app_icon = Path(__file__).resolve().parent / "assets" / icon_spec
        if app_icon.is_file():
            return app_icon.read_bytes(), ".png"
    if icon_spec in BUILTIN_ICONS:
        return BUILTIN_ICONS[icon_spec]
    return None


def slugify_app_id(name: str) -> str:
    """Genera un identificador seguro en minúsculas a partir del nombre."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug or "app-externa"


class AppCatalog:
    """Gestiona la combinación del catálogo base y las apps añadidas por el usuario."""

    def __init__(self, paths: AppPaths) -> None:
        self.paths = paths

    def load(self) -> list[AppEntry]:
        """Carga las aplicaciones combinando las integradas y las personalizadas."""
        entries_by_id: dict[str, AppEntry] = {app.id: app for app in get_builtin_apps()}
        if self.paths.catalog_file.is_file():
            raw = json.loads(self.paths.catalog_file.read_text(encoding="utf-8"))
            for item in raw.get("apps", []):
                entry = AppEntry.from_dict(item)
                entries_by_id[entry.id] = entry
        return list(entries_by_id.values())

    def save_custom_apps(self, apps: list[AppEntry]) -> None:
        """Guarda las entradas no integradas en el catálogo de usuario."""
        self.paths.data_dir.mkdir(parents=True, exist_ok=True)
        builtin_ids = {app.id for app in get_builtin_apps()}
        custom = [app.to_dict() for app in apps if not app.builtin or app.id not in builtin_ids]
        payload = {"version": 1, "apps": custom}
        self.paths.catalog_file.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def add_app(self, entry: AppEntry) -> list[AppEntry]:
        """Añade o actualiza una aplicación en el catálogo y devuelve la lista completa."""
        apps = self.load()
        updated = [app for app in apps if app.id != entry.id]
        updated.append(entry)
        self.save_custom_apps(updated)
        return self.load()

    def remove_custom_app(self, app_id: str) -> list[AppEntry]:
        """Elimina una aplicación personalizada del catálogo."""
        apps = self.load()
        remaining = [app for app in apps if not (app.id == app_id and not app.builtin)]
        self.save_custom_apps(remaining)
        return self.load()


# ---------------------------------------------------------------------------
# Resolución de enlaces de descarga
# ---------------------------------------------------------------------------


class ResolutionError(RuntimeError):
    """Error al resolver la URL final de descarga de una aplicación."""


@dataclass(frozen=True)
class ResolvedDownload:
    """Resultado de resolver una página o enlace de descarga."""

    url: str
    filename: str
    version: str = ""
    checksum_url: str = ""
    package_kind: str = ""


def infer_package_kind(filename_or_url: str) -> str:
    """Determina el tipo de paquete a partir del nombre de archivo o URL."""
    lower = urlparse(filename_or_url).path.lower()
    if lower.endswith((".tar.gz", ".tgz")):
        return "tar.gz"
    if lower.endswith((".tar.xz", ".txz")):
        return "tar.xz"
    if lower.endswith(".tar.bz2"):
        return "tar.bz2"
    if lower.endswith(".tar.zst"):
        return "tar.zst"
    if lower.endswith(".zip"):
        return "zip"
    if lower.endswith(".appimage"):
        return "appimage"
    return "binary"


def _filename_from_disposition(header_value: str | None) -> str:
    if not header_value:
        return ""
    match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";\r\n]+)"?', header_value, re.IGNORECASE)
    return unquote(match.group(1).strip()) if match else ""


def _filename_from_url(url: str) -> str:
    path = unquote(urlparse(url).path)
    return path.rsplit("/", 1)[-1]


def _is_arm64() -> bool:
    return platform.machine().lower() in ("aarch64", "arm64")


def _is_jetbrains_toolbox_url(url: str, resolver_hint: str = "") -> bool:
    if resolver_hint == "jetbrains_toolbox":
        return True
    parsed = urlparse(url)
    return "jetbrains.com" in parsed.netloc.lower() and "toolbox" in parsed.path.lower()


def _is_infomaniak_kdrive_url(url: str, resolver_hint: str = "") -> bool:
    if resolver_hint == "infomaniak_kdrive":
        return True
    lower = url.lower()
    return "infomaniak.com/drive/latest" in lower or "download.storage.infomaniak.com/drive/desktopclient" in lower


def resolve_jetbrains_toolbox(
    source_url: str,
    session: requests.Session | None = None,
    timeout: int = 20,
) -> ResolvedDownload:
    """Resuelve la última versión Linux de JetBrains Toolbox vía API oficial o fallback HTML."""
    client = session or requests.Session()
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}

    api_error: Exception | None = None
    try:
        resp = client.get(JETBRAINS_TBA_API, headers=headers, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        releases = payload.get("TBA") or []
        if releases:
            latest = releases[0]
            downloads = latest.get("downloads") or {}
            platform_key = "linuxARM64" if _is_arm64() else "linux"
            info = downloads.get(platform_key) or downloads.get("linux")
            if info and info.get("link"):
                link = str(info["link"])
                filename = _filename_from_url(link) or "jetbrains-toolbox.tar.gz"
                version = str(latest.get("version") or latest.get("build") or "")
                checksum_url = str(info.get("checksumLink") or "")
                return ResolvedDownload(
                    url=link,
                    filename=filename,
                    version=version,
                    checksum_url=checksum_url,
                    package_kind=infer_package_kind(filename),
                )
    except Exception as exc:
        api_error = exc

    try:
        page = client.get(source_url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
        page.raise_for_status()
        match = re.search(
            r"https://download(?:-cdn)?\.jetbrains\.com/toolbox/jetbrains-toolbox-[0-9.]+\.tar\.gz",
            page.text,
        )
        if match:
            link = match.group(0)
            filename = _filename_from_url(link)
            ver_match = re.search(r"jetbrains-toolbox-([0-9.]+)\.tar\.gz", filename)
            return ResolvedDownload(
                url=link,
                filename=filename,
                version=ver_match.group(1) if ver_match else "",
                package_kind="tar.gz",
            )
    except Exception as html_exc:
        raise ResolutionError(
            f"No se pudo resolver la descarga de JetBrains Toolbox: {api_error or html_exc}"
        ) from html_exc

    raise ResolutionError(
        f"No se encontró el enlace Linux de JetBrains Toolbox ({api_error or 'respuesta vacía'})."
    )


def resolve_infomaniak_kdrive(
    source_url: str,
    fallback_url: str = "",
    session: requests.Session | None = None,
    timeout: int = 20,
) -> ResolvedDownload:
    """Resuelve la última versión Linux AppImage de Infomaniak kDrive."""
    client = session or requests.Session()
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}

    api_error: Exception | None = None
    try:
        resp = client.get(INFOMANIAK_KDRIVE_LATEST, headers=headers, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        key = "linux-arm64" if _is_arm64() else "linux-amd64"
        info = payload.get(key) or payload.get("linux-amd64") or {}
        dl_url = str(info.get("downloadurl") or "")
        if dl_url:
            filename = _filename_from_url(dl_url) or "kDrive.AppImage"
            return ResolvedDownload(
                url=dl_url,
                filename=filename,
                version=str(info.get("version") or ""),
                package_kind=infer_package_kind(filename),
            )
    except Exception as exc:
        api_error = exc

    candidate = fallback_url or (source_url if source_url.lower().endswith(".appimage") else "")
    if candidate:
        filename = _filename_from_url(candidate) or "kDrive.AppImage"
        ver_match = re.search(r"kDrive-([0-9.]+)-", filename, re.IGNORECASE)
        return ResolvedDownload(
            url=candidate,
            filename=filename,
            version=ver_match.group(1) if ver_match else "",
            package_kind=infer_package_kind(filename),
        )

    raise ResolutionError(
        f"No se pudo resolver la última versión de kDrive ({api_error or 'respuesta vacía'})."
    )


def _score_linux_asset(name_or_url: str) -> int:
    lower = name_or_url.lower()
    if any(tok in lower for tok in ("win32", "windows", "macos", "darwin", ".exe", ".dmg", ".msi")):
        return -100
    if not any(lower.endswith(ext) or ext in lower for ext in ARCHIVE_EXTENSIONS):
        return -50

    score = 0
    if lower.endswith(".appimage") or ".appimage" in lower:
        score += 40
    elif lower.endswith((".tar.gz", ".tgz", ".tar.xz")):
        score += 20

    arm64 = _is_arm64()
    if arm64 and any(tok in lower for tok in ("arm64", "aarch64")):
        score += 30
    elif not arm64 and any(tok in lower for tok in ("x86_64", "amd64", "x64")):
        score += 30
    elif (arm64 and any(tok in lower for tok in ("x86_64", "amd64", "x64"))) or (
        not arm64 and any(tok in lower for tok in ("arm64", "aarch64"))
    ):
        score -= 40

    if "linux" in lower:
        score += 10
    return score


def _find_candidate_link_in_html(html: str, base_url: str) -> str | None:
    meta_refresh = re.search(
        r'<meta[^>]+http-equiv=["\']refresh["\'][^>]+content=["\'][^"\']*url=([^"\'>\s]+)',
        html,
        re.IGNORECASE,
    )
    if meta_refresh:
        return urljoin(base_url, meta_refresh.group(1).strip())

    hrefs = re.findall(r'href=["\']([^"\']+)["\']', html, re.IGNORECASE)
    scored: list[tuple[int, str]] = []
    for raw_href in hrefs:
        abs_url = urljoin(base_url, raw_href)
        sc = _score_linux_asset(abs_url)
        if sc > 0:
            scored.append((sc, abs_url))

    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    return scored[0][1]


def _resolve_github_release_asset(
    url: str,
    client: requests.Session,
    timeout: int = 20,
) -> ResolvedDownload | None:
    parsed = urlparse(url)
    if "github.com" not in parsed.netloc.lower():
        return None
    match = re.match(r"^/([^/]+)/([^/]+)/releases(?:/tag/([^/]+))?", parsed.path)
    if not match:
        return None
    owner, repo, tag = match.group(1), match.group(2), match.group(3)
    api_url = (
        f"https://api.github.com/repos/{owner}/{repo}/releases/tags/{tag}"
        if tag
        else f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
    )
    try:
        resp = client.get(
            api_url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception:
        return None

    assets = payload.get("assets") or []
    scored: list[tuple[int, dict[str, Any]]] = []
    for asset in assets:
        dl_url = str(asset.get("browser_download_url") or "")
        name = str(asset.get("name") or "")
        sc = _score_linux_asset(name or dl_url)
        if sc > 0 and dl_url:
            scored.append((sc, asset))

    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    best = scored[0][1]
    dl_url = str(best["browser_download_url"])
    filename = str(best.get("name") or _filename_from_url(dl_url))
    version = str(payload.get("tag_name") or "").lstrip("v")
    return ResolvedDownload(
        url=dl_url,
        filename=filename,
        version=version,
        package_kind=infer_package_kind(filename),
    )


def resolve_download_url(
    source_url: str,
    resolver_hint: str = "",
    fallback_url: str = "",
    session: requests.Session | None = None,
    timeout: int = 20,
) -> ResolvedDownload:
    """Resuelve una URL directa o página web de descarga a un archivo instalable."""
    if _is_jetbrains_toolbox_url(source_url, resolver_hint=resolver_hint):
        return resolve_jetbrains_toolbox(source_url, session=session, timeout=timeout)
    if _is_infomaniak_kdrive_url(source_url, resolver_hint=resolver_hint):
        return resolve_infomaniak_kdrive(
            source_url, fallback_url=fallback_url, session=session, timeout=timeout
        )

    # Resolver específico para GitHub Copilot AppImage
    if resolver_hint == "github_copilot_appimage":
        client_gh = session or requests.Session()
        arch_suffix = "arm64" if _is_arm64() else "x64"
        direct_url = f"https://github.com/github/app/releases/latest/download/GitHub-Copilot-linux-{arch_suffix}.AppImage"
        try:
            head = client_gh.head(
                source_url,
                headers={"User-Agent": USER_AGENT},
                allow_redirects=True,
                timeout=timeout,
            )
            final = str(head.url)
            if final.lower().endswith(".appimage"):
                fname = _filename_from_url(final) or f"GitHub-Copilot-linux-{arch_suffix}.AppImage"
                ver_m = re.search(r"(\d+\.\d+[\d.]*)", fname)
                return ResolvedDownload(
                    url=final,
                    filename=fname,
                    version=ver_m.group(1) if ver_m else "",
                    package_kind="appimage",
                )
        except Exception:
            pass
        # Fallback directo
        fname_fb = fallback_url and _filename_from_url(fallback_url) or f"GitHub-Copilot-linux-{arch_suffix}.AppImage"
        fb = fallback_url or direct_url
        return ResolvedDownload(url=fb, filename=fname_fb, package_kind="appimage")

    client = session or requests.Session()
    direct_name = _filename_from_url(source_url)
    if direct_name.lower().endswith(ARCHIVE_EXTENSIONS):
        return ResolvedDownload(
            url=source_url,
            filename=direct_name,
            package_kind=infer_package_kind(direct_name),
        )

    try:
        resp = client.get(
            source_url,
            headers={"User-Agent": USER_AGENT},
            stream=True,
            allow_redirects=True,
            timeout=timeout,
        )
        resp.raise_for_status()
    except Exception as exc:
        raise ResolutionError(f"Error al consultar {source_url}: {exc}") from exc

    final_url = str(resp.url)
    content_type = (resp.headers.get("Content-Type") or "").lower()
    disp_name = _filename_from_disposition(resp.headers.get("Content-Disposition"))
    filename = disp_name or _filename_from_url(final_url)

    if "text/html" not in content_type and filename:
        resp.close()
        return ResolvedDownload(
            url=final_url,
            filename=filename,
            package_kind=infer_package_kind(filename),
        )

    html = resp.text
    resp.close()
    gh_release = _resolve_github_release_asset(final_url, client=client, timeout=timeout)
    if gh_release is not None:
        return gh_release

    candidate = _find_candidate_link_in_html(html, final_url)
    if candidate:
        cand_name = _filename_from_url(candidate) or "package.bin"
        return ResolvedDownload(
            url=candidate,
            filename=cand_name,
            package_kind=infer_package_kind(cand_name),
        )

    raise ResolutionError(
        f"La URL {source_url} devolvió HTML y no contiene un enlace directo (.tar.gz, .zip, .AppImage) para Linux."
    )


# ---------------------------------------------------------------------------
# Integración en el menú del sistema (XDG .desktop / hicolor / SyCoCa)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DesktopIntegrationResult:
    """Rutas generadas al integrar una aplicación en el menú del sistema."""

    desktop_file: Path
    icon_file: Path | None
    bin_symlink: Path | None


def _desktop_filename(app: AppEntry) -> str:
    if app.desktop_id:
        return app.desktop_id if app.desktop_id.endswith(".desktop") else f"{app.desktop_id}.desktop"
    return f"{app.id}.desktop"


def _icon_theme_target(paths: AppPaths, app_id: str, suffix: str) -> Path:
    if suffix == ".svg":
        return paths.icons_dir / "scalable" / "apps" / f"{app_id}.svg"
    if suffix in (".png", ".xpm", ".ico"):
        return paths.icons_dir / "256x256" / "apps" / f"{app_id}{suffix}"
    return paths.icons_dir / "256x256" / "apps" / f"{app_id}.png"


def install_icon(
    paths: AppPaths,
    app: AppEntry,
    install_dir: Path | None = None,
) -> Path | None:
    """Instala el logotipo de la app en el tema hicolor local del usuario."""
    icon_data = get_icon_bytes(app.icon, data_dir=paths.data_dir)
    if icon_data is None and install_dir is not None and install_dir.is_dir():
        for pattern in ("*.svg", "*.png"):
            matches = sorted(install_dir.rglob(pattern))
            if matches:
                icon_data = (matches[0].read_bytes(), matches[0].suffix.lower())
                break

    if icon_data is None:
        return None

    raw_bytes, suffix = icon_data
    target = _icon_theme_target(paths, app.id, suffix)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw_bytes)
    return target


def refresh_system_menu_caches(paths: AppPaths) -> list[str]:
    """Actualiza las cachés de aplicaciones e iconos en KDE/GNOME/XFCE."""
    executed: list[str] = []
    commands: list[list[str]] = []

    if shutil.which("update-desktop-database"):
        commands.append(["update-desktop-database", str(paths.applications_dir)])
    if shutil.which("gtk-update-icon-cache"):
        commands.append(["gtk-update-icon-cache", "-f", "-t", str(paths.icons_dir)])
    for sycoca in ("kbuildsycoca6", "kbuildsycoca5"):
        if shutil.which(sycoca):
            commands.append([sycoca, "--noincremental"])
            break

    for cmd in commands:
        try:
            subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=15,
            )
            executed.append(cmd[0])
        except Exception:
            continue
    return executed


def integrate_desktop_entry(
    paths: AppPaths,
    app: AppEntry,
    exec_path: Path,
    install_dir: Path,
    exec_override: str = "",
    create_symlink: bool = True,
) -> DesktopIntegrationResult:
    """Crea la entrada .desktop, instala el icono, crea enlace en ~/.local/bin y refresca el menú."""
    paths.applications_dir.mkdir(parents=True, exist_ok=True)
    paths.bin_dir.mkdir(parents=True, exist_ok=True)

    icon_file = install_icon(paths, app, install_dir=install_dir)
    icon_value = app.id if icon_file is not None else "application-x-executable"

    bin_symlink: Path | None = None
    if create_symlink:
        bin_name = app.binary_name or app.id
        bin_symlink = paths.bin_dir / bin_name
        if bin_symlink.is_symlink() or bin_symlink.exists():
            bin_symlink.unlink()
        bin_symlink.symlink_to(exec_path)

    desktop_category = app.desktop_category or DESKTOP_CATEGORY_BY_UI.get(app.category, "Utility")
    if not desktop_category.endswith(";"):
        desktop_category = f"{desktop_category};"

    terminal_val = app.extra_desktop_keys.get("Terminal", "false")
    exec_line = exec_override or f"{exec_path} %u"

    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Version=1.0",
        f"Name={app.name}",
        f"Comment={app.description or app.name}",
        f"Exec={exec_line}",
        f"Icon={icon_value}",
        f"Categories={desktop_category}",
        f"Terminal={terminal_val}",
        "StartupNotify=true",
    ]
    if app.startup_wm_class:
        lines.append(f"StartupWMClass={app.startup_wm_class}")
    if icon_file is not None:
        lines.append(f"X-Icon-Path={icon_file}")
    lines.append(f"X-External-App-Id={app.id}")
    for key, val in app.extra_desktop_keys.items():
        if key != "Terminal":
            lines.append(f"{key}={val}")

    desktop_file = paths.applications_dir / _desktop_filename(app)
    desktop_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(desktop_file, 0o755)

    refresh_system_menu_caches(paths)
    return DesktopIntegrationResult(
        desktop_file=desktop_file,
        icon_file=icon_file,
        bin_symlink=bin_symlink,
    )


def remove_desktop_integration(
    paths: AppPaths,
    desktop_file: Path | None,
    icon_file: Path | None,
    bin_symlink: Path | None,
) -> None:
    """Elimina la entrada .desktop, el icono y el symlink, y refresca las cachés del menú."""
    for target in (desktop_file, icon_file, bin_symlink):
        if target is not None and (target.is_symlink() or target.is_file()):
            target.unlink()
    refresh_system_menu_caches(paths)


def _extract_exec_binary(exec_raw: str) -> str:
    """Extrae la ruta del binario ignorando envoltorios como 'env VAR=VAL ...'."""
    try:
        tokens = shlex.split(exec_raw)
    except ValueError:
        tokens = exec_raw.split()
    for token in tokens:
        if token == "env" or ("=" in token and not token.startswith("/")):
            continue
        if token.startswith("%"):
            continue
        return token
    return ""


def _is_command_available(command: str) -> bool:
    """Comprueba si un ejecutable indicado por ruta o nombre está disponible."""
    if not command:
        return False
    candidate = Path(command).expanduser()
    if candidate.is_absolute() or "/" in command:
        return candidate.exists()
    return shutil.which(command) is not None


def detect_existing_desktop_entry(paths: AppPaths, app: AppEntry) -> dict[str, str] | None:
    """Detecta si ya existe una entrada .desktop para la app en ~/.local/share/applications."""
    candidate = paths.applications_dir / _desktop_filename(app)
    if not candidate.is_file() and paths.applications_dir.is_dir():
        app_name_low = app.name.strip().lower()
        for entry in sorted(paths.applications_dir.glob("*.desktop")):
            content = entry.read_text(encoding="utf-8", errors="replace")
            name_m = re.search(r"^(?:X-AppImage-Name|Name)=(.+)$", content, re.MULTILINE)
            if name_m and name_m.group(1).strip().lower() == app_name_low:
                candidate = entry
                break

    if not candidate.is_file():
        return None
    text = candidate.read_text(encoding="utf-8", errors="replace")
    tryexec_match = re.search(r"^TryExec=(.+)$", text, re.MULTILINE)
    exec_match = re.search(r"^Exec=(.+)$", text, re.MULTILINE)
    icon_path_match = re.search(r"^X-Icon-Path=(.+)$", text, re.MULTILINE)
    icon_match = re.search(r"^Icon=(.+)$", text, re.MULTILINE)

    exec_cmd = tryexec_match.group(1).strip() if tryexec_match else ""
    if not exec_cmd and exec_match:
        exec_cmd = _extract_exec_binary(exec_match.group(1).strip())

    icon_file = ""
    if icon_path_match:
        icon_file = icon_path_match.group(1).strip()
    elif icon_match and icon_match.group(1).strip().startswith("/"):
        icon_file = icon_match.group(1).strip()

    return {
        "desktop_file": str(candidate),
        "exec_path": exec_cmd,
        "icon_file": icon_file,
    }


# ---------------------------------------------------------------------------
# Motor de instalación / desinstalación
# ---------------------------------------------------------------------------


class InstallError(RuntimeError):
    """Error durante la descarga, extracción o desinstalación de una app."""


@dataclass(frozen=True)
class AppStatus:
    """Estado actual de una aplicación en el sistema."""

    state: str  # "managed" | "system" | "not_installed"
    installed: InstalledApp | None = None
    system_desktop_file: str = ""
    system_exec_path: str = ""
    system_icon_file: str = ""


class InstalledRegistry:
    """Registro persistente de aplicaciones gestionadas por este instalador."""

    def __init__(self, paths: AppPaths) -> None:
        self.paths = paths

    def load(self) -> dict[str, InstalledApp]:
        if not self.paths.installed_file.is_file():
            return {}
        raw = json.loads(self.paths.installed_file.read_text(encoding="utf-8"))
        return {
            app_id: InstalledApp.from_dict(data)
            for app_id, data in raw.get("installed", {}).items()
        }

    def save(self, entries: dict[str, InstalledApp]) -> None:
        self.paths.data_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "installed": {app_id: item.to_dict() for app_id, item in entries.items()},
        }
        self.paths.installed_file.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def put(self, record: InstalledApp) -> None:
        entries = self.load()
        entries[record.app_id] = record
        self.save(entries)

    def remove(self, app_id: str) -> None:
        entries = self.load()
        if app_id in entries:
            del entries[app_id]
            self.save(entries)


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _make_executable(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _download_file(
    url: str,
    dest: Path,
    progress: ProgressCallback | None = None,
    session: requests.Session | None = None,
    timeout: int = 30,
) -> None:
    client = session or requests.Session()
    with client.get(url, headers={"User-Agent": USER_AGENT}, stream=True, timeout=timeout) as resp:
        resp.raise_for_status()
        total_raw = resp.headers.get("Content-Length")
        total = int(total_raw) if total_raw and total_raw.isdigit() else None
        downloaded = 0
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=1024 * 64):
                if not chunk:
                    continue
                fh.write(chunk)
                downloaded += len(chunk)
                if progress is not None:
                    pct = int((downloaded * 100) / total) if total else None
                    mb_done = downloaded / (1024 * 1024)
                    if total:
                        progress(f"Descargando: {mb_done:.1f} / {total / (1024 * 1024):.1f} MB", pct)
                    else:
                        progress(f"Descargando: {mb_done:.1f} MB", None)


def _verify_sha256_if_available(
    file_path: Path,
    checksum_url: str,
    session: requests.Session | None = None,
    timeout: int = 15,
) -> None:
    if not checksum_url:
        return
    client = session or requests.Session()
    resp = client.get(checksum_url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    resp.raise_for_status()
    tokens = resp.text.strip().split()
    if not tokens or len(tokens[0]) != 64:
        return
    expected = tokens[0].lower()
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    actual = digest.hexdigest().lower()
    if actual != expected:
        raise InstallError(
            f"Error de integridad SHA-256: esperado {expected[:12]}..., recibido {actual[:12]}..."
        )


def _safe_extract_tar(archive: Path, target_dir: Path) -> None:
    with tarfile.open(archive, "r:*") as tf:
        for member in tf.getmembers():
            dest_path = (target_dir / member.name).resolve()
            if not _is_within(dest_path, target_dir) and dest_path != target_dir.resolve():
                raise InstallError(f"Ruta insegura en el archivo tar: {member.name}")
        try:
            tf.extractall(target_dir, filter="data")
        except TypeError:
            tf.extractall(target_dir)


def _safe_extract_zip(archive: Path, target_dir: Path) -> None:
    with zipfile.ZipFile(archive, "r") as zf:
        for info in zf.infolist():
            dest_path = (target_dir / info.filename).resolve()
            if not _is_within(dest_path, target_dir) and dest_path != target_dir.resolve():
                raise InstallError(f"Ruta insegura en el archivo zip: {info.filename}")
        zf.extractall(target_dir)
        for info in zf.infolist():
            if (info.external_attr >> 16) & stat.S_IXUSR:
                extracted = target_dir / info.filename
                if extracted.is_file():
                    _make_executable(extracted)


def _collapse_single_root_dir(stage_dir: Path) -> Path:
    entries = list(stage_dir.iterdir())
    return entries[0] if len(entries) == 1 and entries[0].is_dir() else stage_dir


def _unpack_package(package_file: Path, resolved: ResolvedDownload, install_dir: Path) -> None:
    if install_dir.exists():
        shutil.rmtree(install_dir)
    install_dir.mkdir(parents=True, exist_ok=True)

    kind = resolved.package_kind
    if kind == "appimage" or package_file.name.lower().endswith(".appimage"):
        dest_file = install_dir / package_file.name
        shutil.copy2(package_file, dest_file)
        _make_executable(dest_file)
        return

    if kind in ("tar.gz", "tar.xz", "tar.bz2", "tar.zst", "zip"):
        with tempfile.TemporaryDirectory(prefix="extapp-stage-") as tmp:
            stage = Path(tmp)
            if kind == "zip":
                _safe_extract_zip(package_file, stage)
            elif kind == "tar.zst":
                if not shutil.which("tar"):
                    raise InstallError("Se necesita el comando 'tar' para extraer .tar.zst.")
                subprocess.run(["tar", "--zstd", "-xf", str(package_file), "-C", str(stage)], check=True)
            else:
                _safe_extract_tar(package_file, stage)
            root = _collapse_single_root_dir(stage)
            for item in root.iterdir():
                shutil.move(str(item), str(install_dir / item.name))
        return

    dest_file = install_dir / package_file.name
    shutil.copy2(package_file, dest_file)
    _make_executable(dest_file)


def _locate_executable(install_dir: Path, app: AppEntry) -> Path:
    if app.exec_relpath:
        explicit = install_dir / app.exec_relpath
        if explicit.is_file():
            _make_executable(explicit)
            return explicit

    for name in (n for n in (app.binary_name, app.id) if n):
        for candidate in (install_dir / "bin" / name, install_dir / name):
            if candidate.is_file():
                _make_executable(candidate)
                return candidate

    appimages = sorted(install_dir.rglob("*.AppImage")) + sorted(install_dir.rglob("*.appimage"))
    if appimages:
        _make_executable(appimages[0])
        return appimages[0]

    for path in sorted(install_dir.rglob("*")):
        if path.is_file() and os.access(path, os.X_OK):
            if not path.name.endswith((".so", ".sh")) and ".so." not in path.name:
                return path

    files = [p for p in sorted(install_dir.iterdir()) if p.is_file()]
    if len(files) == 1:
        _make_executable(files[0])
        return files[0]

    raise InstallError(f"No se encontró ningún binario ejecutable dentro de {install_dir}.")


def build_git_make_install_script(app: AppEntry, repo_dir: Path, distro: DistroProfile) -> str:
    """Genera un script shell genérico (Debian/Fedora/Arch/openSUSE) para repositorios Git con Makefile."""
    deps_cmd = distro.build_install_deps_command()
    lines = ["#!/usr/bin/env bash", "set -euo pipefail"]
    if deps_cmd:
        lines.append(deps_cmd)

    lines.extend([
        f'REPO_DIR="{repo_dir}"',
        f'REPO_URL="{app.url}"',
        'mkdir -p "$(dirname "$REPO_DIR")"',
        'if [ -d "$REPO_DIR/.git" ]; then',
        '  git -C "$REPO_DIR" pull --ff-only',
        "else",
        '  rm -rf "$REPO_DIR"',
        '  git clone --depth 1 "$REPO_URL" "$REPO_DIR"',
        "fi",
        'if [ -n "${PKEXEC_UID:-}" ]; then',
        '  chown -R "$PKEXEC_UID:$(id -g "$PKEXEC_UID")" "$REPO_DIR"',
        "fi",
        'cd "$REPO_DIR"',
    ])

    if app.id == "grub-btrfs":
        lines.extend([
            'if [ -f "$REPO_DIR/config" ]; then',
            '  if [ -d /boot/grub2 ] || command -v grub2-mkconfig >/dev/null 2>&1; then',
            '    MKCFG_BIN="$(command -v grub2-mkconfig || echo /sbin/grub2-mkconfig)"',
            '    sed -i "/^GRUB_BTRFS_GRUB_DIRNAME=/d;/^GRUB_BTRFS_MKCONFIG=/d;/^GRUB_BTRFS_SCRIPT_CHECK=/d" "$REPO_DIR/config"',
            '    printf \'\\nGRUB_BTRFS_GRUB_DIRNAME="/boot/grub2"\\nGRUB_BTRFS_MKCONFIG="%s"\\nGRUB_BTRFS_SCRIPT_CHECK="grub2-script-check"\\n\' "$MKCFG_BIN" >> "$REPO_DIR/config"',
            "  fi",
            "fi",
            "make install",
            f"if command -v {distro.grub_mkconfig_cmd.split()[0]} >/dev/null 2>&1; then",
            f"  {distro.grub_mkconfig_cmd}",
            "elif command -v update-grub >/dev/null 2>&1; then",
            "  update-grub",
            "elif command -v grub2-mkconfig >/dev/null 2>&1; then",
            "  grub2-mkconfig -o /boot/grub2/grub.cfg",
            "elif command -v grub-mkconfig >/dev/null 2>&1; then",
            "  grub-mkconfig -o /boot/grub/grub.cfg",
            "fi",
            "if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then",
            "  systemctl daemon-reload || true",
            "  systemctl enable --now grub-btrfsd.service || true",
            "fi",
        ])
    else:
        lines.append("make install")

    return "\n".join(lines) + "\n"


def build_git_make_uninstall_script(app: AppEntry, repo_dir: Path, distro: DistroProfile) -> str:
    """Genera un script shell de desinstalación limpia para repositorios Git con Makefile."""
    lines = ["#!/usr/bin/env bash", "set -euo pipefail", f'REPO_DIR="{repo_dir}"']
    if app.id == "grub-btrfs":
        lines.extend([
            "if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then",
            "  systemctl disable --now grub-btrfsd.service 2>/dev/null || true",
            "  systemctl disable --now grub-btrfs.path 2>/dev/null || true",
            "fi",
            'if [ -f "$REPO_DIR/Makefile" ]; then',
            '  make -C "$REPO_DIR" uninstall || true',
            "fi",
            "rm -f /etc/grub.d/41_snapshots-btrfs /usr/bin/grub-btrfsd /usr/local/bin/grub-btrfsd",
            "rm -rf /etc/default/grub-btrfs",
            "if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then",
            "  systemctl daemon-reload || true",
            "fi",
            f"if command -v {distro.grub_mkconfig_cmd.split()[0]} >/dev/null 2>&1; then",
            f"  {distro.grub_mkconfig_cmd} || true",
            "elif command -v update-grub >/dev/null 2>&1; then",
            "  update-grub || true",
            "elif command -v grub2-mkconfig >/dev/null 2>&1; then",
            "  grub2-mkconfig -o /boot/grub2/grub.cfg || true",
            "elif command -v grub-mkconfig >/dev/null 2>&1; then",
            "  grub-mkconfig -o /boot/grub/grub.cfg || true",
            "fi",
        ])
    else:
        lines.extend([
            'if [ -f "$REPO_DIR/Makefile" ]; then',
            '  make -C "$REPO_DIR" uninstall',
            "fi",
        ])
    return "\n".join(lines) + "\n"


def build_system_package_install_script(app: AppEntry, distro: DistroProfile) -> str:
    """Genera un script shell de instalación mediante el gestor de paquetes del sistema."""
    pkg_name = app.binary_name or app.id
    lines = ["#!/usr/bin/env bash", "set -euo pipefail"]

    if distro.family == "debian":
        lines.extend([
            "apt-get update",
            f"DEBIAN_FRONTEND=noninteractive apt-get install -y {pkg_name}",
        ])
    elif distro.family == "fedora":
        lines.append(f"dnf install -y {pkg_name}")
    elif distro.family == "arch":
        lines.append(f"pacman -S --noconfirm --needed {pkg_name}")
    elif distro.family == "suse":
        lines.append(f"zypper --non-interactive install {pkg_name}")
    else:
        raise RuntimeError(
            f"Distribución '{distro.pretty_name}' no soportada para instalar {app.name} automáticamente."
        )

    if app.id == "snapper":
        lines.extend([
            "if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then",
            "  systemctl daemon-reload || true",
            "  systemctl enable --now snapper-timeline.timer snapper-cleanup.timer || true",
            "fi",
        ])

    return "\n".join(lines) + "\n"


def build_system_package_uninstall_script(app: AppEntry, distro: DistroProfile) -> str:
    """Genera un script shell de desinstalación mediante el gestor de paquetes del sistema."""
    pkg_name = app.binary_name or app.id
    lines = ["#!/usr/bin/env bash", "set -euo pipefail"]

    if app.id == "snapper":
        lines.extend([
            "if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then",
            "  systemctl disable --now snapper-timeline.timer snapper-cleanup.timer 2>/dev/null || true",
            "fi",
        ])

    if distro.family == "debian":
        lines.append(f"DEBIAN_FRONTEND=noninteractive apt-get remove -y {pkg_name}")
    elif distro.family == "fedora":
        lines.append(f"dnf remove -y {pkg_name}")
    elif distro.family == "arch":
        lines.append(f"pacman -R --noconfirm {pkg_name}")
    elif distro.family == "suse":
        lines.append(f"zypper --non-interactive remove {pkg_name}")
    else:
        raise RuntimeError(
            f"Distribución '{distro.pretty_name}' no soportada para desinstalar {app.name} automáticamente."
        )

    return "\n".join(lines) + "\n"


def _run_privileged_script(script_text: str) -> None:
    """Ejecuta un script con privilegios mediante pkexec (o directamente si ya es root)."""
    with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False, encoding="utf-8") as tmp:
        tmp.write(script_text)
        script_path = Path(tmp.name)
    try:
        script_path.chmod(0o755)
        if os.geteuid() == 0:
            cmd = ["bash", str(script_path)]
        elif shutil.which("pkexec"):
            cmd = ["pkexec", "bash", str(script_path)]
        else:
            raise InstallError("No se encontró 'pkexec' para solicitar permisos de administrador.")
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or f"código {proc.returncode}").strip()
            raise InstallError(f"Error al ejecutar acción con privilegios: {detail}")
    finally:
        if script_path.exists():
            script_path.unlink()


def is_gearlever_installed() -> bool:
    """Comprueba si Gear Lever está instalado mediante Flatpak."""
    if not shutil.which("flatpak"):
        return False
    proc = subprocess.run(
        ["flatpak", "info", GEARLEVER_FLATPAK_ID],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0


def ensure_gearlever_installed(progress: ProgressCallback | None = None) -> None:
    """Instala flatpak (si falta) y Gear Lever desde Flathub si no está presente."""
    def report(msg: str) -> None:
        if progress is not None:
            progress(msg, None)

    if not shutil.which("flatpak"):
        distro = detect_distro()
        report(f"Instalando Flatpak en {distro.family}...")
        install_cmds = {
            "debian": "apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y flatpak",
            "fedora": "dnf install -y flatpak",
            "arch": "pacman -S --needed --noconfirm flatpak",
            "suse": "zypper --non-interactive install flatpak",
        }
        cmd = install_cmds.get(distro.family)
        if not cmd:
            raise InstallError(
                "Flatpak no está instalado y no se reconoció el gestor de paquetes de tu distribución."
            )
        _run_privileged_script(f"#!/usr/bin/env bash\nset -euo pipefail\n{cmd}\n")

    if is_gearlever_installed():
        return

    report("Configurando Flathub e instalando Gear Lever...")
    remotes = subprocess.run(
        ["flatpak", "remotes", "--columns=name"],
        capture_output=True,
        text=True,
        check=False,
    )
    has_flathub = "flathub" in (remotes.stdout or "").split()
    if not has_flathub:
        add_sys = subprocess.run(
            ["flatpak", "remote-add", "--if-not-exists", "flathub", FLATHUB_REPO_URL],
            capture_output=True,
            text=True,
            check=False,
        )
        if add_sys.returncode != 0:
            subprocess.run(
                ["flatpak", "remote-add", "--if-not-exists", "--user", "flathub", FLATHUB_REPO_URL],
                capture_output=True,
                text=True,
                check=False,
            )

    install_proc = subprocess.run(
        ["flatpak", "install", "-y", "flathub", GEARLEVER_FLATPAK_ID],
        capture_output=True,
        text=True,
        check=False,
    )
    if install_proc.returncode != 0:
        user_proc = subprocess.run(
            ["flatpak", "install", "-y", "--user", "flathub", GEARLEVER_FLATPAK_ID],
            capture_output=True,
            text=True,
            check=False,
        )
        if user_proc.returncode != 0:
            detail = (user_proc.stderr or install_proc.stderr or user_proc.stdout).strip()
            raise InstallError(f"No se pudo instalar Gear Lever con Flatpak: {detail}")


def _list_gearlever_installed() -> list[dict[str, Any]]:
    proc = subprocess.run(
        ["flatpak", "run", GEARLEVER_FLATPAK_ID, "--list-installed", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    try:
        data = json.loads(proc.stdout)
        return list(data.get("installed", []))
    except Exception:
        return []


def _find_gearlever_integrated_paths(
    paths: AppPaths,
    app: AppEntry,
    source_filename: str,
) -> tuple[Path | None, Path | None, Path | None]:
    existing = detect_existing_desktop_entry(paths, app)
    desktop_file = Path(existing["desktop_file"]) if existing and existing["desktop_file"] else None
    exec_path = Path(existing["exec_path"]) if existing and existing["exec_path"] else None
    icon_file = Path(existing["icon_file"]) if existing and existing["icon_file"] else None

    if exec_path is None or not exec_path.exists():
        stem_low = Path(source_filename).stem.lower()
        name_low = app.name.lower()
        for item in _list_gearlever_installed():
            item_name = str(item.get("name") or "").lower()
            item_path = str(item.get("file_path") or "")
            if item_name == name_low or (item_path and stem_low[:6] in Path(item_path).stem.lower()):
                if item_path and Path(item_path).exists():
                    exec_path = Path(item_path)
                    break

    return exec_path, desktop_file, icon_file


def integrate_appimage_with_gearlever(
    paths: AppPaths,
    app: AppEntry,
    appimage_path: Path,
    progress: ProgressCallback | None = None,
) -> tuple[Path, Path | None, Path | None]:
    """Integra un archivo AppImage en el sistema delegando la gestión en Gear Lever."""
    ensure_gearlever_installed(progress=progress)
    _make_executable(appimage_path)

    if progress is not None:
        progress(f"Integrando {app.name} con Gear Lever...", None)

    # Sintaxis correcta: flatpak run <id> --integrate <file> [--replace] [-y]
    proc = subprocess.run(
        [
            "flatpak", "run", GEARLEVER_FLATPAK_ID,
            "--integrate", str(appimage_path),
            "--replace",
            "-y",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    # Gear Lever devuelve 0 en éxito; cualquier otro código es error.
    # Algunos mensajes de error van a stdout (no stderr), los recogemos ambos.
    output_text = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        detail = output_text.strip() or f"código de salida {proc.returncode}"
        raise InstallError(f"Gear Lever no pudo integrar {appimage_path.name}: {detail}")

    refresh_system_menu_caches(paths)
    exec_path, desktop_file, icon_file = _find_gearlever_integrated_paths(
        paths, app=app, source_filename=appimage_path.name
    )
    if exec_path is None:
        exec_path = appimage_path

    installed_icon = install_icon(paths, app, install_dir=appimage_path.parent)
    if desktop_file is None:
        integration = integrate_desktop_entry(
            paths,
            app=app,
            exec_path=exec_path,
            install_dir=appimage_path.parent,
            create_symlink=False,
        )
        desktop_file = integration.desktop_file
        installed_icon = integration.icon_file or installed_icon
        icon_file = installed_icon
    elif installed_icon is not None:
        lines = desktop_file.read_text(encoding="utf-8", errors="replace").splitlines()
        updated_lines: list[str] = []
        has_icon = False
        has_icon_path = False
        for line in lines:
            if line.startswith("Icon="):
                updated_lines.append(f"Icon={app.id}")
                has_icon = True
            elif line.startswith("X-Icon-Path="):
                updated_lines.append(f"X-Icon-Path={installed_icon}")
                has_icon_path = True
            else:
                updated_lines.append(line)
        if not has_icon:
            updated_lines.append(f"Icon={app.id}")
        if not has_icon_path:
            updated_lines.append(f"X-Icon-Path={installed_icon}")
        desktop_file.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")
        icon_file = installed_icon

    return exec_path, desktop_file, icon_file


def remove_appimage_with_gearlever(
    paths: AppPaths,
    exec_path: Path,
    delete_file: bool = True,
) -> None:
    """Elimina un AppImage integrado usando la CLI de Gear Lever."""
    # Sintaxis: --remove <file> [-y] [--delete]
    cmd = ["flatpak", "run", GEARLEVER_FLATPAK_ID, "--remove", str(exec_path), "-y"]
    if delete_file:
        cmd.append("--delete")
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=60)
    if proc.returncode != 0:
        detail = ((proc.stderr or "") + (proc.stdout or "")).strip() or f"código {proc.returncode}"
        raise InstallError(f"Gear Lever no pudo desinstalar {exec_path.name}: {detail}")
    refresh_system_menu_caches(paths)


class AppInstaller:
    """Orquesta instalación, detección de estado y desinstalación."""

    def __init__(self, paths: AppPaths) -> None:
        self.paths = paths
        self.registry = InstalledRegistry(paths)

    def get_status(self, app: AppEntry) -> AppStatus:
        records = self.registry.load()
        record = records.get(app.id)
        if record is not None:
            exec_ok = bool(record.exec_path) and Path(record.exec_path).exists()
            existing = detect_existing_desktop_entry(self.paths, app)
            desktop_exec_ok = (
                bool(record.desktop_file)
                and Path(record.desktop_file).is_file()
                and existing is not None
                and _is_command_available(existing.get("exec_path", ""))
            )
            if exec_ok or desktop_exec_ok:
                return AppStatus(state="managed", installed=record)
            # El registro existe pero los archivos no: limpiar y continuar detección
            self.registry.remove(app.id)

        # Detección secundaria: .desktop existente en el sistema
        existing = detect_existing_desktop_entry(self.paths, app)
        if existing is not None:
            exec_path = existing.get("exec_path", "")
            if _is_command_available(exec_path):
                return AppStatus(
                    state="system",
                    system_desktop_file=existing["desktop_file"],
                    system_exec_path=exec_path,
                    system_icon_file=existing.get("icon_file", ""),
                )

        for binary_name in dict.fromkeys((app.binary_name, app.id)):
            if binary_name and (system_binary := shutil.which(binary_name)):
                return AppStatus(
                    state="system",
                    system_exec_path=str(Path(system_binary).resolve()),
                )

        if is_gearlever_installed():
            app_names = {app.name.strip().casefold(), app.id.replace("-", " ").casefold()}
            for item in _list_gearlever_installed():
                item_name = str(item.get("name") or "").strip().casefold()
                item_path = str(item.get("file_path") or "")
                if item_path and Path(item_path).is_file() and item_name in app_names:
                    return AppStatus(
                        state="system",
                        system_exec_path=item_path,
                    )

        if app.id == "grub-btrfs" and Path("/etc/grub.d/41_snapshots-btrfs").exists():
            return AppStatus(state="system", system_exec_path="/etc/grub.d/41_snapshots-btrfs")

        return AppStatus(state="not_installed")

    def install(
        self,
        app: AppEntry,
        progress: ProgressCallback | None = None,
        session: requests.Session | None = None,
    ) -> InstalledApp:
        def report(msg: str, pct: int | None = None) -> None:
            if progress is not None:
                progress(msg, pct)

        if app.install_kind == "git_make_system":
            return self._install_git_make_system(app, report=report)
        if app.install_kind == "system_package":
            return self._install_system_package(app, report=report)

        report(f"Resolviendo enlace de descarga para {app.name}...", None)
        resolved = resolve_download_url(
            app.url,
            resolver_hint=app.resolver_hint,
            fallback_url=app.fallback_url,
            session=session,
        )

        is_appimage = resolved.package_kind == "appimage" or resolved.filename.lower().endswith(
            ".appimage"
        )
        if is_appimage:
            ensure_gearlever_installed(progress=report)
            install_dir = self.paths.apps_dir / app.id
            install_dir.mkdir(parents=True, exist_ok=True)
            download_path = install_dir / resolved.filename
        else:
            self.paths.cache_dir.mkdir(parents=True, exist_ok=True)
            download_path = self.paths.cache_dir / resolved.filename

        try:
            report(f"Descargando {resolved.filename}...", 0)
            _download_file(resolved.url, download_path, progress=progress, session=session)

            if resolved.checksum_url:
                report("Verificando suma SHA-256...", None)
                _verify_sha256_if_available(download_path, resolved.checksum_url, session=session)

            if is_appimage:
                exec_path, desktop_file, icon_file = integrate_appimage_with_gearlever(
                    self.paths,
                    app=app,
                    appimage_path=download_path,
                    progress=progress,
                )
                install_dir = download_path.parent
                self.paths.bin_dir.mkdir(parents=True, exist_ok=True)
                bin_symlink = self.paths.bin_dir / (app.binary_name or app.id)
                if bin_symlink.is_symlink() or bin_symlink.exists():
                    bin_symlink.unlink()
                if exec_path.exists():
                    bin_symlink.symlink_to(exec_path)
                else:
                    bin_symlink = None

                record = InstalledApp(
                    app_id=app.id,
                    name=app.name,
                    version=resolved.version,
                    source_url=app.url,
                    resolved_url=resolved.url,
                    install_dir=str(install_dir),
                    exec_path=str(exec_path),
                    desktop_file=str(desktop_file) if desktop_file else "",
                    icon_file=str(icon_file) if icon_file else "",
                    bin_symlink=str(bin_symlink) if bin_symlink else "",
                    installed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                )
                self.registry.put(record)
                report(f"{app.name} integrado en el sistema con Gear Lever.", 100)
                return record

            install_dir = self.paths.apps_dir / app.id
            report(f"Instalando en {install_dir}...", None)
            _unpack_package(download_path, resolved, install_dir)

            exec_path = _locate_executable(install_dir, app)
            report("Integrando en el menú del sistema...", None)
            desktop_res = integrate_desktop_entry(
                self.paths,
                app=app,
                exec_path=exec_path,
                install_dir=install_dir,
            )

            record = InstalledApp(
                app_id=app.id,
                name=app.name,
                version=resolved.version,
                source_url=app.url,
                resolved_url=resolved.url,
                install_dir=str(install_dir),
                exec_path=str(exec_path),
                desktop_file=str(desktop_res.desktop_file),
                icon_file=str(desktop_res.icon_file) if desktop_res.icon_file else "",
                bin_symlink=str(desktop_res.bin_symlink) if desktop_res.bin_symlink else "",
                installed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            )
            self.registry.put(record)
            report(f"{app.name} instalado e integrado en el menú.", 100)
            return record
        finally:
            if not is_appimage and download_path.exists():
                download_path.unlink()

    def _install_git_make_system(
        self,
        app: AppEntry,
        report: Callable[[str, int | None], None],
    ) -> InstalledApp:
        distro = detect_distro()
        repo_dir = self.paths.apps_dir / app.id
        report(f"Instalando {app.name} desde Git ({distro.family}) con privilegios...", None)
        script = build_git_make_install_script(app, repo_dir=repo_dir, distro=distro)
        _run_privileged_script(script)
        repo_dir.mkdir(parents=True, exist_ok=True)

        if app.id == "grub-btrfs":
            status_script = repo_dir / "grub-btrfs-status.sh"
            status_script.write_text(
                "\n".join([
                    "#!/usr/bin/env bash",
                    "echo '=== Estado de grub-btrfs ==='",
                    "ls -l /etc/grub.d/41_snapshots-btrfs 2>/dev/null || echo 'Script GRUB no encontrado'",
                    "echo ''",
                    "systemctl status grub-btrfsd.service --no-pager || true",
                    "echo ''",
                    "read -r -p 'Pulsa Enter para cerrar...'",
                    "",
                ]),
                encoding="utf-8",
            )
            _make_executable(status_script)
            exec_path = status_script
        else:
            exec_path = repo_dir

        report("Integrando en el menú del sistema...", None)
        desktop_res = integrate_desktop_entry(
            self.paths,
            app=app,
            exec_path=exec_path,
            install_dir=repo_dir,
            create_symlink=False,
        )
        record = InstalledApp(
            app_id=app.id,
            name=app.name,
            version="git",
            source_url=app.url,
            resolved_url=app.url,
            install_dir=str(repo_dir),
            exec_path=str(exec_path),
            desktop_file=str(desktop_res.desktop_file),
            icon_file=str(desktop_res.icon_file) if desktop_res.icon_file else "",
            bin_symlink="",
            installed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        self.registry.put(record)
        report(f"{app.name} instalado e integrado correctamente.", 100)
        return record

    def _install_system_package(
        self,
        app: AppEntry,
        report: Callable[[str, int | None], None],
    ) -> InstalledApp:
        distro = detect_distro()
        app_dir = self.paths.apps_dir / app.id
        report(f"Instalando {app.name} mediante gestor de paquetes ({distro.family}) con privilegios...", None)
        script = build_system_package_install_script(app, distro=distro)
        _run_privileged_script(script)
        app_dir.mkdir(parents=True, exist_ok=True)

        if app.id == "snapper":
            status_script = app_dir / "snapper-status.sh"
            status_script.write_text(
                "\n".join([
                    "#!/usr/bin/env bash",
                    "echo '=== Configuraciones de Snapper ==='",
                    "snapper list-configs || true",
                    "echo ''",
                    "echo '=== Instantáneas de Snapper ==='",
                    "snapper list || true",
                    "echo ''",
                    "read -r -p 'Pulsa Enter para cerrar...'",
                    "",
                ]),
                encoding="utf-8",
            )
            _make_executable(status_script)
            exec_path = status_script
        else:
            exec_path = Path(shutil.which(app.binary_name or app.id) or (app.binary_name or app.id))

        report("Integrando en el menú del sistema...", None)
        desktop_res = integrate_desktop_entry(
            self.paths,
            app=app,
            exec_path=exec_path,
            install_dir=app_dir,
            create_symlink=False,
        )
        record = InstalledApp(
            app_id=app.id,
            name=app.name,
            version="system",
            source_url=app.url,
            resolved_url=app.url,
            install_dir=str(app_dir),
            exec_path=str(exec_path),
            desktop_file=str(desktop_res.desktop_file),
            icon_file=str(desktop_res.icon_file) if desktop_res.icon_file else "",
            bin_symlink="",
            installed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        self.registry.put(record)
        report(f"{app.name} instalado e integrado correctamente.", 100)
        return record

    def uninstall(
        self,
        app: AppEntry,
        remove_external_dir: bool = False,
        progress: ProgressCallback | None = None,
    ) -> None:
        def report(msg: str, pct: int | None = None) -> None:
            if progress is not None:
                progress(msg, pct)

        status = self.get_status(app)
        if status.state == "managed" and status.installed is not None:
            rec = status.installed
            install_dir = Path(rec.install_dir)
            exec_path = Path(rec.exec_path)
            if exec_path.name.lower().endswith(".appimage") and is_gearlever_installed():
                report(f"Desinstalando {app.name} mediante Gear Lever...", None)
                if exec_path.exists():
                    remove_appimage_with_gearlever(self.paths, exec_path=exec_path, delete_file=True)
                remove_desktop_integration(
                    self.paths,
                    desktop_file=Path(rec.desktop_file) if rec.desktop_file else None,
                    icon_file=Path(rec.icon_file) if rec.icon_file else None,
                    bin_symlink=Path(rec.bin_symlink) if rec.bin_symlink else None,
                )
                if install_dir.exists() and _is_within(install_dir, self.paths.apps_dir):
                    shutil.rmtree(install_dir)
                self.registry.remove(app.id)
                report(f"{app.name} desinstalado correctamente.", 100)
                return

            if app.install_kind == "git_make_system":
                report(f"Desinstalando {app.name} del sistema...", None)
                script = build_git_make_uninstall_script(app, repo_dir=install_dir, distro=detect_distro())
                _run_privileged_script(script)
            elif app.install_kind == "system_package":
                report(f"Desinstalando {app.name} del sistema...", None)
                script = build_system_package_uninstall_script(app, distro=detect_distro())
                _run_privileged_script(script)

            report(f"Eliminando archivos de {app.name}...", None)
            if install_dir.exists() and _is_within(install_dir, self.paths.apps_dir):
                shutil.rmtree(install_dir)

            report("Quitando entrada del menú del sistema...", None)
            remove_desktop_integration(
                self.paths,
                desktop_file=Path(rec.desktop_file) if rec.desktop_file else None,
                icon_file=Path(rec.icon_file) if rec.icon_file else None,
                bin_symlink=Path(rec.bin_symlink) if rec.bin_symlink else None,
            )
            self.registry.remove(app.id)
            report(f"{app.name} desinstalado correctamente.", 100)
            return

        if status.state == "system":
            if app.install_kind == "git_make_system":
                report(f"Desinstalando {app.name} del sistema...", None)
                repo_dir = self.paths.apps_dir / app.id
                script = build_git_make_uninstall_script(app, repo_dir=repo_dir, distro=detect_distro())
                _run_privileged_script(script)
                report(f"{app.name} desinstalado del sistema.", 100)
                return
            if app.install_kind == "system_package":
                report(f"Desinstalando {app.name} del sistema...", None)
                script = build_system_package_uninstall_script(app, distro=detect_distro())
                _run_privileged_script(script)
                report(f"{app.name} desinstalado del sistema.", 100)
                return

            if (
                status.system_exec_path.lower().endswith(".appimage")
                and Path(status.system_exec_path).exists()
                and is_gearlever_installed()
            ):
                report(f"Quitando {app.name} mediante Gear Lever...", None)
                remove_appimage_with_gearlever(
                    self.paths,
                    exec_path=Path(status.system_exec_path),
                    delete_file=remove_external_dir,
                )
                bin_symlink = self.paths.bin_dir / (app.binary_name or app.id)
                if bin_symlink.is_symlink():
                    bin_symlink.unlink()
                report(f"{app.name} eliminado mediante Gear Lever.", 100)
                return

            report(f"Quitando integración del menú para {app.name}...", None)
            desktop_file = Path(status.system_desktop_file) if status.system_desktop_file else None
            icon_file = Path(status.system_icon_file) if status.system_icon_file else None
            bin_symlink = self.paths.bin_dir / (app.binary_name or app.id)
            if not bin_symlink.is_symlink():
                bin_symlink = None

            remove_desktop_integration(
                self.paths,
                desktop_file=desktop_file,
                icon_file=icon_file if icon_file and _is_within(icon_file, self.paths.icons_dir) else None,
                bin_symlink=bin_symlink,
            )

            if remove_external_dir and status.system_exec_path:
                exec_p = Path(status.system_exec_path)
                app_root = exec_p.parent.parent if exec_p.parent.name == "bin" else exec_p.parent
                if app_root.is_dir() and app_root != Path.home() and _is_within(app_root, Path.home()):
                    shutil.rmtree(app_root)
            report(f"{app.name} eliminado del menú del sistema.", 100)
            return

        raise InstallError(f"{app.name} no está instalado.")


# ---------------------------------------------------------------------------
# Interfaz gráfica PySide6 (tema genérico del sistema)
# ---------------------------------------------------------------------------

STYLESHEET = """
QLabel#HeaderTitle {
    font-size: 18px;
    font-weight: 700;
}
QLabel#HeaderSubtitle {
    font-size: 12px;
    color: palette(placeholder-text);
}
QToolBar#MainToolBar {
    border: none;
    border-bottom: 1px solid palette(mid);
    padding: 6px 12px;
    spacing: 8px;
}
QFrame#AppCard {
    background-color: palette(base);
    border: 1px solid palette(mid);
    border-radius: 10px;
}
QLabel#AppTitle {
    font-size: 15px;
    font-weight: 700;
}
QLabel#AppMeta {
    color: palette(placeholder-text);
    font-size: 11px;
}
QLabel#StatusBadge {
    border: 1px solid palette(mid);
    border-radius: 10px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 600;
}
QLabel#StatusBadge[state="installed"] {
    border-color: #16a34a;
    color: #16a34a;
}
QLabel#StatusBadge[state="system"] {
    border-color: palette(highlight);
}
QToolBar#MainToolBar QToolButton {
    background-color: palette(button);
    border: 1px solid palette(mid);
    border-radius: 6px;
    padding: 5px 11px;
}
QToolBar#MainToolBar QToolButton:hover {
    border-color: palette(highlight);
}
QToolBar#MainToolBar QToolButton:pressed {
    background-color: palette(midlight);
}
QPushButton {
    background-color: palette(button);
    border: 1px solid palette(mid);
    border-radius: 6px;
    padding: 6px 13px;
}
QPushButton:hover {
    border-color: palette(highlight);
}
QPushButton:pressed {
    background-color: palette(midlight);
}
QPushButton:disabled {
    color: palette(placeholder-text);
    border-color: palette(midlight);
}
QPushButton#UninstallButton:hover {
    border-color: #dc2626;
}
QLabel#ProgressText {
    font-size: 12px;
    color: palette(placeholder-text);
}
QPlainTextEdit#LogPanel {
    font-family: monospace;
    font-size: 12px;
}
"""


class InstallWorker(QtCore.QObject):
    """Ejecuta la instalación de una aplicación en un QThread."""

    progress = QtCore.Signal(str, int)
    finished = QtCore.Signal(bool, str)

    def __init__(self, installer: AppInstaller, app: AppEntry) -> None:
        super().__init__()
        self.installer = installer
        self.app = app

    @QtCore.Slot()
    def run(self) -> None:
        try:
            record = self.installer.install(
                self.app,
                progress=lambda msg, pct: self.progress.emit(msg, -1 if pct is None else pct),
            )
            ver = f" v{record.version}" if record.version else ""
            self.finished.emit(
                True,
                f"{self.app.name}{ver} instalado en {record.install_dir} e integrado en el menú.",
            )
        except Exception as exc:
            self.finished.emit(False, str(exc))


class UninstallWorker(QtCore.QObject):
    """Ejecuta la desinstalación de una aplicación en un QThread."""

    progress = QtCore.Signal(str, int)
    finished = QtCore.Signal(bool, str)

    def __init__(self, installer: AppInstaller, app: AppEntry, remove_external_dir: bool = False) -> None:
        super().__init__()
        self.installer = installer
        self.app = app
        self.remove_external_dir = remove_external_dir

    @QtCore.Slot()
    def run(self) -> None:
        try:
            self.installer.uninstall(
                self.app,
                remove_external_dir=self.remove_external_dir,
                progress=lambda msg, pct: self.progress.emit(msg, -1 if pct is None else pct),
            )
            self.finished.emit(True, f"{self.app.name} desinstalado correctamente.")
        except Exception as exc:
            self.finished.emit(False, str(exc))


class AddAppDialog(QtWidgets.QDialog):
    """Formulario modal para registrar una app con su URL y logotipo."""

    def __init__(self, paths: AppPaths, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.paths = paths
        self.setWindowTitle("Añadir aplicación externa")
        self.setMinimumWidth(520)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setSpacing(12)

        form = QtWidgets.QFormLayout()
        form.setSpacing(10)

        self.name_edit = QtWidgets.QLineEdit()
        self.name_edit.setPlaceholderText("Ej. JetBrains Toolbox, Obsidian, Bruno...")

        self.url_edit = QtWidgets.QLineEdit()
        self.url_edit.setPlaceholderText("https://... (.tar.gz, .zip, .AppImage, .git o página web)")

        icon_row = QtWidgets.QHBoxLayout()
        self.icon_edit = QtWidgets.QLineEdit()
        self.icon_edit.setPlaceholderText("Ruta a icono .svg o .png (opcional)")
        browse_btn = QtWidgets.QPushButton("Examinar...")
        browse_btn.clicked.connect(self._browse_icon)
        icon_row.addWidget(self.icon_edit)
        icon_row.addWidget(browse_btn)

        self.category_combo = QtWidgets.QComboBox()
        self.category_combo.addItems(list(DESKTOP_CATEGORY_BY_UI.keys()))

        self.binary_edit = QtWidgets.QLineEdit()
        self.binary_edit.setPlaceholderText("Nombre del ejecutable (opcional, se autodetecta)")

        self.desc_edit = QtWidgets.QTextEdit()
        self.desc_edit.setPlaceholderText("Descripción breve de la aplicación...")
        self.desc_edit.setFixedHeight(78)

        form.addRow("Nombre *:", self.name_edit)
        form.addRow("URL de descarga *:", self.url_edit)
        form.addRow("Logo (SVG/PNG):", icon_row)
        form.addRow("Categoría:", self.category_combo)
        form.addRow("Ejecutable:", self.binary_edit)
        form.addRow("Descripción:", self.desc_edit)
        layout.addLayout(form)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok).setText("Guardar")
        buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._result_entry: AppEntry | None = None

    def _browse_icon(self) -> None:
        selected, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Seleccionar logotipo de la aplicación",
            str(Path.home()),
            "Imágenes (*.svg *.png *.jpg *.jpeg *.xpm);;Todos los archivos (*)",
        )
        if selected:
            self.icon_edit.setText(selected)

    def _on_accept(self) -> None:
        name = self.name_edit.text().strip()
        url = self.url_edit.text().strip()
        if not name or not url:
            QtWidgets.QMessageBox.warning(
                self,
                "Campos obligatorios",
                "Debes indicar al menos el nombre y la URL de descarga.",
            )
            return
        if not url.startswith(("http://", "https://")):
            QtWidgets.QMessageBox.warning(
                self,
                "URL no válida",
                "La URL debe empezar por http:// o https://",
            )
            return

        app_id = slugify_app_id(name)
        icon_spec = self.icon_edit.text().strip()
        if icon_spec:
            src = Path(icon_spec).expanduser()
            if src.is_file():
                icons_store = self.paths.data_dir / "icons"
                icons_store.mkdir(parents=True, exist_ok=True)
                dest = icons_store / f"{app_id}{src.suffix.lower()}"
                shutil.copy2(src, dest)
                icon_spec = dest.name

        category = self.category_combo.currentText()
        install_kind = "git_make_system" if url.lower().endswith(".git") else "package"
        self._result_entry = AppEntry(
            id=app_id,
            name=name,
            url=url,
            description=self.desc_edit.toPlainText().strip(),
            category=category,
            desktop_category=DESKTOP_CATEGORY_BY_UI.get(category, "Utility"),
            icon=icon_spec,
            binary_name=self.binary_edit.text().strip() or app_id,
            desktop_id=f"{app_id}.desktop",
            startup_wm_class=app_id,
            install_kind=install_kind,
            builtin=False,
        )
        self.accept()

    def build_entry(self) -> AppEntry | None:
        """Devuelve la entrada creada si el usuario aceptó el diálogo."""
        return self._result_entry


def render_app_pixmap(app: AppEntry, paths: AppPaths, size: int = 56) -> QtGui.QPixmap:
    """Renderiza el logotipo de la app en un QPixmap nítido."""
    icon_data = get_icon_bytes(app.icon, data_dir=paths.data_dir)
    if icon_data is not None:
        raw_bytes, suffix = icon_data
        if suffix == ".svg":
            renderer = QtSvg.QSvgRenderer(QtCore.QByteArray(raw_bytes))
            if renderer.isValid():
                pixmap = QtGui.QPixmap(size, size)
                pixmap.fill(QtCore.Qt.GlobalColor.transparent)
                painter = QtGui.QPainter(pixmap)
                painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
                renderer.render(painter)
                painter.end()
                return pixmap
        pix = QtGui.QPixmap()
        if pix.loadFromData(raw_bytes):
            return pix.scaled(
                size,
                size,
                QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                QtCore.Qt.TransformationMode.SmoothTransformation,
            )

    theme_icon = QtGui.QIcon.fromTheme(app.id, QtGui.QIcon.fromTheme("application-x-executable"))
    return theme_icon.pixmap(size, size)


class LogDialog(QtWidgets.QDialog):
    """Ventana independiente para consultar el registro de operaciones."""

    def __init__(self, entries: list[str], parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Registro de operaciones")
        self.resize(680, 420)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        self.text_edit = QtWidgets.QPlainTextEdit()
        self.text_edit.setObjectName("LogPanel")
        self.text_edit.setReadOnly(True)
        self.text_edit.setPlainText("\n".join(entries))
        layout.addWidget(self.text_edit, 1)

        btn_row = QtWidgets.QHBoxLayout()
        self.clear_btn = QtWidgets.QPushButton("Limpiar")
        self.copy_btn = QtWidgets.QPushButton("Copiar")
        close_btn = QtWidgets.QPushButton("Cerrar")
        close_btn.clicked.connect(self.accept)
        self.copy_btn.clicked.connect(self._copy_all)
        btn_row.addWidget(self.clear_btn)
        btn_row.addWidget(self.copy_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

    def append_line(self, line: str) -> None:
        self.text_edit.appendPlainText(line)

    def _copy_all(self) -> None:
        QtWidgets.QApplication.clipboard().setText(self.text_edit.toPlainText())


class AppCard(QtWidgets.QFrame):
    """Tarjeta limpia y compacta de aplicación con logo, estado y acciones."""

    install_requested = QtCore.Signal(object)
    uninstall_requested = QtCore.Signal(object)
    launch_requested = QtCore.Signal(object)
    remove_catalog_requested = QtCore.Signal(object)

    def __init__(
        self,
        app: AppEntry,
        status: AppStatus,
        paths: AppPaths,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.app = app
        self.status = status
        self.paths = paths
        self.setObjectName("AppCard")
        self.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(10)

        top = QtWidgets.QHBoxLayout()
        top.setSpacing(16)

        self.logo_label = QtWidgets.QLabel()
        self.logo_label.setFixedSize(48, 48)
        self.logo_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.logo_label.setObjectName("AppLogo")
        self.logo_label.setPixmap(render_app_pixmap(app, paths, size=46))
        top.addWidget(self.logo_label, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)

        info_col = QtWidgets.QVBoxLayout()
        info_col.setSpacing(3)

        title_row = QtWidgets.QHBoxLayout()
        title_row.setSpacing(8)

        self.name_label = QtWidgets.QLabel(app.name)
        self.name_label.setObjectName("AppTitle")
        title_row.addWidget(self.name_label)

        domain = urlparse(app.url).netloc or app.url
        self.category_badge = QtWidgets.QLabel(f"{app.category} · {domain}")
        self.category_badge.setObjectName("AppMeta")
        title_row.addWidget(self.category_badge)

        self.status_badge = QtWidgets.QLabel()
        self.status_badge.setObjectName("StatusBadge")
        title_row.addWidget(self.status_badge)
        title_row.addStretch(1)
        info_col.addLayout(title_row)

        self.desc_label = QtWidgets.QLabel(app.description or "Aplicación externa fuera de repositorios.")
        self.desc_label.setWordWrap(True)
        self.desc_label.setObjectName("AppDesc")
        self.desc_label.setToolTip(f"Fuente: {app.url}")
        info_col.addWidget(self.desc_label)

        top.addLayout(info_col, 1)

        btn_row = QtWidgets.QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.setAlignment(QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignRight)

        self.launch_btn = QtWidgets.QPushButton("Abrir")
        self.launch_btn.setObjectName("SecondaryButton")
        self.launch_btn.clicked.connect(lambda: self.launch_requested.emit(self.app))
        btn_row.addWidget(self.launch_btn)

        self.install_btn = QtWidgets.QPushButton("Instalar")
        self.install_btn.setObjectName("InstallButton")
        self.install_btn.clicked.connect(lambda: self.install_requested.emit(self.app))
        btn_row.addWidget(self.install_btn)

        self.uninstall_btn = QtWidgets.QPushButton("Desinstalar")
        self.uninstall_btn.setObjectName("UninstallButton")
        self.uninstall_btn.clicked.connect(lambda: self.uninstall_requested.emit(self.app))
        btn_row.addWidget(self.uninstall_btn)

        if not app.builtin:
            self.remove_btn = QtWidgets.QPushButton("Quitar")
            self.remove_btn.setObjectName("GhostButton")
            self.remove_btn.setToolTip("Quitar aplicación de la lista")
            self.remove_btn.clicked.connect(lambda: self.remove_catalog_requested.emit(self.app))
            btn_row.addWidget(self.remove_btn)
        else:
            self.remove_btn = None

        top.addLayout(btn_row)
        root.addLayout(top)

        self.progress_bar = QtWidgets.QProgressBar()
        self.progress_bar.setFixedHeight(5)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.hide()
        root.addWidget(self.progress_bar)

        self.progress_label = QtWidgets.QLabel()
        self.progress_label.setObjectName("ProgressText")
        self.progress_label.hide()
        root.addWidget(self.progress_label)

        self.apply_status(status)

    def apply_status(self, status: AppStatus) -> None:
        """Actualiza badges y botones según el estado actual de instalación."""
        self.status = status
        self.uninstall_btn.setToolTip("")
        if status.state == "managed" and status.installed is not None:
            ver = f" v{status.installed.version}" if status.installed.version else ""
            self.status_badge.setText(f"✔ Instalada{ver}")
            self.status_badge.setProperty("state", "installed")
            self.install_btn.setText("Actualizar")
            self.install_btn.setEnabled(True)
            self.install_btn.setVisible(True)
            self.launch_btn.setEnabled(True)
            self.launch_btn.setVisible(True)
            self.uninstall_btn.setEnabled(True)
            self.uninstall_btn.setVisible(True)
            if self.remove_btn is not None:
                self.remove_btn.setEnabled(False)
        elif status.state == "system":
            self.status_badge.setText("En el sistema")
            self.status_badge.setProperty("state", "system")
            self.install_btn.setText("Reinstalar")
            self.install_btn.setEnabled(True)
            self.install_btn.setVisible(True)
            self.launch_btn.setEnabled(bool(status.system_exec_path))
            self.launch_btn.setVisible(True)
            uninstall_available = (
                bool(status.system_desktop_file)
                or status.system_exec_path.lower().endswith(".appimage")
                or self.app.install_kind == "git_make_system"
            )
            self.uninstall_btn.setEnabled(uninstall_available)
            self.uninstall_btn.setVisible(True)
            self.uninstall_btn.setToolTip(
                ""
                if uninstall_available
                else "Esta instalación pertenece al sistema; desinstálala con el gestor de paquetes."
            )
            if self.remove_btn is not None:
                self.remove_btn.setEnabled(True)
        else:
            # No instalada: siempre mostrar "Instalar", ocultar Desinstalar/Abrir
            self.status_badge.setText("No instalada")
            self.status_badge.setProperty("state", "none")
            self.install_btn.setText("Instalar")
            self.install_btn.setEnabled(True)
            self.install_btn.setVisible(True)
            self.launch_btn.setEnabled(False)
            self.launch_btn.setVisible(False)
            self.uninstall_btn.setEnabled(False)
            self.uninstall_btn.setVisible(False)
            if self.remove_btn is not None:
                self.remove_btn.setEnabled(True)

        self.status_badge.style().unpolish(self.status_badge)
        self.status_badge.style().polish(self.status_badge)

    def set_busy(self, busy: bool, message: str = "", percent: int = -1) -> None:
        """Muestra u oculta el progreso y deshabilita botones mientras trabaja."""
        self.install_btn.setEnabled(not busy)
        # Desinstalar/Abrir solo si está instalado y no ocupado
        can_uninstall = not busy and (
            self.status.state == "managed"
            or (
                self.status.state == "system"
                and (
                    bool(self.status.system_desktop_file)
                    or self.status.system_exec_path.lower().endswith(".appimage")
                    or self.app.install_kind == "git_make_system"
                )
            )
        )
        can_open = not busy and self.status.state != "not_installed"
        self.uninstall_btn.setEnabled(can_uninstall)
        self.launch_btn.setEnabled(can_open and self.launch_btn.isVisible())
        if self.remove_btn is not None:
            self.remove_btn.setEnabled(not busy and self.status.state != "managed")

        if busy:
            self.progress_bar.show()
            self.progress_label.show()
            self.progress_label.setText(message)
            if percent < 0:
                self.progress_bar.setRange(0, 0)
            else:
                self.progress_bar.setRange(0, 100)
                self.progress_bar.setValue(percent)
        else:
            self.progress_bar.hide()
            self.progress_label.hide()


def _load_app_window_icon() -> QtGui.QIcon:
    renderer = QtSvg.QSvgRenderer(QtCore.QByteArray(_APP_INSTALLER_SVG))
    if renderer.isValid():
        pix = QtGui.QPixmap(64, 64)
        pix.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(pix)
        renderer.render(painter)
        painter.end()
        return QtGui.QIcon(pix)
    return QtGui.QIcon.fromTheme("system-software-install")


class MainWindow(QtWidgets.QMainWindow):
    """Ventana principal del instalador de aplicaciones fuera de los repositorios."""

    def __init__(self, paths: AppPaths | None = None) -> None:
        super().__init__()
        self.paths = paths or get_default_paths()
        self.catalog = AppCatalog(self.paths)
        self.installer = AppInstaller(self.paths)
        self.cards: dict[str, AppCard] = {}
        self.log_entries: list[str] = []
        self._log_dialog: LogDialog | None = None
        self._active_jobs: list[tuple[QtCore.QThread, QtCore.QObject]] = []

        self.setWindowTitle("Gestor de Aplicaciones Externas")
        self.setWindowIcon(_load_app_window_icon())
        self.resize(900, 620)
        self.setStyleSheet(STYLESHEET)

        # Barra superior limpia con apartado Registro
        toolbar = QtWidgets.QToolBar("Barra principal")
        toolbar.setObjectName("MainToolBar")
        toolbar.setMovable(False)
        toolbar.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.addToolBar(toolbar)

        self.add_action = QtGui.QAction("+ Añadir aplicación", self)
        self.add_action.triggered.connect(self._open_add_dialog)
        toolbar.addAction(self.add_action)

        self.log_action = QtGui.QAction("Registro", self)
        self.log_action.triggered.connect(self._open_log_dialog)
        toolbar.addAction(self.log_action)

        spacer = QtWidgets.QWidget()
        spacer.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        toolbar.addWidget(spacer)

        self.integrate_self_action = QtGui.QAction("Integrar esta app al menú", self)
        self.integrate_self_action.triggered.connect(self._integrate_self_to_menu)
        toolbar.addAction(self.integrate_self_action)

        central = QtWidgets.QWidget()
        central.setObjectName("CentralWidget")
        self.setCentralWidget(central)

        root = QtWidgets.QVBoxLayout(central)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(14)

        header = QtWidgets.QHBoxLayout()
        header_text = QtWidgets.QVBoxLayout()
        header_text.setSpacing(2)
        title = QtWidgets.QLabel("Aplicaciones externas")
        title.setObjectName("HeaderTitle")
        subtitle = QtWidgets.QLabel(
            "Instala y desinstala software fuera de los repositorios integrándolo en tu menú."
        )
        subtitle.setObjectName("HeaderSubtitle")
        header_text.addWidget(title)
        header_text.addWidget(subtitle)
        header.addLayout(header_text, 1)

        self.search_edit = QtWidgets.QLineEdit()
        self.search_edit.setPlaceholderText("Buscar...")
        self.search_edit.setFixedWidth(220)
        self.search_edit.textChanged.connect(self._apply_filters)
        header.addWidget(self.search_edit)

        self.category_filter = QtWidgets.QComboBox()
        self.category_filter.addItem("Todas")
        self.category_filter.currentTextChanged.connect(self._apply_filters)
        header.addWidget(self.category_filter)
        root.addLayout(header)

        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.cards_container = QtWidgets.QWidget()
        self.cards_layout = QtWidgets.QVBoxLayout(self.cards_container)
        self.cards_layout.setContentsMargins(0, 0, 4, 0)
        self.cards_layout.setSpacing(10)
        self.cards_layout.addStretch(1)
        self.scroll.setWidget(self.cards_container)
        root.addWidget(self.scroll, 1)

        self.reload_catalog()

    def log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {message}"
        self.log_entries.append(line)
        if self._log_dialog is not None and self._log_dialog.isVisible():
            self._log_dialog.append_line(line)
        self.statusBar().showMessage(message, 5000)

    def _open_log_dialog(self) -> LogDialog:
        if self._log_dialog is None:
            self._log_dialog = LogDialog(self.log_entries, parent=self)
            self._log_dialog.clear_btn.clicked.connect(self._clear_logs)
        else:
            self._log_dialog.text_edit.setPlainText("\n".join(self.log_entries))
        self._log_dialog.show()
        self._log_dialog.raise_()
        self._log_dialog.activateWindow()
        return self._log_dialog

    def _clear_logs(self) -> None:
        self.log_entries.clear()
        if self._log_dialog is not None:
            self._log_dialog.text_edit.clear()

    def reload_catalog(self) -> None:
        """Recarga el catálogo y reconstruye las tarjetas manteniendo filtros."""
        apps = self.catalog.load()
        current_cat = self.category_filter.currentText()
        categories = ["Todas"] + sorted({app.category for app in apps if app.category})

        self.category_filter.blockSignals(True)
        self.category_filter.clear()
        self.category_filter.addItems(categories)
        idx = self.category_filter.findText(current_cat)
        self.category_filter.setCurrentIndex(idx if idx >= 0 else 0)
        self.category_filter.blockSignals(False)

        while self.cards_layout.count() > 1:
            item = self.cards_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.cards.clear()

        for app in apps:
            card = AppCard(app=app, status=self.installer.get_status(app), paths=self.paths)
            card.install_requested.connect(self._on_install_requested)
            card.uninstall_requested.connect(self._on_uninstall_requested)
            card.launch_requested.connect(self._on_launch_requested)
            card.remove_catalog_requested.connect(self._on_remove_catalog_requested)
            self.cards_layout.insertWidget(self.cards_layout.count() - 1, card)
            self.cards[app.id] = card

        self._apply_filters()

    def _apply_filters(self) -> None:
        query = self.search_edit.text().strip().lower()
        cat = self.category_filter.currentText()
        for card in self.cards.values():
            matches_cat = cat == "Todas" or card.app.category == cat
            matches_query = (
                not query
                or query in card.app.name.lower()
                or query in card.app.description.lower()
                or query in card.app.url.lower()
            )
            card.setVisible(matches_cat and matches_query)

    def _open_add_dialog(self) -> None:
        dialog = AddAppDialog(self.paths, parent=self)
        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            entry = dialog.build_entry()
            if entry is not None:
                self.catalog.add_app(entry)
                self.log(f"Añadida aplicación al catálogo: {entry.name} ({entry.url})")
                self.reload_catalog()

    def _on_remove_catalog_requested(self, app: AppEntry) -> None:
        self.catalog.remove_custom_app(app.id)
        self.log(f"Eliminada de la lista: {app.name}")
        self.reload_catalog()

    def _start_worker(self, worker: QtCore.QObject) -> None:
        thread = QtCore.QThread(self)
        worker.moveToThread(thread)
        queued = QtCore.Qt.ConnectionType.QueuedConnection
        worker.progress.connect(self._on_worker_progress, queued)
        worker.finished.connect(self._on_worker_finished, queued)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_worker_thread_finished, queued)
        thread.finished.connect(thread.deleteLater)
        thread.started.connect(worker.run)
        self._active_jobs.append((thread, worker))
        thread.start()

    def _on_install_requested(self, app: AppEntry) -> None:
        card = self.cards.get(app.id)
        if card is None:
            return

        self._launch_install_worker(app, card)

    def _launch_install_worker(self, app: AppEntry, card: AppCard) -> None:
        """Lanza el worker de instalación directamente."""
        card.set_busy(True, "Preparando descarga...", -1)
        self.log(f"Iniciando instalación de {app.name} desde {app.url}...")
        self._start_worker(InstallWorker(self.installer, app))

    def _on_uninstall_requested(self, app: AppEntry) -> None:
        card = self.cards.get(app.id)
        if card is None:
            return
        status = self.installer.get_status(app)
        remove_external_dir = False

        if status.state == "not_installed":
            QtWidgets.QMessageBox.information(
                self,
                f"{app.name}",
                f"{app.name} no está instalada actualmente.",
            )
            return

        if status.state == "system" and app.install_kind not in ("git_make_system", "system_package"):
            reply = QtWidgets.QMessageBox.question(
                self,
                f"Desinstalar {app.name}",
                (
                    f"{app.name} estaba instalado fuera de este gestor ({status.system_exec_path}).\n\n"
                    "¿Quieres quitarlo del menú del sistema y eliminar también su carpeta de instalación?"
                ),
                QtWidgets.QMessageBox.StandardButton.Yes
                | QtWidgets.QMessageBox.StandardButton.No
                | QtWidgets.QMessageBox.StandardButton.Cancel,
            )
            if reply == QtWidgets.QMessageBox.StandardButton.Cancel:
                return
            remove_external_dir = reply == QtWidgets.QMessageBox.StandardButton.Yes
        else:
            confirm = QtWidgets.QMessageBox.question(
                self,
                f"Desinstalar {app.name}",
                f"¿Seguro que deseas desinstalar {app.name} y eliminarlo del menú del sistema?\n\nPodrás volver a instalarlo cuando quieras.",
            )
            if confirm != QtWidgets.QMessageBox.StandardButton.Yes:
                return

        card.set_busy(True, f"Desinstalando {app.name}...", -1)
        self.log(f"Desinstalando {app.name}...")
        self._start_worker(
            UninstallWorker(self.installer, app, remove_external_dir=remove_external_dir),
        )

    @QtCore.Slot(str, int)
    def _on_worker_progress(self, message: str, percent: int) -> None:
        worker = self.sender()
        if not isinstance(worker, (InstallWorker, UninstallWorker)):
            self.log("Error interno: no se pudo identificar la operación en curso.")
            return

        card = self.cards.get(worker.app.id)
        if card is not None:
            card.set_busy(True, message, percent)

    @QtCore.Slot(bool, str)
    def _on_worker_finished(self, ok: bool, message: str) -> None:
        worker = self.sender()
        if not isinstance(worker, (InstallWorker, UninstallWorker)):
            self.log("Error interno: no se pudo identificar la operación completada.")
            return

        app = worker.app
        thread = worker.thread()
        thread.quit()

        card = self.cards.get(app.id)
        new_status = self.installer.get_status(app)
        if card is not None:
            card.set_busy(False)
            card.apply_status(new_status)

        self.log(message)
        if not ok:
            QtWidgets.QMessageBox.critical(self, f"Error con {app.name}", message)
        elif new_status.state == "not_installed" and isinstance(worker, UninstallWorker):
            # Desinstalación exitosa: ofrecer reinstalar
            answer = QtWidgets.QMessageBox.question(
                self,
                f"{app.name} desinstalada",
                f"{app.name} se desinstaló correctamente.\n\n¿Deseas volver a instalarla?",
                QtWidgets.QMessageBox.StandardButton.Yes
                | QtWidgets.QMessageBox.StandardButton.No,
            )
            if answer == QtWidgets.QMessageBox.StandardButton.Yes and card is not None:
                self._on_install_requested(app)

    @QtCore.Slot()
    def _on_worker_thread_finished(self) -> None:
        thread = self.sender()
        if not isinstance(thread, QtCore.QThread):
            self.log("Error interno: no se pudo identificar el hilo completado.")
            return

        self._active_jobs = [
            job for job in self._active_jobs if job[0] is not thread
        ]

    def _on_launch_requested(self, app: AppEntry) -> None:
        status = self.installer.get_status(app)
        exec_path = ""
        if status.state == "managed" and status.installed is not None:
            exec_path = status.installed.exec_path
        elif status.state == "system":
            exec_path = status.system_exec_path

        if not exec_path or not Path(exec_path).exists():
            QtWidgets.QMessageBox.warning(
                self,
                "Ejecutable no encontrado",
                f"No se encontró el binario de {app.name}.",
            )
            return

        if app.extra_desktop_keys.get("Terminal") == "true":
            cmd: list[str] | None = None
            for term, flag in (
                ("konsole", "-e"),
                ("gnome-terminal", "--"),
                ("xfce4-terminal", "-e"),
                ("kitty", "--"),
                ("alacritty", "-e"),
                ("xterm", "-e"),
            ):
                if shutil.which(term):
                    cmd = [term, flag, exec_path]
                    break
            if cmd is None:
                QtWidgets.QMessageBox.information(
                    self,
                    app.name,
                    f"Ejecuta este comando en tu terminal:\n{exec_path}",
                )
                return
        else:
            cmd = [exec_path]

        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.log(f"Iniciando {app.name}: {exec_path}")

    def _integrate_self_to_menu(self) -> None:
        """Crea la entrada .desktop de este script portable en el menú del sistema."""
        self.paths.applications_dir.mkdir(parents=True, exist_ok=True)
        icon_dest = self.paths.icons_dir / "scalable" / "apps" / "external-apps-installer.svg"
        icon_dest.parent.mkdir(parents=True, exist_ok=True)
        icon_dest.write_bytes(_APP_INSTALLER_SVG)

        script_path = Path(__file__).resolve()
        desktop_file = self.paths.applications_dir / "external-apps-installer.desktop"
        desktop_content = "\n".join([
            "[Desktop Entry]",
            "Type=Application",
            "Version=1.0",
            "Name=Gestor de Apps Externas",
            "Comment=Instala y desinstala aplicaciones que no están en los repositorios",
            f"Exec={sys.executable} {script_path}",
            f"Path={script_path.parent}",
            "Icon=external-apps-installer",
            "Categories=System;PackageManager;",
            "Terminal=false",
            "StartupNotify=true",
            "",
        ])
        desktop_file.write_text(desktop_content, encoding="utf-8")
        os.chmod(desktop_file, 0o755)
        refresh_system_menu_caches(self.paths)
        self.log(f"Gestor integrado en el menú del sistema: {desktop_file}")
        QtWidgets.QMessageBox.information(
            self,
            "Integrado en el menú",
            f"Se creó el lanzador en:\n{desktop_file}",
        )


def main(argv: list[str] | None = None) -> int:
    app = QtWidgets.QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("Gestor de Aplicaciones Externas")
    app.setDesktopFileName("external-apps-installer")
    window = MainWindow()
    window.showMaximized()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
