#!/usr/bin/env python3
"""
Instalador de kde-app-categories (v2).

Deja el menú de KDE Plasma organizado de forma inteligente:

  * instala el helper  ~/.local/bin/kde-app-categories
  * crea o migra       ~/.config/kde-app-categories.conf
  * genera el menú     ~/.config/menus/applications-merged/kde-app-categories.menu
  * añade las carpetas "Agentes", "Sistema" y "Utilidades" y submenús
    por temática
  * crea el icono de robot para la categoría Agentes
  * instala las unidades systemd de usuario (servicio + demonio vigía)
  * las habilita, aplica los cambios y verifica el resultado

Es idempotente: se puede volver a ejecutar sin romper nada.
No debe ejecutarse como root: son ajustes del usuario.

Uso:
    python3 kde-app-categories-install.py          # ventana gráfica
    python3 kde-app-categories-install.py --cli    # modo consola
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
DAEMON = BIN_DIR / f"{APP}-daemon"
CONF = XDG_CONFIG / f"{APP}.conf"
UNIT_DIR = XDG_CONFIG / "systemd" / "user"
SERVICE = UNIT_DIR / f"{APP}.service"
DAEMON_SERVICE = UNIT_DIR / f"{APP}-daemon.service"
LEGACY_PATH_UNIT = UNIT_DIR / f"{APP}.path"

MENU_MERGE_DIR = XDG_CONFIG / "menus" / "applications-merged"
MENU_MERGE = MENU_MERGE_DIR / f"{APP}.menu"
DIRECTORY_DIR = XDG_DATA / "desktop-directories"
AGENT_ICON = XDG_DATA / "icons" / "hicolor" / "scalable" / "apps" / "kde-agents.svg"

# ---------------------------------------------------------------------------
# Helper que hace el trabajo real
# ---------------------------------------------------------------------------

HELPER_SRC = r'''#!/usr/bin/env python3
"""
kde-app-categories — organiza el menú de KDE con categorías inteligentes.

Modos:
  kde-app-categories              clasifica y aplica AUTO + overrides del .conf
  kde-app-categories --apply      solo los overrides explícitos del .conf
  kde-app-categories --auto       solo la clasificación automática
  kde-app-categories --dry-run    muestra lo que haría, sin escribir
  kde-app-categories --audit      lista apps que caen en más de una carpeta
  kde-app-categories --list       muestra la clasificación de las apps instaladas
  kde-app-categories --catalog    muestra el catálogo de apps conocidas
  kde-app-categories --refresh    regenera menú/iconos y refresca KDE
  kde-app-categories --help

