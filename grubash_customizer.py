#!/usr/bin/env python3
"""GruBash Customizer: GRUB, Plymouth, terminal y tipografías KDE en un único archivo."""
from __future__ import annotations

import argparse
import configparser
import getpass
import hashlib
import io
import json
import os
import pwd
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path

try:
    from PySide6.QtCore import QProcess, QSize, Qt, QUrl
    from PySide6.QtGui import QAction, QColor, QDesktopServices, QFont
    from PySide6.QtWidgets import (
        QAbstractItemView,
        QApplication,
        QCheckBox,
        QColorDialog,
        QComboBox,
        QDialog,
        QFileDialog,
        QGridLayout,
        QGroupBox,
        QHBoxLayout,
        QHeaderView,
        QLabel,
        QLineEdit,
        QListWidget,
        QListWidgetItem,
        QMainWindow,
        QMessageBox,
        QPushButton,
        QSlider,
        QStackedWidget,
        QTableWidget,
        QTableWidgetItem,
        QVBoxLayout,
        QWidget,
    )
except ImportError:
    if "--system-action" not in sys.argv:
        print(
            "GruBash Customizer necesita PySide6 (Qt 6). Instálalo desde "
            "los repositorios de tu distribución.",
            file=sys.stderr,
        )
        raise SystemExit(2)
    QWidget = object
    QMainWindow = object

APP_NAME = "GruBash Customizer"
# Identificador técnico estable: se conserva para no perder los temas de GRUB,
# las copias de seguridad ni las fuentes importadas con versiones anteriores.
APP_ID = "system-customizer"
SYSTEM_BACKUPS = Path("/var/backups/kde-customizer")
RESULT_PREFIX = "RESULT_JSON "
FONT_FAMILIES = {"inter": "Inter", "ubuntu": "Ubuntu", "microsoft": "Arial"}
TEXT_COLORS = (
    ("Menta KDE", "#87FFAF"),
    ("Menta claro", "#AFFFD7"),
    ("Verde", "#2ECC71"),
    ("Personalizado…", None),
)
DEFAULT_ACCENT = "#87FFAF"
DEFAULT_GRUB_TEXT = "#D8DEE9"
# Distros que generan las entradas desde BLS (Boot Loader Specification) y, por
# tanto, ignoran GRUB_DISABLE_SUBMENU hasta desactivar GRUB_ENABLE_BLSCFG.
BLS_IDENTIFIERS = {
    "fedora", "rhel", "centos", "rocky", "almalinux", "alma", "nobara",
    "bazzite", "oracle", "ol", "scientific", "cloudlinux",
}


def home() -> Path:
    return Path.home()


def config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", home() / ".config"))


def data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME", home() / ".local/share"))


def user_backup_root() -> Path:
    return data_home() / "kde-customizer" / "backups"


def user_grub_cfg_candidates(distro_id: str, id_like: set[str]) -> tuple[str, str]:
    identifiers = {distro_id.lower(), *(item.lower() for item in id_like)}
    debian_arch = {
        "debian", "ubuntu", "linuxmint", "pop", "kali",
        "arch", "manjaro", "endeavouros", "artix", "garuda",
    }
    if identifiers & debian_arch:
        return "/boot/grub/grub.cfg", "/boot/grub2/grub.cfg"
    return "/boot/grub2/grub.cfg", "/boot/grub/grub.cfg"


def os_release_ids() -> tuple[str, set[str]]:
    try:
        values = {}
        for line in Path("/etc/os-release").read_text(
            encoding="utf-8"
        ).splitlines():
            key, separator, value = line.partition("=")
            if separator and key in {"ID", "ID_LIKE"}:
                values[key] = value.strip().strip('"').lower()
        return values.get("ID", ""), set(values.get("ID_LIKE", "").split())
    except OSError:
        return "", set()


def grub_cfg_path() -> Path:
    override = os.environ.get("KDC_GRUB_CFG")
    if override:
        return Path(override)
    preferred = user_grub_cfg_candidates(*os_release_ids())
    return next(
        (Path(path) for path in preferred if Path(path).exists()),
        Path(preferred[0]),
    )


def grub_defaults_path() -> Path:
    return Path(os.environ.get("KDC_GRUB_DEFAULTS", "/etc/default/grub"))


def grub_defaults_dropin_path() -> Path:
    return (
        grub_defaults_path().parent
        / "grub.d"
        / "zzzz-grubash-customizer.cfg"
    )


def grub_theme_dir() -> Path:
    override = os.environ.get("KDC_THEME_ROOT")
    root = Path(override) if override else grub_cfg_path().parent / "themes"
    return root / APP_ID


