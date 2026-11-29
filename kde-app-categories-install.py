#!/usr/bin/env python3
"""
Instalador de kde-app-categories.

Deja el sistema listo para que cada aplicación aparezca solo en la
categoría que tú decidas en el menú de KDE Plasma:

  * instala el helper  ~/.local/bin/kde-app-categories
  * crea (si no existe) ~/.config/kde-app-categories.conf
  * crea las unidades systemd de usuario (servicio + path)
  * las habilita y las ejecuta una vez
  * verifica que los overrides quedaron bien

Es idempotente: se puede volver a ejecutar sin romper nada.

Uso:
    python3 kde-app-categories-install.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

APP = "kde-app-categories"

HOME = Path.home()
XDG_CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config")
XDG_DATA = Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local" / "share")

BIN_DIR = HOME / ".local" / "bin"
HELPER = BIN_DIR / APP
CONF = XDG_CONFIG / f"{APP}.conf"
UNIT_DIR = XDG_CONFIG / "systemd" / "user"
SERVICE = UNIT_DIR / f"{APP}.service"
PATH_UNIT = UNIT_DIR / f"{APP}.path"

# ---------------------------------------------------------------------------
# Helper que hace el trabajo real
# ---------------------------------------------------------------------------

HELPER_SRC = r'''#!/usr/bin/env python3
"""
kde-app-categories — deja cada app en una sola categoría del menú de KDE.

Modos:
  kde-app-categories              aplica AUTO + overrides del .conf
  kde-app-categories --apply      solo los overrides explícitos del .conf
  kde-app-categories --auto       solo la recolocación automática
  kde-app-categories --dry-run    muestra lo que haría, sin escribir
  kde-app-categories --audit      lista apps que caen en más de una carpeta
  kde-app-categories --help

Configuración: ~/.config/kde-app-categories.conf
Overrides:     ~/.local/share/applications/
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

HOME = Path.home()
XDG_CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config")
XDG_DATA = Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local" / "share")

CONF = XDG_CONFIG / "kde-app-categories.conf"
DEST = XDG_DATA / "applications"

SRC_DIRS = [
    "/usr/share/applications",
    "/usr/local/share/applications",
    "/var/lib/flatpak/exports/share/applications",
    str(HOME / ".local/share/flatpak/exports/share/applications"),
    "/var/lib/snapd/desktop/applications",
    str(DEST),
]

MENU_FILES = [
    "/etc/xdg/menus/plasma-applications.menu",
    "/etc/xdg/menus/applications.menu",
]

DEFAULT_ORDER = (
    "Documentation TextEditor Utility Office Development Graphics AudioVideo "
    "Network Education Science Game System Settings Accessibility"
).split()

DESKTOP_GROUP = "Desktop Entry"


# ---------------------------------------------------------------------------
# Lectura de .desktop
# ---------------------------------------------------------------------------


def read_group(path: Path) -> dict[str, str]:
    data: dict[str, str] = {}
    group = None
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return data
    for line in lines:
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            group = s[1:-1]
            continue
        if group == DESKTOP_GROUP and "=" in s and not s.startswith("#"):
            key, value = s.split("=", 1)
            data.setdefault(key.strip(), value.strip())
    return data


def read_categories(path: Path) -> list[str]:
    raw = read_group(path).get("Categories", "")
    return [c for c in raw.split(";") if c]


def is_hidden(path: Path) -> bool:
    data = read_group(path)
    return data.get("NoDisplay", "").lower() == "true" or data.get(
        "Hidden", ""
    ).lower() == "true"


def effective_files() -> dict[str, Path]:
    """id -> .desktop efectivo (prioriza los overrides del usuario)."""
    found: dict[str, Path] = {}
    for directory in [str(DEST), *SRC_DIRS]:
        p = Path(directory)
        if not p.is_dir():
            continue
        for f in p.glob("*.desktop"):
            found.setdefault(f.name, f)
    return found


def find_src(ident: str) -> Path | None:
    for directory in SRC_DIRS:
        candidate = Path(directory) / ident
        if candidate.is_file():
            return candidate
    return None


def set_categories(path: Path, cats: list[str]) -> None:
    """Reescribe Categories= conservando el resto del archivo."""
    new_line = "Categories=" + ";".join(cats) + ";"
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    in_group = False
    replaced = False
    out: list[str] = []
    for line in lines:
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            in_group = s[1:-1] == DESKTOP_GROUP
            out.append(line)
            if in_group and not replaced:
                # se insertará al final del grupo si no existe la clave
                pass
            continue
        if in_group and s.startswith("Categories="):
            out.append(new_line)
            replaced = True
            continue
        out.append(line)
    if not replaced:
        # insertar tras la cabecera [Desktop Entry]
        for i, line in enumerate(out):
            if line.strip() == f"[{DESKTOP_GROUP}]":
                out.insert(i + 1, new_line)
                break
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def write_override(ident: str, cats: list[str]) -> bool:
    src = find_src(ident)
    if src is None:
        return False
    dst = DEST / ident
    DEST.mkdir(parents=True, exist_ok=True)
    if src != dst:
        shutil.copyfile(src, dst)
    set_categories(dst, cats)
    return True