Configuración: ~/.config/kde-app-categories.conf
Overrides:     ~/.local/share/applications/
Menú:          ~/.config/menus/applications-merged/kde-app-categories.menu
"""

from __future__ import annotations

import base64
import os
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path

HOME = Path.home()
XDG_CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config")
XDG_DATA = Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local" / "share")

CONF = XDG_CONFIG / "kde-app-categories.conf"
DEST = XDG_DATA / "applications"
MENU_MERGE_DIR = XDG_CONFIG / "menus" / "applications-merged"
MENU_MERGE = MENU_MERGE_DIR / "kde-app-categories.menu"
DIRECTORY_DIR = XDG_DATA / "desktop-directories"
ICON_DIR = XDG_DATA / "icons" / "hicolor" / "scalable" / "apps"
AGENT_ICON = ICON_DIR / "kde-agents.svg"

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

DESKTOP_GROUP = "Desktop Entry"

# ---------------------------------------------------------------------------
# Categorías principales
# ---------------------------------------------------------------------------

AGENTS = "Agents"
DEVELOPMENT = "Development"
GRAPHICS = "Graphics"
NETWORK = "Network"
AUDIOVIDEO = "AudioVideo"
OFFICE = "Office"
GAME = "Game"
SYSTEM = "System"
UTILITY = "Utility"
EDUCATION = "Education"
SCIENCE = "Science"
DOCUMENTATION = "Documentation"
SETTINGS = "Settings"

PRIMARY = [
    AGENTS, DEVELOPMENT, GRAPHICS, NETWORK, AUDIOVIDEO, OFFICE,
    GAME, SYSTEM, UTILITY, EDUCATION, SCIENCE, DOCUMENTATION,
]

DEFAULT_ORDER = list(PRIMARY)

PRIMARY_LABEL = {
    AGENTS: "Agentes",
    DEVELOPMENT: "Desarrollo",
    GRAPHICS: "Gráficos",
    NETWORK: "Internet",
    AUDIOVIDEO: "Multimedia",
    OFFICE: "Oficina",
    GAME: "Juegos",
    SETTINGS: "Ajustes",
    SYSTEM: "Sistema",
    UTILITY: "Utilidades",
    EDUCATION: "Educación",
    SCIENCE: "Ciencia",
    DOCUMENTATION: "Documentación",
}

# ---------------------------------------------------------------------------
# Marcadores de submenú
#
# Son categorías propias (no estándar) que solo sirven para colocar una app
# en un submenú concreto. El menú principal excluye estos marcadores para que
# la app no aparezca dos veces.
# ---------------------------------------------------------------------------

M_EDITORS = "X-KDE-AC-Editores"
M_VCS = "X-KDE-AC-ControlVersiones"
M_WEB = "X-KDE-AC-DesarrolloWeb"
M_DB = "X-KDE-AC-BasesDatos"
M_CONTAINERS = "X-KDE-AC-Contenedores"
M_DEVTOOLS = "X-KDE-AC-HerramientasDev"
M_BROWSERS = "X-KDE-AC-Navegadores"
M_CHAT = "X-KDE-AC-Mensajeria"
M_EMAIL = "X-KDE-AC-Correo"
M_DOWNLOADS = "X-KDE-AC-Descargas"
M_CLOUD = "X-KDE-AC-Nube"
M_NETTOOLS = "X-KDE-AC-RedRemoto"
M_PLAYERS = "X-KDE-AC-Reproductores"
M_AV_EDIT = "X-KDE-AC-EdicionAV"
M_RECORDERS = "X-KDE-AC-Grabacion"
M_VIEWERS = "X-KDE-AC-Visores"
M_GRAPHICS_EDIT = "X-KDE-AC-EdicionGrafica"
M_3D = "X-KDE-AC-3D"
M_DOCUMENTS = "X-KDE-AC-Documentos"
M_PDF = "X-KDE-AC-PDF"
M_NOTES = "X-KDE-AC-Notas"
M_PIM = "X-KDE-AC-CorreoAgenda"
M_TERMINALS = "X-KDE-AC-Terminales"
M_MONITORS = "X-KDE-AC-Monitorizacion"
M_DISKS = "X-KDE-AC-DiscosCopias"
M_PACKAGES = "X-KDE-AC-Paquetes"
M_FILEMANAGERS = "X-KDE-AC-GestoresArchivos"
M_SECURITY = "X-KDE-AC-Seguridad"
M_VIRT = "X-KDE-AC-Virtualizacion"
M_APPIMAGE = "X-KDE-AC-AppImage"
M_CONFIG = "X-KDE-AC-Configuracion"
M_ABOUT = "X-KDE-AC-Informacion"
M_ARCHIVERS = "X-KDE-AC-Compresores"
M_SCREENSHOTS = "X-KDE-AC-Capturas"
M_CALCULATORS = "X-KDE-AC-Calculadoras"
M_ACCESSORIES = "X-KDE-AC-Accesorios"
M_ACCESSIBILITY = "X-KDE-AC-Accesibilidad"

# primary -> [(marcador, slug, nombre visible, icono)]
SUBMENUS = {
    DEVELOPMENT: [
        (M_EDITORS, "kde-ac-editores", "Editores e IDEs", "accessories-text-editor"),
        (M_VCS, "kde-ac-control-versiones", "Control de versiones", "applications-development"),
        (M_WEB, "kde-ac-desarrollo-web", "Desarrollo web", "internet-web-browser"),
        (M_DB, "kde-ac-bases-datos", "Bases de datos", "server-database"),
        (M_CONTAINERS, "kde-ac-contenedores", "Contenedores", "applications-system"),
        (M_DEVTOOLS, "kde-ac-herramientas-dev", "Herramientas de desarrollo", "applications-engineering"),
    ],
    NETWORK: [
        (M_BROWSERS, "kde-ac-navegadores", "Navegadores", "internet-web-browser"),
        (M_CHAT, "kde-ac-mensajeria", "Mensajería", "im-user"),
        (M_EMAIL, "kde-ac-correo", "Correo", "internet-mail"),
        (M_DOWNLOADS, "kde-ac-descargas", "Descargas", "folder-download"),
        (M_CLOUD, "kde-ac-nube", "Nube y sincronización", "folder-cloud"),
        (M_NETTOOLS, "kde-ac-red-remoto", "Red y acceso remoto", "network-workgroup"),
    ],
    AUDIOVIDEO: [
        (M_PLAYERS, "kde-ac-reproductores", "Reproductores", "media-playback-start"),
        (M_AV_EDIT, "kde-ac-edicion-av", "Edición de audio y vídeo", "media-record"),
        (M_RECORDERS, "kde-ac-grabacion", "Grabación", "media-record"),
    ],
    GRAPHICS: [
        (M_VIEWERS, "kde-ac-visores", "Visores", "document-preview"),
        (M_GRAPHICS_EDIT, "kde-ac-edicion-grafica", "Edición de imagen", "applications-graphics"),
        (M_3D, "kde-ac-3d", "3D y animación", "applications-graphics"),
    ],
    OFFICE: [
        (M_DOCUMENTS, "kde-ac-documentos", "Documentos", "x-office-document"),
        (M_PDF, "kde-ac-pdf", "PDF y ebooks", "application-pdf"),
        (M_NOTES, "kde-ac-notas", "Notas y productividad", "view-pim-notes"),
        (M_PIM, "kde-ac-correo-agenda", "Correo y agenda", "view-pim-calendar"),
    ],
    SYSTEM: [
        (M_CONFIG, "kde-ac-configuracion", "Configuración", "preferences-system"),
        (M_ABOUT, "kde-ac-informacion", "Información del sistema", "dialog-information"),
        (M_MONITORS, "kde-ac-monitorizacion", "Monitorización", "utilities-system-monitor"),
        (M_TERMINALS, "kde-ac-terminales", "Terminales", "utilities-terminal"),
        (M_FILEMANAGERS, "kde-ac-gestores-archivos", "Gestores de archivos", "system-file-manager"),
        (M_PACKAGES, "kde-ac-paquetes", "Gestión de paquetes", "system-software-install"),
        (M_SECURITY, "kde-ac-seguridad", "Seguridad y contraseñas", "security-high"),
        (M_DISKS, "kde-ac-discos-copias", "Discos y copias", "drive-harddisk"),
    ],
    UTILITY: [
        (M_VIRT, "kde-ac-virtualizacion", "Virtualización", "computer"),
        (M_APPIMAGE, "kde-ac-appimage", "Aplicaciones AppImage", "application-x-executable"),
        (M_ARCHIVERS, "kde-ac-compresores", "Compresores", "package-x-generic"),
        (M_SCREENSHOTS, "kde-ac-capturas", "Capturas de pantalla", "applets-screenshooter"),
        (M_CALCULATORS, "kde-ac-calculadoras", "Calculadoras", "accessories-calculator"),
        (M_ACCESSORIES, "kde-ac-accesorios", "Accesorios", "applications-utilities"),
        (M_ACCESSIBILITY, "kde-ac-accesibilidad", "Accesibilidad", "preferences-desktop-accessibility"),
    ],
}

# Menú XDG real que corresponde a cada categoría principal.
MENU_FOR_PRIMARY = {
    DEVELOPMENT: "Development",
    GRAPHICS: "Graphics",
    NETWORK: "Internet",
    AUDIOVIDEO: "Multimedia",
    OFFICE: "Office",
    GAME: "Games",
    SYSTEM: "System",
    UTILITY: "Utilities",
    EDUCATION: "Education",
    SCIENCE: "Science",
    DOCUMENTATION: "Help",
}

# ---------------------------------------------------------------------------
# Catálogo integrado de apps conocidas
# ---------------------------------------------------------------------------


def _row(display: str, primary: str, marker: str, *aliases: str):
    return display, primary, marker, aliases


_AGENTS = [
    _row("OpenCode", AGENTS, "", "opencode", "open-code", "postinstall-hub-opencode"),
    _row("OpenHands", AGENTS, "", "openhands", "openhands-agent-canvas",
         "openhands_agent_canvas", "openhands-app"),
    _row("GitHub Copilot", AGENTS, "", "github-copilot", "github_copilot",
         "copilot", "com-github-githubapp", "github-handler"),
    _row("Antigravity", AGENTS, "", "antigravity", "google-antigravity"),
    _row("Claude", AGENTS, "", "claude", "claude-desktop", "anthropic-claude"),
    _row("ChatGPT", AGENTS, "", "chatgpt", "chatgpt-desktop", "openai-chatgpt"),
    _row("Cursor", AGENTS, "", "cursor", "cursor-ai", "cursor-editor"),
    _row("Windsurf", AGENTS, "", "windsurf", "codeium-windsurf"),
    _row("Codeium", AGENTS, "", "codeium"),
    _row("Tabnine", AGENTS, "", "tabnine"),
    _row("Aider", AGENTS, "", "aider", "aider-chat"),
    _row("Continue", AGENTS, "", "continue", "continue-dev"),
    _row("Cline", AGENTS, "", "cline"),
    _row("Roo Code", AGENTS, "", "roo-code", "roocode"),
    _row("Kilo Code", AGENTS, "", "kilo-code", "kilocode"),
    _row("Goose", AGENTS, "", "goose", "block-goose"),
    _row("Open Interpreter", AGENTS, "", "open-interpreter", "openinterpreter"),
    _row("LM Studio", AGENTS, "", "lm-studio", "lmstudio"),
    _row("Jan", AGENTS, "", "jan", "jan-ai"),
    _row("GPT4All", AGENTS, "", "gpt4all"),
    _row("Ollama", AGENTS, "", "ollama", "ollama-app"),
    _row("AnythingLLM", AGENTS, "", "anythingllm", "anything-llm"),
    _row("Msty", AGENTS, "", "msty"),
    _row("LibreChat", AGENTS, "", "librechat"),
    _row("Open WebUI", AGENTS, "", "open-webui", "openwebui"),
    _row("Cherry Studio", AGENTS, "", "cherry-studio", "cherrystudio"),
    _row("LobeChat", AGENTS, "", "lobe-chat", "lobechat"),
    _row("Chatbox", AGENTS, "", "chatbox"),
    _row("Codex", AGENTS, "", "codex", "openai-codex"),
    _row("Gemini CLI", AGENTS, "", "gemini-cli", "gemini"),
    _row("Qwen Code", AGENTS, "", "qwen-code", "qwen"),
    _row("ComfyUI", AGENTS, "", "comfyui", "comfy-ui"),
    _row("Stable Diffusion", AGENTS, "", "stable-diffusion",
         "stable-diffusion-webui", "automatic1111", "a1111"),
    _row("InvokeAI", AGENTS, "", "invokeai", "invoke-ai"),
    _row("Fooocus", AGENTS, "", "fooocus"),
    _row("KoboldCpp", AGENTS, "", "koboldcpp"),
    _row("SillyTavern", AGENTS, "", "sillytavern", "silly-tavern"),
    _row("Dify", AGENTS, "", "dify"),
    _row("Flowise", AGENTS, "", "flowise"),
    _row("LangFlow", AGENTS, "", "langflow"),
    _row("n8n", AGENTS, "", "n8n"),
    _row("LocalAI", AGENTS, "", "localai"),
    _row("Text Generation WebUI", AGENTS, "", "text-generation-webui", "oobabooga"),
    _row("Perplexity", AGENTS, "", "perplexity"),
    _row("DeepSeek", AGENTS, "", "deepseek"),
    _row("Mistral", AGENTS, "", "mistral", "mistral-ai"),
    _row("Trae", AGENTS, "", "trae"),
    _row("Kiro", AGENTS, "", "kiro"),
    _row("Void", AGENTS, "", "void-editor", "void-ai"),
    _row("Hex (dictado)", AGENTS, "", "hex", "anomaly-hex"),
    _row("Handy (dictado)", AGENTS, "", "handy", "handy-toggle"),
]

_DEV = [
    _row("Visual Studio Code", DEVELOPMENT, M_EDITORS, "code",
         "visual-studio-code", "vscode", "com-visualstudio-code",
         "com-microsoft-vscode"),
    _row("VSCodium", DEVELOPMENT, M_EDITORS, "codium", "vscodium",
         "com-vscodium-ce"),
    _row("Zed", DEVELOPMENT, M_EDITORS, "zed", "zed-editor", "dev-zed-zed"),
    _row("Sublime Text", DEVELOPMENT, M_EDITORS, "sublime-text",
         "sublime_text", "subl"),
    _row("Atom", DEVELOPMENT, M_EDITORS, "atom"),
    _row("Brackets", DEVELOPMENT, M_EDITORS, "brackets"),
    _row("Geany", DEVELOPMENT, M_EDITORS, "geany"),
    _row("Lapce", DEVELOPMENT, M_EDITORS, "lapce"),
    # Kate va a Utilidades (no a Desarrollo): es una app de KDE que
    # influye en el sistema y el usuario la quiere junto a las utilidades.
    _row("Kate", UTILITY, M_ACCESSORIES, "kate", "org-kde-kate"),
    _row("KWrite", DEVELOPMENT, M_EDITORS, "kwrite", "org-kde-kwrite"),
    _row("KDevelop", DEVELOPMENT, M_EDITORS, "kdevelop", "org-kde-kdevelop"),
    _row("Gedit", DEVELOPMENT, M_EDITORS, "gedit", "org-gnome-gedit"),
    _row("GNOME Text Editor", DEVELOPMENT, M_EDITORS, "gnome-text-editor"),
    _row("Mousepad", DEVELOPMENT, M_EDITORS, "mousepad"),
    _row("Leafpad", DEVELOPMENT, M_EDITORS, "leafpad"),
    _row("Pluma", DEVELOPMENT, M_EDITORS, "pluma"),
    _row("Xed", DEVELOPMENT, M_EDITORS, "xed"),
    _row("FeatherPad", DEVELOPMENT, M_EDITORS, "featherpad"),
    _row("Notepadqq", DEVELOPMENT, M_EDITORS, "notepadqq"),
    _row("Neovim", DEVELOPMENT, M_EDITORS, "neovim", "nvim"),
    _row("Vim", DEVELOPMENT, M_EDITORS, "vim", "gvim"),
    _row("Emacs", DEVELOPMENT, M_EDITORS, "emacs", "emacsclient"),
    _row("Micro", DEVELOPMENT, M_EDITORS, "micro"),
    _row("Helix", DEVELOPMENT, M_EDITORS, "helix", "hx"),
    _row("IntelliJ IDEA", DEVELOPMENT, M_EDITORS, "idea", "intellij-idea",
         "intellij-idea-community", "intellij-idea-ultimate"),
    _row("PyCharm", DEVELOPMENT, M_EDITORS, "pycharm", "pycharm-community",
         "pycharm-professional"),
    _row("WebStorm", DEVELOPMENT, M_EDITORS, "webstorm"),
    _row("PhpStorm", DEVELOPMENT, M_EDITORS, "phpstorm"),
    _row("GoLand", DEVELOPMENT, M_EDITORS, "goland"),
    _row("CLion", DEVELOPMENT, M_EDITORS, "clion"),
    _row("Rider", DEVELOPMENT, M_EDITORS, "rider"),
    _row("DataGrip", DEVELOPMENT, M_EDITORS, "datagrip"),
    _row("RubyMine", DEVELOPMENT, M_EDITORS, "rubymine"),
    _row("Android Studio", DEVELOPMENT, M_EDITORS, "android-studio"),
    _row("Fleet", DEVELOPMENT, M_EDITORS, "fleet", "jetbrains-fleet"),
    _row("JetBrains Toolbox", DEVELOPMENT, M_EDITORS, "jetbrains-toolbox",
         "jetbrainsd"),
    _row("Eclipse", DEVELOPMENT, M_EDITORS, "eclipse"),
    _row("NetBeans", DEVELOPMENT, M_EDITORS, "netbeans", "apache-netbeans"),
    _row("Qt Creator", DEVELOPMENT, M_EDITORS, "qtcreator", "qt-creator"),
    _row("Code::Blocks", DEVELOPMENT, M_EDITORS, "codeblocks", "code-blocks"),
    _row("Arduino IDE", DEVELOPMENT, M_EDITORS, "arduino", "arduino-ide"),
    _row("Thonny", DEVELOPMENT, M_EDITORS, "thonny"),
    _row("Spyder", DEVELOPMENT, M_EDITORS, "spyder"),
    _row("RStudio", DEVELOPMENT, M_EDITORS, "rstudio"),
    _row("BlueJ", DEVELOPMENT, M_EDITORS, "bluej"),
    _row("Greenfoot", DEVELOPMENT, M_EDITORS, "greenfoot"),
    _row("Processing", DEVELOPMENT, M_EDITORS, "processing", "processing-ide"),
    _row("Godot", DEVELOPMENT, M_DEVTOOLS, "godot", "godot-engine"),
    _row("Unity Hub", DEVELOPMENT, M_DEVTOOLS, "unityhub", "unity-hub"),
    _row("GDevelop", DEVELOPMENT, M_DEVTOOLS, "gdevelop"),
    _row("Tiled", DEVELOPMENT, M_DEVTOOLS, "tiled"),
    _row("Jupyter", DEVELOPMENT, M_DEVTOOLS, "jupyter", "jupyter-notebook",
         "jupyterlab"),
    _row("Qt D-Bus Viewer", DEVELOPMENT, M_DEVTOOLS, "qdbusviewer",
         "org-qt-qdbusviewer6"),
    _row("GTK Icon Browser", DEVELOPMENT, M_DEVTOOLS, "gtk3-icon-browser"),
    _row("KWtype", DEVELOPMENT, M_DEVTOOLS, "kwtype"),
    _row("Git GUI", DEVELOPMENT, M_VCS, "git-gui", "gitgui"),
    _row("gitk", DEVELOPMENT, M_VCS, "gitk"),
    _row("gitg", DEVELOPMENT, M_VCS, "gitg"),
    _row("Giggle", DEVELOPMENT, M_VCS, "giggle"),
    _row("Git Cola", DEVELOPMENT, M_VCS, "git-cola", "gitcola"),
    _row("Meld", DEVELOPMENT, M_VCS, "meld"),
    _row("KDiff3", DEVELOPMENT, M_VCS, "kdiff3"),
    _row("Diffuse", DEVELOPMENT, M_VCS, "diffuse"),
    _row("Beyond Compare", DEVELOPMENT, M_VCS, "bcompare", "beyond-compare"),
    _row("SmartGit", DEVELOPMENT, M_VCS, "smartgit"),
    _row("GitKraken", DEVELOPMENT, M_VCS, "gitkraken"),
    _row("GitHub Desktop", DEVELOPMENT, M_VCS, "github-desktop",
         "com-github-githubdesktop"),
    _row("Sublime Merge", DEVELOPMENT, M_VCS, "sublime-merge"),
    _row("RabbitVCS", DEVELOPMENT, M_VCS, "rabbitvcs"),
    _row("KDESvn", DEVELOPMENT, M_VCS, "kdesvn"),
    _row("Postman", DEVELOPMENT, M_WEB, "postman"),
    _row("Insomnia", DEVELOPMENT, M_WEB, "insomnia"),
    _row("Bruno", DEVELOPMENT, M_WEB, "bruno"),
    _row("Hoppscotch", DEVELOPMENT, M_WEB, "hoppscotch"),
    _row("SoapUI", DEVELOPMENT, M_WEB, "soapui"),
    _row("HTTPie Desktop", DEVELOPMENT, M_WEB, "httpie", "httpie-desktop"),
    _row("DBeaver", DEVELOPMENT, M_DB, "dbeaver"),
    _row("MySQL Workbench", DEVELOPMENT, M_DB, "mysql-workbench"),
    _row("pgAdmin", DEVELOPMENT, M_DB, "pgadmin", "pgadmin4"),
    _row("DB Browser for SQLite", DEVELOPMENT, M_DB, "sqlitebrowser",
         "db-browser-for-sqlite"),
    _row("Beekeeper Studio", DEVELOPMENT, M_DB, "beekeeper-studio"),
    _row("MongoDB Compass", DEVELOPMENT, M_DB, "mongodb-compass"),
    _row("Redis Insight", DEVELOPMENT, M_DB, "redis-insight"),
    _row("Navicat", DEVELOPMENT, M_DB, "navicat"),
    _row("Kexi", DEVELOPMENT, M_DB, "kexi"),
    _row("Docker Desktop", DEVELOPMENT, M_CONTAINERS, "docker-desktop"),
    _row("Podman Desktop", DEVELOPMENT, M_CONTAINERS, "podman-desktop"),
    _row("Lens", DEVELOPMENT, M_CONTAINERS, "lens"),
    _row("Rancher Desktop", DEVELOPMENT, M_CONTAINERS, "rancher-desktop"),
]

_NET = [
    _row("Firefox", NETWORK, M_BROWSERS, "firefox", "firefox-esr",
         "org-mozilla-firefox"),
    _row("LibreWolf", NETWORK, M_BROWSERS, "librewolf"),
    _row("Waterfox", NETWORK, M_BROWSERS, "waterfox"),
    _row("Brave", NETWORK, M_BROWSERS, "brave", "brave-browser",
         "com-brave-browser"),
    _row("Chromium", NETWORK, M_BROWSERS, "chromium", "chromium-browser"),
    _row("Google Chrome", NETWORK, M_BROWSERS, "google-chrome", "chrome",
         "com-google-chrome"),
    _row("Microsoft Edge", NETWORK, M_BROWSERS, "microsoft-edge", "edge"),
    _row("Opera", NETWORK, M_BROWSERS, "opera"),
    _row("Vivaldi", NETWORK, M_BROWSERS, "vivaldi", "vivaldi-stable"),
    _row("Falkon", NETWORK, M_BROWSERS, "falkon", "org-kde-falkon"),
    _row("Epiphany", NETWORK, M_BROWSERS, "epiphany", "gnome-web",
         "org-gnome-epiphany"),
    _row("Midori", NETWORK, M_BROWSERS, "midori"),
    _row("qutebrowser", NETWORK, M_BROWSERS, "qutebrowser"),
    _row("Ungoogled Chromium", NETWORK, M_BROWSERS, "ungoogled-chromium"),
    _row("Tor Browser", NETWORK, M_BROWSERS, "tor-browser", "torbrowser"),
    _row("Min", NETWORK, M_BROWSERS, "min"),
    _row("Nyxt", NETWORK, M_BROWSERS, "nyxt"),
    _row("Floorp", NETWORK, M_BROWSERS, "floorp"),
    _row("Zen Browser", NETWORK, M_BROWSERS, "zen-browser", "zen"),
    _row("Telegram", NETWORK, M_CHAT, "telegram", "telegram-desktop",
         "org-telegram-desktop"),
    _row("Signal", NETWORK, M_CHAT, "signal", "signal-desktop"),
    _row("WhatsApp", NETWORK, M_CHAT, "whatsapp", "whatsapp-desktop",
         "zapzap", "com-rtosta-zapzap"),
    _row("KDE Connect SMS", NETWORK, M_CHAT, "kdeconnect-sms",
         "org-kde-kdeconnect-sms"),
    _row("Discord", NETWORK, M_CHAT, "discord", "discord-canary"),
    _row("Slack", NETWORK, M_CHAT, "slack"),
    _row("Element", NETWORK, M_CHAT, "element", "element-desktop",
         "im-element"),
    _row("Fractal", NETWORK, M_CHAT, "fractal", "org-gnome-fractal"),
    _row("Nheko", NETWORK, M_CHAT, "nheko"),
    _row("Gajim", NETWORK, M_CHAT, "gajim"),
    _row("Pidgin", NETWORK, M_CHAT, "pidgin"),
    _row("HexChat", NETWORK, M_CHAT, "hexchat"),
    _row("WeeChat", NETWORK, M_CHAT, "weechat"),
    _row("Irssi", NETWORK, M_CHAT, "irssi"),
    _row("Zoom", NETWORK, M_CHAT, "zoom", "zoom-client"),
    _row("Microsoft Teams", NETWORK, M_CHAT, "teams", "microsoft-teams",
         "teams-for-linux"),
    _row("Skype", NETWORK, M_CHAT, "skype"),
    _row("Wire", NETWORK, M_CHAT, "wire", "wire-desktop"),
    _row("Session", NETWORK, M_CHAT, "session-desktop"),
    _row("SimpleX", NETWORK, M_CHAT, "simplex", "simplex-desktop"),
    _row("Threema", NETWORK, M_CHAT, "threema"),
    _row("Viber", NETWORK, M_CHAT, "viber"),
    _row("Mattermost", NETWORK, M_CHAT, "mattermost", "mattermost-desktop"),
    _row("Rocket.Chat", NETWORK, M_CHAT, "rocketchat", "rocket-chat"),
    _row("Revolt", NETWORK, M_CHAT, "revolt", "revolt-desktop"),
    _row("qTox", NETWORK, M_CHAT, "qtox", "tox"),
    _row("Thunderbird", NETWORK, M_EMAIL, "thunderbird",
         "org-mozilla-thunderbird"),
    _row("Evolution", NETWORK, M_EMAIL, "evolution", "org-gnome-evolution"),
    _row("Geary", NETWORK, M_EMAIL, "geary", "org-gnome-geary"),
    _row("KMail", NETWORK, M_EMAIL, "kmail", "org-kde-kmail"),
    _row("Mailspring", NETWORK, M_EMAIL, "mailspring"),
    _row("Betterbird", NETWORK, M_EMAIL, "betterbird"),
    _row("Claws Mail", NETWORK, M_EMAIL, "claws-mail"),
    _row("Sylpheed", NETWORK, M_EMAIL, "sylpheed"),
    _row("qBittorrent", NETWORK, M_DOWNLOADS, "qbittorrent",
         "org-qbittorrent-qbittorrent"),
    _row("Transmission", NETWORK, M_DOWNLOADS, "transmission",
         "transmission-gtk", "transmission-qt"),
    _row("Deluge", NETWORK, M_DOWNLOADS, "deluge"),
    _row("KTorrent", NETWORK, M_DOWNLOADS, "ktorrent", "org-kde-ktorrent"),
    _row("Free Download Manager", NETWORK, M_DOWNLOADS, "freedownloadmanager",
         "fdm"),
    _row("JDownloader", NETWORK, M_DOWNLOADS, "jdownloader"),
    _row("Motrix", NETWORK, M_DOWNLOADS, "motrix"),
    _row("Xtreme Download Manager", NETWORK, M_DOWNLOADS, "xdm", "xdman"),
    _row("Persepolis", NETWORK, M_DOWNLOADS, "persepolis"),
    _row("uGet", NETWORK, M_DOWNLOADS, "uget"),
    _row("kDrive", NETWORK, M_CLOUD, "kdrive", "infomaniak-kdrive"),
    _row("Nextcloud", NETWORK, M_CLOUD, "nextcloud", "nextcloud-desktop"),
    _row("ownCloud", NETWORK, M_CLOUD, "owncloud", "owncloud-client"),
    _row("Dropbox", NETWORK, M_CLOUD, "dropbox"),
    _row("Google Drive", NETWORK, M_CLOUD, "google-drive", "googledrive"),
    _row("MEGAsync", NETWORK, M_CLOUD, "megasync"),
    _row("pCloud", NETWORK, M_CLOUD, "pcloud"),
    _row("Insync", NETWORK, M_CLOUD, "insync"),
    _row("Seafile", NETWORK, M_CLOUD, "seafile", "seafile-client"),
    _row("Syncthing", NETWORK, M_CLOUD, "syncthing", "syncthing-gtk"),
    _row("rclone browser", NETWORK, M_CLOUD, "rclone-browser"),
    _row("Resilio Sync", NETWORK, M_CLOUD, "resilio-sync"),
    _row("Remmina", NETWORK, M_NETTOOLS, "remmina"),
    _row("KRDC", NETWORK, M_NETTOOLS, "krdc", "org-kde-krdc"),
    _row("Vinagre", NETWORK, M_NETTOOLS, "vinagre"),
    _row("AnyDesk", NETWORK, M_NETTOOLS, "anydesk"),
    _row("TeamViewer", NETWORK, M_NETTOOLS, "teamviewer"),
    _row("RustDesk", NETWORK, M_NETTOOLS, "rustdesk"),
    _row("X2Go Client", NETWORK, M_NETTOOLS, "x2goclient"),
    _row("PuTTY", NETWORK, M_NETTOOLS, "putty"),
    _row("FileZilla", NETWORK, M_NETTOOLS, "filezilla"),
    _row("WinSCP", NETWORK, M_NETTOOLS, "winscp"),
    _row("gFTP", NETWORK, M_NETTOOLS, "gftp"),
    _row("Wireshark", NETWORK, M_NETTOOLS, "wireshark"),
    _row("Zenmap", NETWORK, M_NETTOOLS, "zenmap"),
    _row("Angry IP Scanner", NETWORK, M_NETTOOLS, "angryipscanner",
         "angry-ip-scanner"),
    _row("KDE Connect", NETWORK, M_NETTOOLS, "kdeconnect",
         "org-kde-kdeconnect-app"),
    _row("Haguichi", NETWORK, M_NETTOOLS, "haguichi"),
    _row("KNetAttach", NETWORK, M_NETTOOLS, "knetattach", "org-kde-knetattach"),
]

_AV = [
    _row("VLC", AUDIOVIDEO, M_PLAYERS, "vlc"),
    _row("mpv", AUDIOVIDEO, M_PLAYERS, "mpv"),
    _row("Celluloid", AUDIOVIDEO, M_PLAYERS, "celluloid",
         "io-github-celluloid"),
    _row("SMPlayer", AUDIOVIDEO, M_PLAYERS, "smplayer"),
    _row("Dragon Player", AUDIOVIDEO, M_PLAYERS, "dragon", "org-kde-dragon"),
    _row("Totem", AUDIOVIDEO, M_PLAYERS, "totem", "org-gnome-totem"),
    _row("Parole", AUDIOVIDEO, M_PLAYERS, "parole"),
    _row("Rhythmbox", AUDIOVIDEO, M_PLAYERS, "rhythmbox"),
    _row("Clementine", AUDIOVIDEO, M_PLAYERS, "clementine"),
    _row("Strawberry", AUDIOVIDEO, M_PLAYERS, "strawberry"),
    _row("Audacious", AUDIOVIDEO, M_PLAYERS, "audacious"),
    _row("Amarok", AUDIOVIDEO, M_PLAYERS, "amarok"),
    _row("Elisa", AUDIOVIDEO, M_PLAYERS, "elisa", "org-kde-elisa"),
    _row("Lollypop", AUDIOVIDEO, M_PLAYERS, "lollypop"),
    _row("Quod Libet", AUDIOVIDEO, M_PLAYERS, "quodlibet"),
    _row("DeaDBeeF", AUDIOVIDEO, M_PLAYERS, "deadbeef"),
    _row("Spotify", AUDIOVIDEO, M_PLAYERS, "spotify"),
    _row("TIDAL", AUDIOVIDEO, M_PLAYERS, "tidal-hifi", "tidal"),
    _row("YouTube Music", AUDIOVIDEO, M_PLAYERS, "youtube-music"),
    _row("Cider", AUDIOVIDEO, M_PLAYERS, "cider"),
    _row("Nuclear", AUDIOVIDEO, M_PLAYERS, "nuclear"),
    _row("Kodi", AUDIOVIDEO, M_PLAYERS, "kodi"),
    _row("Jellyfin", AUDIOVIDEO, M_PLAYERS, "jellyfin",
         "jellyfin-media-player"),
    _row("Plex", AUDIOVIDEO, M_PLAYERS, "plex", "plexmediaplayer"),
    _row("Stremio", AUDIOVIDEO, M_PLAYERS, "stremio"),
    _row("FreeTube", AUDIOVIDEO, M_PLAYERS, "freetube"),
    _row("Haruna", AUDIOVIDEO, M_PLAYERS, "haruna", "org-kde-haruna"),
    _row("Clapper", AUDIOVIDEO, M_PLAYERS, "clapper"),
    _row("Showtime", AUDIOVIDEO, M_PLAYERS, "showtime"),
    _row("Amberol", AUDIOVIDEO, M_PLAYERS, "amberol"),
    _row("Tauon", AUDIOVIDEO, M_PLAYERS, "tauon"),
    _row("Kdenlive", AUDIOVIDEO, M_AV_EDIT, "kdenlive", "org-kde-kdenlive"),
    _row("Shotcut", AUDIOVIDEO, M_AV_EDIT, "shotcut"),
    _row("OpenShot", AUDIOVIDEO, M_AV_EDIT, "openshot", "openshot-qt"),
    _row("Pitivi", AUDIOVIDEO, M_AV_EDIT, "pitivi"),
    _row("DaVinci Resolve", AUDIOVIDEO, M_AV_EDIT, "davinci-resolve",
         "resolve"),
    _row("HandBrake", AUDIOVIDEO, M_AV_EDIT, "handbrake",
         "fr-handbrake-handbrake"),
    _row("Avidemux", AUDIOVIDEO, M_AV_EDIT, "avidemux"),
    _row("Audacity", AUDIOVIDEO, M_AV_EDIT, "audacity",
         "org-audacityteam-audacity"),
    _row("Ardour", AUDIOVIDEO, M_AV_EDIT, "ardour"),
    _row("LMMS", AUDIOVIDEO, M_AV_EDIT, "lmms"),
    _row("REAPER", AUDIOVIDEO, M_AV_EDIT, "reaper"),
    _row("Mixxx", AUDIOVIDEO, M_AV_EDIT, "mixxx"),
    _row("MuseScore", AUDIOVIDEO, M_AV_EDIT, "musescore", "mscore"),
    _row("Flowblade", AUDIOVIDEO, M_AV_EDIT, "flowblade"),
    _row("Olive", AUDIOVIDEO, M_AV_EDIT, "olive", "olive-editor"),
    _row("OBS Studio", AUDIOVIDEO, M_RECORDERS, "obs", "obs-studio",
         "com-obsproject-obsstudio"),
    _row("SimpleScreenRecorder", AUDIOVIDEO, M_RECORDERS,
         "simplescreenrecorder"),
    _row("Kazam", AUDIOVIDEO, M_RECORDERS, "kazam"),
    _row("Peek", AUDIOVIDEO, M_RECORDERS, "peek"),
    _row("RecordMyDesktop", AUDIOVIDEO, M_RECORDERS, "recordmydesktop"),
    _row("Vokoscreen", AUDIOVIDEO, M_RECORDERS, "vokoscreen",
         "vokoscreen-ng"),
    _row("Kooha", AUDIOVIDEO, M_RECORDERS, "kooha"),
    _row("Green Recorder", AUDIOVIDEO, M_RECORDERS, "green-recorder"),
    _row("GNOME Sound Recorder", AUDIOVIDEO, M_RECORDERS,
         "gnome-sound-recorder"),
]

_GFX = [
    _row("Gwenview", GRAPHICS, M_VIEWERS, "gwenview", "org-kde-gwenview"),
    _row("Eye of GNOME", GRAPHICS, M_VIEWERS, "eog", "org-gnome-eog"),
    _row("Eye of MATE", GRAPHICS, M_VIEWERS, "eom"),
    _row("Ristretto", GRAPHICS, M_VIEWERS, "ristretto"),
    _row("Geeqie", GRAPHICS, M_VIEWERS, "geeqie"),
    _row("Nomacs", GRAPHICS, M_VIEWERS, "nomacs"),
    _row("Viewnior", GRAPHICS, M_VIEWERS, "viewnior"),
    _row("feh", GRAPHICS, M_VIEWERS, "feh"),
    _row("gThumb", GRAPHICS, M_VIEWERS, "gthumb"),
    _row("XnView", GRAPHICS, M_VIEWERS, "xnview", "xnviewmp"),
    _row("Shotwell", GRAPHICS, M_VIEWERS, "shotwell"),
    _row("DigiKam", GRAPHICS, M_VIEWERS, "digikam"),
    _row("Loupe", GRAPHICS, M_VIEWERS, "loupe", "org-gnome-loupe"),
    _row("imv", GRAPHICS, M_VIEWERS, "imv"),
    _row("qiv", GRAPHICS, M_VIEWERS, "qiv"),
    _row("GIMP", GRAPHICS, M_GRAPHICS_EDIT, "gimp", "org-gimp-gimp"),
    _row("Krita", GRAPHICS, M_GRAPHICS_EDIT, "krita", "org-kde-krita"),
    _row("Inkscape", GRAPHICS, M_GRAPHICS_EDIT, "inkscape",
         "org-inkscape-inkscape"),
    _row("Pinta", GRAPHICS, M_GRAPHICS_EDIT, "pinta"),
    _row("MyPaint", GRAPHICS, M_GRAPHICS_EDIT, "mypaint"),
    _row("KolourPaint", GRAPHICS, M_GRAPHICS_EDIT, "kolourpaint",
         "org-kde-kolourpaint"),
    _row("LibreOffice Draw", GRAPHICS, M_GRAPHICS_EDIT, "libreoffice-draw"),
    _row("Dia", GRAPHICS, M_GRAPHICS_EDIT, "dia", "dia-gnome"),
    _row("draw.io", GRAPHICS, M_GRAPHICS_EDIT, "drawio", "draw-io",
         "jgraph-drawio"),
    _row("yEd", GRAPHICS, M_GRAPHICS_EDIT, "yed"),
    _row("Darktable", GRAPHICS, M_GRAPHICS_EDIT, "darktable"),
    _row("RawTherapee", GRAPHICS, M_GRAPHICS_EDIT, "rawtherapee"),
    _row("Rapid Photo Downloader", GRAPHICS, M_GRAPHICS_EDIT,
         "rapid-photo-downloader"),
    _row("FontForge", GRAPHICS, M_GRAPHICS_EDIT, "fontforge"),
    _row("Birdfont", GRAPHICS, M_GRAPHICS_EDIT, "birdfont"),
    _row("Aseprite", GRAPHICS, M_GRAPHICS_EDIT, "aseprite"),
    _row("Pixelorama", GRAPHICS, M_GRAPHICS_EDIT, "pixelorama"),
    _row("LibreSprite", GRAPHICS, M_GRAPHICS_EDIT, "libresprite"),
    _row("Karbon", GRAPHICS, M_GRAPHICS_EDIT, "karbon", "calligrakarbon"),
    _row("Blender", GRAPHICS, M_3D, "blender", "org-blender-blender"),
    _row("MeshLab", GRAPHICS, M_3D, "meshlab"),
    _row("Natron", GRAPHICS, M_3D, "natron"),
    _row("Sweet Home 3D", GRAPHICS, M_3D, "sweethome3d"),
    _row("MakeHuman", GRAPHICS, M_3D, "makehuman"),
    _row("Wings 3D", GRAPHICS, M_3D, "wings3d"),
    _row("Dust3D", GRAPHICS, M_3D, "dust3d"),
    _row("ArmorPaint", GRAPHICS, M_3D, "armorpaint"),
]

_OFF = [
    _row("LibreOffice", OFFICE, M_DOCUMENTS, "libreoffice",
         "libreoffice-startcenter"),
    _row("LibreOffice Writer", OFFICE, M_DOCUMENTS, "libreoffice-writer"),
    _row("LibreOffice Calc", OFFICE, M_DOCUMENTS, "libreoffice-calc"),
    _row("LibreOffice Impress", OFFICE, M_DOCUMENTS, "libreoffice-impress"),
    _row("OnlyOffice", OFFICE, M_DOCUMENTS, "onlyoffice",
         "onlyoffice-desktopeditors"),
    _row("WPS Office", OFFICE, M_DOCUMENTS, "wps", "wps-office",
         "wps-office-writer", "wps-office-presentation",
         "wps-office-spreadsheet"),
    _row("FreeOffice", OFFICE, M_DOCUMENTS, "freeoffice",
         "softmaker-freeoffice"),
    _row("SoftMaker Office", OFFICE, M_DOCUMENTS, "softmaker-office"),
    _row("AbiWord", OFFICE, M_DOCUMENTS, "abiword"),
    _row("Gnumeric", OFFICE, M_DOCUMENTS, "gnumeric"),
    _row("Calligra Words", OFFICE, M_DOCUMENTS, "calligrawords"),
    _row("Calligra Sheets", OFFICE, M_DOCUMENTS, "calligrasheets"),
    _row("Calligra Stage", OFFICE, M_DOCUMENTS, "calligrastage"),
    _row("Scribus", OFFICE, M_DOCUMENTS, "scribus"),
    _row("LyX", OFFICE, M_DOCUMENTS, "lyx"),
    _row("TeXstudio", OFFICE, M_DOCUMENTS, "texstudio"),
    _row("TeXmaker", OFFICE, M_DOCUMENTS, "texmaker"),
    _row("Kile", OFFICE, M_DOCUMENTS, "kile"),
    _row("Zotero", OFFICE, M_DOCUMENTS, "zotero"),
    _row("JabRef", OFFICE, M_DOCUMENTS, "jabref"),
    _row("Mendeley", OFFICE, M_DOCUMENTS, "mendeley"),
    _row("Okular", OFFICE, M_PDF, "okular", "org-kde-okular"),
    _row("Evince", OFFICE, M_PDF, "evince", "org-gnome-evince"),
    _row("Zathura", OFFICE, M_PDF, "zathura"),
    _row("Xreader", OFFICE, M_PDF, "xreader"),
    _row("Atril", OFFICE, M_PDF, "atril"),
    _row("MuPDF", OFFICE, M_PDF, "mupdf"),
    _row("qpdfview", OFFICE, M_PDF, "qpdfview"),
    _row("Master PDF Editor", OFFICE, M_PDF, "masterpdfeditor"),
    _row("PDF Arranger", OFFICE, M_PDF, "pdfarranger"),
    _row("Sioyek", OFFICE, M_PDF, "sioyek"),
    _row("Calibre", OFFICE, M_PDF, "calibre"),
    _row("Foliate", OFFICE, M_PDF, "foliate",
         "com-github-johnfactotum-foliate"),
    _row("Obsidian", OFFICE, M_NOTES, "obsidian"),
    _row("Joplin", OFFICE, M_NOTES, "joplin", "net-cozic-joplin"),
    _row("Logseq", OFFICE, M_NOTES, "logseq"),
    _row("CherryTree", OFFICE, M_NOTES, "cherrytree"),
    _row("Zim", OFFICE, M_NOTES, "zim"),
    _row("Xournal++", OFFICE, M_NOTES, "xournalpp", "xournal"),
    _row("Rnote", OFFICE, M_NOTES, "rnote"),
    _row("Standard Notes", OFFICE, M_NOTES, "standard-notes", "standardnotes"),
    _row("Simplenote", OFFICE, M_NOTES, "simplenote"),
    _row("Trilium", OFFICE, M_NOTES, "trilium", "trilium-notes"),
    _row("AnyType", OFFICE, M_NOTES, "anytype"),
    _row("Notion", OFFICE, M_NOTES, "notion", "notion-app"),
    _row("KJots", OFFICE, M_NOTES, "kjots"),
    _row("BasKet", OFFICE, M_NOTES, "basket"),
    _row("RedNotebook", OFFICE, M_NOTES, "rednotebook"),
    _row("KeepNote", OFFICE, M_NOTES, "keepnote"),
    _row("Kontact", OFFICE, M_PIM, "kontact", "org-kde-kontact"),
    _row("KOrganizer", OFFICE, M_PIM, "korganizer"),
    _row("KAddressBook", OFFICE, M_PIM, "kaddressbook"),
    _row("KAlarm", OFFICE, M_PIM, "kalarm"),
    _row("KNotes", OFFICE, M_PIM, "knotes"),
    _row("KTimeTracker", OFFICE, M_PIM, "ktimetracker"),
    _row("GNOME Calendar", OFFICE, M_PIM, "gnome-calendar"),
    _row("GNOME Contacts", OFFICE, M_PIM, "gnome-contacts"),
]

_SYS = [
    _row("Konsole", SYSTEM, M_TERMINALS, "konsole", "org-kde-konsole"),
    _row("GNOME Terminal", SYSTEM, M_TERMINALS, "gnome-terminal"),
    _row("Alacritty", SYSTEM, M_TERMINALS, "alacritty"),
    _row("Kitty", SYSTEM, M_TERMINALS, "kitty"),
    _row("WezTerm", SYSTEM, M_TERMINALS, "wezterm"),
    _row("Foot", SYSTEM, M_TERMINALS, "foot"),
    _row("XTerm", SYSTEM, M_TERMINALS, "xterm"),
    _row("URxvt", SYSTEM, M_TERMINALS, "urxvt"),
    _row("Terminator", SYSTEM, M_TERMINALS, "terminator"),
    _row("Tilix", SYSTEM, M_TERMINALS, "tilix"),
    _row("Xfce4 Terminal", SYSTEM, M_TERMINALS, "xfce4-terminal"),
    _row("MATE Terminal", SYSTEM, M_TERMINALS, "mate-terminal"),
    _row("LXTerminal", SYSTEM, M_TERMINALS, "lxterminal"),
    _row("QTerminal", SYSTEM, M_TERMINALS, "qterminal"),
    _row("Terminology", SYSTEM, M_TERMINALS, "terminology"),
    _row("Hyper", SYSTEM, M_TERMINALS, "hyper"),
    _row("Warp", SYSTEM, M_TERMINALS, "warp", "warp-terminal"),
    _row("Tabby", SYSTEM, M_TERMINALS, "tabby"),
    _row("Black Box", SYSTEM, M_TERMINALS, "blackbox",
         "com-raggesocks-blackbox"),
    _row("Sakura", SYSTEM, M_TERMINALS, "sakura"),
    _row("ST", SYSTEM, M_TERMINALS, "st"),
    _row("Konsole SU", SYSTEM, M_TERMINALS, "konsolesu"),
    _row("Plasma System Monitor", SYSTEM, M_MONITORS, "plasma-systemmonitor",
         "org-kde-plasma-systemmonitor"),
    _row("KSysGuard", SYSTEM, M_MONITORS, "ksysguard"),
    _row("GNOME System Monitor", SYSTEM, M_MONITORS, "gnome-system-monitor"),
    _row("Mission Center", SYSTEM, M_MONITORS, "missioncenter",
         "io-missioncenter-missioncenter"),
    _row("Resources", SYSTEM, M_MONITORS, "resources", "net-nokyan-resources"),
    _row("htop", SYSTEM, M_MONITORS, "htop"),
    _row("btop", SYSTEM, M_MONITORS, "btop"),
    _row("Glances", SYSTEM, M_MONITORS, "glances"),
    _row("Neofetch", SYSTEM, M_ABOUT, "neofetch"),
    _row("Fastfetch", SYSTEM, M_ABOUT, "fastfetch"),
    _row("HardInfo", SYSTEM, M_ABOUT, "hardinfo"),
    _row("CPU-X", SYSTEM, M_ABOUT, "cpu-x"),
    _row("Psensor", SYSTEM, M_MONITORS, "psensor"),
    _row("NVTOP", SYSTEM, M_MONITORS, "nvtop"),
    _row("RadeonTop", SYSTEM, M_MONITORS, "radeontop"),
    _row("KInfoCenter", SYSTEM, M_ABOUT, "kinfocenter",
         "org-kde-kinfocenter"),
    _row("openSUSE Welcome", SYSTEM, M_ABOUT,
         "opensuse-welcome-launcher", "org-opensuse-opensuse-welcome-launcher",
         "org-opensuse-welcome", "welcome-launcher"),
    _row("Centro de bienvenida", SYSTEM, M_ABOUT,
         "plasma-welcome", "org-kde-plasma-welcome", "welcome-center"),
    _row("KSystemLog", SYSTEM, M_MONITORS, "ksystemlog"),
    _row("GNOME Logs", SYSTEM, M_MONITORS, "gnome-logs"),
    _row("QPS", SYSTEM, M_MONITORS, "qps"),
    _row("GParted", SYSTEM, M_DISKS, "gparted"),
    _row("GNOME Disks", SYSTEM, M_DISKS, "gnome-disks", "gnome-disk-utility"),
    _row("KDE Partition Manager", SYSTEM, M_DISKS, "partitionmanager",
         "org-kde-partitionmanager"),
    _row("Timeshift", SYSTEM, M_DISKS, "timeshift"),
    _row("Snapper", SYSTEM, M_DISKS, "snapper", "snapper-gui"),
    _row("Btrfs Assistant", SYSTEM, M_DISKS, "btrfs-assistant"),
    _row("Back In Time", SYSTEM, M_DISKS, "backintime", "back-in-time"),
    _row("Déjà Dup", SYSTEM, M_DISKS, "deja-dup"),
    _row("Duplicity", SYSTEM, M_DISKS, "duplicity"),
    _row("Grsync", SYSTEM, M_DISKS, "grsync"),
    _row("LuckyBackup", SYSTEM, M_DISKS, "luckybackup"),
    _row("Balena Etcher", SYSTEM, M_DISKS, "balena-etcher", "balenaetcher",
         "io-balena-etcher-electron"),
    _row("USB Creator", SYSTEM, M_DISKS, "usb-creator", "usb-creator-gtk"),
    _row("UNetbootin", SYSTEM, M_DISKS, "unetbootin"),
    _row("Ventoy", SYSTEM, M_DISKS, "ventoy", "ventoy2disk"),
    _row("GSmartControl", SYSTEM, M_DISKS, "gsmartcontrol"),
    _row("TestDisk", SYSTEM, M_DISKS, "testdisk", "qphotorec"),
    _row("Clonezilla", SYSTEM, M_DISKS, "clonezilla"),
    _row("KDiskMark", SYSTEM, M_DISKS, "kdiskmark"),
    _row("Discover", SYSTEM, M_PACKAGES, "discover", "org-kde-discover"),
    _row("GNOME Software", SYSTEM, M_PACKAGES, "gnome-software",
         "org-gnome-software"),
    _row("Pamac", SYSTEM, M_PACKAGES, "pamac", "pamac-manager"),
    _row("Octopi", SYSTEM, M_PACKAGES, "octopi"),
    _row("Bauh", SYSTEM, M_PACKAGES, "bauh"),
    _row("Synaptic", SYSTEM, M_PACKAGES, "synaptic"),
    _row("Muon", SYSTEM, M_PACKAGES, "muon"),
    _row("Apper", SYSTEM, M_PACKAGES, "apper"),
    # An AppImage wrapper for the postinstall hub ("Utilidades del sistema").
    _row("Utilidades del sistema", SYSTEM, M_PACKAGES, "asistente-del-sistema"),
    _row("YaST", SYSTEM, M_PACKAGES, "yast", "yast2", "org-opensuse-yast"),
    _row("Flatseal", SYSTEM, M_PACKAGES, "flatseal",
         "com-github-tchx-flatseal"),
    _row("Warehouse", SYSTEM, M_PACKAGES, "warehouse",
         "io-github-flattoolkit-warehouse"),
    _row("Gear Lever", UTILITY, M_APPIMAGE, "gearlever",
         "it-mijorus-gearlever"),
    _row("AppImageLauncher", UTILITY, M_APPIMAGE, "appimagelauncher",
         "appimagelauncher-settings"),
    _row("AppImagePool", UTILITY, M_APPIMAGE, "appimagepool",
         "appimage-pool"),
    _row("Postinstall Hub", SYSTEM, M_PACKAGES, "postinstall-hub",
         "postinstall_hub"),
    _row("External Apps Installer", SYSTEM, M_PACKAGES,
         "external-apps-installer"),
    _row("DNF Dragora", SYSTEM, M_PACKAGES, "dnfdragora"),
    _row("Dolphin", SYSTEM, M_FILEMANAGERS, "dolphin", "org-kde-dolphin"),
    _row("Dolphin (Super User)", SYSTEM, M_FILEMANAGERS, "dolphinsu",
         "org-kde-dolphinsu"),
    _row("Nautilus", SYSTEM, M_FILEMANAGERS, "nautilus",
         "org-gnome-nautilus"),
    _row("Thunar", SYSTEM, M_FILEMANAGERS, "thunar"),
    _row("PCManFM", SYSTEM, M_FILEMANAGERS, "pcmanfm", "pcmanfm-qt"),
    _row("Nemo", SYSTEM, M_FILEMANAGERS, "nemo"),
    _row("Caja", SYSTEM, M_FILEMANAGERS, "caja"),
    _row("Krusader", SYSTEM, M_FILEMANAGERS, "krusader",
         "org-kde-krusader"),
    _row("Double Commander", SYSTEM, M_FILEMANAGERS, "doublecmd",
         "double-commander"),
    _row("Midnight Commander", SYSTEM, M_FILEMANAGERS, "mc"),
    _row("Ranger", SYSTEM, M_FILEMANAGERS, "ranger"),
    _row("SpaceFM", SYSTEM, M_FILEMANAGERS, "spacefm"),
    _row("KeePassXC", SYSTEM, M_SECURITY, "keepassxc",
         "org-keepassxc-keepassxc"),
    _row("Bitwarden", SYSTEM, M_SECURITY, "bitwarden",
         "com-bitwarden-bitwarden"),
    _row("1Password", SYSTEM, M_SECURITY, "1password"),
    _row("Enpass", SYSTEM, M_SECURITY, "enpass"),
    _row("Kleopatra", SYSTEM, M_SECURITY, "kleopatra", "org-kde-kleopatra"),
    _row("GPA", SYSTEM, M_SECURITY, "gpa"),
    _row("Seahorse", SYSTEM, M_SECURITY, "seahorse", "org-gnome-seahorse"),
    _row("VeraCrypt", SYSTEM, M_SECURITY, "veracrypt"),
    _row("Cryptomator", SYSTEM, M_SECURITY, "cryptomator"),
    _row("KGpg", SYSTEM, M_SECURITY, "kgpg"),
    _row("KWalletManager", SYSTEM, M_SECURITY, "kwalletmanager",
         "org-kde-kwalletmanager"),
    _row("KWatchGnuPG", SYSTEM, M_SECURITY, "kwatchgnupg",
         "org-kde-kwatchgnupg"),
    _row("VirtualBox", UTILITY, M_VIRT, "virtualbox",
         "org-virtualbox-virtualbox"),
    _row("Virt-Manager", UTILITY, M_VIRT, "virt-manager",
         "org-virt-manager-virt-manager"),
    _row("GNOME Boxes", UTILITY, M_VIRT, "gnome-boxes", "org-gnome-boxes"),
    _row("VMware Workstation", UTILITY, M_VIRT, "vmware-workstation",
         "vmware-player"),
    _row("QEMU", UTILITY, M_VIRT, "qemu"),
    _row("Multipass", UTILITY, M_VIRT, "multipass"),
    _row("Quickemu", UTILITY, M_VIRT, "quickemu", "quickgui"),
]

_UTIL = [
    _row("Ark", UTILITY, M_ARCHIVERS, "ark", "org-kde-ark"),
    _row("File Roller", UTILITY, M_ARCHIVERS, "file-roller",
         "org-gnome-file-roller"),
    _row("Xarchiver", UTILITY, M_ARCHIVERS, "xarchiver"),
    _row("PeaZip", UTILITY, M_ARCHIVERS, "peazip"),
    _row("7-Zip", UTILITY, M_ARCHIVERS, "7z", "p7zip", "7zip"),
    _row("Engrampa", UTILITY, M_ARCHIVERS, "engrampa"),
    _row("Squeeze", UTILITY, M_ARCHIVERS, "squeeze"),
    _row("Archive Manager", UTILITY, M_ARCHIVERS, "archive-manager"),
    _row("Spectacle", UTILITY, M_SCREENSHOTS, "spectacle",
         "org-kde-spectacle"),
    _row("Flameshot", UTILITY, M_SCREENSHOTS, "flameshot"),
    _row("Shutter", UTILITY, M_SCREENSHOTS, "shutter"),
    _row("KSnip", UTILITY, M_SCREENSHOTS, "ksnip"),
    _row("Scrot", UTILITY, M_SCREENSHOTS, "scrot"),
    _row("Grim", UTILITY, M_SCREENSHOTS, "grim"),
    _row("GNOME Screenshot", UTILITY, M_SCREENSHOTS, "gnome-screenshot"),
    _row("Xfce4 Screenshooter", UTILITY, M_SCREENSHOTS,
         "xfce4-screenshooter"),
    _row("ScreenCloud", UTILITY, M_SCREENSHOTS, "screencloud"),
    _row("KCalc", UTILITY, M_CALCULATORS, "kcalc", "org-kde-kcalc"),
    _row("GNOME Calculator", UTILITY, M_CALCULATORS, "gnome-calculator"),
    _row("Qalculate!", UTILITY, M_CALCULATORS, "qalculate",
         "qalculate-gtk", "qalculate-qt"),
    _row("SpeedCrunch", UTILITY, M_CALCULATORS, "speedcrunch"),
    _row("Galculator", UTILITY, M_CALCULATORS, "galculator"),
    _row("MATE Calc", UTILITY, M_CALCULATORS, "mate-calc"),
    _row("Klipper", UTILITY, M_ACCESSORIES, "klipper", "org-kde-klipper"),
    _row("CopyQ", UTILITY, M_ACCESSORIES, "copyq", "com-hluk-copyq"),
    _row("GPaste", UTILITY, M_ACCESSORIES, "gpaste"),
    _row("Ditto", UTILITY, M_ACCESSORIES, "ditto"),
    _row("Emojier", UTILITY, M_ACCESSORIES, "emojier",
         "org-kde-plasma-emojier"),
    _row("KCharSelect", UTILITY, M_ACCESSORIES, "kcharselect"),
    _row("Catfish", UTILITY, M_ACCESSORIES, "catfish"),
    _row("KFind", UTILITY, M_ACCESSORIES, "kfind"),
    _row("Font Manager", UTILITY, M_ACCESSORIES, "font-manager"),
    _row("QRCA", UTILITY, M_ACCESSORIES, "qrca", "org-kde-qrca"),
    _row("Wine", UTILITY, M_ACCESSORIES, "wine", "winecfg"),
    _row("WineCharm", UTILITY, M_ACCESSORIES, "winecharm",
         "io-github-fastrizwaan-winecharm"),
    _row("ProtonUp-Qt", UTILITY, M_ACCESSORIES, "protonup-qt"),
    _row("Orca", UTILITY, M_ACCESSIBILITY, "orca"),
    _row("Onboard", UTILITY, M_ACCESSIBILITY, "onboard"),
    _row("KMouth", UTILITY, M_ACCESSIBILITY, "kmouth"),
    _row("KMag", UTILITY, M_ACCESSIBILITY, "kmag"),
    _row("Caribou", UTILITY, M_ACCESSIBILITY, "caribou"),
    _row("Mousetweaks", UTILITY, M_ACCESSIBILITY, "mousetweaks"),
    _row("eSpeak", UTILITY, M_ACCESSIBILITY, "espeak", "espeak-ng"),
    _row("Festival", UTILITY, M_ACCESSIBILITY, "festival"),
    _row("KDE Access", UTILITY, M_ACCESSIBILITY, "kaccess"),
]

_EDU = [
    _row("GeoGebra", EDUCATION, "", "geogebra", "geogebra-classic"),
    _row("KAlgebra", EDUCATION, "", "kalgebra"),
    _row("KGeography", EDUCATION, "", "kgeography"),
    _row("KHangMan", EDUCATION, "", "khangman"),
    _row("Kiten", EDUCATION, "", "kiten"),
    _row("KLettres", EDUCATION, "", "klettres"),
    _row("KTouch", EDUCATION, "", "ktouch"),
    _row("KTurtle", EDUCATION, "", "kturtle"),
    _row("KWordQuiz", EDUCATION, "", "kwordquiz"),
    _row("Kanagram", EDUCATION, "", "kanagram"),
    _row("Parley", EDUCATION, "", "parley"),
    _row("GCompris", EDUCATION, "", "gcompris", "gcompris-qt"),
    _row("Tux Paint", EDUCATION, "", "tuxpaint"),
    _row("Tux Math", EDUCATION, "", "tuxmath"),
    _row("Tux Typing", EDUCATION, "", "tuxtype"),
    _row("Childsplay", EDUCATION, "", "childsplay"),
    _row("Gbrainy", EDUCATION, "", "gbrainy"),
    _row("Anki", EDUCATION, "", "anki"),
    _row("Mnemosyne", EDUCATION, "", "mnemosyne"),
    _row("Scratch", EDUCATION, "", "scratch", "scratch-desktop"),
    _row("Kolibri", EDUCATION, "", "kolibri"),
]

_SCI = [
    _row("KStars", SCIENCE, "", "kstars"),
    _row("Stellarium", SCIENCE, "", "stellarium"),
    _row("Celestia", SCIENCE, "", "celestia"),
    _row("Marble", SCIENCE, "", "marble", "org-kde-marble"),
    _row("QGIS", SCIENCE, "", "qgis"),
    _row("GRASS GIS", SCIENCE, "", "grass", "grass-gis"),
    _row("FreeCAD", SCIENCE, "", "freecad"),
    _row("OpenSCAD", SCIENCE, "", "openscad"),
    _row("KiCad", SCIENCE, "", "kicad"),
    _row("Fritzing", SCIENCE, "", "fritzing"),
    _row("GNU Octave", SCIENCE, "", "octave", "gnu-octave"),
    _row("Scilab", SCIENCE, "", "scilab"),
    _row("RKWard", SCIENCE, "", "rkward"),
    _row("Maxima", SCIENCE, "", "maxima", "wxmaxima"),
    _row("SageMath", SCIENCE, "", "sage", "sagemath"),
    _row("Julia", SCIENCE, "", "julia"),
    _row("Avogadro", SCIENCE, "", "avogadro"),
    _row("Kalzium", SCIENCE, "", "kalzium"),
    _row("Step", SCIENCE, "", "step"),
    _row("Chemtool", SCIENCE, "", "chemtool"),
    _row("Gabedit", SCIENCE, "", "gabedit"),
    _row("Jmol", SCIENCE, "", "jmol"),
    _row("PyMOL", SCIENCE, "", "pymol"),
    _row("UGENE", SCIENCE, "", "ugene"),
    _row("SnapGene", SCIENCE, "", "snapgene"),
    _row("ParaView", SCIENCE, "", "paraview"),
    _row("Veusz", SCIENCE, "", "veusz"),
    _row("LabPlot", SCIENCE, "", "labplot"),
    _row("Gnuplot", SCIENCE, "", "gnuplot"),
    _row("Grace", SCIENCE, "", "grace", "xmgrace"),
]

_DOC = [
    _row("KHelpCenter", SYSTEM, M_ABOUT, "khelpcenter",
         "org-kde-khelpcenter"),
    _row("Devhelp", DOCUMENTATION, "", "devhelp"),
    _row("Zeal", DOCUMENTATION, "", "zeal", "org-zeal-zeal"),
    _row("Yelp", DOCUMENTATION, "", "yelp", "org-gnome-yelp"),
    _row("GNOME Help", DOCUMENTATION, "", "gnome-help"),
]

_SET = [
    _row("System Settings", SYSTEM, M_CONFIG, "systemsettings",
         "kdesystemsettings"),
    _row("Menu Editor", SYSTEM, M_CONFIG, "kmenuedit", "org-kde-kmenuedit"),
    _row("KDE Customizer", SYSTEM, M_CONFIG, "kde-customizer"),
    _row("NVIDIA Settings", SYSTEM, M_CONFIG, "nvidia-settings"),
    _row("GNOME Tweaks", SYSTEM, M_CONFIG, "gnome-tweaks"),
    _row("dconf Editor", SYSTEM, M_CONFIG, "dconf-editor",
         "ca-desrt-dconf-editor"),
    _row("GNOME Control Center", SYSTEM, M_CONFIG, "gnome-control-center"),
    _row("Xfce Settings", SYSTEM, M_CONFIG, "xfce4-settings-manager"),
    _row("LXQt Settings", SYSTEM, M_CONFIG, "lxqt-config"),
]

_GAME = [
    _row("Steam", GAME, "", "steam", "com-valvesoftware-steam"),
    _row("Lutris", GAME, "", "lutris", "net-lutris-lutris"),
    _row("Heroic", GAME, "", "heroic",
         "com-heroicgameslauncher-heroicgameslauncher"),
    _row("Bottles", GAME, "", "bottles", "com-usebottles-bottles"),
    _row("GameHub", GAME, "", "gamehub"),
    _row("Faugus Launcher", GAME, "", "faugus-launcher"),
    _row("Prism Launcher", GAME, "", "prismlauncher",
         "org-prismlauncher-prismlauncher"),
    _row("MultiMC", GAME, "", "multimc"),
    _row("ATLauncher", GAME, "", "atlauncher"),
    _row("GDLauncher", GAME, "", "gdlauncher"),
    _row("RetroArch", GAME, "", "retroarch"),
    _row("Dolphin Emulator", GAME, "", "dolphin-emu",
         "org-dolphin-emu-dolphin"),
    _row("PCSX2", GAME, "", "pcsx2"),
    _row("RPCS3", GAME, "", "rpcs3"),
    _row("Ryujinx", GAME, "", "ryujinx"),
    _row("Yuzu", GAME, "", "yuzu"),
    _row("Cemu", GAME, "", "cemu"),
    _row("DuckStation", GAME, "", "duckstation"),
    _row("PPSSPP", GAME, "", "ppsspp"),
    _row("MAME", GAME, "", "mame"),
    _row("DOSBox", GAME, "", "dosbox", "dosbox-x"),
    _row("ScummVM", GAME, "", "scummvm"),
    _row("itch.io", GAME, "", "itch", "itchio"),
    _row("Minigalaxy", GAME, "", "minigalaxy"),
    _row("GOG Galaxy", GAME, "", "gog-galaxy"),
    _row("0 A.D.", GAME, "", "0ad"),
    _row("SuperTuxKart", GAME, "", "supertuxkart"),
    _row("OpenTTD", GAME, "", "openttd"),
    _row("Warzone 2100", GAME, "", "warzone2100"),
    _row("Xonotic", GAME, "", "xonotic"),
    _row("Minetest", GAME, "", "minetest", "luanti"),
    _row("Minecraft", GAME, "", "minecraft", "minecraft-launcher"),
    _row("Knights", GAME, "", "knights"),
    _row("XBoard", GAME, "", "xboard"),
    _row("Scid", GAME, "", "scid"),
    _row("Cute Chess", GAME, "", "cutechess"),
    _row("ChessX", GAME, "", "chessx"),
    _row("KPatience", GAME, "", "kpat"),
    _row("AisleRiot", GAME, "", "aisleriot"),
    _row("KMahjongg", GAME, "", "kmahjongg"),
    _row("GNOME Mahjongg", GAME, "", "gnome-mahjongg"),
    _row("KSudoku", GAME, "", "ksudoku"),
    _row("GNOME Sudoku", GAME, "", "gnome-sudoku"),
    _row("KMines", GAME, "", "kmines"),
    _row("GNOME Mines", GAME, "", "gnome-mines"),
]

CATALOG_ROWS = _AGENTS + _DEV + _NET + _AV + _GFX + _OFF + _SYS + _UTIL + _EDU + _SCI + _DOC + _SET + _GAME

# Apps auxiliares que no deben aparecer en el menú (handlers, duplicados,
# daemons). Se marcan con NoDisplay=true en su override.
HIDE_IDS = {
    "github-handler.desktop",
    "net.local.handy-toggle.desktop",
    "jetbrainsd.desktop",
    "kDrive.desktop",
}

# ---------------------------------------------------------------------------
# Icono de Agentes (robot)
# ---------------------------------------------------------------------------

AGENT_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64">
  <defs>
    <linearGradient id="head" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#8fdcff"/>
      <stop offset="1" stop-color="#2f7fb8"/>
    </linearGradient>
  </defs>
  <circle cx="32" cy="8" r="3.2" fill="#8fdcff"/>
  <rect x="30.4" y="9" width="3.2" height="8" rx="1.6" fill="#8fdcff"/>
  <rect x="9" y="17" width="46" height="36" rx="11" fill="url(#head)" stroke="#1c5f8c" stroke-width="2.2"/>
  <rect x="17" y="26" width="30" height="16" rx="7" fill="#0e2b3f"/>
  <circle cx="26" cy="34" r="4.2" fill="#9af3ff"/>
  <circle cx="38" cy="34" r="4.2" fill="#9af3ff"/>
  <circle cx="26.8" cy="32.8" r="1.4" fill="#ffffff"/>
  <circle cx="38.8" cy="32.8" r="1.4" fill="#ffffff"/>
  <path d="M25 46h14" stroke="#0e2b3f" stroke-width="2.6" stroke-linecap="round" opacity=".65"/>
  <rect x="3" y="28" width="5" height="12" rx="2.5" fill="#2f7fb8"/>
  <rect x="56" y="28" width="5" height="12" rx="2.5" fill="#2f7fb8"/>
</svg>
"""