def find_command(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for directory in ("/usr/sbin", "/sbin", "/usr/local/sbin", "/usr/local/bin"):
        candidate = Path(directory) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(text, encoding="utf-8")
    if path.exists():
        temporary.chmod(path.stat().st_mode & 0o7777)
    else:
        temporary.chmod(0o644)
    os.replace(temporary, path)


def unique_dir(base: Path, stamp: str | None = None) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    candidate = base / stamp
    counter = 1
    while candidate.exists():
        counter += 1
        candidate = base / f"{stamp}-{counter}"
    candidate.mkdir()
    return candidate


def create_user_snapshot(kind: str, paths: list[Path]) -> dict:
    directory = unique_dir(user_backup_root())
    entries = []
    for index, path in enumerate(paths):
        path = Path(path)
        exists = path.exists()
        backup = f"{index:02d}-{path.name}"
        if exists:
            target = directory / backup
            if path.is_dir():
                shutil.copytree(path, target, symlinks=True)
            else:
                shutil.copy2(path, target)
        entries.append({
            "path": str(path),
            "backup": backup,
            "dir": path.is_dir(),
            "exists": exists,
        })
    manifest = {
        "id": directory.name,
        "kind": kind,
        "scope": "user",
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "files": entries,
    }
    (directory / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return manifest


def user_snapshots() -> list[dict]:
    root = user_backup_root()
    if not root.is_dir():
        return []
    result = []
    for directory in root.iterdir():
        path = directory / "manifest.json"
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            data.setdefault("id", directory.name)
            data["_dir"] = str(directory)
            result.append(data)
    result.sort(key=lambda item: item.get("created", ""), reverse=True)
    return result


def is_safe_user_target(path: Path) -> bool:
    try:
        resolved = path.resolve()
        roots = (home().resolve(), config_home().resolve(), data_home().resolve())
    except OSError:
        return False
    return resolved != home().resolve() and any(
        resolved == root or root in resolved.parents for root in roots
    )


def restore_user_snapshot(snapshot_id: str) -> list[str]:
    if not re.fullmatch(r"\d{8}-\d{6}(?:-\d+)?", snapshot_id):
        raise ValueError("Identificador de copia no válido")
    directory = user_backup_root() / snapshot_id
    manifest_path = directory / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError("La copia no existe")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("scope") != "user":
        raise ValueError("No es una copia de usuario")
    restored = []
    for entry in manifest.get("files", []):
        target = Path(entry["path"])
        if not is_safe_user_target(target):
            raise ValueError(f"Destino no permitido: {target}")
        source = directory / entry["backup"]
        if entry.get("exists") is False:
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
        elif entry.get("dir"):
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(source, target, symlinks=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        restored.append(str(target))
    return restored


def rgb_to_xterm(value: str) -> int:
    value = value.strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", value):
        raise ValueError("Color no válido")
    red, green, blue = (int(value[i:i + 2], 16) for i in (0, 2, 4))
    levels = (0, 95, 135, 175, 215, 255)
    def nearest(channel: int) -> int:
        return min(range(6), key=lambda index: abs(levels[index] - channel))
    r, g, b = nearest(red), nearest(green), nearest(blue)
    cube = 16 + 36 * r + 6 * g + b
    gray = round((red + green + blue) / 3)
    gray_index = min(23, max(0, round((gray - 8) / 10)))
    gray_value = 8 + gray_index * 10
    if (gray_value - gray) ** 2 * 3 < (
        (levels[r] - red) ** 2 + (levels[g] - green) ** 2
        + (levels[b] - blue) ** 2
    ):
        return 232 + gray_index
    return cube


PROMPT_BEGIN = "# >>> system-customizer prompt >>>"
PROMPT_END = "# <<< system-customizer prompt <<<"


def _prompt_block(color_index: int, bold: bool, color_hex: str) -> str:
    weight = "1;" if bold else ""
    color = f"\\[\\e[{weight}38;5;{color_index}m\\]"
    reset = "\\[\\e[0m\\]"
    prompt = f"PS1='{color}\\u@\\h{reset}:{color}\\w{reset}{color}>{reset} '"
    return f"{PROMPT_BEGIN}\n# color: {color_hex}\n{prompt}\n{PROMPT_END}\n"


def prompt_status() -> dict | None:
    path = home() / ".bashrc"
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8", errors="replace")
    match = re.search(
        rf"^{re.escape(PROMPT_BEGIN)}\n(.*?)\n{re.escape(PROMPT_END)}",
        text, re.S | re.M,
    )
    if not match:
        return None
    body = match.group(1)
    index = re.search(r"38;5;(\d+)", body)
    color = re.search(r"# color: (#[0-9a-fA-F]{6})", body)
    return {
        "index": int(index.group(1)) if index else 121,
        "bold": "1;38;5;" in body,
        "color": color.group(1).upper() if color else "#87FFAF",
    }


def apply_prompt(color: str, bold: bool) -> None:
    path = home() / ".bashrc"
    create_user_snapshot("Prompt de Bash", [path])
    text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    text = re.sub(
        rf"^{re.escape(PROMPT_BEGIN)}\n.*?^{re.escape(PROMPT_END)}\n?",
        "", text, flags=re.S | re.M,
    ).rstrip("\n")
    if text:
        text += "\n\n"
    atomic_write(path, text + _prompt_block(rgb_to_xterm(color), bold, color))


def _config_file(path: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    parser.optionxform = str
    if path.exists():
        try:
            parser.read_string(path.read_text(encoding="utf-8", errors="replace"))
        except configparser.Error:
            pass
    return parser


def _save_config(path: Path, parser: configparser.ConfigParser) -> None:
    output = io.StringIO()
    parser.write(output)
    atomic_write(path, output.getvalue())


KONSOLE_SCHEME = "KDC-Tema"
KONSOLE_PROFILE = "KDC-Tema.profile"
ANSI_PALETTE = [
    ("Background", "0,0,0"), ("BackgroundIntense", "0,0,0"),
    ("BackgroundFaint", "0,0,0"), ("Color0", "0,0,0"),
    ("Color0Intense", "104,104,104"), ("Color0Faint", "24,24,24"),
    ("Color1", "250,75,75"), ("Color1Intense", "255,84,84"),
    ("Color1Faint", "101,25,25"), ("Color2", "24,178,24"),
    ("Color2Intense", "84,255,84"), ("Color2Faint", "0,101,0"),
    ("Color3", "178,104,24"), ("Color3Intense", "255,255,84"),
    ("Color3Faint", "101,74,0"), ("Color4", "24,24,178"),
    ("Color4Intense", "84,84,255"), ("Color4Faint", "0,0,101"),
    ("Color5", "225,30,225"), ("Color5Intense", "255,84,255"),
    ("Color5Faint", "95,5,95"), ("Color6", "24,178,178"),
    ("Color6Intense", "84,255,255"), ("Color6Faint", "0,101,101"),
    ("Color7", "178,178,178"), ("Color7Intense", "255,255,255"),
    ("Color7Faint", "101,101,101"),
]


def _hex_rgb(value: str) -> str:
    value = value.strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", value):
        raise ValueError("Color no válido")
    return ",".join(str(int(value[i:i + 2], 16)) for i in (0, 2, 4))


def contrast_color(value: str) -> str:
    """Devuelve negro o blanco según el brillo del color de fondo."""
    value = value.strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", value):
        raise ValueError("Color no válido")
    red, green, blue = (int(value[i:i + 2], 16) for i in (0, 2, 4))
    luminance = 0.299 * red + 0.587 * green + 0.114 * blue
    return "#000000" if luminance > 140 else "#FFFFFF"


def write_solid_png(path: Path, hex_color: str, width: int = 8, height: int = 2) -> None:
    """Genera un PNG sólido mínimo sin dependencias externas.

    Se usa para el subrayado del menú de GRUB: un único slice ``_s`` (borde
    inferior) del pixmap style dibuja una línea bajo la entrada seleccionada.
    """
    value = hex_color.strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", value):
        raise ValueError("Color no válido")
    red, green, blue = (int(value[i:i + 2], 16) for i in (0, 2, 4))
    row = b"\x00" + bytes((red, green, blue)) * width
    raw = row * height

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return (
            struct.pack(">I", len(data))
            + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )
    path.write_bytes(png)


def is_bls_distro() -> bool:
    """True si la distribución construye el menú desde entradas BLS."""
    distro_id, id_like = os_release_ids()
    return bool({distro_id.lower(), *id_like} & BLS_IDENTIFIERS)


PLYMOUTH_THEME_ROOT = Path("/usr/share/plymouth/themes")
PLYMOUTH_CONFIG = Path("/etc/plymouth/plymouthd.conf")
PLYMOUTH_DEFAULTS = Path("/usr/share/plymouth/plymouthd.defaults")
PLYMOUTH_KNOWN_THEMES = ("bgrt", "spinner")
PLYMOUTH_THEME_DESCRIPTIONS = {
    "bgrt": "Usa el logotipo del firmware (BGRT) como imagen de arranque.",
    "spinner": "Spinner clásico con el logotipo de la distribución.",
}


def distro_family(
    distro_id: str | None = None,
    id_like: set[str] | None = None,
) -> str:
    """Agrupa la distribución en una familia de gestor de paquetes."""
    if distro_id is None or id_like is None:
        detected_id, detected_like = os_release_ids()
        distro_id = detected_id if distro_id is None else distro_id
        id_like = detected_like if id_like is None else id_like
    identifiers = {distro_id.lower(), *(item.lower() for item in id_like)}
    if identifiers & {
        "debian", "ubuntu", "linuxmint", "pop", "kali", "neon",
        "elementary", "zorin", "mx",
    }:
        return "debian"
    if identifiers & {
        "fedora", "rhel", "centos", "rocky", "almalinux", "alma",
        "nobara", "bazzite", "oracle", "ol", "scientific",
    }:
        return "fedora"
    if identifiers & {
        "arch", "manjaro", "endeavouros", "artix", "garuda", "cachyos",
    }:
        return "arch"
    if identifiers & {
        "suse", "opensuse", "opensuse-leap", "opensuse-tumbleweed", "sles",
    }:
        return "suse"
    return "unknown"


def package_family() -> str:
    """Como distro_family, pero deduce la familia por el gestor instalado."""
    family = distro_family()
    if family != "unknown":
        return family
    for manager, detected in (
        ("apt-get", "debian"), ("dnf", "fedora"),
        ("pacman", "arch"), ("zypper", "suse"),
    ):
        if find_command(manager):
            return detected
    return "unknown"


def plymouth_installed() -> bool:
    return bool(
        PLYMOUTH_THEME_ROOT.is_dir()
        and (
            find_command("plymouth-set-default-theme")
            or find_command("plymouthd")
            or find_command("plymouth")
        )
    )


def plymouth_available_themes() -> list[str]:
    root = PLYMOUTH_THEME_ROOT
    if not root.is_dir():
        return []
    themes = []
    for entry in root.iterdir():
        try:
            if entry.is_dir() and (entry / f"{entry.name}.plymouth").is_file():
                themes.append(entry.name)
        except OSError:
            continue
    return sorted(set(themes))


def plymouth_current_theme() -> str | None:
    tool = find_command("plymouth-set-default-theme")
    if tool:
        try:
            result = subprocess.run(
                [tool], capture_output=True, text=True, timeout=10,
            )
            theme = result.stdout.strip()
            if result.returncode == 0 and theme:
                return theme
        except (OSError, subprocess.SubprocessError):
            pass
    for path in (PLYMOUTH_CONFIG, PLYMOUTH_DEFAULTS):
        parser = _config_file(path)
        theme = parser.get("Daemon", "Theme", fallback="").strip()
        if theme:
            return theme
    return None


def plymouth_install_spec(what: str) -> tuple[str, list[str]]:
    """Devuelve (gestor, paquetes) para instalar Plymouth o sus temas."""
    what = what.strip().lower()
    if what not in {"core", "bgrt", "spinner", "pack"}:
        raise ValueError("Componente de Plymouth no válido")
    family = package_family()
    if family == "debian":
        if what == "core":
            return "apt-get", ["plymouth", "plymouth-themes"]
        return "apt-get", ["plymouth-themes"]
    if family == "fedora":
        if what == "core":
            return "dnf", ["plymouth"]
        if what in ("bgrt", "spinner"):
            return "dnf", [f"plymouth-theme-{what}"]
        return "dnf", ["plymouth-theme-*"]
    if family == "arch":
        # El paquete oficial ya incluye bgrt, spinner y los temas estándar.
        return "pacman", ["plymouth"]
    if family == "suse":
        if what == "core":
            return "zypper", ["plymouth", "plymouth-dracut"]
        if what in ("bgrt", "spinner"):
            return "zypper", [f"plymouth-theme-{what}"]
        return "zypper", ["plymouth-theme-*"]
    raise RuntimeError(
        "No se reconoce la familia de esta distribución. Instala Plymouth y "
        "sus temas con el gestor de paquetes del sistema."
    )


def install_plymouth(what: str) -> str:
    manager, packages = plymouth_install_spec(what)
    binary = find_command(manager)
    if not binary:
        raise RuntimeError(
            f"No se encontró {manager} para instalar Plymouth desde los "
            "repositorios."
        )
    commands = {
        "apt-get": [binary, "install", "-y", "--", *packages],
        "dnf": [binary, "install", "-y", *packages],
        "pacman": [binary, "-S", "--needed", "--noconfirm", *packages],
        "zypper": [binary, "--non-interactive", "install", *packages],
    }
    result = subprocess.run(
        commands[manager], capture_output=True, text=True, timeout=1200,
    )
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(
            f"{manager} no pudo instalar {' '.join(packages)} "
            f"({result.returncode}): {detail[-2000:]}"
        )
    messages = {
        "core": "Plymouth instalado. Elige un tema y pulsa «Aplicar».",
        "bgrt": "Tema bgrt instalado. Ya puedes aplicarlo.",
        "spinner": "Tema spinner instalado. Ya puedes aplicarlo.",
        "pack": "Pack completo de temas de Plymouth instalado.",
    }
    return messages[what.strip().lower()]


def rebuild_initrd() -> None:
    family = package_family()
    command = None
    if family == "debian":
        binary = find_command("update-initramfs")
        if binary:
            command = [binary, "-u", "-k", "all"]
    elif family == "arch":
        binary = find_command("mkinitcpio")
        if binary:
            command = [binary, "-P"]
    else:
        binary = find_command("dracut")
        if binary:
            command = [binary, "-f"]
    if not command:
        raise RuntimeError(
            "No se encontró la herramienta para reconstruir el initrd "
            "(update-initramfs, mkinitcpio o dracut)."
        )
    result = subprocess.run(
        command, capture_output=True, text=True, timeout=1200,
    )
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(
            f"No se pudo reconstruir el initrd ({result.returncode}): "
            f"{detail[-2000:]}"
        )


def apply_plymouth_theme(theme: str, uid: int) -> str:
    if not re.fullmatch(r"[A-Za-z0-9._+-]+", theme):
        raise ValueError("Nombre de tema de Plymouth no válido")
    if not plymouth_installed():
        raise RuntimeError("Plymouth no está instalado en este equipo.")
    if theme not in plymouth_available_themes():
        raise RuntimeError(
            f"El tema «{theme}» no está instalado. Instálalo antes de aplicarlo."
        )
    system_snapshot(uid, f"Tema Plymouth: {theme}", [PLYMOUTH_CONFIG])
    tool = find_command("plymouth-set-default-theme")
    if tool:
        result = subprocess.run(
            [tool, theme, "--rebuild-initrd"],
            capture_output=True, text=True, timeout=1200,
        )
        if result.returncode:
            detail = (result.stderr or result.stdout).strip()
            raise RuntimeError(
                f"No se pudo aplicar el tema {theme} ({result.returncode}): "
                f"{detail[-2000:]}"
            )
    else:
        parser = _config_file(PLYMOUTH_CONFIG)
        if not parser.has_section("Daemon"):
            parser.add_section("Daemon")
        parser.set("Daemon", "Theme", theme)
        _save_config(PLYMOUTH_CONFIG, parser)
        rebuild_initrd()
    return f"Tema Plymouth «{theme}» aplicado y initrd reconstruido."


def apply_konsole(foreground: str, background: str, opacity: float) -> None:
    if not 0.25 <= opacity <= 1:
        raise ValueError("La opacidad debe estar entre 25% y 100%")
    data_dir = data_home() / "konsole"
    scheme = data_dir / f"{KONSOLE_SCHEME}.colorscheme"
    profile = data_dir / KONSOLE_PROFILE
    rc = config_home() / "konsolerc"
    create_user_snapshot("Tema de Konsole", [rc, scheme, profile])
    sections = [f"[{name}]\nColor={color}" for name, color in ANSI_PALETTE]
    sections.extend((
        f"[Background]\nColor={_hex_rgb(background)}",
        f"[Foreground]\nColor={_hex_rgb(foreground)}",
        f"[ForegroundIntense]\nBold=true\nColor={_hex_rgb(foreground)}",
        f"[ForegroundFaint]\nColor={_hex_rgb(foreground)}",
        f"[General]\nDescription=GruBash Customizer\nOpacity={opacity:.2f}",
    ))
    data_dir.mkdir(parents=True, exist_ok=True)
    atomic_write(scheme, "\n\n".join(sections) + "\n")
    atomic_write(
        profile,
        "[General]\nName=GruBash Customizer\nParent=FALLBACK/\n\n"
        f"[Appearance]\nColorScheme={KONSOLE_SCHEME}\n",
    )
    parser = _config_file(rc)
    if not parser.has_section("Desktop Entry"):
        parser.add_section("Desktop Entry")
    parser.set("Desktop Entry", "DefaultProfile", KONSOLE_PROFILE)
    _save_config(rc, parser)


def disable_konsole() -> None:
    data_dir = data_home() / "konsole"
    scheme = data_dir / f"{KONSOLE_SCHEME}.colorscheme"
    profile = data_dir / KONSOLE_PROFILE
    rc = config_home() / "konsolerc"
    create_user_snapshot("Tema de Konsole (quitar)", [rc, scheme, profile])
    parser = _config_file(rc)
    if parser.has_option("Desktop Entry", "DefaultProfile"):
        parser.remove_option("Desktop Entry", "DefaultProfile")
        _save_config(rc, parser)
    for path in (scheme, profile):
        if path.exists():
            path.unlink()


def font_available(family: str) -> bool:
    command = find_command("fc-match")
    if not command:
        return False
    try:
        result = subprocess.run(
            [command, "--format", "%{family[0]}", family],
            check=True, capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.stdout.strip().casefold() == family.casefold()


def font_install_spec(
    font_key: str,
    distro_id: str | None = None,
    id_like: set[str] | None = None,
) -> tuple[str, str] | None:
    if font_key not in FONT_FAMILIES:
        raise ValueError("Tipografía no válida")
    if distro_id is None or id_like is None:
        detected_id, detected_like = os_release_ids()
        distro_id = distro_id if distro_id is not None else detected_id
        id_like = id_like if id_like is not None else detected_like

    identifiers = {distro_id.lower(), *(item.lower() for item in id_like)}
    if identifiers & {"debian", "ubuntu", "linuxmint", "pop", "kali"}:
        packages = {
            "inter": ("apt-get", "fonts-inter"),
            "ubuntu": ("apt-get", "fonts-ubuntu"),
        }
    elif identifiers & {"fedora", "rhel", "rocky", "almalinux"}:
        packages = {"inter": ("dnf", "rsms-inter-fonts")}
    elif identifiers & {"arch", "manjaro", "endeavouros", "artix", "garuda"}:
        packages = {
            "inter": ("pacman", "inter-font"),
            "ubuntu": ("pacman", "ttf-ubuntu-font-family"),
        }
    elif identifiers & {"suse", "opensuse"}:
        packages = {"inter": ("zypper", "inter-fonts")}
    else:
        packages = {}
    return packages.get(font_key)


def install_font_package(font_key: str) -> str:
    spec = font_install_spec(font_key)
    if spec is None:
        family = FONT_FAMILIES.get(font_key)
        if family is None:
            raise ValueError("Tipografía no válida")
        if font_key == "microsoft":
            raise RuntimeError(
                "Arial es una fuente propietaria y no se instala automáticamente. "
                "Importa archivos de fuente que tengas derecho a usar."
            )
        raise RuntimeError(
            "No se encontró un paquete oficial conocido para esta fuente en "
            "esta distribución. Puedes importar archivos TTF/OTF."
        )

    manager, package = spec
    binary = find_command(manager)
    if not binary:
        raise RuntimeError(
            f"No se encontró {manager}; instala la fuente con el gestor "
            "de paquetes de la distribución."
        )
    commands = {
        "apt-get": [binary, "install", "-y", "--", package],
        "dnf": [binary, "install", "-y", package],
        "pacman": [binary, "-S", "--needed", "--noconfirm", package],
        "zypper": [binary, "--non-interactive", "install", "--no-recommends", package],
    }
    result = subprocess.run(
        commands[manager], capture_output=True, text=True, timeout=900,
    )
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(
            f"No se pudo instalar {package} ({result.returncode}): "
            f"{detail[-2000:]}"
        )
    cache = find_command("fc-cache")
    if cache:
        subprocess.run(
            [cache, "-f"], capture_output=True, text=True, timeout=60,
        )
    return f"Paquete {package} instalado."


def install_font_files(font_key: str, filenames: list[str]) -> int:
    family = FONT_FAMILIES.get(font_key)
    if not family:
        raise ValueError("Tipografía no válida")
    if not filenames:
        return 0
    scanner, cache = find_command("fc-scan"), find_command("fc-cache")
    if not scanner or not cache:
        raise RuntimeError("Instala fontconfig para importar archivos de fuente.")
    sources = []
    for filename in filenames:
        source = Path(filename).expanduser()
        if source.suffix.lower() not in {".ttf", ".otf", ".ttc"}:
            raise ValueError(f"Formato no compatible: {source.name}")
        if not source.is_file() or source.stat().st_size > 20 * 1024 * 1024:
            raise ValueError(f"Archivo no válido o mayor de 20 MiB: {source.name}")
        result = subprocess.run(
            [scanner, "--format", "%{family}", str(source)],
            check=True, capture_output=True, text=True, timeout=10,
        )
        actual = {part.strip().casefold() for part in result.stdout.split(",")}
        if family.casefold() not in actual:
            raise ValueError(f"{source.name} no contiene la familia {family}.")
        sources.append(source)
    destination_dir = data_home() / "fonts" / APP_ID
    create_user_snapshot("Instalación de tipografía", [destination_dir])
    destination_dir.mkdir(parents=True, exist_ok=True)
    for source in sources:
        destination = destination_dir / source.name
        if destination.exists() and hashlib.sha256(destination.read_bytes()).digest() != hashlib.sha256(
            source.read_bytes()
        ).digest():
            suffix = 2
            while destination.exists():
                destination = destination_dir / (
                    f"{source.stem}-{suffix}{source.suffix}"
                )
                suffix += 1
        if not destination.exists():
            temporary = destination.with_name(
                f".{destination.name}.tmp-{os.getpid()}"
            )
            try:
                shutil.copyfile(source, temporary)
                os.replace(temporary, destination)
            finally:
                if temporary.exists():
                    temporary.unlink()
    subprocess.run(
        [cache, "-f", str(destination_dir)], check=True,
        capture_output=True, text=True, timeout=30,
    )
    return len(sources)


def _flatten_grub_submenus(config_path: Path, flatten: bool) -> None:
    """Aplana los submenús del grub.cfg generado.

    Necesario en Fedora/RHEL/openSUSE: grub2-mkconfig + blscfg no respetan
    GRUB_DISABLE_SUBMENU, así que hay que post-procesar el fichero generado.
    Cuando ``flatten`` es False no se toca: grub-mkconfig ya agrupa por sí
    mismo en Debian/Ubuntu/Arch.
    """
    if not flatten or not config_path.is_file():
        return
    try:
        text = config_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    pattern = re.compile(
        r"^[ \t]*submenu[ \t]+'[^']*'[ \t]+\$menuentry_id_option[ \t]+'[^']*'[ \t]*\{\n"
        r"(?P<body>.*?)"
        r"^[ \t]*\}[ \t]*$",
        re.M | re.S,
    )
    new_text, count = pattern.subn(lambda m: m.group("body"), text)
    if not count:
        return
    try:
        shutil.copy2(config_path, config_path.with_name(config_path.name + ".bak-flatten"))
    except OSError:
        pass
    config_path.write_text(new_text, encoding="utf-8")


def _update_grub_defaults(path: Path, updates: dict[str, str | None]) -> None:
    """Fija (o elimina, con None) claves en /etc/default/grub."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for key, value in updates.items():
        result, replaced = [], False
        for line in lines:
            if line.startswith(key + "="):
                if value is None:
                    continue
                if not replaced:
                    result.append(f'{key}="{value}"')
                    replaced = True
            else:
                result.append(line)
        if value is not None and not replaced:
            result.append(f'{key}="{value}"')
        lines = result
    atomic_write(path, "\n".join(lines) + "\n")


def _write_theme(
    theme_dir: Path, *, color: str, accent: str, text_color: str,
    underline: bool, image: str | None, background: str = "color",
) -> None:
    theme_dir.mkdir(parents=True, exist_ok=True)
    selected_image = None
    image_line = ""
    if image:
        source = Path(image).resolve()
        selected_image = "background" + source.suffix.lower()
        target = theme_dir / selected_image
        if source != target.resolve():
            shutil.copy2(source, target)
        image_line = f'desktop-image: "{selected_image}"\n'
    for extension in ("png", "jpg", "jpeg", "tga"):
        candidate = theme_dir / f"background.{extension}"
        if candidate.name != selected_image and candidate.exists():
            candidate.unlink()
    for stale in theme_dir.glob("underline_*.png"):
        try:
            stale.unlink()
        except OSError:
            pass
    background_color = color
    selected_item_color = accent
    underline_color = accent
    if background == "accent":
        # El acento pasa a ser el fondo: el texto seleccionado y el subrayado
        # necesitan un color que contraste para seguir siendo legibles.
        background_color = accent
        selected_item_color = contrast_color(accent)
        underline_color = selected_item_color
    # «inherit» sin item_pixmap_style deja la caja del elemento seleccionado
    # sin imagen: desactiva cualquier fondo secundario del listado.
    selected_style = "inherit"
    if underline:
        # Sólo el borde inferior (_s): GRUB lo escala en horizontal y dibuja
        # una línea bajo la entrada seleccionada.
        write_solid_png(theme_dir / "underline_s.png", underline_color)
        selected_style = "underline_*.png"
    theme_text = (
        # Metadatos en comentarios (GRUB los ignora) para que la app recupere
        # el modo de fondo y el acento reales al volver a abrirse.
        f"# customizer-background: {background}\n"
        f"# customizer-color: {color.upper()}\n"
        f"# customizer-accent: {accent.upper()}\n"
        # El título superior hereda el color del texto para que no quede
        # invisible sobre fondos oscuros (GRUB lo pinta negro por defecto).
        f'title-color: "{text_color.upper()}"\n'
        'title-font: "DejaVu Sans Bold 16"\n'
        f'desktop-color: "{background_color.upper()}"\n'
        f"{image_line}"
        '+ boot_menu {\n'
        '  left = 20%\n  top = 20%\n  width = 60%\n  height = 60%\n'
        f'  item_color = "{text_color.upper()}"\n'
        f'  selected_item_color = "{selected_item_color.upper()}"\n'
        f'  selected_item_pixmap_style = "{selected_style}"\n'
        '  icon_width = 24\n  icon_height = 24\n'
        '  item_height = 28\n  item_spacing = 6\n'
        '  item_font = "DejaVu Sans Regular 14"\n'
        '}\n'
        '+ label {\n'
        '  id = "__timeout__"\n'
        '  text = "Arranca en %d s"\n'
        '  color = "#A0A8B8"\n'
        '  align = "center"\n'
        '  left = 0\n  top = 88%\n'
        '  width = 100%\n  height = 10%\n'
        '}\n'
    )
    atomic_write(theme_dir / "theme.txt", theme_text)


def _write_grub_dropin(theme_path: str) -> bool:
    """Anula fondos genéricos en /etc/default/grub.d si la distro lo usa."""
    dropin = grub_defaults_dropin_path()
    if not dropin.parent.is_dir():
        return False
    atomic_write(dropin, (
        "# Generado por GruBash Customizer.\n"
        "# Anula los fondos genéricos de la distribución y fija el tema "
        "propio.\n"
        "GRUB_BACKGROUND=\n"
        f'GRUB_THEME="{theme_path}"\n'
    ))
    return True


def _strip_distro_background(config_path: Path) -> int:
    """Neutraliza fondos que la distro inyecta directamente en grub.cfg.

    Debian/Ubuntu suelen envolver el fondo en
    ``if background_image "..."; then ... else ... fi``. Se cambia sólo la
    condición para conservar el bloque de colores de respaldo.
    """
    if not config_path.is_file():
        return 0
    try:
        text = config_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0
    result: list[str] = []
    count = 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        newline = line[len(body):]
        conditional = re.match(
            r"^(\s*)(if|elif)\s+background_image\b(.*)$", body
        )
        if conditional:
            indent, keyword, rest = conditional.groups()
            then_match = re.search(r";\s*then\b(.*)$", rest)
            tail = then_match.group(1) if then_match else ""
            result.append(f"{indent}{keyword} false; then{tail}{newline}")
            count += 1
            continue
        bare = re.match(
            r"^(\s*)(?:set\s+)?background_image(?:\s|=|$)", body
        )
        if bare:
            result.append(f"{bare.group(1)}true{newline}")
            count += 1
            continue
        result.append(line)
    if not count:
        return 0
    try:
        shutil.copy2(
            config_path, config_path.with_name(config_path.name + ".bak-background")
        )
    except OSError:
        pass
    config_path.write_text("".join(result), encoding="utf-8")
    return count


def _verify_grub_defaults(defaults: Path, theme_path: str) -> list[str]:
    problems: list[str] = []
    try:
        text = defaults.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ["no se pudo leer /etc/default/grub"]
    theme_match = re.search(r'(?m)^GRUB_THEME="?([^"\n]*)"?', text)
    if not theme_match or theme_match.group(1).strip() != theme_path:
        problems.append("GRUB_THEME no apunta al tema de la aplicación")
    background_match = re.search(r"(?m)^GRUB_BACKGROUND=(.*)$", text)
    if not background_match:
        problems.append('falta GRUB_BACKGROUND=""')
    else:
        value = re.sub(r"\s+#.*$", "", background_match.group(1)).strip().strip("\"'")
        if value:
            problems.append("GRUB_BACKGROUND no está vacío")
    if re.search(r'(?m)^GRUB_TERMINAL\s*=\s*"?console"?\s*$', text):
        problems.append('GRUB_TERMINAL="console" impide el modo gráfico')
    conf_dir = defaults.parent / "grub.d"
    if conf_dir.is_dir():
        # Se evalúa el último valor efectivo en orden alfabético: nuestro
        # drop-in zzzz... se carga al final y neutraliza los anteriores.
        dropin_bg = None
        dropin_bg_file = None
        dropin_theme = None
        dropin_theme_file = None

        def assignment_value(raw: str) -> str:
            return re.sub(r"\s+#.*$", "", raw).strip().strip("\"'")

        for conf in sorted(conf_dir.glob("*.cfg")):
            try:
                conf_text = conf.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for conf_line in conf_text.splitlines():
                match = re.match(
                    r"^\s*(?:export\s+)?GRUB_BACKGROUND=(.*)$", conf_line
                )
                if match:
                    dropin_bg = assignment_value(match.group(1))
                    dropin_bg_file = conf.name
                match = re.match(
                    r"^\s*(?:export\s+)?GRUB_THEME=(.*)$", conf_line
                )
                if match:
                    dropin_theme = assignment_value(match.group(1))
                    dropin_theme_file = conf.name
        if dropin_bg:
            problems.append(
                f"{dropin_bg_file} redefine GRUB_BACKGROUND y puede restaurar "
                "el fondo de la distribución"
            )
        if dropin_theme is not None and dropin_theme != theme_path:
            problems.append(
                f"{dropin_theme_file} redefine GRUB_THEME y sustituye el tema "
                "de la aplicación"
            )
    return problems


def _verify_grub_theme(
    theme_dir: Path, *, color: str, accent: str, text_color: str,
    underline: bool, image: str | None, background: str = "color",
) -> list[str]:
    problems: list[str] = []
    try:
        text = (theme_dir / "theme.txt").read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        return ["no se pudo leer el theme.txt del tema"]
    expected_color = accent if background == "accent" else color
    expected_accent = (
        contrast_color(accent) if background == "accent" else accent
    )
    color_match = re.search(r'(?m)^\s*desktop-color\s*[=:]\s*"([^"]+)"', text)
    if not color_match or color_match.group(1).upper() != expected_color.upper():
        problems.append("el color de fondo del tema no coincide")
    accent_match = re.search(
        r'(?m)^\s*selected_item_color\s*[=:]\s*"([^"]+)"', text
    )
    if not accent_match or accent_match.group(1).upper() != expected_accent.upper():
        problems.append("el color de acento del tema no coincide")
    text_match = re.search(r'(?m)^\s*item_color\s*[=:]\s*"([^"]+)"', text)
    if not text_match or text_match.group(1).upper() != text_color.upper():
        problems.append("el color de texto del tema no coincide")
    image_match = re.search(r'(?m)^\s*desktop-image\s*[=:]\s*"([^"]+)"', text)
    if image:
        if not image_match:
            problems.append("el tema no incluye la imagen de fondo elegida")
        elif not (theme_dir / image_match.group(1)).is_file():
            problems.append("la imagen de fondo del tema no existe")
    elif image_match:
        problems.append("el tema conserva una imagen de fondo no solicitada")
    pixmap_match = re.search(
        r'(?m)^\s*selected_item_pixmap_style\s*[=:]\s*"([^"]*)"', text
    )
    pixmap = pixmap_match.group(1).strip() if pixmap_match else ""
    if underline and "underline" not in pixmap:
        problems.append("el subrayado del tema no está configurado")
    if not underline and pixmap not in {"", "inherit"}:
        problems.append("el tema conserva un fondo secundario del listado")
    underline_files = list(theme_dir.glob("underline_*.png"))
    if underline and not underline_files:
        problems.append("falta la imagen de subrayado")
    if not underline and underline_files:
        problems.append("quedan imágenes de subrayado sin usar")
    return problems


def _verify_grub_cfg(config_path: Path, theme_dir: Path) -> list[str]:
    try:
        text = config_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if not text.strip():
        return []
    problems: list[str] = []
    theme_match = re.search(r"(?m)^\s*set\s+theme=([^\n]+)$", text)
    expected = f"/{theme_dir.parent.name}/{theme_dir.name}/theme.txt"
    if not theme_match or expected not in theme_match.group(1):
        problems.append("grub.cfg no carga el tema de la aplicación")
    if re.search(
        r"(?m)^\s*(?:(?:if|elif)\s+|(?:set[ \t]+)?)"
        r"background_image(?:[ \t=]|$)",
        text,
    ):
        problems.append("grub.cfg contiene un background_image")
    return problems


def verify_grub_appearance(
    *, color: str, accent: str, text_color: str, underline: bool,
    image: str | None, background: str = "color",
    defaults: Path | None = None, config_path: Path | None = None,
    theme_dir: Path | None = None,
) -> list[str]:
    """Devuelve las desviaciones detectadas respecto a lo esperado."""
    defaults = defaults or grub_defaults_path()
    config_path = config_path or grub_cfg_path()
    theme_dir = theme_dir or grub_theme_dir()
    theme_path = str(theme_dir / "theme.txt")
    problems = _verify_grub_defaults(defaults, theme_path)
    problems += _verify_grub_theme(
        theme_dir, color=color, accent=accent, text_color=text_color,
        underline=underline, image=image, background=background,
    )
    problems += _verify_grub_cfg(config_path, theme_dir)
    if list(config_path.parent.glob(".background_cache.*")):
        problems.append("queda una caché de fondo de la distribución")
    return problems


def _ensure_grub_applied(
    *, defaults: Path, config_path: Path, binary: str, theme_dir: Path,
    color: str, accent: str, text_color: str, underline: bool,
    image: str | None, flatten: bool, background: str = "color",
) -> list[str]:
    """Verifica lo aplicado y corrige automáticamente cualquier deriva."""
    theme_path = str(theme_dir / "theme.txt")

    def verify() -> list[str]:
        return verify_grub_appearance(
            color=color, accent=accent, text_color=text_color,
            underline=underline, image=image, background=background,
            defaults=defaults, config_path=config_path, theme_dir=theme_dir,
        )

    problems = verify()
    if not problems:
        return []

    updates: dict[str, str | None] = {
        "GRUB_THEME": theme_path,
        "GRUB_BACKGROUND": "",
    }
    try:
        defaults_text = defaults.read_text(encoding="utf-8", errors="replace")
    except OSError:
        defaults_text = ""
    if re.search(r'(?m)^GRUB_TERMINAL\s*=\s*"?console"?\s*$', defaults_text):
        updates["GRUB_TERMINAL"] = None
        updates["GRUB_TERMINAL_OUTPUT"] = "gfxterm"
    _update_grub_defaults(defaults, updates)
    _write_grub_dropin(theme_path)

    if _verify_grub_theme(
        theme_dir, color=color, accent=accent, text_color=text_color,
        underline=underline, image=image, background=background,
    ):
        repair_image = image
        if image:
            source = Path(image)
            if not source.is_file():
                fallback = theme_dir / ("background" + source.suffix.lower())
                repair_image = str(fallback) if fallback.is_file() else None
        _write_theme(
            theme_dir, color=color, accent=accent, text_color=text_color,
            underline=underline, image=repair_image, background=background,
        )

    completed = subprocess.run(
        [binary, "-o", str(config_path)], capture_output=True, text=True,
    )
    if completed.returncode == 0:
        _flatten_grub_submenus(config_path, flatten=flatten)
        _strip_distro_background(config_path)
    for stale_cache in config_path.parent.glob(".background_cache.*"):
        try:
            stale_cache.unlink()
        except OSError:
            pass
    return verify()


def apply_system_appearance(payload: dict) -> str:
    defaults = grub_defaults_path()
    if not defaults.is_file():
        raise RuntimeError("No existe /etc/default/grub.")
    config_path = grub_cfg_path()
    generator = (
        ("grub-mkconfig", "grub2-mkconfig")
        if config_path.parent.name == "grub"
        else ("grub2-mkconfig", "grub-mkconfig")
    )
    binary = next((find_command(name) for name in generator if find_command(name)), None)
    if not binary:
        raise RuntimeError(
            "No se encontró grub-mkconfig ni grub2-mkconfig. "
            "Instala el paquete GRUB de tu distribución."
        )

    mode = str(payload.get("mode", "auto")).strip().lower()
    if mode != "auto" and not re.fullmatch(r"\d{3,5}x\d{3,5}", mode):
        raise ValueError("Resolución no válida")
    color = str(payload.get("color", "#101014"))
    _hex_rgb(color)
    accent = str(payload.get("accent", DEFAULT_ACCENT))
    _hex_rgb(accent)
    text_color = str(payload.get("text", DEFAULT_GRUB_TEXT))
    _hex_rgb(text_color)
    background = str(payload.get("background", "color")).strip().lower()
    if background not in {"color", "image", "accent"}:
        raise ValueError("Modo de fondo no válido")
    underline = payload.get("underline", False)
    if not isinstance(underline, bool):
        raise ValueError("Opción de subrayado no válida")
    submenu = payload.get("submenu", True)
    if not isinstance(submenu, bool):
        raise ValueError("Opción de submenús no válida")
    image = payload.get("background_image") if background == "image" else None
    if image is not None:
        if not isinstance(image, str):
            raise ValueError("Ruta de imagen no válida")
        source = Path(image).resolve()
        extension = source.suffix.lower()
        if extension not in {".png", ".jpg", ".jpeg", ".tga"}:
            raise ValueError("La imagen debe ser PNG, JPEG o TGA")
        if not source.is_file() or not 4 <= source.stat().st_size <= 25 * 1024 * 1024:
            raise ValueError("La imagen no existe o supera el límite de 25 MiB")
        with source.open("rb") as image_file:
            header = image_file.read(18)
        if extension == ".png" and not header.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("El archivo no contiene una imagen PNG válida")
        if extension in {".jpg", ".jpeg"} and not header.startswith(b"\xff\xd8\xff"):
            raise ValueError("El archivo no contiene una imagen JPEG válida")
        if extension == ".tga" and (
            len(header) < 18 or header[2] not in {2, 3, 10, 11}
            or header[12:14] == b"\0\0" or header[14:16] == b"\0\0"
        ):
            raise ValueError("El archivo no contiene una imagen TGA válida")

    theme_dir = grub_theme_dir()
    theme_path = str(theme_dir / "theme.txt")
    dropin = grub_defaults_dropin_path()
    snapshot_paths = [defaults, config_path, theme_dir]
    if dropin.parent.is_dir():
        snapshot_paths.append(dropin)
    system_snapshot(payload.get("uid", invoking_uid()), "Personalización de GRUB",
                    snapshot_paths)
    lines = defaults.read_text(encoding="utf-8", errors="replace").splitlines()
    def set_value(key: str, value: str) -> None:
        nonlocal lines
        result, replaced = [], False
        for line in lines:
            if line.startswith(key + "="):
                if not replaced:
                    result.append(f'{key}="{value}"')
                    replaced = True
            else:
                result.append(line)
        if not replaced:
            result.append(f'{key}="{value}"')
        lines = result
    def remove_value(key: str) -> None:
        nonlocal lines
        lines = [line for line in lines if not line.startswith(key + "=")]

    if mode == "auto":
        set_value("GRUB_GFXMODE", "auto")
        remove_value("GRUB_GFXPAYLOAD_LINUX")
    else:
        set_value("GRUB_GFXMODE", f"{mode},{mode}x32,auto")
        set_value("GRUB_GFXPAYLOAD_LINUX", "keep")
    bls = is_bls_distro()
    if submenu:
        remove_value("GRUB_DISABLE_SUBMENU")
        if bls:
            # Fedora/RHEL generan las entradas desde BLS e ignoran
            # GRUB_DISABLE_SUBMENU; para recuperar los submenús hay que
            # desactivar BLS y volver a enumerar los kernels con 10_linux.
            set_value("GRUB_ENABLE_BLSCFG", "false")
    else:
        set_value("GRUB_DISABLE_SUBMENU", "y")
        if bls:
            # Restaura el comportamiento por defecto (BLS activo) para que
            # los kernels nuevos se sigan detectando automáticamente.
            remove_value("GRUB_ENABLE_BLSCFG")
    if not any(line.startswith("GRUB_TERMINAL=") for line in lines):
        set_value("GRUB_TERMINAL_OUTPUT", "gfxterm")
    atomic_write(defaults, "\n".join(lines) + "\n")

    _write_theme(
        theme_dir, color=color, accent=accent, text_color=text_color,
        underline=underline, image=image, background=background,
    )
    lines = defaults.read_text(encoding="utf-8", errors="replace").splitlines()
    result, replaced = [], False
    for line in lines:
        if line.startswith("GRUB_THEME="):
            if not replaced:
                result.append(f'GRUB_THEME="{theme_path}"')
                replaced = True
        else:
            result.append(line)
    if not replaced:
        result.append(f'GRUB_THEME="{theme_path}"')
    atomic_write(defaults, "\n".join(result) + "\n")
    # Desactiva cualquier fondo predeterminado de la distribución
    # (p. ej. 05_debian_theme/desktop-base en Debian/Ubuntu). Un
    # GRUB_BACKGROUND vacío pero definido hace que esos scripts no
    # apliquen su imagen y solo se use el tema propio (color o imagen).
    lines = defaults.read_text(encoding="utf-8", errors="replace").splitlines()
    set_value("GRUB_BACKGROUND", "")
    atomic_write(defaults, "\n".join(lines) + "\n")
    _write_grub_dropin(theme_path)

    completed = subprocess.run(
        [binary, "-o", str(config_path)],
        capture_output=True, text=True,
    )
    if completed.returncode:
        detail = (completed.stderr or completed.stdout).strip()
        raise RuntimeError(
            f"{Path(binary).name} falló ({completed.returncode}): {detail[-2000:]}"
        )
    _flatten_grub_submenus(config_path, flatten=not submenu)
    _strip_distro_background(config_path)
    for stale_cache in config_path.parent.glob(".background_cache.*"):
        try:
            stale_cache.unlink()
        except OSError:
            pass
    remaining = _ensure_grub_applied(
        defaults=defaults, config_path=config_path, binary=binary,
        theme_dir=theme_dir, color=color, accent=accent,
        text_color=text_color, underline=underline, image=image,
        flatten=not submenu, background=background,
    )
    if remaining:
        return (
            "GRUB actualizado, pero la verificación final detectó desviaciones "
            "que no se pudieron corregir automáticamente: "
            + "; ".join(remaining)
            + ". Revisa /etc/default/grub y vuelve a aplicar."
        )
    return "GRUB actualizado. Reinicia para ver los cambios."


def _system_backup_root() -> Path:
    return Path(os.environ.get("KDC_SYSTEM_BACKUPS", SYSTEM_BACKUPS))


def invoking_uid() -> int:
    for name in ("PKEXEC_UID", "SUDO_UID"):
        try:
            return int(os.environ[name])
        except (KeyError, ValueError):
            continue
    return os.getuid()


def user_home_for(uid: int) -> Path:
    override = os.environ.get("KDC_USER_HOME")
    return Path(override) if override else Path(pwd.getpwuid(uid).pw_dir)


def system_snapshot(uid: int, kind: str, paths: list[Path]) -> dict:
    root = _system_backup_root()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(root, 0o700)
    directory = unique_dir(root)
    entries = []
    public_entries = []
    for index, path in enumerate(paths):
        path = Path(path)
        exists = path.exists()
        backup = f"{index:02d}-{path.name}"
        entry = {
            "path": str(path), "backup": backup, "dir": path.is_dir(),
            "exists": exists,
        }
        entries.append(entry)
        public_entries.append({k: entry[k] for k in ("path", "dir", "exists")})
        if exists:
            target = directory / backup
            if path.is_dir():
                shutil.copytree(path, target, symlinks=True)
            else:
                shutil.copy2(path, target)
    manifest = {
        "id": directory.name, "kind": kind, "scope": "system",
        "created": time.strftime("%Y-%m-%d %H:%M:%S"), "files": entries,
    }
    manifest_path = directory / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    manifest_path.chmod(0o600)
    user_app_dir = user_home_for(uid) / ".local/share/kde-customizer"
    user_root = user_app_dir / "backups"
    user_root.mkdir(parents=True, exist_ok=True)
    os.chown(user_app_dir, uid, -1)
    os.chown(user_root, uid, -1)
    public_dir = user_root / directory.name
    public_dir.mkdir(exist_ok=True)
    public = {**manifest, "files": public_entries}
    public_path = public_dir / "manifest.json"
    public_path.write_text(
        json.dumps(public, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    public_path.chmod(0o644)
    os.chown(public_dir, uid, -1)
    os.chown(public_path, uid, -1)
    return manifest


def system_snapshots(uid: int) -> list[dict]:
    root = user_home_for(uid) / ".local/share/kde-customizer/backups"
    result = []
    if not root.is_dir():
        return result
    for directory in root.iterdir():
        manifest_path = directory / "manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            item = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(item, dict) and item.get("scope") == "system":
            result.append(item)
    return result


def restore_system_snapshot(uid: int, snapshot: str) -> str:
    if not re.fullmatch(r"\d{8}-\d{6}(?:-\d+)?", snapshot):
        raise ValueError("Identificador de copia no válido")
    root = _system_backup_root().resolve()
    directory = (root / snapshot).resolve()
    if directory.parent != root:
        raise ValueError("Ruta de copia no permitida")
    manifest_path = directory / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError("La copia de sistema no existe")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    theme_root = grub_theme_dir().parent.resolve()
    allowed = {
        grub_defaults_path().resolve(),
        grub_defaults_dropin_path().resolve(),
        grub_cfg_path().resolve(),
        PLYMOUTH_CONFIG.resolve(),
    }
    for entry in manifest.get("files", []):
        target = Path(entry["path"])
        resolved = target.resolve()
        if resolved not in allowed and theme_root not in resolved.parents:
            raise ValueError(f"Destino no permitido: {target}")
        source = directory / entry["backup"]
        if entry.get("exists") is False:
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
        elif source.exists() and entry.get("dir"):
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(source, target, symlinks=True)
        elif source.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    if str(manifest.get("kind", "")).startswith("Tema Plymouth"):
        rebuild_initrd()
        return "Copia de Plymouth restaurada; initrd reconstruido."
    regenerate_grub()
    return "Copia de GRUB restaurada."


def regenerate_grub() -> None:
    config_path = grub_cfg_path()
    order = (
        ("grub-mkconfig", "grub2-mkconfig")
        if config_path.parent.name == "grub"
        else ("grub2-mkconfig", "grub-mkconfig")
    )
    binary = next((find_command(name) for name in order if find_command(name)), None)
    if not binary:
        raise RuntimeError("No se encontró grub-mkconfig ni grub2-mkconfig.")
    result = subprocess.run(
        [binary, "-o", str(config_path)], capture_output=True, text=True,
    )
    if result.returncode:
        raise RuntimeError(
            f"{Path(binary).name} falló ({result.returncode}): "
            f"{(result.stderr or result.stdout).strip()[-2000:]}"
        )


def system_action(action: str, payload: dict) -> str:
    if os.geteuid() != 0:
        raise PermissionError("La acción requiere permisos de administrador.")
    uid = invoking_uid()
    for name in (
        "KDC_GRUB_DEFAULTS", "KDC_GRUB_CFG", "KDC_THEME_ROOT",
        "KDC_SYSTEM_BACKUPS", "KDC_USER_HOME",
    ):
        os.environ.pop(name, None)
    if action == "set-appearance":
        return apply_system_appearance({**payload, "uid": uid})
    if action == "restore":
        return restore_system_snapshot(uid, str(payload.get("snapshot", "")))
    if action == "install-font":
        return install_font_package(str(payload.get("font", "")))
    if action == "plymouth-install":
        return install_plymouth(str(payload.get("what", "core")))
    if action == "plymouth-apply":
        return apply_plymouth_theme(str(payload.get("theme", "")), uid)
    raise ValueError("Acción administrativa no permitida")


def run_system_action_cli(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "--system-action",
        choices=(
            "set-appearance", "restore", "install-font",
            "plymouth-install", "plymouth-apply",
        ),
    )
    parser.add_argument("--payload", default="{}")
    args = parser.parse_args(argv)
    try:
        payload = json.loads(args.payload)
        if not isinstance(payload, dict):
            raise ValueError("Payload no válido")
        result = system_action(args.system_action, payload)
        print(RESULT_PREFIX + json.dumps({"ok": True, "message": result}))
        return 0
    except Exception as exc:
        print(RESULT_PREFIX + json.dumps({"ok": False, "error": str(exc)}))
        return 1


def parse_result(output: str) -> dict | None:
    for line in reversed(output.splitlines()):
        if line.startswith(RESULT_PREFIX):
            try:
                return json.loads(line[len(RESULT_PREFIX):])
            except ValueError:
                return None
    return None


class Page(QWidget):
    def __init__(self, app):
        super().__init__()
        self.app = app

    def refresh(self):
        pass


def page_title(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("pageTitle")
    return label


def hint(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("hint")
    label.setWordWrap(True)
    return label


class GrubPage(Page):
    RESOLUTIONS = (
        ("Automática", "auto"),
        ("1920 × 1080 (Full HD)", "1920x1080"),
        ("2560 × 1440 (QHD)", "2560x1440"),
        ("3840 × 2160 (4K)", "3840x2160"),
        ("Personalizada…", "custom"),
    )

    def __init__(self, app):
        super().__init__(app)
        self.color = "#101014"
        self.accent_color = DEFAULT_ACCENT
        self.text_color = DEFAULT_GRUB_TEXT
        self.image_path = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(14)
        layout.addWidget(page_title("Personalizar GRUB"))
        layout.addWidget(hint(
            "Fondo sólido, imagen o color de acento, resolución del menú, "
            "color del texto y del título, color del acento, subrayado de la "
            "entrada seleccionada y agrupación de entradas. Al aplicar, el "
            "sistema pedirá autenticación de administrador. Los cambios se "
            "ven al reiniciar."
        ))
        box = QGroupBox("Apariencia y menú")
        grid = QGridLayout(box)
        grid.addWidget(QLabel("Resolución:"), 0, 0)
        self.resolution = QComboBox()
        for label, value in self.RESOLUTIONS:
            self.resolution.addItem(label, value)
        grid.addWidget(self.resolution, 0, 1)
        self.custom_mode = QLineEdit()
        self.custom_mode.setPlaceholderText("1920x1080")
        self.custom_mode.setVisible(False)
        grid.addWidget(self.custom_mode, 1, 1)
        self.resolution.currentIndexChanged.connect(
            lambda: self.custom_mode.setVisible(
                self.resolution.currentData() == "custom"
            )
        )
        grid.addWidget(QLabel("Fondo:"), 2, 0)
        self.background_mode = QComboBox()
        self.background_mode.addItem("Color sólido", "color")
        self.background_mode.addItem("Imagen", "image")
        self.background_mode.addItem("Color de acento", "accent")
        grid.addWidget(self.background_mode, 2, 1)
        self.color_button = QPushButton()
        self.color_button.clicked.connect(self.pick_color)
        grid.addWidget(self.color_button, 3, 1)
        self.image_button = QPushButton("Elegir imagen…")
        self.image_button.clicked.connect(self.pick_image)
        grid.addWidget(self.image_button, 3, 1)
        self.image_label = QLabel("No se ha seleccionado una imagen.")
        self.image_label.setObjectName("hint")
        grid.addWidget(self.image_label, 4, 1)
        self.accent_hint = hint(
            "El fondo usará el color de acento y se desactivarán los fondos "
            "genéricos de la distribución y el resaltado secundario del "
            "listado de arranque."
        )
        self.accent_hint.setVisible(False)
        grid.addWidget(self.accent_hint, 4, 1)
        self.background_mode.currentIndexChanged.connect(self.update_background)

        grid.addWidget(QLabel("Color de acento:"), 5, 0)
        self.accent_button = QPushButton()
        self.accent_button.clicked.connect(self.pick_accent)
        grid.addWidget(self.accent_button, 5, 1)
        self.set_accent(self.accent_color)

        grid.addWidget(QLabel("Color del texto:"), 6, 0)
        self.text_button = QPushButton()
        self.text_button.clicked.connect(self.pick_text)
        grid.addWidget(self.text_button, 6, 1)
        self.set_text(self.text_color)

        grid.addWidget(QLabel("Subrayado:"), 7, 0)
        self.underline = QCheckBox("Subrayar la entrada seleccionada")
        grid.addWidget(self.underline, 7, 1)

        grid.addWidget(QLabel("Entradas:"), 8, 0)
        self.submenu = QComboBox()
        self.submenu.addItem("Agrupar sistemas en submenús", True)
        self.submenu.addItem("Mostrar todas las entradas", False)
        grid.addWidget(self.submenu, 8, 1)
        self.apply_button = QPushButton("Aplicar cambios")
        self.apply_button.setObjectName("primary")
        self.apply_button.clicked.connect(self.apply)
        grid.addWidget(self.apply_button, 9, 1)
        layout.addWidget(box)
        self.status = hint("")
        layout.addWidget(self.status)
        self.warning = hint("")
        self.warning.setStyleSheet("color: #b06a00;")
        layout.addWidget(self.warning)
        layout.addStretch(1)
        self.set_color(self.color)
        self.update_background()

    def set_color(self, value: str):
        self.color = value.upper()
        color = QColor(self.color)
        text = "#000000" if color.value() > 150 else "#ffffff"
        self.color_button.setText(self.color)
        self.color_button.setStyleSheet(
            f"background:{self.color};color:{text};padding:5px 10px"
        )

    def set_accent(self, value: str):
        self.accent_color = value.upper()
        color = QColor(self.accent_color)
        text = "#000000" if color.value() > 150 else "#ffffff"
        self.accent_button.setText(self.accent_color)
        self.accent_button.setStyleSheet(
            f"background:{self.accent_color};color:{text};padding:5px 10px"
        )

    def set_text(self, value: str):
        self.text_color = value.upper()
        color = QColor(self.text_color)
        text = "#000000" if color.value() > 150 else "#ffffff"
        self.text_button.setText(self.text_color)
        self.text_button.setStyleSheet(
            f"background:{self.text_color};color:{text};padding:5px 10px"
        )

    def pick_color(self):
        color = QColorDialog.getColor(QColor(self.color), self, "Fondo de GRUB")
        if color.isValid():
            self.set_color(color.name())

    def pick_accent(self):
        color = QColorDialog.getColor(
            QColor(self.accent_color), self, "Color de acento de GRUB"
        )
        if color.isValid():
            self.set_accent(color.name())

    def pick_text(self):
        color = QColorDialog.getColor(
            QColor(self.text_color), self, "Color del texto de GRUB"
        )
        if color.isValid():
            self.set_text(color.name())

    def pick_image(self):
        filename, _ = QFileDialog.getOpenFileName(
            self, "Elegir fondo", str(home()),
            "Imágenes (*.png *.jpg *.jpeg *.tga)",
        )
        if filename:
            self.image_path = filename
            self.image_label.setText(Path(filename).name)

    def update_background(self):
        mode = self.background_mode.currentData()
        image = mode == "image"
        accent = mode == "accent"
        self.color_button.setVisible(mode == "color")
        self.image_button.setVisible(image)
        self.image_label.setVisible(image)
        self.accent_hint.setVisible(accent)

    def apply(self):
        mode = self.resolution.currentData()
        if mode == "custom":
            mode = self.custom_mode.text().strip().lower().replace(" ", "")
            if not re.fullmatch(r"\d{3,5}x\d{3,5}", mode):
                self.app.show_error("Resolución no válida", "Usa el formato 1920x1080.")
                return
        image = None
        if self.background_mode.currentData() == "image":
            if not self.image_path:
                self.app.show_error("Falta la imagen", "Elige un fondo.")
                return
            image = self.image_path
        self.app.run_system(
            "set-appearance",
            {"mode": mode, "color": self.color,
             "accent": self.accent_color,
             "text": self.text_color,
             "background": self.background_mode.currentData(),
             "underline": self.underline.isChecked(),
             "background_image": image,
             "submenu": self.submenu.currentData()},
            self.refresh,
        )

    def refresh(self):
        supported = (
            grub_defaults_path().is_file()
            and bool(find_command("grub-mkconfig") or find_command("grub2-mkconfig"))
            and (os.geteuid() == 0 or bool(find_command("pkexec")))
        )
        self.apply_button.setEnabled(supported)
        if not grub_defaults_path().is_file():
            self.warning.setText(
                "No existe /etc/default/grub. Este equipo no presenta una "
                "configuración GRUB estándar compatible."
            )
        elif not (find_command("grub-mkconfig") or find_command("grub2-mkconfig")):
            self.warning.setText(
                "No se encontró grub-mkconfig/grub2-mkconfig. Instala GRUB "
                "desde los repositorios de la distribución."
            )
        elif os.geteuid() != 0 and not find_command("pkexec"):
            self.warning.setText(
                "Falta pkexec/polkit para solicitar permisos al aplicar GRUB."
            )
        else:
            self.warning.setText("")
        self.warning.setVisible(bool(self.warning.text()))
        state = self.grub_status()
        current = state.get("gfxmode") or "auto"
        index = self.resolution.findData(current)
        if index < 0:
            self.resolution.setCurrentIndex(self.resolution.findData("custom"))
            self.custom_mode.setText(current)
        else:
            self.resolution.setCurrentIndex(index)
        self.submenu.setCurrentIndex(self.submenu.findData(state.get("submenu", True)))
        if self.submenu.currentData() and is_bls_distro():
            note = (
                "En Fedora/RHEL los submenús requieren desactivar BLS "
                "(GRUB_ENABLE_BLSCFG=false); se hará al aplicar. Los kernels "
                "nuevos seguirán apareciendo tras regenerar GRUB."
            )
            existing = self.warning.text().strip()
            self.warning.setText(f"{existing} {note}".strip() if existing else note)
            self.warning.setVisible(True)
        background = state.get("background")
        if background not in {"color", "image", "accent"}:
            if state.get("image"):
                background = "image"
            elif (
                state.get("color") and state.get("accent")
                and state["color"].upper() == state["accent"].upper()
            ):
                background = "accent"
            else:
                background = "color"
        if (grub_theme_dir() / "theme.txt").is_file() and state.get("color"):
            issues = verify_grub_appearance(
                color=state["color"],
                accent=state.get("accent") or DEFAULT_ACCENT,
                text_color=state.get("text") or DEFAULT_GRUB_TEXT,
                underline=bool(state.get("underline")),
                image=state.get("image"),
                background=background,
            )
            if issues:
                note = (
                    "Configuración de GRUB fuera de lo esperado (se corregirá "
                    "al pulsar Aplicar): " + "; ".join(issues) + "."
                )
                existing = self.warning.text().strip()
                self.warning.setText(f"{existing} {note}".strip() if existing else note)
                self.warning.setVisible(True)
        if state.get("color"):
            self.set_color(state["color"])
        if state.get("accent"):
            self.set_accent(state["accent"])
        if state.get("text"):
            self.set_text(state["text"])
        self.underline.setChecked(bool(state.get("underline")))
        self.background_mode.setCurrentIndex(
            self.background_mode.findData(background)
        )
        if background == "image" and state.get("image"):
            image = grub_theme_dir() / state["image"]
            if image.is_file():
                self.image_path = str(image)
                self.image_label.setText(image.name)
        self.update_background()
        background_label = {
            "color": "color sólido",
            "image": "imagen",
            "accent": "color de acento",
        }.get(background, background)
        self.status.setText(
            f"Resolución: {current} · Fondo: {background_label} · "
            f"Entradas: {'submenús' if state.get('submenu') else 'lista completa'} · "
            f"Acento: {self.accent_color} · Texto: {self.text_color}"
        )

    @staticmethod
    def grub_status():
        result = {"gfxmode": None, "submenu": True,
                  "color": None, "image": None, "accent": None,
                  "text": None, "underline": False, "background": None}
        defaults = grub_defaults_path()
        if defaults.is_file():
            text = defaults.read_text(encoding="utf-8", errors="replace")
            for key in ("GRUB_GFXMODE", "GRUB_DISABLE_SUBMENU"):
                match = re.search(rf'^{key}="?([^"\n]*)"?', text, re.M)
                if match and key == "GRUB_GFXMODE":
                    result["gfxmode"] = match.group(1).strip().split(",")[0]
                elif match and key == "GRUB_DISABLE_SUBMENU":
                    result["submenu"] = match.group(1).strip() != "y"
        # En distros que no respetan GRUB_DISABLE_SUBMENU (Fedora, RHEL,
        # openSUSE) el estado real está en el grub.cfg generado.
        cfg = grub_cfg_path()
        if cfg.is_file():
            try:
                cfg_text = cfg.read_text(encoding="utf-8", errors="replace")
                result["submenu"] = bool(re.search(r"(?m)^\s*submenu\s+", cfg_text))
            except OSError:
                pass
        theme = grub_theme_dir() / "theme.txt"
        if theme.is_file():
            text = theme.read_text(encoding="utf-8", errors="replace")
            custom_background = re.search(
                r"(?m)^\s*#\s*customizer-background\s*:\s*([a-z]+)", text
            )
            custom_color = re.search(
                r"(?m)^\s*#\s*customizer-color\s*:\s*(#[0-9a-fA-F]{6})", text
            )
            custom_accent = re.search(
                r"(?m)^\s*#\s*customizer-accent\s*:\s*(#[0-9a-fA-F]{6})", text
            )
            color = re.search(
                r'(?m)^\s*desktop-color\s*[=:]\s*"(#[0-9a-fA-F]{6})"', text
            )
            accent = re.search(
                r'(?m)^\s*selected_item_color\s*[=:]\s*"(#[0-9a-fA-F]{6})"', text
            )
            item_text = re.search(
                r'(?m)^\s*item_color\s*[=:]\s*"(#[0-9a-fA-F]{6})"', text
            )
            pixmap = re.search(
                r'(?m)^\s*selected_item_pixmap_style\s*[=:]\s*"([^"]*)"', text
            )
            image = re.search(
                r'(?m)^\s*desktop-image\s*[=:]\s*"([^"]+)"', text
            )
            color_match = custom_color or color
            accent_match = custom_accent or accent
            result["color"] = color_match.group(1).upper() if color_match else None
            result["accent"] = (
                accent_match.group(1).upper() if accent_match else None
            )
            result["text"] = item_text.group(1).upper() if item_text else None
            result["underline"] = bool(pixmap and "underline" in pixmap.group(1))
            result["image"] = image.group(1) if image else None
            if custom_background:
                result["background"] = custom_background.group(1).lower()
        return result


class TerminalPage(Page):
    def __init__(self, app):
        super().__init__(app)
        self.foreground = TEXT_COLORS[0][1]
        self.custom_foreground = self.foreground
        self.background = "#101014"
        self.bold_state = True
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(12)
        layout.addWidget(page_title("Personalizar terminal"))
        layout.addWidget(hint(
            "El color del prompt se aplica a Bash. El fondo es un perfil opcional "
            "de Konsole; otros emuladores conservan su propio tema."
        ))
        layout.addWidget(QLabel("Color del texto y prompt:"))
        self.color_combo = QComboBox()
        for label, value in TEXT_COLORS:
            self.color_combo.addItem(label, value)
        layout.addWidget(self.color_combo)
        self.bold = QCheckBox("Usar negrita en el prompt")
        self.bold.setChecked(True)
        layout.addWidget(self.bold)
        self.preview = QLabel(f"{getpass.getuser()}@{socket.gethostname()}:~>")
        self.preview.setObjectName("preview")
        layout.addWidget(self.preview)
        layout.addWidget(QLabel("Fondo de Konsole:"))
        self.background_mode = QComboBox()
        self.background_mode.addItem("Aspecto genérico", "default")
        self.background_mode.addItem("Color sólido", "solid")
        self.background_mode.addItem("Transparente", "transparent")
        layout.addWidget(self.background_mode)
        self.bg_button = QPushButton(self.background)
        self.bg_button.clicked.connect(self.pick_bg)
        layout.addWidget(self.bg_button)
        self.opacity_text = QLabel("Opacidad: 85%")
        layout.addWidget(self.opacity_text)
        self.opacity = QSlider(Qt.Orientation.Horizontal)
        self.opacity.setRange(25, 100)
        self.opacity.setValue(85)
        layout.addWidget(self.opacity)
        buttons = QHBoxLayout()
        prompt_button = QPushButton("Aplicar al prompt Bash")
        prompt_button.setObjectName("primary")
        prompt_button.clicked.connect(self.apply_prompt)
        konsole_button = QPushButton("Aplicar perfil de Konsole")
        konsole_button.clicked.connect(self.apply_konsole)
        buttons.addWidget(prompt_button)
        buttons.addWidget(konsole_button)
        layout.addLayout(buttons)
        self.status = hint("")
        layout.addWidget(self.status)
        layout.addStretch(1)
        self.color_combo.currentIndexChanged.connect(self.select_color)
        self.background_mode.currentIndexChanged.connect(self.update_background)
        self.opacity.valueChanged.connect(
            lambda value: self.opacity_text.setText(f"Opacidad: {value}%")
        )
        self.bold.toggled.connect(self.update_preview)
        self.update_background()
        self.update_preview()

    def select_color(self):
        value = self.color_combo.currentData()
        if value:
            self.foreground = value
        else:
            color = QColorDialog.getColor(QColor(self.custom_foreground), self)
            if color.isValid():
                self.custom_foreground = color.name().upper()
                self.foreground = self.custom_foreground
        self.update_preview()

    def pick_bg(self):
        color = QColorDialog.getColor(QColor(self.background), self)
        if color.isValid():
            self.background = color.name().upper()
            self.bg_button.setText(self.background)
            self.update_preview()

    def update_background(self):
        mode = self.background_mode.currentData()
        self.bg_button.setVisible(mode == "solid")
        self.opacity.setEnabled(mode == "transparent")
        self.opacity_text.setEnabled(mode == "transparent")
        self.update_preview()

    def update_preview(self):
        mode = self.background_mode.currentData()
        background = self.background if mode == "solid" else "#101014"
        font = QFont("monospace", 11)
        font.setBold(self.bold.isChecked())
        self.preview.setFont(font)
        self.preview.setStyleSheet(
            f"background:{background};color:{self.foreground};"
            "border:1px solid #2a2a30;border-radius:6px;padding:9px 12px"
        )

    def apply_prompt(self):
        try:
            apply_prompt(self.foreground, self.bold.isChecked())
        except (OSError, ValueError) as exc:
            self.app.show_error("No se pudo aplicar el prompt", str(exc))
            return
        self.app.toast("Prompt actualizado; abre una terminal nueva o ejecuta source ~/.bashrc.")
        self.refresh()

    def apply_konsole(self):
        mode = self.background_mode.currentData()
        try:
            if mode == "default":
                disable_konsole()
                self.app.toast("Konsole vuelve al aspecto genérico.")
            else:
                opacity = self.opacity.value() / 100 if mode == "transparent" else 1.0
                background = self.background if mode == "solid" else "#101014"
                apply_konsole(self.foreground, background, opacity)
                self.app.toast("Perfil de Konsole aplicado. Abre otra ventana.")
        except (OSError, ValueError) as exc:
            self.app.show_error("No se pudo aplicar el perfil", str(exc))
            return
        self.refresh()

    def refresh(self):
        state = prompt_status()
        if state:
            self.foreground = state["color"]
            self.custom_foreground = self.foreground
            index = self.color_combo.findData(self.foreground)
            self.color_combo.setCurrentIndex(
                index if index >= 0 else self.color_combo.findData(None)
            )
            self.bold.setChecked(state["bold"])
        profile = _config_file(config_home() / "konsolerc").get(
            "Desktop Entry", "DefaultProfile", fallback=""
        )
        self.status.setText(
            f"Bash: {'personalizado' if state else 'por defecto'} · "
            f"Konsole: {'perfil personalizado' if profile == KONSOLE_PROFILE else 'genérico'}"
        )
        self.update_preview()


class TypographyPage(Page):
    def __init__(self, app):
        super().__init__(app)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(14)
        layout.addWidget(page_title("Personalizar tipografía"))
        layout.addWidget(hint(
            "Cambia las fuentes generales de KDE Plasma para este usuario. "
            "La pantalla de bloqueo puede heredarlas según Plasma; el inicio "
            "de sesión (SDDM u otro gestor) usa configuración propia y no se modifica."
        ))
        layout.addWidget(QLabel("Familia tipográfica:"))
        self.family = QComboBox()
        self.family.addItem("Inter", "inter")
        self.family.addItem("Ubuntu", "ubuntu")
        self.family.addItem("Microsoft (Arial)", "microsoft")
        layout.addWidget(self.family)
        self.state = hint("")
        layout.addWidget(self.state)
        apply_button = QPushButton("Aplicar a KDE")
        apply_button.setObjectName("primary")
        apply_button.clicked.connect(self.apply)
        layout.addWidget(apply_button)
        install_row = QHBoxLayout()
        self.repo_install_button = QPushButton("Instalar desde repositorios…")
        self.repo_install_button.clicked.connect(self.install_from_repositories)
        self.import_button = QPushButton("Importar archivos TTF/OTF…")
        self.import_button.clicked.connect(self.install)
        install_row.addWidget(self.repo_install_button)
        install_row.addWidget(self.import_button)
        layout.addLayout(install_row)
        layout.addStretch(1)
        self.family.currentIndexChanged.connect(self.refresh)

    def apply(self):
        family_key = self.family.currentData()
        family = FONT_FAMILIES[family_key]
        if not font_available(family):
            QMessageBox.warning(
                self, "Fuente no instalada",
                "Importa archivos de fuente locales o instálala desde los "
                "repositorios de tu distribución.",
            )
            return
        path = config_home() / "kdeglobals"
        create_user_snapshot(f"Tipografía: {family}", [path])
        parser = _config_file(path)
        settings = {
            "General": ("font", "menuFont", "toolBarFont", "taskbarFont",
                        "smallestReadableFont"),
            "WM": ("activeFont",),
        }
        for section, keys in settings.items():
            if not parser.has_section(section):
                parser.add_section(section)
            for key in keys:
                value = parser.get(
                    section, key, fallback="Noto Sans,10,-1,5,50,0,0,0,0,0"
                )
                parts = value.split(",")
                if len(parts) < 2:
                    parts = [family, "10", "-1", "5", "50", "0", "0", "0", "0", "0"]
                else:
                    parts[0] = family
                parser.set(section, key, ",".join(parts))
        _save_config(path, parser)
        self.app.toast(
            "Tipografía aplicada. Vuelve a abrir las aplicaciones KDE para actualizar."
        )

    def install(self):
        family = FONT_FAMILIES[self.family.currentData()]
        filenames, _ = QFileDialog.getOpenFileNames(
            self, f"Importar archivos de {family}", "",
            "Fuentes (*.ttf *.otf *.ttc)",
        )
        if not filenames:
            return
        try:
            count = install_font_files(self.family.currentData(), filenames)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            self.app.show_error("No se pudieron importar las fuentes", str(exc))
            return
        self.app.toast(f"{count} archivo(s) de {family} importados para este usuario.")
        self.refresh()

    def install_from_repositories(self):
        font_key = self.family.currentData()
        family = FONT_FAMILIES[font_key]
        spec = font_install_spec(font_key)
        if spec is None:
            return
        manager, package = spec
        if QMessageBox.question(
            self,
            "Instalar tipografía",
            f"Se instalará {family} desde los repositorios configurados "
            f"mediante {manager} (paquete {package}).\n\n"
            "Se solicitará autorización de administrador. ¿Continuar?",
        ) != QMessageBox.StandardButton.Yes:
            return
        self.app.run_system(
            "install-font", {"font": font_key}, self.refresh
        )

    def refresh(self):
        family = FONT_FAMILIES[self.family.currentData()]
        available = font_available(family)
        spec = font_install_spec(self.family.currentData())
        if available:
            message = f"{family}: instalada y lista para aplicar."
        elif spec:
            message = (
                f"{family}: no detectada. Puedes instalarla desde los "
                "repositorios de la distribución o importar archivos locales."
            )
        elif self.family.currentData() == "microsoft":
            message = (
                "Arial no se instala automáticamente por su licencia. "
                "Importa archivos locales que tengas derecho a usar."
            )
        elif spec and not find_command(spec[0]):
            message = (
                f"{family}: se admite el paquete {spec[1]}, pero no se encontró "
                f"el gestor {spec[0]}. Puedes importar archivos locales."
            )
        else:
            message = (
                f"{family}: no hay un paquete oficial configurado para esta "
                "distribución; puedes importar archivos locales."
            )
        self.state.setText(message)
        self.repo_install_button.setVisible(not available and spec is not None)
        self.repo_install_button.setEnabled(
            (bool(find_command("pkexec")) or os.geteuid() == 0)
            and bool(spec and find_command(spec[0]))
        )
        self.import_button.setVisible(not available)


class PlymouthPage(Page):
    def __init__(self, app):
        super().__init__(app)
        self.plymouth_ready = False
        self.installed_themes: set[str] = set()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(14)
        layout.addWidget(page_title("Plymouth"))
        layout.addWidget(hint(
            "Plymouth es la pantalla gráfica que aparece al arrancar, antes "
            "del escritorio. Detectamos si está instalado y puedes añadirlo "
            "desde aquí. También puedes instalar los temas bgrt y spinner, "
            "aplicarlos o instalar el pack completo de temas de la "
            "distribución. Al aplicar un tema se reconstruye el initrd."
        ))
        self.state = hint("")
        layout.addWidget(self.state)

        box = QGroupBox("Tema de arranque")
        grid = QGridLayout(box)
        grid.addWidget(QLabel("Tema:"), 0, 0)
        self.theme_combo = QComboBox()
        grid.addWidget(self.theme_combo, 0, 1)
        self.theme_info = hint("")
        grid.addWidget(self.theme_info, 1, 0, 1, 2)

        buttons = QHBoxLayout()
        self.install_plymouth_button = QPushButton("Instalar Plymouth")
        self.install_plymouth_button.clicked.connect(self.install_core)
        self.install_theme_button = QPushButton("Instalar tema seleccionado")
        self.install_theme_button.clicked.connect(self.install_theme)
        self.apply_button = QPushButton("Aplicar tema seleccionado")
        self.apply_button.setObjectName("primary")
        self.apply_button.clicked.connect(self.apply_theme)
        buttons.addWidget(self.install_plymouth_button)
        buttons.addWidget(self.install_theme_button)
        buttons.addWidget(self.apply_button)
        grid.addLayout(buttons, 2, 0, 1, 2)

        pack_row = QHBoxLayout()
        self.pack_button = QPushButton("Instalar pack completo de temas")
        self.pack_button.clicked.connect(self.install_pack)
        pack_row.addWidget(self.pack_button)
        pack_row.addStretch(1)
        grid.addLayout(pack_row, 3, 0, 1, 2)
        layout.addWidget(box)

        self.warning = hint("")
        self.warning.setStyleSheet("color: #b06a00;")
        layout.addWidget(self.warning)
        layout.addStretch(1)
        self.theme_combo.currentIndexChanged.connect(self.update_theme_info)

    def _selected_theme(self) -> str:
        return str(self.theme_combo.currentData() or "")

    @staticmethod
    def _admin_ready() -> bool:
        return os.geteuid() == 0 or bool(find_command("pkexec"))

    def refresh(self):
        self.plymouth_ready = plymouth_installed()
        self.installed_themes = set(plymouth_available_themes())
        current = plymouth_current_theme()
        selected = self._selected_theme() or current or PLYMOUTH_KNOWN_THEMES[0]
        names = sorted(self.installed_themes | set(PLYMOUTH_KNOWN_THEMES))
        self.theme_combo.blockSignals(True)
        self.theme_combo.clear()
        for name in names:
            suffix = "" if name in self.installed_themes else " (no instalado)"
            self.theme_combo.addItem(name + suffix, name)
        index = self.theme_combo.findData(selected)
        self.theme_combo.setCurrentIndex(index if index >= 0 else 0)
        self.theme_combo.blockSignals(False)

        if self.plymouth_ready:
            self.state.setText(
                "Plymouth está instalado · Tema actual: "
                f"{current or 'desconocido'}"
            )
        else:
            self.state.setText(
                "Plymouth no está instalado. Usa «Instalar Plymouth» para "
                "añadirlo a este equipo."
            )
        self.install_plymouth_button.setVisible(not self.plymouth_ready)
        self.theme_combo.setEnabled(self.plymouth_ready)
        self.pack_button.setVisible(self.plymouth_ready)
        self.pack_button.setEnabled(self._admin_ready())
        if self._admin_ready():
            self.warning.setText("")
        else:
            self.warning.setText(
                "Falta pkexec/polkit para solicitar permisos de administrador."
            )
        self.warning.setVisible(bool(self.warning.text()))
        self.update_theme_info()

    def update_theme_info(self):
        name = self._selected_theme()
        if not name:
            self.theme_info.setText("")
            self.install_theme_button.setVisible(False)
            self.apply_button.setVisible(False)
            return
        installed = name in self.installed_themes
        description = PLYMOUTH_THEME_DESCRIPTIONS.get(name, "")
        if installed:
            self.theme_info.setText(
                f"{description or f'El tema {name} está instalado.'}"
            )
        else:
            prefix = f"{description} " if description else ""
            self.theme_info.setText(
                f"{prefix}El tema {name} no está instalado todavía."
            )
        can_install = (
            self.plymouth_ready
            and not installed
            and name in PLYMOUTH_KNOWN_THEMES
        )
        self.install_theme_button.setVisible(can_install)
        self.install_theme_button.setEnabled(can_install and self._admin_ready())
        self.apply_button.setVisible(self.plymouth_ready and installed)
        self.apply_button.setEnabled(
            self.plymouth_ready and installed and self._admin_ready()
        )

    def install_core(self):
        if QMessageBox.question(
            self, "Instalar Plymouth",
            "Se instalará Plymouth y sus temas desde los repositorios de la "
            "distribución. Se pedirá autorización de administrador.\n\n"
            "¿Continuar?",
        ) != QMessageBox.StandardButton.Yes:
            return
        self.app.run_system("plymouth-install", {"what": "core"}, self.refresh)

    def install_theme(self):
        name = self._selected_theme()
        if name not in PLYMOUTH_KNOWN_THEMES:
            return
        try:
            _, packages = plymouth_install_spec(name)
        except (RuntimeError, ValueError) as exc:
            self.app.show_error("No se pudo preparar la instalación", str(exc))
            return
        if QMessageBox.question(
            self, "Instalar tema de Plymouth",
            f"Se instalará el paquete {', '.join(packages)} para el tema "
            f"«{name}». Se pedirá autorización de administrador.\n\n"
            "¿Continuar?",
        ) != QMessageBox.StandardButton.Yes:
            return
        self.app.run_system("plymouth-install", {"what": name}, self.refresh)

    def install_pack(self):
        try:
            _, packages = plymouth_install_spec("pack")
        except (RuntimeError, ValueError) as exc:
            self.app.show_error("No se pudo preparar la instalación", str(exc))
            return
        if QMessageBox.question(
            self, "Instalar pack completo de temas",
            "Se instalarán todos los temas de Plymouth disponibles para esta "
            f"distribución ({', '.join(packages)}). Se pedirá autorización "
            "de administrador.\n\n¿Continuar?",
        ) != QMessageBox.StandardButton.Yes:
            return
        self.app.run_system("plymouth-install", {"what": "pack"}, self.refresh)

    def apply_theme(self):
        name = self._selected_theme()
        if not name:
            return
        if QMessageBox.question(
            self, "Aplicar tema de Plymouth",
            f"Se aplicará el tema «{name}» y se reconstruirá el initrd.\n"
            "El cambio se verá en el próximo arranque. ¿Continuar?",
        ) != QMessageBox.StandardButton.Yes:
            return
        self.app.run_system("plymouth-apply", {"theme": name}, self.refresh)


class BackupsPage(Page):
    def __init__(self, app):
        super().__init__(app)
        self.snapshots_by_id = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.addWidget(hint(
            "Las configuraciones de usuario y del sistema se respaldan antes "
            "de modificarse."
        ))
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Fecha", "Cambio", "Ámbito", "Archivos"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.table, 1)
        buttons = QHBoxLayout()
        self.restore_button = QPushButton("Restaurar seleccionada")
        self.restore_button.clicked.connect(self.restore)
        refresh_button = QPushButton("Actualizar")
        refresh_button.clicked.connect(self.refresh)
        open_button = QPushButton("Abrir carpeta")
        open_button.clicked.connect(self.open_folder)
        buttons.addWidget(self.restore_button)
        buttons.addWidget(refresh_button)
        buttons.addWidget(open_button)
        layout.addLayout(buttons)

    def open_folder(self):
        user_backup_root().mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(user_backup_root())))

    def refresh(self):
        entries = user_snapshots() + system_snapshots(invoking_uid())
        entries.sort(key=lambda item: item.get("created", ""), reverse=True)
        self.snapshots_by_id = {item["id"]: item for item in entries}
        self.table.setRowCount(len(entries))
        for row, item in enumerate(entries):
            values = (
                item.get("created", ""), item.get("kind", ""),
                "Sistema" if item.get("scope") == "system" else "Usuario",
                str(len(item.get("files", []))),
            )
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setData(Qt.ItemDataRole.UserRole, item["id"])
                self.table.setItem(row, column, cell)
        self.restore_button.setEnabled(bool(entries))

    def restore(self):
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        snapshot = self.snapshots_by_id.get(
            item.data(Qt.ItemDataRole.UserRole) if item else None
        )
        if not snapshot:
            QMessageBox.information(self, "Sin selección", "Selecciona una copia.")
            return
        if QMessageBox.question(
            self, "Restaurar copia",
            f"¿Restaurar «{snapshot.get('kind', snapshot['id'])}» "
            f"del {snapshot.get('created', '')}?",
        ) != QMessageBox.StandardButton.Yes:
            return
        if snapshot.get("scope") == "system":
            self.app.run_system(
                "restore", {"snapshot": snapshot["id"]}, self.refresh
            )
            return
        try:
            restored = restore_user_snapshot(snapshot["id"])
        except (OSError, ValueError) as exc:
            self.app.show_error("No se pudo restaurar", str(exc))
            return
        self.app.toast("Restaurado: " + ", ".join(restored))
        self.refresh()


class LogPage(Page):
    def __init__(self, app):
        super().__init__(app)
        layout = QVBoxLayout(self)
        self.output = QLabel()
        self.output.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.output.setFont(QFont("monospace", 10))
        self.output.setWordWrap(True)
        layout.addWidget(self.output)

    def append(self, text: str):
        self.output.setText(self.output.text() + text + "\n")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(800, 580)
        self.runs = []
        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.sidebar = QListWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFixedWidth(165)
        self.stack = QStackedWidget()
        layout.addWidget(self.sidebar)
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(central)
        self.pages = [
            GrubPage(self), TerminalPage(self), TypographyPage(self),
            PlymouthPage(self),
        ]
        for name, page in zip(
            ("GRUB", "Terminal", "Tipografía", "Plymouth"), self.pages
        ):
            item = QListWidgetItem(name)
            item.setSizeHint(QSize(0, 44))
            self.sidebar.addItem(item)
            self.stack.addWidget(page)
        self.backups = BackupsPage(self)
        self.log = LogPage(self)
        tools = self.menuBar().addMenu("Herramientas")
        backup_action = QAction("Copias de seguridad…", self)
        backup_action.triggered.connect(self.show_backups)
        tools.addAction(backup_action)
        log_action = QAction("Registro de operaciones…", self)
        log_action.triggered.connect(self.show_log)
        tools.addAction(log_action)
        self.backup_dialog = QDialog(self)
        self.backup_dialog.setWindowTitle("Copias de seguridad")
        self.backup_dialog.resize(700, 420)
        QVBoxLayout(self.backup_dialog).addWidget(self.backups)
        self.log_dialog = QDialog(self)
        self.log_dialog.setWindowTitle("Registro de operaciones")
        self.log_dialog.resize(700, 420)
        QVBoxLayout(self.log_dialog).addWidget(self.log)
        self.sidebar.currentRowChanged.connect(self.change_page)
        self.sidebar.setCurrentRow(0)
        self.statusBar().showMessage("Listo")
        self.setStyleSheet("""
            QLabel#pageTitle {font-size:21px;font-weight:600}
            QLabel#hint {color:palette(mid)}
            QLabel#preview {border:1px solid #2a2a30;border-radius:6px;padding:9px}
            QListWidget#sidebar {border:0;background:palette(window)}
            QListWidget#sidebar::item {padding:12px 14px;border-radius:8px;margin:2px 6px}
            QListWidget#sidebar::item:selected {background:palette(highlight);color:palette(highlighted-text)}
            QPushButton#primary {font-weight:600}
        """)
        self.refresh_all()

    def change_page(self, index: int):
        if index >= 0:
            self.stack.setCurrentIndex(index)
            self.pages[index].refresh()

    def refresh_all(self):
        for page in self.pages:
            page.refresh()
        self.backups.refresh()

    def append_log(self, text: str):
        stamp = time.strftime("%H:%M:%S")
        self.log.append(f"[{stamp}] {text}")

    def toast(self, text: str):
        self.append_log(text)
        self.statusBar().showMessage(text, 8000)

    def show_error(self, title: str, text: str):
        self.append_log(f"{title}: {text}")
        QMessageBox.warning(self, title, text)

    def show_backups(self):
        self.backups.refresh()
        self.backup_dialog.exec()

    def show_log(self):
        self.log_dialog.exec()

    def run_system(self, action: str, payload: dict, on_success):
        if os.geteuid() == 0:
            program = sys.executable
        else:
            program = find_command("pkexec")
            if not program:
                self.show_error(
                    "Falta polkit",
                    "No se encontró pkexec. Instala polkit para autorizar "
                    "cambios de GRUB o instalar fuentes desde los repositorios. "
                    "Los cambios de terminal y la tipografía de KDE no lo requieren.",
                )
                return
        self.append_log(f"Solicitando permiso para {action}…")
        self.statusBar().showMessage("Esperando autorización de administrador…")
        process = QProcess(self)
        self.runs.append(process)
        script = str(Path(__file__).resolve())
        args = [sys.executable, script, "--system-action", action,
                "--payload", json.dumps(payload, ensure_ascii=False)]
        process.setProgram(program)
        process.setArguments(args)
        process.readyReadStandardOutput.connect(
            lambda p=process: self._read_output(p, "stdout")
        )
        process.readyReadStandardError.connect(
            lambda p=process: self._read_output(p, "stderr")
        )
        process.finished.connect(
            lambda code, status, p=process: self._system_finished(
                p, int(code), on_success
            )
        )
        process.start()

    def _read_output(self, process, stream):
        output = (
            bytes(process.readAllStandardOutput()).decode(errors="replace")
            if stream == "stdout" else
            bytes(process.readAllStandardError()).decode(errors="replace")
        )
        if stream == "stdout":
            process._system_output = getattr(process, "_system_output", "") + output
        else:
            process._system_error = getattr(process, "_system_error", "") + output

    def _system_finished(self, process, code: int, on_success):
        if process in self.runs:
            self.runs.remove(process)
        output = getattr(process, "_system_output", "")
        error = getattr(process, "_system_error", "").strip()
        if output.strip():
            self.append_log(output.strip())
        if error:
            self.append_log(error)
        result = parse_result(output)
        if code == 0 and result and result.get("ok"):
            self.toast(result.get("message", "Hecho"))
            on_success()
            self.refresh_all()
            return
        if result and result.get("error"):
            message = result["error"]
        elif code in (126, 127):
            message = "Autorización cancelada o denegada."
        elif error:
            message = error[-1500:]
        else:
            message = f"La operación terminó con código {code}."
        self.show_error("No se pudo aplicar", message)


def run_application() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName(APP_ID)
    app.setDesktopFileName(APP_ID)
    window = MainWindow()
    window.show()
    return app.exec()


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--system-action" in argv:
        return run_system_action_cli(argv)
    return run_application()


if __name__ == "__main__":
    raise SystemExit(main())