# ---------------------------------------------------------------------------
# Menú XDG
# ---------------------------------------------------------------------------


def load_menu_root() -> ET.Element | None:
    for candidate in MENU_FILES:
        if Path(candidate).is_file():
            try:
                return ET.parse(candidate).getroot()
            except ET.ParseError:
                return None
    return None


def evaluate(el: ET.Element, cats: set[str], fname: str) -> bool:
    tag = el.tag
    if tag == "Category":
        return (el.text or "").strip() in cats
    if tag == "Filename":
        return (el.text or "").strip() == fname
    if tag == "All":
        return True
    if tag == "And":
        return all(evaluate(c, cats, fname) for c in el)
    if tag == "Or":
        return any(evaluate(c, cats, fname) for c in el)
    if tag == "Not":
        return not any(evaluate(c, cats, fname) for c in el)
    return False


def menu_contains(menu: ET.Element, cats: set[str], fname: str) -> bool:
    if menu.find("OnlyUnallocated") is not None:
        return False

    includes = menu.findall("Include")
    if includes:
        direct = any(evaluate(c, cats, fname) for inc in includes for c in inc)
        if direct:
            excludes = menu.findall("Exclude")
            if any(evaluate(c, cats, fname) for exc in excludes for c in exc):
                direct = False
            if direct:
                return True

    return any(menu_contains(child, cats, fname) for child in menu.findall("Menu"))


def top_menus(root: ET.Element | None, cats: list[str], fname: str) -> list[str]:
    if root is None:
        return []
    cat_set = set(cats)
    names = []
    for menu in root.findall("Menu"):
        if menu.find("OnlyUnallocated") is not None:
            continue
        if menu_contains(menu, cat_set, fname):
            names.append((menu.findtext("Name") or "").strip())
    return names


def choose_category(
    root: ET.Element | None, cats: list[str], fname: str, order: list[str]
) -> str | None:
    """Categoría que, por sí sola, coloca la app en una carpeta válida."""
    for cat in order:
        if cat in cats and top_menus(root, [cat], fname):
            return cat
    for cat in cats:
        if top_menus(root, [cat], fname):
            return cat
    return None


# ---------------------------------------------------------------------------
# Configuración
# ---------------------------------------------------------------------------


def load_conf() -> tuple[bool, list[str], dict[str, list[str]]]:
    auto = True
    order = list(DEFAULT_ORDER)
    mapping: dict[str, list[str]] = {}

    if not CONF.is_file():
        return auto, order, mapping

    for raw in CONF.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if not value:
            continue
        upper = key.upper()
        if upper == "AUTO":
            auto = value.lower() in {"1", "yes", "si", "sí", "true", "on"}
        elif upper == "AUTO_ORDER":
            parsed = value.replace(",", " ").replace(";", " ").split()
            if parsed:
                order = parsed
        elif key.endswith(".desktop"):
            mapping[key] = [c for c in value.split(";") if c]
    return auto, order, mapping


# ---------------------------------------------------------------------------
# Acciones
# ---------------------------------------------------------------------------