AGENT_ICON_SYMBOLIC_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64" fill="currentColor">
  <circle cx="32" cy="8" r="3.2"/>
  <rect x="30.4" y="9" width="3.2" height="8" rx="1.6"/>
  <rect x="9" y="17" width="46" height="36" rx="11" fill="none" stroke="currentColor" stroke-width="3.4"/>
  <rect x="17" y="26" width="30" height="16" rx="7" opacity=".28"/>
  <circle cx="26" cy="34" r="4.2"/>
  <circle cx="38" cy="34" r="4.2"/>
  <path d="M25 46h14" stroke="currentColor" stroke-width="2.8" stroke-linecap="round" opacity=".7"/>
  <rect x="3" y="28" width="5" height="12" rx="2.5"/>
  <rect x="56" y="28" width="5" height="12" rx="2.5"/>
</svg>
"""

AGENT_ICON_PNGS = {16: 'iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAACXBIWXMAAA7EAAAOxAGVKw4bAAACHUlEQVQ4jb2SXUhTcRjGf+dsbruY5nRqlLppY+QIZBFIF5ZXQRDRjV3URURQ3nQh1k0g64PoJrzsIgoCL4qCQowkSUjqwr6MPkywre30gTq0zXPm2XbOzvl3E8ZU7KoeeOGF532f5+XlgX+JgbjoG4iLvo1mnBuREgT+ZrJGINIdc+W8mxoBUnFlDqD5+EArgDe39P3TvQvGKpM/6LoyFHO7Kg5X+3wVAMi/eRsBkM1kzJJt3xk7e+DSGoE9lx/EWsKh2LZQa5noasRnEkJJfDk/fu7QxRWBSHfM5Y9G3+7e2xmxrRIzL56hLabLFitr6wl3dCI7nEyMP5/Kpeaib66fMh3R2KOI7G+aqPa6qfLV1L4cus3002FC7WHejT1m8VuCUHuYV8P3UbMq/uB2spnMkuas6t3SdXTUKZDqkaRAySx91vUC88kZdu7fx7HTJylZFgJW+qmJ9+h6AdM0QXIEBNQ7JURaCBTDtFjWi1RuDjA5MsoNYHJkFGClr2vrYFkvYhgWCFmRJJGWAFpOXA00NIUf+rc27hDCZn76NUU1U/YDd5WPhrZdSJLMwo+vH2cTHw4qg/1JGSB584yiatk5dUkjnzfw1AURDndZeeqC5PMGmqqhquqsMtifLAuSoeV70lbyiaeyJuiscOFpjJRdUChBbmGBgvozZRl6z7pBaj5yzSd76ZYluW29DNjCnsYo3k3d6s1ulJX/i19YEuZ7rGbfuQAAAABJRU5ErkJggg==', 22: 'iVBORw0KGgoAAAANSUhEUgAAABYAAAAWCAYAAADEtGw7AAAACXBIWXMAAA7EAAAOxAGVKw4bAAADLUlEQVQ4jeWSQWgcVRzGfzOzszsmY7PZpElcN9IW0mgbIglWsWAPIlGLKFKpEKixqKXqoS3UeujBiNBDtKSngtQUteBNUIhSU3pJDsWqaSPbSEm2mCZsNjbZ7Ka7mzczb2Y8bHZt0hoXLx784MHjex8/vvd/D/5rnUz4W08m/K2V5pVKQh/E/WDYYAEgI6j7sE2x/23Bu3Qq4Y/0J/zhSvOBisk+P1Z0vRXdM/tAT19X2DQ7tFAoWvIamxq2Acyl/hgvea5lJfP5wujNz49e+Edw5/vnzrZuf/j52toNTZqur9vKdRwW09nU5PXJwZ9OdL/1t+Dthz87s+PJx/ZvaW3R1iWu0eT4hDd6+ecz8VNvHix5ZUDs9b6WaCx2vK2zo15KDyk9pONSyOUQywLrjmULCx8V6RZzG2rDSio5F1Y2PfFd9uoPi7DyeO295ztzqZuP1EYiYcsq/qSZ8TGGz50mn03fs2V1TYRd+94htu1RACIbI+Hk7NzO9t7z4V97nxtVV3JDVfVNhy1hh4SwyecLXBzoRzqCPUcP8eqRd1FVFVVV2X3wDXqOH0M6gosD/RTyywhhYwk7ZNbFDgFD5cYKmAqq4UgXIRxuz6ewl/M8/sJuuva+zEMa/DJyCYBn9++jXYffxuJcHvye9OwsZn0jjnQBxVDALINLkq6LsGzQDQCm4tdIpbNMC0FyYhKAW7NzDBsGU/FrAPh6CGHZSOmuGlUAwIdPHCtnyGDVAUvYQIDmjqeYvjLCRy++giddPM8D4MSeblRNRdoOzR278AhgiSLYFWJIra75ZmUKRTX39HVFt7R+tTEaqytW8clMT5BPp8Bf83IKVEeaCDe3gFJE3ErOLCRvXO+e/uLYXzMG0H3t99uZbPb+SGNdyTMaNpPPZnGls4qraTpGw2aEJcveUiazBCTKmdJmcWxowWx/ZgdaoE3RdEW6LtJ18XzQjCq0+8zyUg0TdINSZmlx3stl5genBo6cveNSq7XpwOmvzZr6pwN6MIymrj1eLddDOnamsLRw4canb+9dM627FX3t45eCenCnrygPrsdVfGZsx7qU/PK9b9dv8L/Wn6HBYA/wep/IAAAAAElFTkSuQmCC', 24: 'iVBORw0KGgoAAAANSUhEUgAAABgAAAAYCAYAAADgdz34AAAACXBIWXMAAA7EAAAOxAGVKw4bAAADaUlEQVRIie1VXWhTZxh+vnNykpOa2Nh2kTZtXduki1Vrqazb0BsRRbxxu9hUFFu0nWzTGwXFG8vYJtiLlTkGK9KKwhD0RkEF0UKVyVwViRaPqdFW20ZYm9pGT5rz+327iCdLJM3MnRc+cC7e53uf9/ec7wDvEo6FmftYmLkL0ZBCgtttGAUAzUDNoSB59TY6WyHVgEAoyL9QdEdYb3eE9RaiyduBd9uJxU5e5ix7JvaCB4AlO7rLLS5puujkmY5/5ouRcwfBvT2dHIedZWVeRU689Fg8x/E8AFBqmhbnWrBwdio26QC4Uw+Pd/zwvwmaD/9xZlnj0s2B+oBTcNjzNZiGrmqIPHw8F5ak87ePbt+eecZnGvX7fj+ysqlxtz/4UREDgWnSt3oYCEo+KBUoY36zchWJDV68YcXM2gExWWt5VXWRquopgjHMTD5HcnYmZ+VOzyIs8lYAJDUIX3W18+7fd1oB/JiVoLHz8qe6on/otikKBYOqaTANA1d7ujAhhfKOp7KhCev3HARvS9Xq8ZRoSw9d2CqIwtP732+6lXpDCNcniI6TiYTsUVUdqqrjwfUrmJBCqKj345tfuvDFd1+DEAJCCDa0t+HAbz+jPFCHCSmEB9evwNLNzcnFgug4CcL1pTsgDEUARMoYlNfjmXo2CgDYuGc31q5ugbimBYP9AyAANrS3YZ0IzCrt6D1wGFPPRrHk45SOMoAHRKRiZu+AMQZr/pzdAQAYl8IYW/0ZkrKM6fEoACApy+iHC2NSOO1r6SilWSO0EvSDsXrGWK2qagAAb7AZI7eu4VrfaUg3/8L0eBRKIgEA+GnzFpRW+fB8OAJCCLzBZlg6RhnA6E0QbhjI+A6qdv1a4V7oGvCvaApYXDw6gui9P6HJ8ZwLtruK4Vu5BsW+2jT3ZCgUib+YWTtxen80KwEA1HQcjwaaPqkg5D+aMQolPp0zgVhcCkI4ZDhjODQYfXpiX+WbI0qBcJdfxmd3ic4FaZWpK4g9upczQVlDC3hBTNvKnExByKWskFmKL8/ytSWx+yW+mgbBLqIQGJqC6eioNNLz7bJMPruDc1+ZtK1zVWzMPM/ZhOWC022npp73QuJ4QdOTrzTTMIYEJ/38zfN5/2hVrV11Bsf5bSbL24ohMNVmIDJ+6uCTfH7vMS/+BREkcxIUpW1oAAAAAElFTkSuQmCC', 32: 'iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAAACXBIWXMAAA7EAAAOxAGVKw4bAAAEVElEQVRYhe2W32tURxTHP3Pv3d3EzbpJ7YrEmOBaMGjUYNVYsEifpNQ2aFmfqlBa+tIES/0DYkD6Voskti/2RfsUHyS21UopLSjUiooYW1JsN7qbUOsmXVazWffemTt9yO5mf+WHi/SlfmFgOOfO+X7n3HNmBv7vELUu7LujvU0+DgIks5zp7xB2LXGsWgU0+TioBadyc4Ava4lj1CrgWaFmAcksZ4AoEM3N/1sB/R3C1pDUkKz1/8NSayAyZIZI1Jeb7Se2BghFTjaU+xKEMpw9oBYLPX8XRIbM1kC81zCsHunIMOin7BihLY8VdV05GHu8ZmA+MVWDthw6vtrr85wPNi1f//LObf6Vq1bi9/ufij6dTvPwwUNuXL2eTiVTo3ZWdo+f/nhicQGRITPc+Pe1DZ0btuzY9YppiJqPCgBcrbl25Wf1261fb0Wbp3bQ3+8W+ytqoDUQ7w0EV6zf2rXdVFKx6E9cArZ2bTfj0Vh767jsjcGJYl9FFwjD7NnYuckvHYVjy2cypKPY2LnZL4TRU85XmoHIkKmceDjQ2IjtyILZzqS5eu4rYrevM5NKLrjbZcEmWjdvY+e+d/DWz9VNoKkRV8owkSGzuCAtgI6jFzebWpx30ZeS97SwLC9OToDWLt8OHCMxdnd2gccDgHSc0p3k7DOpJKOXv2dq/B5vfNSPELNJtiwvWmNs2hD43Oj7bo8S+q07R1+/bQCYrugG2gzE+wCOIwvj/sjNAnlX914++eECX/x0ka7uvQXyavbE2F3uj9wsiQWQ42jLcc7WgBDazMUyAGypsB2J7Ugm42OFHe47cphQnYd9yy3ePnIYy+OZ1w4wGR8rxLFlIeslnFVPQukotJ6du64u8U25cDoNbtmaanbX1TjOLLGS1fvJANBa5L0uUFLB/hebc6Iczn16Amk72HZu7jjz2gH8K5pLYhVz5DktAGXoYVOL91z0JeAD25GYuRQEW9sJrl5LamKMX4a/4caFSwVBeVSzNzavJdjWXuimfAZc9CkDsUcZehjKTsJQ5GSDb1nmceeu1zBNs2CX2Qx/Xv6aqT9GyKYfVU1lHj7/cla8tIl1r76J5Zu7v5RS3LryI9mZ+kDi7IfTeXtJDSQIZVp0XGdm0sJXt2zOYXgI795PePf+BcmLoaFQ+QDZJzMgcBOEMsXflRbh2QNKvPtZ9HHq0TpheiuDuorE7zfR0qnwAQjLQ2j9VoRhVvimU48QhhktvxUrukBod3Dyr9ixuoZGf/k9pF2FUgqtqle0EAaOIxFGaedoDYmJWFq4erB8TYWAWHrNwBoxcXBy4t6WYKjFLBcRXNtZlTwPKTUwl3qtIZUYV45tj8bbUgMVoqsFaTl0fLUwGTYtb3vDC6v8Vl09pulZkLgcSjnIJxmm/3mQVtIe1Yolvgfy6OszWu8He7WgR2s3jH7K96PAFcKICs1grC01UP4OWFxAMeZ5Ey6Epb4Jn+M5/gWye0/pr0X1SAAAAABJRU5ErkJggg==', 48: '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', 64: 'iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAACXBIWXMAAA7EAAAOxAGVKw4bAAAINUlEQVR4nO2ae2xUxxXGf3N3vbu28WP9wNjgB1BIIIRCCDG4FYlakhJVRQpyA0lDTZX0j6qtVBKbpkFV1QdpajtQVYpSKY0CSQshRVSioUqbpqK0MZCWJgQSoDTBxi+MX9i73pf3zvQP75pd4929d21sJPaTRrqPb879zrnnzsydGUghhRRuZYjperBSSuz6LyUAWxfSIYRQ06FjWgLQ+Kkqt0j2AatDl47pGo/UzhMtU61Fm+oHKqXEGOcBVmuSvVOtBaYhA3aeV7OFhbbx7lmDzP7u7aJjKvVMeQbcbJjyAGxdSAdwbOx1BU1T/fZhGgIghFC6xiOIa5+BgDap8ehUa4Fp+gRq54kWFIfD5woOT0cPAKk2IBWAWz4A1sk0VrS5ITPdorKMcPt6ev0OhwMAv8/nq9hSP8tIPa8uXF2v1Q1NQGYUJjQQKvtG42IpqVawXsACIHuSdCXCoIILAg5pGgcuvVL7cbKGkgpAaU39fNCeVfBwsg+eTAh4A+QzrXu2fZJEXXMo3dKwSSnxCuAQAkrLS6n4zFxmFhWRmZWBzWYza9IUAoEAQy4PV7q6aP7fRVpbWlEj/5E+ocSW1lef2m/GnqkAzKlp3Ab8AqB8XgVV932O/MJ8MyYmHb3dvTQdeZeWT5vDl77ftqe23mh9wwEIvfl9AJWfX8VdlXcjpm02IRpKwX9O/JsT/zwOgFBik9FMMORCaU39fIV2BnCsrKrkrsoVyau9gXj/vZO89+4JAJ9ALjHSJhjsBrVnAUdpRRlL716OLuWEhN4o3LliOR1tHbS1tDqk0HYAmxLVSZgBoa7uIwQ8tKkaZ37epIi9Uejv7eMPrx8ABRZpWdzy2taz8fgJM0BKqgGKZ5eQ7cy9ad9+GNnOXIpLSuhs70BaZDXw03j8hAEIDXIoKZuDrt/czodRUj6HzvYOlJLrmWgAQiM8nHn5SAMBGPZ6+OCvh7j4wb8Y7O4kGPAb1T2+QJud7MJi5i5bybK160lLz0hYx+kMd81iQUL78W4WfvWFGeDNBrA57AnTv/3caY7+9kXcfd0JRRpFMOCnr72ZvvZmzh87wprHvsXs2++MW8eWbg8f5hRtbsiM9+8QFYDl2w+X61bLbwSsUnBcDl75wdU+LwCaZon7CXScO81bL/zMoFvJwd3XzZ9+9RMe/M4PKb5tSUyepllGjwsLihYV/eitn4d9sgT1J97f8eXRyZeo3+GQ82uBGQLWalmFjeF7SkpkjOL3uPnH3l+PK0YIQU5hATmFBQgDIycj/KO/exG/xx1Tj4rIVC2r4PlIn2Sa5aVIW1EZIAT3ErE+IzRRNRocqWJmwIfvvMlQf8911xdVrWJD3VacxUUA9Hd2cbBhF2ebjo9rxyh/qL+HD995k2Xrqse1o8trTghNW030mtN9kSfREyKKtFjnupQxS+vpk+M68/jO53AWF5EmYKkNls4p4vGdz7GoatWE+a1nTsbVZMSn6wMQB1KXMYurtyuKK4RgQ93Wa86lQaUNHkiHdAEb6r43IT6Au+dKXE1GYSoAeqwypqvLLsgfTWOAfh0k4JbgV+AsnkVOYUHSfIBgwBdTj5kAGJ4S05WK+rbMoFWHvUMjzhiRZpQfS4+ujOs0kQF6zGJJi54EGezppb8z+rPwRjjT33mZge6epPkAFps9riajMBwAXYZ6gnFKRt7MKK5SioMNu2LaOtjwywnxATKdhTH1mBmxRwdAMBzrPF4bULRw6XWGzzYd5+Unn456s/2dXbz85NPjdoNm+TMXLjXWBsTxCca0AUrx99CgYeRcqibgXmBkkBEjtBUrv0jbqeP4Bvuuc2rHQxtHG7CxaTwWRvmOnDzm3rM2ph4Z0Q0qKY8Joa2JuH0kkhuVAZag/gSCtwE3grelq7s2fC9enyvS7Nzx4NdiOjbQ3ZPQeTP8O9Y9BlaboXGAdPU8FemTNqx/M9JW3LFpxZb6WUGldQJ8tmoNaTZ7PDr9Lef5+M/78I/JhMmCPTuPxV96FGf5wri84YCfU01HAbAKWdy8e9vlWFzD3aCSKiq1xkNO6QLu2byNSyf/Rs8nZ/Bd7UUfntjvsCXNjiM3n4L5Syhb8QUsdkdCHcpEdx03AENDmW57xsjfYGA4gLAYiJfVRlnlOsoq1xkWYQZGJmUCw4HRY68uXPG4cT3q/v233XNqGgeBbL/Pj9XmMChzeuH3jmbdQKJ1RCNTYhcErPC4B0nPNLTuGYWgz0vAlVybYMvKw+pIN13PMzQYOlIXEnGNTIkdAla4+3rJLSg2JSTo93Kp6Y+gkpxLFBplVV/BajcXBFffSMCF0A4l4iYMgKZxQEp+POQewOtxY3MknpMLQ5cShYJk94AKNdLNmpiJDvg8eNxXAdB07UDCRxgxWlrTuF/BwxlZucyquM3UiqLu9xIICTIL24xcLGbevoLLzefwuAZQgv3tu2sTLowY7AblM6Ct97iuOvq62smZaeJTSLNjcxYl5sWAmXWIwe5OPK4BAJ+m5HYjdYwvjn79+Y1KqNcBcgpnk5U/axq3Wo+BAlfvZQa620OnamP7nro3jFS1JKaMYPDUXz7KXvaAF7jf73Hh97qx2tLRNAtKqWkrAb+X/s6LDF0NDZ2F2ta+p+6luM5EwPwGiZFM2A04AGzpM7BnZmO1Z2CxWhHajd13paREDwYJ+j34hwYJeN3hWzd+g0QYpTX186XQdgjFxmTqTzaUYL+m5PYp2SITifLNuxZJi6weWYMTC4CcidgzgQFQF4TQDmm6diDRCnA8TGozZmabXLKY7G1yKaSQQgoppJBCCrcs/g8c/vF8MXkFUAAAAABJRU5ErkJggg==', 128: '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', 256: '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'}

AGENT_DIRECTORY = """[Desktop Entry]
Type=Directory
Name=Agentes
Name[en]=Agents
Comment=Asistentes y agentes de IA
Icon=kde-agents
"""

# ---------------------------------------------------------------------------
# Detección y clasificación
# ---------------------------------------------------------------------------

AGENT_RE = re.compile(
    r"(?:^|[-_.\s])("
    r"opencode|openhands|copilot|antigravity|cursor|windsurf|claude|chatgpt|"
    r"chatbox|lm-?studio|gpt4all|ollama|anythingllm|msty|librechat|"
    r"open-?webui|cherry-?studio|lobe-?chat|codex|aider|continue|cline|"
    r"kilo-?code|tabnine|codeium|sourcegraph|cody|goose|open-?interpreter|"
    r"stable-?diffusion|comfyui|invokeai|automatic1111|fooocus|koboldcpp|"
    r"sillytavern|dify|flowise|langflow|n8n|langchain|text-generation-webui|"
    r"oobabooga|localai|perplexity|deepseek|mistral|qwen|gemini|trae|kiro|"
    r"void-editor|anomaly-hex|handy"
    r")(?:[-_.\s]|$)",
    re.IGNORECASE,
)

EDITOR_RE = re.compile(
    r"(?:^|[-_.\s])("
    r"kate|kwrite|gedit|mousepad|leafpad|pluma|xed|featherpad|notepadqq|"
    r"geany|neovim|nvim|vim|gvim|emacs|micro|helix|hx|sublime|atom|brackets|"
    r"lapce|code|codium|zed|idea|pycharm|webstorm|phpstorm|goland|clion|"
    r"rider|datagrip|rubymine|android-studio|fleet|eclipse|netbeans|qtcreator|"
    r"codeblocks|thonny|spyder|rstudio|bluej|greenfoot|processing"
    r")(?:[-_.\s]|$)",
    re.IGNORECASE,
)

TERMINAL_RE = re.compile(
    r"(?:^|[-_.\s])("
    r"konsole|gnome-terminal|alacritty|kitty|wezterm|foot|xterm|urxvt|"
    r"terminator|tilix|xfce4-terminal|mate-terminal|lxterminal|qterminal|"
    r"terminology|hyper|warp|tabby|blackbox|sakura|st"
    r")(?:[-_.\s]|$)",
    re.IGNORECASE,
)


def _norm(value: str) -> str:
    value = value.strip().lower()
    value = re.sub(r"\.desktop$", "", value)
    value = re.sub(r"[^a-z0-9]+", "-", value)
    return value.strip("-")


CATALOG: dict[str, tuple[str, str, str]] = {}


def _build_catalog() -> None:
    for display, primary, marker, aliases in CATALOG_ROWS:
        for alias in aliases:
            key = _norm(alias)
            if key:
                CATALOG[key] = (display, primary, marker)


_build_catalog()

# ---------------------------------------------------------------------------
# Lectura de .desktop
# ---------------------------------------------------------------------------

_GROUP_CACHE: dict[str, dict[str, str]] = {}


def read_group(path: Path) -> dict[str, str]:
    key = str(path)
    if key in _GROUP_CACHE:
        return _GROUP_CACHE[key]
    data: dict[str, str] = {}
    group = None
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        _GROUP_CACHE[key] = data
        return data
    for line in lines:
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            group = s[1:-1]
            continue
        if group == DESKTOP_GROUP and "=" in s and not s.startswith("#"):
            k, v = s.split("=", 1)
            data.setdefault(k.strip(), v.strip())
    _GROUP_CACHE[key] = data
    return data


def read_categories(path: Path) -> list[str]:
    raw = read_group(path).get("Categories", "")
    return [c for c in raw.split(";") if c]


KMENUEDIT_MENU = XDG_CONFIG / "menus" / "applications-kmenuedit.menu"

_HIDDEN_OVERLAY: set[str] | None = None


def hidden_overlay() -> set[str]:
    """Apps que el editor de menús de KDE ha ocultado (.hidden)."""
    global _HIDDEN_OVERLAY
    if _HIDDEN_OVERLAY is not None:
        return _HIDDEN_OVERLAY
    ids: set[str] = set()
    try:
        if KMENUEDIT_MENU.is_file():
            root = ET.parse(KMENUEDIT_MENU).getroot()
            for menu in root.iter("Menu"):
                if (menu.findtext("Name") or "").strip() != ".hidden":
                    continue
                for inc in menu.findall("Include"):
                    for fn in inc.findall("Filename"):
                        value = (fn.text or "").strip()
                        if value:
                            ids.add(value)
    except (OSError, ET.ParseError):
        pass
    _HIDDEN_OVERLAY = ids
    return ids


def is_hidden(path: Path) -> bool:
    data = read_group(path)
    if (
        data.get("NoDisplay", "").lower() == "true"
        or data.get("Hidden", "").lower() == "true"
    ):
        return True
    if path.name in hidden_overlay():
        return True
    only = [x.strip() for x in data.get("OnlyShowIn", "").split(";") if x.strip()]
    if only and "KDE" not in only:
        return True
    not_show = [x.strip() for x in data.get("NotShowIn", "").split(";") if x.strip()]
    if not_show and "KDE" in not_show:
        return True
    return False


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
    dst = DEST / ident
    if dst.is_file():
        return dst
    for directory in SRC_DIRS:
        candidate = Path(directory) / ident
        if candidate.is_file():
            return candidate
    return None


def _rewrite_key(path: Path, key: str, value: str) -> None:
    """Reescribe una clave del grupo [Desktop Entry] conservando el resto."""
    new_line = f"{key}={value}"
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    in_group = False
    replaced = False
    out: list[str] = []
    for line in lines:
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            in_group = s[1:-1] == DESKTOP_GROUP
            out.append(line)
            continue
        if in_group and s.startswith(f"{key}="):
            out.append(new_line)
            replaced = True
            continue
        out.append(line)
    if not replaced:
        for i, line in enumerate(out):
            if line.strip() == f"[{DESKTOP_GROUP}]":
                out.insert(i + 1, new_line)
                break
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    _GROUP_CACHE.pop(str(path), None)


def set_categories(path: Path, cats: list[str]) -> None:
    _rewrite_key(path, "Categories", ";".join(cats) + ";" if cats else ";")


def set_nodisplay(path: Path, hidden: bool = True) -> None:
    _rewrite_key(path, "NoDisplay", "true" if hidden else "false")


def write_override(ident: str, cats: list[str], hide: bool = False) -> bool:
    src = find_src(ident)
    if src is None:
        return False
    dst = DEST / ident
    DEST.mkdir(parents=True, exist_ok=True)
    if src != dst:
        shutil.copyfile(src, dst)
        _GROUP_CACHE.pop(str(dst), None)
    set_categories(dst, cats)
    if hide:
        set_nodisplay(dst, True)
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
# Clasificación
# ---------------------------------------------------------------------------


def entry_keys(ident: str, data: dict[str, str]) -> list[str]:
    keys: list[str] = []

    def add(value: str) -> None:
        key = _norm(value)
        if key and key not in keys:
            keys.append(key)

    stem = ident[:-8] if ident.endswith(".desktop") else ident
    add(stem)
    parts = stem.split(".")
    if len(parts) > 1:
        add(parts[-1])
    add(data.get("Name", ""))
    exec_value = data.get("Exec", "")
    if exec_value:
        try:
            tokens = shlex.split(exec_value)
        except ValueError:
            tokens = exec_value.split()
        for token in tokens:
            if token.startswith("-"):
                continue
            base = os.path.basename(token)
            if base:
                add(base)
                break
    icon = data.get("Icon", "")
    if icon:
        add(Path(icon).stem if "/" in icon else icon)
    return keys


def catalog_match(ident: str, data: dict[str, str]) -> tuple[str, str, str] | None:
    for key in entry_keys(ident, data):
        hit = CATALOG.get(key)
        if hit:
            return hit
    return None


def classify_heuristic(ident: str, data: dict[str, str]) -> tuple[str, str, str] | None:
    cats = set(read_categories(Path(data.get("_path", "")))) if data.get("_path") else set()
    hay = " ".join([
        ident,
        data.get("Name", ""),
        data.get("Exec", ""),
        data.get("Icon", ""),
    ])

    if AGENT_RE.search(hay):
        return AGENTS, "", "heurística: IA"
    if "TextEditor" in cats or EDITOR_RE.search(hay):
        return DEVELOPMENT, M_EDITORS, "heurística: editor"
    if "TerminalEmulator" in cats or TERMINAL_RE.search(hay):
        return SYSTEM, M_TERMINALS, "heurística: terminal"
    if "WebBrowser" in cats:
        return NETWORK, M_BROWSERS, "heurística: navegador"
    if "InstantMessaging" in cats or "Chat" in cats:
        return NETWORK, M_CHAT, "heurística: mensajería"
    if "Email" in cats:
        return NETWORK, M_EMAIL, "heurística: correo"
    if "FileTransfer" in cats or "P2P" in cats:
        return NETWORK, M_DOWNLOADS, "heurística: descargas"
    if "RemoteAccess" in cats:
        return NETWORK, M_NETTOOLS, "heurística: red"
    if "FileManager" in cats:
        return SYSTEM, M_FILEMANAGERS, "heurística: archivos"
    if "PackageManager" in cats:
        return SYSTEM, M_PACKAGES, "heurística: paquetes"
    if "Monitor" in cats:
        return SYSTEM, M_MONITORS, "heurística: monitorización"
    if "Game" in cats:
        return GAME, "", "heurística: juego"
    if "Settings" in cats:
        return SYSTEM, M_CONFIG, "heurística: configuración"
    if "Graphics" in cats:
        if "Viewer" in cats:
            return GRAPHICS, M_VIEWERS, "heurística: visor"
        if "3DGraphics" in cats:
            return GRAPHICS, M_3D, "heurística: 3D"
        return GRAPHICS, M_GRAPHICS_EDIT, "heurística: gráficos"
    if "AudioVideo" in cats:
        if "Recorder" in cats:
            return AUDIOVIDEO, M_RECORDERS, "heurística: grabación"
        if "AudioVideoEditing" in cats:
            return AUDIOVIDEO, M_AV_EDIT, "heurística: edición A/V"
        return AUDIOVIDEO, M_PLAYERS, "heurística: reproductor"
    if "Office" in cats:
        if "Viewer" in cats:
            return OFFICE, M_PDF, "heurística: PDF"
        return OFFICE, M_DOCUMENTS, "heurística: oficina"
    if "Education" in cats:
        return EDUCATION, "", "heurística: educación"
    if "Science" in cats or cats & {
        "Astronomy", "Biology", "Chemistry", "Geology", "MedicalSoftware",
        "Physics", "Math",
    }:
        return SCIENCE, "", "heurística: ciencia"
    if "Documentation" in cats:
        return DOCUMENTATION, "", "heurística: documentación"
    if "System" in cats:
        return SYSTEM, "", "heurística: sistema"
    if "TerminalEmulator" in cats:
        return SYSTEM, M_TERMINALS, "heurística: terminal"
    if "Utility" in cats or "Accessibility" in cats:
        if "Calculator" in cats:
            return UTILITY, M_CALCULATORS, "heurística: calculadora"
        if "Archiving" in cats or "Compression" in cats:
            return UTILITY, M_ARCHIVERS, "heurística: compresor"
        if "Accessibility" in cats:
            return UTILITY, M_ACCESSIBILITY, "heurística: accesibilidad"
        return UTILITY, M_ACCESSORIES, "heurística: utilidad"
    if "Development" in cats:
        if "RevisionControl" in cats:
            return DEVELOPMENT, M_VCS, "heurística: control de versiones"
        if "WebDevelopment" in cats:
            return DEVELOPMENT, M_WEB, "heurística: desarrollo web"
        if "Database" in cats:
            return DEVELOPMENT, M_DB, "heurística: base de datos"
        return DEVELOPMENT, M_DEVTOOLS, "heurística: desarrollo"
    return None


def classify(ident: str, path: Path, data: dict[str, str]) -> tuple[str, str, str] | None:
    hit = catalog_match(ident, data)
    if hit:
        display, primary, marker = hit
        return primary, marker, f"catálogo: {display}"
    data = dict(data)
    data["_path"] = str(path)
    return classify_heuristic(ident, data)


def desired_categories(primary: str, marker: str) -> list[str]:
    return [primary] + ([marker] if marker else [])

# ---------------------------------------------------------------------------
# Recursos del menú (icono, carpetas y XML)
# ---------------------------------------------------------------------------


def write_text_if_changed(path: Path, text: str, mode: int = 0o644) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            if path.read_text(encoding="utf-8") == text:
                return False
        except (OSError, UnicodeDecodeError):
            pass
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return True


def write_bytes_if_changed(path: Path, data: bytes, mode: int = 0o644) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            if path.read_bytes() == data:
                return False
        except OSError:
            pass
    path.write_bytes(data)
    path.chmod(mode)
    return True


def directory_text(name: str, icon: str) -> str:
    return (
        "[Desktop Entry]\n"
        "Type=Directory\n"
        f"Name={name}\n"
        f"Icon={icon}\n"
    )


def build_menu_xml() -> str:
    hidden = sorted(hidden_overlay())

    def exclude_block(indent: str, categories: list[str]) -> list[str]:
        if not hidden and not categories:
            return []
        lines = [f"{indent}<Exclude>"]
        for name in hidden:
            lines.append(f"{indent}  <Filename>{name}</Filename>")
        for cat in categories:
            lines.append(f"{indent}  <Category>{cat}</Category>")
        lines.append(f"{indent}</Exclude>")
        return lines

    lines = [
        '<!DOCTYPE Menu PUBLIC "-//freedesktop//DTD Menu 1.0//EN" '
        '"http://www.freedesktop.org/standards/menu-spec/menu-1.0.dtd">',
        "<Menu>",
        "  <!-- Agentes de IA (categoría propia) -->",
        "  <Menu>",
        "    <Name>Agents</Name>",
        "    <Directory>kde-agents.directory</Directory>",
        "    <Include><Category>Agents</Category></Include>",
        *exclude_block("    ", []),
        "  </Menu>",
    ]

    for primary, entries in SUBMENUS.items():
        menu_name = MENU_FOR_PRIMARY[primary]
        categories = [marker for marker, _s, _n, _i in entries]
        if primary == SYSTEM:
            # La categoría estándar Settings vive ahora dentro de Sistema >
            # Configuración; la excluimos del nivel superior para no duplicar.
            categories.append(SETTINGS)
        lines.append("  <Menu>")
        lines.append(f"    <Name>{menu_name}</Name>")
        lines.extend(exclude_block("    ", categories))
        for marker, slug, _name, _icon in entries:
            lines.append("    <Menu>")
            lines.append(f"      <Name>{slug}</Name>")
            lines.append(f"      <Directory>{slug}.directory</Directory>")
            include_cats = [marker]
            if marker == M_CONFIG:
                # Cualquier app con la categoría estándar Settings también
                # cae en Configuración, aunque no lleve nuestro marcador.
                include_cats.append(SETTINGS)
            lines.append("      <Include>")
            for cat in include_cats:
                lines.append(f"        <Category>{cat}</Category>")
            lines.append("      </Include>")
            lines.extend(exclude_block("      ", []))
            lines.append("    </Menu>")
        lines.append("  </Menu>")

    lines.append("</Menu>")
    return "\n".join(lines) + "\n"


def _theme_app_dirs(index_file: Path) -> list[str]:
    """Carpetas */apps declaradas por un index.theme."""
    dirs: list[str] = []
    try:
        text = index_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return dirs
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith(("Directories=", "ScaledDirectories=")):
            continue
        _, value = line.split("=", 1)
        for item in value.split(","):
            item = item.strip()
            if not item:
                continue
            if (
                item == "apps"
                or item.startswith("apps/")
                or item.endswith("/apps")
            ):
                if item not in dirs:
                    dirs.append(item)
    return dirs


def icon_theme_overlays() -> list[tuple[str, list[str]]]:
    """Temas de iconos instalados y sus carpetas de apps indexadas.

    KIconLoader solo busca en las carpetas que el index.theme de cada tema
    declara. Un icono solo en hicolor/scalable/apps no siempre se hereda
    (por ejemplo, Focus no declara scalable/apps). Por eso copiamos el
    icono en las carpetas apps/ declaradas por cada tema, como capa de
    usuario en ~/.local/share/icons/<tema>/.
    """
    roots = [
        XDG_DATA / "icons",
        Path("/usr/local/share/icons"),
        Path("/usr/share/icons"),
    ]
    themes: dict[str, list[str]] = {}
    for root in roots:
        if not root.is_dir():
            continue
        try:
            entries = sorted(root.iterdir())
        except OSError:
            continue
        for theme_dir in entries:
            if not theme_dir.is_dir():
                continue
            index = theme_dir / "index.theme"
            if not index.is_file():
                continue
            dirs = _theme_app_dirs(index)
            if dirs:
                themes.setdefault(theme_dir.name, dirs)
    return sorted(themes.items())


def install_agent_icons_in_themes() -> int:
    changed = 0
    base = XDG_DATA / "icons"
    for theme, rels in icon_theme_overlays():
        for rel in rels:
            try:
                target = base / theme / rel
                if write_text_if_changed(target / "kde-agents.svg", AGENT_ICON_SVG):
                    changed += 1
                if write_text_if_changed(
                    target / "kde-agents-symbolic.svg", AGENT_ICON_SYMBOLIC_SVG
                ):
                    changed += 1
            except OSError:
                # Un tema de solo lectura no debe impedir el resto.
                continue
    return changed


def ensure_assets() -> int:
    changed = 0

    # Icono en todas las ubicaciones que consultan los distintos cargadores
    # (apps, categories, SVG y PNG por tamaños). Así funciona tanto con
    # Breeze como con temas de iconos personalizados que heredan de hicolor.
    scalable = ICON_DIR.parent
    for path in (AGENT_ICON, scalable / "categories" / "kde-agents.svg"):
        if write_text_if_changed(path, AGENT_ICON_SVG):
            changed += 1
    for path in (
        ICON_DIR / "kde-agents-symbolic.svg",
        scalable / "categories" / "kde-agents-symbolic.svg",
    ):
        if write_text_if_changed(path, AGENT_ICON_SYMBOLIC_SVG):
            changed += 1
    for size, payload in sorted(AGENT_ICON_PNGS.items()):
        path = (
            XDG_DATA
            / "icons"
            / "hicolor"
            / f"{size}x{size}"
            / "apps"
            / "kde-agents.png"
        )
        if write_bytes_if_changed(path, base64.b64decode(payload)):
            changed += 1
    changed += install_agent_icons_in_themes()

    if write_text_if_changed(
        DIRECTORY_DIR / "kde-agents.directory", AGENT_DIRECTORY
    ):
        changed += 1

    # Ya no existe el menú Ajustes: su carpeta pasa a Sistema > Configuración.
    stale_settings = DIRECTORY_DIR / "kde-ac-settings.directory"
    if stale_settings.is_file():
        stale_settings.unlink()
        changed += 1

    for entries in SUBMENUS.values():
        for _marker, slug, name, icon in entries:
            path = DIRECTORY_DIR / f"{slug}.directory"
            if write_text_if_changed(path, directory_text(name, icon)):
                changed += 1
    if write_text_if_changed(MENU_MERGE, build_menu_xml()):
        changed += 1

    # Restos de versiones anteriores que ya no referencia el menú.
    for stale_name in (
        "kde-ac-agents.directory",
        "kde-ac-root.directory",
        "kde-ac-editores-util.directory",
    ):
        stale = DIRECTORY_DIR / stale_name
        if stale.is_file():
            stale.unlink()
            changed += 1
    return changed


_SESSION_VARS = (
    "XDG_DATA_DIRS",
    "XDG_MENU_PREFIX",
    "XDG_CURRENT_DESKTOP",
    "LANG",
    "LANGUAGE",
    "LC_ALL",
    "LC_MESSAGES",
)


def desktop_session_env() -> dict[str, str]:
    """Variables relevantes de la sesión gráfica en curso.

    La base ksycoca que usa plasmashell se elige a partir de XDG_DATA_DIRS
    (y el idioma). Si el helper se lanza desde un AppImage o un entorno
    empaquetado, XDG_DATA_DIRS puede incluir montajes temporales y
    kbuildsycoca escribiría en OTRA base que plasmashell no lee. Leemos el
    entorno real de plasmashell (o del gestor de usuario) para reconstruir
    exactamente la misma base.
    """
    import glob

    for cmd in ("plasmashell", "kwin_wayland", "kded6"):
        for pid_dir in glob.glob("/proc/[0-9]*"):
            try:
                with open(f"{pid_dir}/comm", encoding="utf-8", errors="replace") as fh:
                    if fh.read().strip() != cmd:
                        continue
                with open(f"{pid_dir}/environ", "rb") as fh:
                    entries = fh.read().split(b"\0")
            except OSError:
                continue
            found: dict[str, str] = {}
            for item in entries:
                key, sep, val = item.partition(b"=")
                if not sep:
                    continue
                name = key.decode("utf-8", "replace")
                if name in _SESSION_VARS:
                    found[name] = val.decode("utf-8", "replace")
            if found.get("XDG_DATA_DIRS"):
                return found

    # Respaldo: el entorno del gestor de usuario de systemd suele ser el de
    # la sesión y no incluye montajes temporales.
    if shutil.which("systemctl"):
        try:
            out = subprocess.run(
                ["systemctl", "--user", "show-environment"],
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        found = {}
        for line in out.splitlines():
            key, sep, val = line.partition("=")
            if sep and key in _SESSION_VARS:
                found[key] = val
        if found.get("XDG_DATA_DIRS"):
            return found
    return {}


def clean_data_dirs(value: str) -> str:
    """Quita montajes temporales (AppImage) de XDG_DATA_DIRS."""
    keep = []
    for item in value.split(":"):
        if not item:
            continue
        low = item.lower()
        if "/tmp/.mount_" in item or ".mount_" in item or "appimage" in low:
            continue
        if item not in keep:
            keep.append(item)
    return ":".join(keep)


def refresh() -> None:
    if shutil.which("update-desktop-database"):
        subprocess.run(
            ["update-desktop-database", str(DEST)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    # Invalidar caches de iconos/SVG de KDE para que detecte kde-agents sin
    # necesidad de cerrar sesión. Se regeneran solos.
    for name in ("icon-cache.kcache", "plasma_theme_default.kcache"):
        cache = HOME / ".cache" / name
        try:
            if cache.is_file():
                cache.unlink()
        except OSError:
            pass
    ksvg_cache = HOME / ".cache" / "ksvg-elements"
    try:
        if ksvg_cache.is_dir():
            shutil.rmtree(ksvg_cache)
    except OSError:
        pass

    icon_root = ICON_DIR.parents[1]
    if shutil.which("gtk-update-icon-cache") and icon_root.is_dir():
        subprocess.run(
            ["gtk-update-icon-cache", "-f", "-t", str(icon_root)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    env = dict(os.environ)
    session = desktop_session_env()
    if session.get("XDG_DATA_DIRS"):
        env.update(session)
    else:
        env["XDG_DATA_DIRS"] = clean_data_dirs(env.get("XDG_DATA_DIRS", ""))
    if not env.get("XDG_DATA_DIRS"):
        env.pop("XDG_DATA_DIRS", None)

    for tool in ("kbuildsycoca6", "kbuildsycoca5"):
        if shutil.which(tool):
            subprocess.run(
                [tool, "--noincremental"],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return


# ---------------------------------------------------------------------------
# Acciones
# ---------------------------------------------------------------------------


def auto_apply(order: list[str], dry: bool) -> int:
    root = load_menu_root()
    if root is None:
        print("AVISO: no encuentro el menú XDG; no aplico el modo auto.", file=sys.stderr)
        return 0

    changed = 0
    stats: dict[str, int] = {}

    for ident, path in sorted(effective_files().items()):
        if is_hidden(path):
            continue
        data = read_group(path)
        current = read_categories(path)

        if ident in HIDE_IDS:
            print(f"  {ident}: ocultar entrada auxiliar")
            if not dry:
                if not write_override(ident, current, hide=True):
                    print(f"  {ident}: no encuentro el original", file=sys.stderr)
                    continue
            changed += 1
            continue

        result = classify(ident, path, data)
        desired: list[str] | None = None
        source = ""

        if result:
            primary, marker, source = result
            desired = desired_categories(primary, marker)
        else:
            menus = top_menus(root, current, ident)
            if len(menus) > 1:
                chosen = choose_category(root, current, ident, order)
                if chosen:
                    desired = [chosen]
                    source = "reducir duplicados"
                else:
                    print(
                        f"  {ident}: no sé reducir {current} ({menus})",
                        file=sys.stderr,
                    )
                    continue

        if desired is None or current == desired:
            continue

        print(
            f"  {ident}: {';'.join(current) or '(vacío)'} -> "
            f"{';'.join(desired)}  [{source}]"
        )
        if not dry:
            if not write_override(ident, desired):
                print(f"  {ident}: no encuentro el original", file=sys.stderr)
                continue
        changed += 1
        stats[desired[0]] = stats.get(desired[0], 0) + 1

    if stats:
        summary = ", ".join(
            f"{PRIMARY_LABEL.get(cat, cat)}: {n}" for cat, n in sorted(stats.items())
        )
        print(f"  Resumen: {summary}")
    return changed


def apply_map(mapping: dict[str, list[str]], dry: bool) -> int:
    changed = 0
    for ident, cats in mapping.items():
        if not cats:
            continue
        dst = DEST / ident
        if dst.is_file() and read_categories(dst) == cats:
            continue
        print(f"  {ident} -> {';'.join(cats)}  [conf]")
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
        if AGENTS in cats and "Agents" not in menus:
            menus.append("Agents")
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


def show_list() -> int:
    _auto, _order, mapping = load_conf()
    groups: dict[str, list[tuple[str, str, str]]] = {}
    unknown: list[tuple[str, str]] = []

    for ident, path in sorted(effective_files().items()):
        if is_hidden(path) or ident in HIDE_IDS:
            continue
        data = read_group(path)
        name = data.get("Name", ident)
        if ident in mapping and mapping[ident]:
            cats = mapping[ident]
            primary = cats[0]
            source = "conf"
        else:
            result = classify(ident, path, data)
            if not result:
                unknown.append((ident, name))
                continue
            primary, _marker, source = result
        groups.setdefault(primary, []).append((ident, name, source))

    total = sum(len(v) for v in groups.values()) + len(unknown)
    print(f"Aplicaciones visibles: {total}\n")
    for primary in PRIMARY:
        items = groups.get(primary, [])
        if not items:
            continue
        print(f"{PRIMARY_LABEL[primary]} ({len(items)}):")
        for ident, name, source in items:
            print(f"  {ident:<42} {name}  [{source}]")
        print()
    # Categorías antiguas o personalizadas que ya no son de primer nivel.
    for primary, items in groups.items():
        if primary in PRIMARY:
            continue
        print(f"{PRIMARY_LABEL.get(primary, primary)} ({len(items)}):")
        for ident, name, source in items:
            print(f"  {ident:<42} {name}  [{source}]")
        print()
    if unknown:
        print(f"Sin clasificar ({len(unknown)}):")
        for ident, name in unknown:
            print(f"  {ident:<42} {name}")
    return 0


def show_catalog() -> int:
    groups: dict[str, list[str]] = {}
    for display, primary, _marker, _aliases in CATALOG_ROWS:
        groups.setdefault(primary, []).append(display)
    print(f"Catálogo integrado: {len(CATALOG_ROWS)} apps conocidas\n")
    for primary in PRIMARY:
        items = groups.get(primary, [])
        if not items:
            continue
        print(f"{PRIMARY_LABEL[primary]} ({len(items)}):")
        print(textwrap.fill(", ".join(items), width=78, initial_indent="  ",
                            subsequent_indent="  "))
        print()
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

    if "--catalog" in args:
        return show_catalog()
    if "--list" in args:
        return show_list()
    if "--audit" in args:
        return audit(order)
    if "--refresh" in args:
        ensure_assets()
        refresh()
        print("Menú, iconos y subcategorías regenerados.")
        return 0

    if not dry:
        ensure_assets()

    changed = 0
    if auto and not only_map:
        changed += auto_apply(order, dry)
    if mapping and not only_auto:
        changed += apply_map(mapping, dry)

    if not dry:
        # Refresca siempre: los iconos, las carpetas y la base ksycoca pueden
        # necesitar actualizarse aunque no cambie ninguna categoría. Además
        # asegura que kbuildsycoca use el entorno real de Plasma.
        refresh()
        if changed:
            print(f"Aplicadas {changed} entradas.")
        else:
            print("Nada que cambiar.")
    elif not changed:
        print("Nada que cambiar.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except KeyboardInterrupt:
        sys.exit(130)
'''

DEFAULT_CONF = """# Mapa de categorías para el menú de KDE Plasma.
#
# Formato:  <archivo.desktop> = <Categorías;separadas;por;punto;y;coma>
# Deja SOLO las categorías que quieras; el resto se elimina.
# Se puede comentar con #. Ejecuta `kde-app-categories --list`
# para ver cómo queda cada app y `--audit` para detectar duplicados.
#
# AUTO = yes: clasifica automáticamente cada app en UNA sola carpeta.
# AUTO_ORDER: prioridad cuando una app encaja en varias (la primera gana).
#
# La clasificación automática usa un catálogo integrado de más de 600 apps
# conocidas (editores, navegadores, agentes de IA, utilidades, etc.) y, si
# no reconoce una app, aplica reglas por sus categorías XDG.
#
# Categorías principales disponibles:
#   Agents Development Graphics Network AudioVideo Office Game
#   System Utility Education Science Documentation
#
# Para colocar una app en un submenú concreto, añade su marca:
#   Development;X-KDE-AC-Editores;      (Editores e IDEs)
#   Network;X-KDE-AC-Navegadores;       (Navegadores)
#   System;X-KDE-AC-Terminales;         (Terminales)
#   System;X-KDE-AC-Configuracion;      (Ajustes del sistema)
#   Utility;X-KDE-AC-Virtualizacion;    (VirtualBox, QEMU, Virt-Manager...)
#   Utility;X-KDE-AC-AppImage;          (Gear Lever, AppImageLauncher...)
#   Utility;X-KDE-AC-Capturas;          (Capturas de pantalla)
#
AUTO = yes
AUTO_ORDER = Agents Development Graphics Network AudioVideo Office Game System Utility Education Science Documentation

# Preferencias explícitas (mandan sobre el modo AUTO).
# Ejemplos:
# org.kde.kate.desktop      = Utility;X-KDE-AC-Accesorios;
# org.kde.dolphin.desktop   = System;X-KDE-AC-GestoresArchivos;
# org.kde.gwenview.desktop  = Graphics;X-KDE-AC-Visores;
# org.kde.ark.desktop       = Utility;X-KDE-AC-Compresores;
# nvidia-settings.desktop   = System;X-KDE-AC-Configuracion;
"""

OLD_AUTO_ORDER = (
    "Documentation TextEditor Utility Office Development Graphics AudioVideo "
    "Network Education Science Game System Settings Accessibility"
).split()

# Orden que introdujo la primera versión de este instalador. También hay
# que migrarlo: ya no existe el menú superior "Ajustes".
V2_AUTO_ORDER = (
    "Agents Development Graphics Network AudioVideo Office Game Settings "
    "System Utility Education Science Documentation"
).split()

NEW_AUTO_ORDER = (
    "Agents Development Graphics Network AudioVideo Office Game System "
    "Utility Education Science Documentation"
)

# Reglas antiguas por defecto que la v2 sustituye por el catálogo.
# Solo se eliminan si el valor coincide exactamente con el antiguo.
STALE_OVERRIDES = {
    "org.kde.kate.desktop": "Utility;",
    "org.kde.okular.desktop": "Office;",
    "org.kde.kinfocenter.desktop": "Documentation;",
    "com.microsoft.VSCode.desktop": "Development;IDE;",
    "org.opensuse.Welcome.desktop": "Documentation;",
    "org.opensuse.opensuse_welcome_launcher.desktop": "Documentation;",
}

SERVICE_UNIT = """\
[Unit]
Description=Normaliza las categorias de las apps en el menu KDE