def refresh() -> None:
    for tool in ("kbuildsycoca6", "kbuildsycoca5"):
        if shutil.which(tool):
            subprocess.run(
                [tool, "--noincremental"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return


def auto_apply(order: list[str], dry: bool) -> int:
    root = load_menu_root()
    if root is None:
        print("AVISO: no encuentro el menú XDG; no aplico el modo auto.", file=sys.stderr)
        return 0

    changed = 0
    for ident, path in sorted(effective_files().items()):
        if is_hidden(path):
            continue
        cats = read_categories(path)
        menus = top_menus(root, cats, ident)
        if len(menus) <= 1:
            continue
        chosen = choose_category(root, cats, ident, order)
        if chosen is None:
            print(f"  {ident}: no sé reducir {cats} ({menus})", file=sys.stderr)
            continue
        print(f"  {ident}: {','.join(menus)} -> {chosen}")
        if not dry:
            if not write_override(ident, [chosen]):
                print(f"  {ident}: no encuentro el original", file=sys.stderr)
                continue
        changed += 1
    return changed


def apply_map(mapping: dict[str, list[str]], dry: bool) -> int:
    changed = 0
    for ident, cats in mapping.items():
        if not cats:
            continue
        print(f"  {ident} -> {';'.join(cats)}")
        if not dry:
            if not write_override(ident, cats):
                print(f"  {ident}: no encuentro el original", file=sys.stderr)
                continue
        changed += 1
    return changed


def audit(order: list[str]) -> int:
    root = load_menu_root()
    if root is None:
        print("No encuentro el menú XDG.", file=sys.stderr)
        return 1
    found = 0
    for ident, path in sorted(effective_files().items()):
        if is_hidden(path):
            continue
        cats = read_categories(path)
        menus = top_menus(root, cats, ident)
        if len(menus) <= 1:
            continue
        chosen = choose_category(root, cats, ident, order)
        print(f"{ident}")
        print(f"    categorías: {';'.join(cats)}")
        print(f"    aparece en: {', '.join(menus)}")
        print(f"    elegiría:   {chosen or '(ninguna)'}")
        found += 1
    if not found:
        print("Todo correcto: ninguna app cae en más de una carpeta.")
    return 0


def main(argv: list[str]) -> int:
    args = argv[1:]
    if "-h" in args or "--help" in args:
        print(__doc__)
        return 0

    auto, order, mapping = load_conf()
    dry = "--dry-run" in args
    only_map = "--apply" in args
    only_auto = "--auto" in args

    if "--audit" in args:
        return audit(order)

    changed = 0
    if auto and not only_map:
        changed += auto_apply(order, dry)
    if mapping and not only_auto:
        changed += apply_map(mapping, dry)

    if changed and not dry:
        refresh()
        print(f"Aplicadas {changed} entradas.")
    elif not changed:
        print("Nada que cambiar.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except KeyboardInterrupt:
        sys.exit(130)
'''

DEFAULT_CONF = """# Mapa de categorías para el menú de KDE.
#
# Formato:  <archivo.desktop> = <Categorías;separadas;por;punto;y;coma>
# Deja SOLO las categorías que quieras; el resto se elimina.
# Se puede comentar con #. Ejecuta `kde-app-categories --audit`
# para ver qué apps caen hoy en más de una carpeta.

# AUTO = yes: recoloca automáticamente cada app en UNA sola carpeta.
# AUTO_ORDER: prioridad cuando una app encaja en varias (la primera gana).
AUTO = yes
AUTO_ORDER = Documentation TextEditor Utility Office Development Graphics AudioVideo Network Education Science Game System Settings Accessibility

# Preferencias explícitas (mandan sobre el modo AUTO):
org.kde.kate.desktop = Utility;
org.kde.okular.desktop = Office;
org.kde.kinfocenter.desktop = Documentation;
org.opensuse.Welcome.desktop = Documentation;
org.opensuse.opensuse_welcome_launcher.desktop = Documentation;
com.microsoft.VSCode.desktop = Development;IDE;

# Más ejemplos:
# org.kde.dolphin.desktop   = System;FileManager;
# org.kde.gwenview.desktop  = Graphics;Viewer;
# org.kde.ark.desktop       = Utility;Archiving;Compression;
# nvidia-settings.desktop   = System;
# vlc.desktop               = AudioVideo;Player;
"""

SERVICE_UNIT = """\
[Unit]
Description=Normaliza las categorias de las apps en el menu KDE

[Service]
Type=oneshot
ExecStart=%h/.local/bin/kde-app-categories

[Install]
WantedBy=default.target
"""


def path_unit() -> str:
    """Genera la unidad .path vigilando solo directorios que existan."""
    candidates = [
        "/usr/share/applications",
        "/usr/local/share/applications",
        "/var/lib/flatpak/exports/share/applications",
        str(HOME / ".local/share/flatpak/exports/share/applications"),
        "/var/lib/snapd/desktop/applications",
    ]
    dirs = [d for d in candidates if Path(d).is_dir()]
    lines = [
        "[Unit]",
        "Description=Vigila los .desktop del sistema para normalizar categorias (KDE)",
        "",
        "[Path]",
    ]
    lines += [f"PathChanged={d}" for d in dirs]
    lines += [
        "Unit=kde-app-categories.service",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------


def write(path: Path, text: str, mode: int = 0o644) -> bool:
    """Escribe el archivo solo si cambia. Devuelve True si hubo cambios."""
    path.parent.mkdir(parents=True, exist_ok=True)
    changed = True
    if path.exists():
        try:
            changed = path.read_text(encoding="utf-8") != text
        except (OSError, UnicodeDecodeError):
            changed = True
    if changed:
        path.write_text(text, encoding="utf-8")
    if path.exists() and (path.stat().st_mode & 0o777) != mode:
        path.chmod(mode)
    return changed


def run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, text=True, capture_output=True)
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"falló: {' '.join(cmd)}\n{detail}")
    return proc


def user_systemd_available() -> bool:
    if not shutil.which("systemctl"):
        return False
    proc = subprocess.run(
        ["systemctl", "--user", "show-environment"],
        text=True,
        capture_output=True,
    )
    return proc.returncode == 0


def verify() -> list[str]:
    """Comprueba que cada entrada del .conf se aplicó de verdad."""
    problems: list[str] = []
    if not CONF.exists():
        return ["no existe el archivo de configuración"]

    for raw in CONF.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or "=" not in line:
            continue
        ident, cats = (part.strip() for part in line.split("=", 1))
        if not ident.endswith(".desktop"):
            continue
        dst = XDG_DATA / "applications" / ident
        if not dst.exists():
            problems.append(f"{ident}: sin override (¿app no instalada?)")
            continue
        found = ""
        for entry in dst.read_text(encoding="utf-8", errors="replace").splitlines():
            if entry.startswith("Categories="):
                found = entry.split("=", 1)[1].strip()
                break
        if found != cats:
            problems.append(f"{ident}: Categories={found!r}, esperado {cats!r}")
    return problems


# ---------------------------------------------------------------------------
# Instalación
# ---------------------------------------------------------------------------


def main() -> int:
    print("== Instalador de kde-app-categories ==\n")

    if os.geteuid() == 0:
        print("[x] No ejecutes esto como root: son ajustes de tu usuario.")
        print("    Vuelve a lanzarlo con tu usuario normal.")
        return 1

    # 1. Helper
    if write(HELPER, HELPER_SRC, 0o755):
        print(f"[ok] Helper instalado: {HELPER}")
    else:
        print(f"[ok] Helper ya estaba al día: {HELPER}")

    # 2. Configuración (nunca se pisa la del usuario)
    if CONF.exists():
        print(f"[ok] Configuración existente, se respeta: {CONF}")
    else:
        write(CONF, DEFAULT_CONF)
        print(f"[ok] Configuración creada: {CONF}")

    # 3. Unidades systemd de usuario
    write(SERVICE, SERVICE_UNIT)
    write(PATH_UNIT, path_unit())
    print(f"[ok] Unidades systemd: {SERVICE.name}, {PATH_UNIT.name}")

    # 4. Activar
    if user_systemd_available():
        try:
            run(["systemctl", "--user", "daemon-reload"])
            run(["systemctl", "--user", "enable", "--now", SERVICE.name])
            run(["systemctl", "--user", "enable", "--now", PATH_UNIT.name])
            print("[ok] Servicio y vigilancia habilitados y arrancados")
        except RuntimeError as exc:
            print(f"[!] No se pudieron habilitar las unidades: {exc}")
            print("    Se aplica ahora manualmente; tras reiniciar sesión")
            print("    vuelve a ejecutar este instalador.")
            run([str(HELPER)], check=False)
    else:
        print("[!] systemd de usuario no disponible en esta sesión.")
        print("    Se aplica ahora manualmente; las unidades quedan creadas")
        print("    y se activarán al entrar en una sesión con systemd.")
        run([str(HELPER)], check=False)

    # 5. Verificación
    problems = verify()
    print()
    if problems:
        print("[!] Revisa esto:")
        for item in problems:
            print(f"    - {item}")
    else:
        print("[ok] Verificado: todas las entradas del .conf están aplicadas.")

    # 5b. Comprobar que ninguna app quede en varias carpetas
    audit = run([str(HELPER), "--audit"], check=False)
    if "Todo correcto" not in audit.stdout:
        print("[!] Aún hay apps en más de una carpeta:")
        print(audit.stdout.rstrip())
        print("    Añade una línea al .conf o ajusta AUTO_ORDER.")
    else:
        print("[ok] Ninguna app aparece en más de una carpeta.")

    # 6. Avisos útiles
    if str(BIN_DIR) not in os.environ.get("PATH", "").split(":"):
        print(f"[!] {BIN_DIR} no está en PATH; usa la ruta completa o añádelo.")

    if not shutil.which("plasmashell"):
        print("[!] No detecto Plasma; el ajuste no tendrá efecto hasta usarlo.")

    print(
        """
Listo. A partir de ahora:
  - modo AUTO: cada app se recoloca sola en una única carpeta
  - al iniciar sesión se re-aplica solo (unidad .service)
  - al instalar/actualizar apps se re-aplica solo (unidad .path)
  - para forzar cambios: edita el .conf y ejecuta `kde-app-categories`
  - para revisar: `kde-app-categories --audit`

Si el menú no cambia al momento:
  systemctl --user restart plasma-plasmashell
"""
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nCancelado.")
        sys.exit(130)