[Service]
Type=oneshot
ExecStart=%h/.local/bin/kde-app-categories

[Install]
WantedBy=default.target
"""

DAEMON_UNIT = """\
[Unit]
Description=Vigila la instalacion de apps y actualiza el menu de KDE
After=kde-app-categories.service

[Service]
Type=simple
ExecStart=%h/.local/bin/kde-app-categories-daemon
Restart=always
RestartSec=2

[Install]
WantedBy=default.target
"""

# Demonio ligero sin dependencias externas. Vigila los directorios donde se
# instalan los .desktop (sistema, usuario y Flatpak), espera a que terminen
# de escribirse los cambios y lanza el servicio que reorganiza el menu.
DAEMON_SRC = r'''#!/usr/bin/env python3
"""Vigila la instalacion de aplicaciones y actualiza el menu de KDE."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

HOME = Path.home()
SERVICE = "kde-app-categories.service"
HELPER = HOME / ".local" / "bin" / "kde-app-categories"
POLL_INTERVAL = 1.0
DEBOUNCE = 1.5

_running = True


def _stop(signum, frame):
    global _running
    _running = False


def log(message: str) -> None:
    print(f"[kde-app-categories-daemon] {message}", flush=True)


def watched_dirs() -> list[Path]:
    data_home = Path(
        os.environ.get("XDG_DATA_HOME") or HOME / ".local" / "share"
    )
    candidates = [
        data_home / "applications",
        HOME / ".local/share/applications",
        Path("/usr/share/applications"),
        Path("/usr/local/share/applications"),
        Path("/var/lib/flatpak/exports/share/applications"),
        HOME / ".local/share/flatpak/exports/share/applications",
        Path("/var/lib/snapd/desktop/applications"),
    ]
    for base in os.environ.get("XDG_DATA_DIRS", "").split(":"):
        if base:
            candidates.append(Path(base) / "applications")

    result: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        try:
            if path.is_dir():
                result.append(path)
        except OSError:
            continue
    return result


def snapshot() -> tuple[tuple[str, tuple[tuple[str, int, int], ...]], ...]:
    state = []
    for directory in watched_dirs():
        entries = []
        try:
            with os.scandir(directory) as scan:
                for entry in scan:
                    if not entry.name.endswith(".desktop"):
                        continue
                    try:
                        info = entry.stat(follow_symlinks=True)
                    except OSError:
                        continue
                    entries.append(
                        (entry.name, info.st_mtime_ns, info.st_size)
                    )
        except OSError:
            continue
        entries.sort()
        state.append((str(directory), tuple(entries)))
    return tuple(sorted(state))


def apply_changes() -> None:
    try:
        proc = subprocess.run(
            ["systemctl", "--user", "start", SERVICE],
            text=True,
            capture_output=True,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"no se pudo lanzar {SERVICE}: {exc}")
        proc = None

    if proc is not None and proc.returncode == 0:
        log("aplicaciones cambiadas: menu actualizado")
        return

    if proc is not None:
        detail = (proc.stderr or proc.stdout).strip()
        log(f"{SERVICE} fallo: {detail}")
    if HELPER.is_file():
        try:
            fallback = subprocess.run(
                [str(HELPER)],
                text=True,
                capture_output=True,
                timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            log(f"tampoco se pudo ejecutar el helper: {exc}")
            return
        if fallback.returncode == 0:
            log("aplicaciones cambiadas: menu actualizado (helper directo)")
        else:
            detail = (fallback.stderr or fallback.stdout).strip()
            log(f"el helper fallo: {detail}")


def main() -> int:
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    baseline = snapshot()
    dirs = ", ".join(str(path) for path in watched_dirs())
    log(f"demonio iniciado; vigilando: {dirs or '(sin directorios)'}")

    pending = None
    changed_at = 0.0
    while _running:
        current = snapshot()
        if current == baseline:
            pending = None
        elif current != pending:
            pending = current
            changed_at = time.monotonic()
        elif time.monotonic() - changed_at >= DEBOUNCE:
            apply_changes()
            baseline = snapshot()
            pending = None
        time.sleep(POLL_INTERVAL)

    log("demonio detenido")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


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


# ---------------------------------------------------------------------------
# Migración de la configuración
# ---------------------------------------------------------------------------


def migrate_conf() -> bool:
    """Actualiza reglas antiguas por defecto conservando el resto.

    Solo toca valores que coinciden exactamente con los antiguos valores
    por defecto. Si el usuario los cambió, se respetan tal cual.
    """
    if not CONF.is_file():
        return False

    original = CONF.read_text(encoding="utf-8", errors="replace")
    out: list[str] = []
    changed = False

    for raw in original.splitlines():
        line = raw.split("#", 1)[0].strip()
        if line and "=" in line:
            key, value = (part.strip() for part in line.split("=", 1))
            upper = key.upper()
            if upper == "AUTO_ORDER":
                parsed = value.replace(",", " ").replace(";", " ").split()
                if parsed in (OLD_AUTO_ORDER, V2_AUTO_ORDER):
                    out.append(f"AUTO_ORDER = {NEW_AUTO_ORDER}")
                    changed = True
                    continue
            if key in STALE_OVERRIDES and value == STALE_OVERRIDES[key]:
                changed = True
                continue
        out.append(raw)

    if not changed:
        return False

    backup = CONF.parent / (CONF.name + ".bak")
    backup.write_text(original, encoding="utf-8")
    CONF.write_text("\n".join(out).rstrip("\n") + "\n", encoding="utf-8")
    return True


# ---------------------------------------------------------------------------
# Verificación
# ---------------------------------------------------------------------------


def verify() -> list[str]:
    problems: list[str] = []

    if not HELPER.is_file():
        problems.append(f"no se instaló el helper: {HELPER}")
    if not DAEMON.is_file():
        problems.append(f"no se instaló el demonio vigía: {DAEMON}")
    if not DAEMON_SERVICE.is_file():
        problems.append(f"no se creó la unidad del demonio: {DAEMON_SERVICE}")
    if not MENU_MERGE.is_file():
        problems.append(f"no se generó el menú: {MENU_MERGE}")
    if not AGENT_ICON.is_file():
        problems.append(f"no se generó el icono: {AGENT_ICON}")

    if not CONF.is_file():
        problems.append("no existe el archivo de configuración")
        return problems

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


def install() -> int:
    print("== Instalador de kde-app-categories ==\n")

    if os.geteuid() == 0:
        print("[x] No ejecutes esto como root: son ajustes de tu usuario.")
        print("    Vuelve a lanzarlo con tu usuario normal.")
        return 1

    # 1. Helper y demonio vigía
    if write(HELPER, HELPER_SRC, 0o755):
        print(f"[ok] Helper instalado: {HELPER}")
    else:
        print(f"[ok] Helper ya estaba al día: {HELPER}")

    if write(DAEMON, DAEMON_SRC, 0o755):
        print(f"[ok] Demonio vigía instalado: {DAEMON}")
    else:
        print(f"[ok] Demonio vigía ya estaba al día: {DAEMON}")

    # 2. Configuración (nunca se pisa la del usuario)
    if CONF.exists():
        if migrate_conf():
            print(f"[ok] Configuración migrada (copia en {CONF.name}.bak)")
        else:
            print(f"[ok] Configuración existente, se respeta: {CONF}")
    else:
        write(CONF, DEFAULT_CONF)
        print(f"[ok] Configuración creada: {CONF}")

    # 3. Unidades systemd de usuario
    MENU_MERGE_DIR.mkdir(parents=True, exist_ok=True)
    (XDG_DATA / "applications").mkdir(parents=True, exist_ok=True)

    # Retirar el antiguo vigilante .path: el demonio persistente lo sustituye.
    legacy_path = LEGACY_PATH_UNIT.exists()
    if legacy_path and user_systemd_available():
        run(["systemctl", "--user", "disable", "--now",
             LEGACY_PATH_UNIT.name], check=False)
    if legacy_path:
        LEGACY_PATH_UNIT.unlink()
        print(f"[ok] Vigilante .path antiguo retirado: {LEGACY_PATH_UNIT.name}")

    write(SERVICE, SERVICE_UNIT)
    write(DAEMON_SERVICE, DAEMON_UNIT)
    print(f"[ok] Unidades systemd: {SERVICE.name}, {DAEMON_SERVICE.name}")

    # 4. Activar y aplicar ahora
    if user_systemd_available():
        try:
            run(["systemctl", "--user", "daemon-reload"])
            if legacy_path:
                run(["systemctl", "--user", "stop",
                     LEGACY_PATH_UNIT.name], check=False)
            run(["systemctl", "--user", "enable", SERVICE.name])
            # Aplicar una vez de forma síncrona antes de arrancar el demonio.
            run(["systemctl", "--user", "restart", SERVICE.name])
            run(["systemctl", "--user", "enable", DAEMON_SERVICE.name])
            run(["systemctl", "--user", "restart", DAEMON_SERVICE.name])
            print("[ok] Servicio y demonio vigía habilitados y aplicados")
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
        print("[ok] Verificado: helper, demonio, menú, icono y overrides del .conf.")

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
Listo. El menú de KDE queda organizado así:
  - Agentes: OpenCode, GitHub Copilot, Antigravity, OpenHands, Hex, Handy...
  - Desarrollo > Editores e IDEs, Control de versiones, Desarrollo web,
    Bases de datos, Contenedores, Herramientas de desarrollo
  - Internet > Navegadores, Mensajería, Correo, Descargas, Nube, Red remota
  - Multimedia, Gráficos, Oficina, Juegos y Ayuda
  - Sistema > Configuración, Información, Monitorización, Terminales,
    Archivos, Paquetes, Seguridad y Discos
  - Utilidades > Virtualización, AppImage, Compresores, Capturas,
    Calculadoras, Accesorios y Accesibilidad
  - Los editores de texto viven en Desarrollo; Kate, por ser de KDE,
    va en Utilidades > Accesorios
  - Las apps de IA viven en Agentes, con icono de robot

A partir de ahora:
  - al iniciar sesión se re-aplica solo (unidad .service)
  - al instalar/actualizar apps se re-aplica solo (demonio vigía)
  - para revisar la clasificación: `kde-app-categories --list`
  - para ver el catálogo:          `kde-app-categories --catalog`
  - para detectar duplicados:      `kde-app-categories --audit`

Si el menú no cambia al momento:
  systemctl --user restart plasma-plasmashell
"""
    )
    return 0


# ---------------------------------------------------------------------------
# Interfaz gráfica
# ---------------------------------------------------------------------------


def _load_qt():
    """Carga PySide6 o PyQt6, el mismo stack del resto de programas."""
    try:
        from PySide6 import QtCore, QtGui, QtWidgets
        return QtCore, QtGui, QtWidgets
    except ImportError:
        pass
    try:
        from PyQt6 import QtCore, QtGui, QtWidgets
        return QtCore, QtGui, QtWidgets
    except ImportError as exc:
        raise RuntimeError(
            "Falta PySide6 o PyQt6 para abrir la ventana.\n"
            "Instálalo con: sudo zypper install python3-PySide6\n"
            "o ejecuta el instalador en modo consola con --cli."
        ) from exc


def _display_available() -> bool:
    return bool(
        os.environ.get("QT_QPA_PLATFORM")
        or os.environ.get("WAYLAND_DISPLAY")
        or os.environ.get("DISPLAY")
    )


def _create_gui_window(app):
    QtCore, QtGui, QtWidgets = _load_qt()

    # Texto secundario legible tanto en temas claros como oscuros: mezcla el
    # color de texto de la paleta con el fondo en vez de usar palette(mid),
    # que en modo oscuro queda demasiado apagado.
    palette = app.palette()
    text_color = palette.color(QtGui.QPalette.ColorRole.WindowText)
    bg_color = palette.color(QtGui.QPalette.ColorRole.Window)

    def blend(fg, bg, ratio):
        r = round(fg.red() * ratio + bg.red() * (1 - ratio))
        g = round(fg.green() * ratio + bg.green() * (1 - ratio))
        b = round(fg.blue() * ratio + bg.blue() * (1 - ratio))
        return QtGui.QColor(r, g, b)

    muted = blend(text_color, bg_color, 0.72)
    muted_css = f"color: rgb({muted.red()}, {muted.green()}, {muted.blue()});"
    dark = bg_color.lightness() < 128
    error_color = "#ff7b80" if dark else "#c62828"

    class Spinner(QtWidgets.QWidget):
        """Indicador circular animado."""

        def __init__(self):
            super().__init__()
            self.setFixedSize(34, 34)
            self._angle = 0
            self._timer = QtCore.QTimer(self)
            self._timer.setInterval(30)
            self._timer.timeout.connect(self._advance)

        def start(self):
            self._angle = 0
            self._timer.start()
            self.update()

        def stop(self):
            self._timer.stop()

        def _advance(self):
            self._angle = (self._angle + 12) % 360
            self.update()

        def paintEvent(self, event):
            painter = QtGui.QPainter(self)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            rect = QtCore.QRectF(5.0, 5.0, self.width() - 10.0,
                                 self.height() - 10.0)

            track = QtGui.QPen(QtGui.QColor(128, 128, 128, 70))
            track.setWidthF(3.5)
            track.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
            painter.setPen(track)
            painter.drawEllipse(rect)

            pen = QtGui.QPen(QtGui.QColor("#3daee9"))
            pen.setWidthF(3.5)
            pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawArc(rect, int(-self._angle * 16),
                            int(-105 * 16))

    class ResultIcon(QtWidgets.QWidget):
        """Tick verde de éxito o aspa roja de error."""

        def __init__(self):
            super().__init__()
            self.setFixedSize(34, 34)
            self._ok = True

        def set_ok(self, ok: bool):
            self._ok = ok
            self.update()

        def paintEvent(self, event):
            painter = QtGui.QPainter(self)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            color = QtGui.QColor("#2eb85c" if self._ok else "#e5484d")
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(QtCore.QRectF(3.0, 3.0, 28.0, 28.0))

            pen = QtGui.QPen(QtGui.QColor("#ffffff"))
            pen.setWidthF(3.5)
            pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            w = float(self.width())
            h = float(self.height())
            if self._ok:
                path = QtGui.QPainterPath()
                path.moveTo(w * 0.29, h * 0.52)
                path.lineTo(w * 0.43, h * 0.66)
                path.lineTo(w * 0.72, h * 0.35)
                painter.drawPath(path)
            else:
                painter.drawLine(QtCore.QPointF(w * 0.35, h * 0.35),
                                 QtCore.QPointF(w * 0.65, h * 0.65))
                painter.drawLine(QtCore.QPointF(w * 0.65, h * 0.35),
                                 QtCore.QPointF(w * 0.35, h * 0.65))

    class Window(QtWidgets.QWidget):
        def __init__(self):
            super().__init__()
            self.busy = False
            self._output: list[str] = []
            self._ok = True
            self._result_pending = False
            self._elapsed = QtCore.QElapsedTimer()

            self.proc = QtCore.QProcess(self)
            self.proc.setProcessChannelMode(
                QtCore.QProcess.ProcessChannelMode.MergedChannels)
            self.proc.readyReadStandardOutput.connect(self._read_output)
            self.proc.finished.connect(self._on_finished)
            self.proc.errorOccurred.connect(self._on_error)

            self.setWindowTitle("Aplicar cambios al menú de aplicaciones")
            self.setWindowIcon(QtGui.QIcon.fromTheme(
                "preferences-desktop-menu"))
            self.setMinimumWidth(460)
            self.resize(460, 238)

            root = QtWidgets.QVBoxLayout(self)
            root.setContentsMargins(26, 24, 26, 20)
            root.setSpacing(10)

            title = QtWidgets.QLabel(
                "Aplicar cambios al menú de aplicaciones")
            title.setWordWrap(True)
            title.setStyleSheet(
                "font-size: 17px; font-weight: 600;")
            root.addWidget(title)

            subtitle = QtWidgets.QLabel(
                "Organiza las aplicaciones instaladas en el menú de "
                "KDE Plasma.")
            subtitle.setWordWrap(True)
            subtitle.setStyleSheet(muted_css)
            root.addWidget(subtitle)

            status_row = QtWidgets.QHBoxLayout()
            status_row.setContentsMargins(0, 8, 0, 6)
            status_row.setSpacing(10)

            icon_slot = QtWidgets.QWidget()
            icon_slot.setFixedSize(34, 34)
            slot_layout = QtWidgets.QVBoxLayout(icon_slot)
            slot_layout.setContentsMargins(0, 0, 0, 0)
            slot_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            self.spinner = Spinner()
            self.result_icon = ResultIcon()
            self.spinner.hide()
            self.result_icon.hide()
            slot_layout.addWidget(self.spinner)
            slot_layout.addWidget(self.result_icon)
            status_row.addWidget(icon_slot)

            self.status_label = QtWidgets.QLabel(
                "Pulsa «Iniciar» para aplicar los cambios.")
            self.status_label.setWordWrap(True)
            self.status_label.setStyleSheet(muted_css)
            status_row.addWidget(self.status_label, 1)
            root.addLayout(status_row)

            self.details = QtWidgets.QPlainTextEdit()
            self.details.setReadOnly(True)
            self.details.setMaximumHeight(130)
            self.details.setStyleSheet(
                "font-family: monospace; font-size: 11px;")
            self.details.hide()
            root.addWidget(self.details)

            root.addStretch(1)

            buttons = QtWidgets.QHBoxLayout()
            buttons.setSpacing(8)
            buttons.addStretch(1)

            self.btn_details = QtWidgets.QPushButton("Ver detalles")
            self.btn_details.clicked.connect(self._toggle_details)
            self.btn_details.hide()
            buttons.addWidget(self.btn_details)

            self.btn_start = QtWidgets.QPushButton("Iniciar")
            self.btn_start.setDefault(True)
            self.btn_start.setMinimumWidth(96)
            self.btn_start.clicked.connect(self.start)
            buttons.addWidget(self.btn_start)

            self.btn_close = QtWidgets.QPushButton("Cerrar")
            self.btn_close.setMinimumWidth(96)
            self.btn_close.clicked.connect(self.close)
            self.btn_close.hide()
            buttons.addWidget(self.btn_close)

            root.addLayout(buttons)

            self.adjustSize()
            screen = app.primaryScreen()
            if screen:
                frame = self.frameGeometry()
                frame.moveCenter(screen.availableGeometry().center())
                self.move(frame.topLeft())

        def start(self):
            if self.busy:
                return
            self.busy = True
            self._output = []
            self._ok = True
            self._result_pending = False
            self._elapsed.start()

            self.btn_start.hide()
            self.btn_details.hide()
            self.btn_close.hide()
            self.details.hide()
            self.result_icon.hide()
            self.spinner.show()
            self.spinner.start()
            self.status_label.setText(
                "Aplicando cambios al menú de aplicaciones…")
            self.status_label.setStyleSheet("font-weight: 600;")
            self.adjustSize()

            self.proc.start(
                sys.executable,
                [str(Path(__file__).resolve()), "--install-now"],
            )

        def _read_output(self):
            raw = self.proc.readAllStandardOutput()
            try:
                chunk = bytes(raw).decode("utf-8", "replace")
            except Exception:
                chunk = str(raw)
            if chunk:
                self._output.append(chunk)

        def _on_finished(self, code, status=None):
            ok = code == 0
            if status is not None:
                ok = ok and (
                    status == QtCore.QProcess.ExitStatus.NormalExit)
            self._schedule_result(ok, code)

        def _on_error(self, error):
            if error == QtCore.QProcess.ProcessError.FailedToStart:
                if not self._output:
                    self._output.append(
                        "No se pudo iniciar el proceso del instalador.")
                self._schedule_result(False, 127)

        def _schedule_result(self, ok: bool, code: int):
            if self._result_pending or not self.busy:
                return
            self._result_pending = True
            self._ok = ok
            self._exit_code = code
            remaining = max(0, 700 - self._elapsed.elapsed())
            QtCore.QTimer.singleShot(remaining, self._show_result)

        def _show_result(self):
            self.busy = False
            self._result_pending = False
            self.spinner.stop()
            self.spinner.hide()
            self.result_icon.set_ok(self._ok)
            self.result_icon.show()

            if self._ok:
                self.status_label.setText(
                    "Cambios aplicados correctamente")
                self.status_label.setStyleSheet("font-weight: 600;")
                self.btn_details.hide()
                self.details.hide()
                self.btn_close.setDefault(True)
                self.btn_close.setFocus()
            else:
                self.status_label.setText(
                    "No se pudieron aplicar los cambios")
                self.status_label.setStyleSheet(
                    f"font-weight: 600; color: {error_color};")
                details = "".join(self._output).strip()
                if not details:
                    details = f"El proceso terminó con código {self._exit_code}."
                self.details.setPlainText(details)
                self.btn_details.setText("Ver detalles")
                self.btn_details.show()
                self.btn_close.setDefault(True)
                self.btn_close.setFocus()

            self.btn_close.show()
            self.adjustSize()

        def _toggle_details(self):
            visible = not self.details.isVisible()
            self.details.setVisible(visible)
            self.btn_details.setText(
                "Ocultar detalles" if visible else "Ver detalles")
            self.adjustSize()

        def closeEvent(self, event):
            if self.busy:
                event.ignore()
                return
            event.accept()

    return Window()


def run_gui() -> int:
    QtCore, QtGui, QtWidgets = _load_qt()
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([sys.argv[0]])
    window = _create_gui_window(app)
    window.show()
    return app.exec()


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    if "-h" in args or "--help" in args:
        print(__doc__)
        return 0

    # Proceso interno lanzado por la ventana (o por quien pida consola).
    if "--install-now" in args:
        return install()

    if "--cli" in args or "--no-gui" in args:
        return install()

    if os.geteuid() == 0:
        print("[x] No ejecutes esto como root: son ajustes de tu usuario.")
        print("    Vuelve a lanzarlo con tu usuario normal.")
        return 1

    if "--gui" in args or _display_available():
        try:
            return run_gui()
        except RuntimeError as exc:
            print(f"[!] {exc}")
            if "--gui" in args:
                return 1
            # Sin Qt o sin escritorio, sigue en consola.
    return install()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nCancelado.")
        sys.exit(130)
