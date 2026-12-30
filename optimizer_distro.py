#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Optimizador del sistema
=======================

Aplicación independiente para preparar y optimizar una distribución recién
instalada. Reúne en una sola ventana las tareas que antes estaban repartidas
entre las postinstalaciones de Debian y Fedora, y añade soporte para Arch Linux
y openSUSE.

Qué hace
--------
  - Repositorios complementarios sin modificar los configurados:
      * Debian/Ubuntu: si faltan componentes, añade un archivo APT aparte
        con la suite y el mirror oficiales que ya uses (adaptado a tu versión:
        Debian 11 no tiene non-free-firmware; Debian 12/13/Testing sí).
      * Fedora: instala RPM Fusion Free y Nonfree para tu versión.
      * Arch: comprueba [extra] (y opcionalmente [multilib]) sin tocar
        /etc/pacman.conf.
      * openSUSE: añade Packman para tu versión solo si no existe; no habilita,
        deshabilita ni elimina repositorios existentes.
  - Optimización del gestor de paquetes:
      * APT: descargas en paralelo, reintentos y caché.
      * DNF: descargas en paralelo y selección de mirror (DNF4).
      * pacman: solo informa; no modifica /etc/pacman.conf ni mirrorlist.
      * Zypper: conexiones concurrentes y reintentos.
  - Los mirrors se miden en modo solo lectura: nunca se reescriben las fuentes
    de APT ni /etc/pacman.d/mirrorlist.
  - Códecs de audio y vídeo (FFmpeg, GStreamer, MP3, VA-API/VDPAU).
  - Componentes básicos del escritorio: instala wl-clipboard (wl-copy) y
    pipewire-alsa si faltan, y deja las carpetas de usuario con permisos
    seguros (sin escritura para grupo u otros).
  - Copias de seguridad de todos los ficheros de configuración que se tocan en
    /var/backups/system-optimizer/<fecha>/...

La interfaz se ejecuta SIN privilegios. No se ejecuta nada hasta pulsar el
botón «Iniciar». Solo la ejecución real se lanza con pkexec ejecutando este
mismo script en modo "--root-run". El modo simulación ("--dry-run") no modifica
nada y no pide contraseña.

Dependencias
------------
  - Python 3.8 o superior.
  - PySide6 o PyQt6 para la interfaz gráfica.
  - pkexec/polkit para la ejecución con privilegios.

Modos de línea de comandos
--------------------------
  --detect            Muestra el sistema detectado y los pasos disponibles.
  --list              Lista los pasos aplicables a esta distribución.
  --check             Comprueba dependencias y el entorno.
  --self-test         Ejecuta pruebas internas de los parsers.
  --root-run ...      Uso interno desde pkexec.
  --dry-run           Con --root-run, simula sin cambiar el sistema.
"""

import argparse
import concurrent.futures
import getpass
import glob
import os
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime

SCRIPT_PATH = os.path.abspath(__file__)
BACKUP_ROOT = "/var/backups/system-optimizer"
DRY_RUN = False

ALL_FAMILIES = ("debian", "ubuntu", "fedora", "arch", "suse")
FAMILY_LABELS = {
    "debian": "Debian",
    "ubuntu": "Ubuntu",
    "fedora": "Fedora",
    "arch": "Arch Linux",
    "suse": "openSUSE",
    "unknown": "Desconocida",
}

DEBIAN_COMPONENTS = ("main", "contrib", "non-free", "non-free-firmware")
UBUNTU_COMPONENTS = ("main", "restricted", "universe", "multiverse")
COMPLEMENTARY_APT_FILE = (
    "/etc/apt/sources.list.d/optimizador-complementarios.sources"
)


# --------------------------------------------------------------------------
#  Utilidades generales
# --------------------------------------------------------------------------
def os_release():
    data = {}
    for path in ("/etc/os-release", "/usr/lib/os-release"):
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, value = line.split("=", 1)
                    data[key] = value.strip().strip('"').strip("'")
        except OSError:
            pass
        break
    return data


def detect_family(info=None):
    info = info or os_release()
    distro_id = (info.get("ID") or "").lower()
    like = (info.get("ID_LIKE") or "").lower().split()

    if distro_id in ("ubuntu", "linuxmint", "pop", "elementary", "zorin",
                     "neon", "kde-neon") or "ubuntu" in like:
        return "ubuntu"
    if distro_id in ("debian", "kali", "raspbian", "mx", "antix") \
            or "debian" in like:
        return "debian"
    if distro_id in ("fedora", "nobara", "ultramarine") or \
            ("fedora" in like and distro_id not in
             ("rhel", "centos", "rocky", "almalinux", "ol", "amzn")):
        return "fedora"
    if distro_id in ("arch", "manjaro", "endeavouros", "garuda", "artix") \
            or "arch" in like:
        return "arch"
    if distro_id.startswith(("opensuse", "suse")) or "suse" in like:
        return "suse"
    return "unknown"


FAMILY = detect_family()


def distro_id():
    return (os_release().get("ID") or "").lower()


def distro_version():
    return os_release().get("VERSION_ID") or os_release().get("VERSION") or ""


def distro_pretty():
    info = os_release()
    return info.get("PRETTY_NAME") or info.get("NAME") or "Linux"


def pkg_manager():
    if FAMILY in ("debian", "ubuntu"):
        return shutil.which("apt-get")
    if FAMILY == "fedora":
        return shutil.which("dnf")
    if FAMILY == "arch":
        return shutil.which("pacman")
    if FAMILY == "suse":
        return shutil.which("zypper")
    return None


def kernel_release():
    return os.uname().release


def secure_boot_enabled():
    if shutil.which("mokutil"):
        code, out = run(["mokutil", "--sb-state"], timeout=10)
        low = out.lower()
        if code == 0 and "enabled" in low:
            return True
        if code == 0 and "disabled" in low:
            return False
    try:
        folder = "/sys/firmware/efi/efivars"
        for name in os.listdir(folder):
            if not name.startswith("SecureBoot-"):
                continue
            with open(os.path.join(folder, name), "rb") as fh:
                data = fh.read()
            return len(data) > 4 and data[4] == 1
    except (OSError, PermissionError):
        pass
    return False


def read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def say(msg=""):
    print(msg, flush=True)


def warn(msg):
    say("[AVISO] " + msg)


def _env(lang_c=True):
    env = os.environ.copy()
    if lang_c:
        env["LC_ALL"] = "C"
        env["LANG"] = "C"
    return env


def apt_env():
    env = _env()
    env["DEBIAN_FRONTEND"] = "noninteractive"
    env["APT_LISTCHANGES_FRONTEND"] = "none"
    return env


def run(cmd, env=None, timeout=60):
    """Ejecuta un comando de solo lectura y devuelve (código, salida)."""
    full_env = _env()
    if env:
        full_env.update(env)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              env=full_env, timeout=timeout)
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except FileNotFoundError:
        return 127, "No se encontró el comando: %s" % cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "Tiempo de espera agotado: %s" % " ".join(cmd)


def stream(cmd, env=None, ok_codes=(0,), timeout=None):
    """Ejecuta un comando mostrando su salida en tiempo real."""
    say("$ " + shlex.join(cmd))
    if DRY_RUN:
        return
    full_env = _env()
    if env:
        full_env.update(env)
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            env=full_env, bufsize=1)
    except FileNotFoundError:
        raise RuntimeError("No se encontró el comando «%s»." % cmd[0])
    except OSError as exc:
        raise RuntimeError("No se pudo ejecutar «%s»: %s" % (cmd[0], exc))
    try:
        if proc.stdout is not None:
            for line in proc.stdout:
                say(line.rstrip("\r\n"))
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise RuntimeError("Tiempo de espera agotado: %s" % shlex.join(cmd))
    if code not in ok_codes:
        raise RuntimeError("«%s» terminó con código %d."
                           % (shlex.join(cmd), code))


def _write_file(path, content):
    """Escribe de forma atómica, siguiendo el destino si es un enlace."""
    target = os.path.realpath(path)
    folder = os.path.dirname(target)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = target + ".tmp-optimizador"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(content)
    if os.path.exists(target):
        try:
            shutil.copymode(target, tmp)
        except OSError:
            pass
    os.replace(tmp, target)


def backup(path, stamp):
    if not os.path.exists(path):
        return None
    dest = os.path.join(BACKUP_ROOT, stamp, path.lstrip("/"))
    if DRY_RUN:
        say("[simulación] Copiaría %s a %s" % (path, dest))
        return None
    try:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy2(path, dest)
        say("Copia de seguridad: %s -> %s" % (path, dest))
        return dest
    except OSError as exc:
        raise RuntimeError("No se pudo hacer copia de seguridad de %s: %s"
                           % (path, exc))


def write_conf(path, content, stamp):
    if read_text(path) == content:
        say("%s ya estaba actualizado." % path)
        return
    if DRY_RUN:
        say("[simulación] Escribiría %s (%d bytes)." % (path, len(content)))
        return
    backup(path, stamp)
    _write_file(path, content)
    say("Configuración escrita en %s" % path)


def restore_backup(path, backup_path):
    if DRY_RUN or not backup_path or not os.path.exists(backup_path):
        return
    try:
        shutil.copy2(backup_path, os.path.realpath(path))
        say("Restaurado %s desde %s" % (path, backup_path))
    except OSError as exc:
        warn("No se pudo restaurar %s: %s" % (path, exc))


def reboot_hint():
    if DRY_RUN:
        return
    if os.path.exists("/var/run/reboot-required"):
        say("Se recomienda reiniciar el equipo para aplicar los cambios.")
    elif FAMILY == "suse":
        code, _ = run(["zypper", "--non-interactive", "needs-rebooting"],
                      timeout=30)
        if code == 102:
            say("Se recomienda reiniciar el equipo para aplicar los cambios.")
    elif FAMILY == "fedora":
        code, _ = run(["dnf", "needs-restarting", "-r"], timeout=60)
        if code == 1:
            say("Se recomienda reiniciar el equipo para aplicar los cambios.")


# --------------------------------------------------------------------------
#  APT: fuentes, componentes y selección de mirror
# --------------------------------------------------------------------------
def apt_source_files():
    files = []
    path = "/etc/apt/sources.list"
    if os.path.isfile(path) and os.path.getsize(path) > 0:
        files.append(path)
    folder = "/etc/apt/sources.list.d"
    if os.path.isdir(folder):
        for name in sorted(os.listdir(folder)):
            if name.endswith((".list", ".sources")):
                files.append(os.path.join(folder, name))
    return files


_DEBIAN_ARCHIVE_HOST_RE = re.compile(
    r"^(?:deb|ftp\d*(?:\.[a-z]{2})?)\.debian\.org$")


def _apt_url_parts(token):
    """Analiza una URL de APT sin dejar que el userinfo engañe al host."""
    token = (token or "").strip()
    if not token or any(char.isspace() for char in token):
        return None
    try:
        parsed = urllib.parse.urlsplit(token)
        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https", "ftp"):
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        host = (parsed.hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    if not host:
        return None
    return parsed, scheme, host


def _is_official_uri(token, family):
    """Solo acepta hosts oficiales reales de Debian o Ubuntu."""
    parts = _apt_url_parts(token)
    if not parts:
        return False
    _, _, host = parts
    if family == "ubuntu":
        return host == "ubuntu.com" or host.endswith(".ubuntu.com")
    if family == "debian":
        return (host == "security.debian.org"
                or bool(_DEBIAN_ARCHIVE_HOST_RE.match(host)))
    return False


def _is_debian_security_uri(token):
    parts = _apt_url_parts(token)
    if not parts:
        return False
    parsed, _, host = parts
    if host == "security.debian.org":
        return True
    if host == "deb.debian.org" or _DEBIAN_ARCHIVE_HOST_RE.match(host):
        path = parsed.path or ""
        return path == "/debian-security" \
            or path.startswith("/debian-security/")
    return False


def _is_security_suite(suite):
    return suite.lower().endswith("-security")


def _deb822_enabled(value):
    return value.strip().lower() not in ("no", "false", "0")


def _is_rewritable_apt_uri(token, family):
    """Indica si el URI pertenece a un mirror oficial que sí se puede cambiar."""
    parts = _apt_url_parts(token)
    if not parts:
        return False
    parsed, scheme, host = parts
    if scheme not in ("http", "https"):
        return False
    path = parsed.path or ""
    if family == "debian":
        if not _DEBIAN_ARCHIVE_HOST_RE.match(host):
            return False
        return path == "/debian" or path.startswith("/debian/")
    if family == "ubuntu":
        if not (host == "archive.ubuntu.com"
                or host.endswith(".archive.ubuntu.com")):
            return False
        return path == "/ubuntu" or path.startswith("/ubuntu/")
    return False


def _parse_apt_list_line(line):
    """Devuelve (tipo, índice_uri, tokens) para una entrada activa."""
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "#" in stripped:
        return None
    tokens = stripped.split()
    if not tokens or tokens[0] not in ("deb", "deb-src"):
        return None
    index = 1
    if index < len(tokens) and tokens[index].startswith("["):
        while index < len(tokens) and not tokens[index].endswith("]"):
            index += 1
        index += 1
    if index >= len(tokens):
        return None
    return tokens[0], index, tokens


def _fold_deb822(lines):
    fields = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith((" ", "\t")):
            i += 1
            continue
        match = re.match(r"^([A-Za-z-]+):\s*(.*)$", line)
        if not match:
            i += 1
            continue
        key = match.group(1).lower()
        value = match.group(2).strip()
        start = i
        i += 1
        while i < len(lines) and lines[i].startswith((" ", "\t")):
            value += " " + lines[i].strip()
            i += 1
        fields.append([key, value, start, i])
    return fields


def _apt_entries_from_text(path, text):
    """Entradas APT activas de tipo deb (solo lectura)."""
    entries = []
    if path.endswith(".sources"):
        for fields in _iter_deb822_entries(text):
            if not _deb822_enabled(fields.get("enabled", "yes")):
                continue
            types = fields.get("types", "deb").lower().split()
            if "deb" not in types:
                continue
            entries.append({
                "uris": fields.get("uris", "").split(),
                "suites": fields.get("suites", "").split(),
                "components": fields.get("components", "").split(),
            })
        return entries
    for line in text.splitlines():
        parsed = _parse_apt_list_line(line)
        if not parsed:
            continue
        kind, uri_index, tokens = parsed
        if kind != "deb" or len(tokens) <= uri_index + 1:
            continue
        entries.append({
            "uris": [tokens[uri_index]],
            "suites": [tokens[uri_index + 1]],
            "components": tokens[uri_index + 2:],
        })
    return entries


def debian_components_for_distro(suite=None, family=None):
    info = os_release()
    is_ubuntu = (family == "ubuntu" or distro_id() == "ubuntu"
                 or "ubuntu" in (info.get("ID_LIKE") or "").lower().split())
    if is_ubuntu:
        return UBUNTU_COMPONENTS, True
    token = (suite or "").lower().split("-")[0]
    release = token or (info.get("VERSION_CODENAME") or "").lower()
    version = "" if token else (info.get("VERSION_ID") or "")
    old_release = release in ("stretch", "buster", "bullseye")
    if not old_release and version:
        match = re.match(r"(\d+)", version)
        if match and int(match.group(1)) <= 11:
            old_release = True
    if old_release:
        # «non-free-firmware» existe desde Debian 12 (bookworm); en
        # versiones anteriores el firmware sigue dentro de non-free.
        return tuple(item for item in DEBIAN_COMPONENTS
                     if item != "non-free-firmware"), False
    return DEBIAN_COMPONENTS, False


def _default_apt_mirror(family):
    if family == "debian":
        return "http://deb.debian.org/debian"
    return "http://archive.ubuntu.com/ubuntu"


def _os_release_suite(family):
    info = os_release()
    if family == "ubuntu":
        codename = (info.get("UBUNTU_CODENAME")
                    or info.get("VERSION_CODENAME") or "").strip()
    else:
        codename = (info.get("VERSION_CODENAME")
                    or info.get("UBUNTU_CODENAME") or "").strip()
    if codename:
        return codename
    if family == "debian":
        version = (info.get("VERSION_ID") or "").strip()
        return {"11": "bullseye", "12": "bookworm", "13": "trixie"}.get(
            version, "")
    return ""


def plan_debian_complementary(family, sources=None):
    """Calcula (sin escribir nada) el archivo APT complementario necesario.

    ``sources`` es una lista de ``(ruta, texto)``; por defecto se leen las
    fuentes reales de APT en modo solo lectura. Devuelve None si los
    repositorios configurados ya tienen todos los componentes, o un dict con
    ``uri``, ``suite`` y ``components`` (solo los que faltan).
    """
    if sources is None:
        sources = [(path, read_text(path)) for path in apt_source_files()]
    entries = []
    for path, text in sources:
        entries.extend(_apt_entries_from_text(path, text))
    official = []
    for entry in entries:
        if entry["uris"] and all(
                _is_official_uri(uri, family) for uri in entry["uris"]):
            official.append(entry)

    mirror = None
    suite = None
    for entry in official:
        uri = next((item for item in entry["uris"]
                    if _is_official_uri(item, family)), None)
        if not uri:
            continue
        if family == "debian" and _is_debian_security_uri(uri):
            continue
        for candidate in entry["suites"]:
            if not candidate or _is_security_suite(candidate):
                continue
            if mirror is None:
                mirror = uri.rstrip("/")
            suite = candidate
            break
        if suite:
            break

    if not suite:
        suite = _os_release_suite(family)
        if not suite:
            return None
    if not mirror:
        mirror = _default_apt_mirror(family)

    wanted, is_ubuntu = debian_components_for_distro(suite, family)
    if family == "ubuntu":
        wanted = UBUNTU_COMPONENTS
    present = set()
    for entry in official:
        if suite not in entry["suites"]:
            continue
        present.update(entry["components"])
    missing = [item for item in wanted if item not in present]
    if not missing:
        return None
    return {
        "family": family,
        "uri": mirror,
        "suite": suite,
        "components": tuple(missing),
    }


def build_debian_complementary_text(plan):
    return (
        "# Repositorios complementarios generados por Optimizador del sistema.\n"
        "# No se modifica ningún archivo de repositorios existente.\n"
        "Types: deb\n"
        "URIs: %s\n"
        "Suites: %s\n"
        "Components: %s\n" % (
            plan["uri"], plan["suite"], " ".join(plan["components"]))
    )


def enable_debian_components(stamp):
    """Añade un archivo APT complementario sin tocar los existentes."""
    family = "ubuntu" if debian_components_for_distro()[1] else "debian"
    plan = plan_debian_complementary(family)
    if not plan:
        say("Los repositorios configurados ya tienen los componentes "
            "necesarios; no se modifica nada.")
        return []
    content = build_debian_complementary_text(plan)
    if read_text(COMPLEMENTARY_APT_FILE) == content:
        say("El repositorio complementario ya está configurado: %s"
            % COMPLEMENTARY_APT_FILE)
        return []
    if DRY_RUN:
        say("[simulación] Crearía %s con los componentes %s (suite %s)"
            % (COMPLEMENTARY_APT_FILE,
               " ".join(plan["components"]), plan["suite"]))
    else:
        backup(COMPLEMENTARY_APT_FILE, stamp)
        _write_file(COMPLEMENTARY_APT_FILE, content)
        say("Repositorio complementario creado en %s (componentes: %s)."
            % (COMPLEMENTARY_APT_FILE, " ".join(plan["components"])))
    return [COMPLEMENTARY_APT_FILE]


def _apt_error_urls(output):
    urls = []
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped.startswith(("Err:", "W:", "E:", "N:")):
            continue
        for url in re.findall(r"(?:https?|ftp)://[^\s'\"<>]+", stripped):
            urls.append(url.rstrip(".,;:)"))
    return urls


def _apt_third_party_only_failure(output, family):
    failed = _apt_error_urls(output)
    if family not in ("debian", "ubuntu") or not failed:
        return False
    return not any(_is_official_uri(url, family)
                   or _is_rewritable_apt_uri(url, family)
                   for url in failed)


def apt_update_report(family=None):
    if DRY_RUN:
        say("[simulación] Ejecutaría apt-get update")
        return 0
    family = family or FAMILY
    code, out = run(["apt-get", "update", "-y"], env=apt_env(),
                    timeout=900)
    for line in out.splitlines():
        if line.strip().startswith(("E:", "W:", "Err:", "N:", "Ign:")):
            say(line.rstrip())
    if code != 0:
        if _apt_third_party_only_failure(out, family):
            warn("Fallaron algunos repositorios de terceros, pero los "
                 "índices oficiales sí se actualizaron.")
            return 0
        warn("«apt-get update» terminó con errores (código %d)." % code)
    return code


def _iter_deb822_entries(text):
    for chunk in re.split(r"\n[ \t]*\n", text):
        fields = {field[0]: field[1]
                  for field in _fold_deb822(chunk.splitlines())}
        if fields:
            yield fields


def apt_main_suite(family):
    for path in apt_source_files():
        text = read_text(path)
        if path.endswith(".sources"):
            for fields in _iter_deb822_entries(text):
                if not _deb822_enabled(fields.get("enabled", "yes")):
                    continue
                types = fields.get("types", "deb").lower().split()
                if "deb" not in types and "deb-src" not in types:
                    continue
                uris = fields.get("uris", "").split()
                if not any(_is_rewritable_apt_uri(token, family)
                           for token in uris):
                    continue
                suites = [suite for suite in
                          fields.get("suites", "").split()
                          if not _is_security_suite(suite)]
                if suites:
                    return suites[0]
        else:
            for line in text.splitlines():
                parsed = _parse_apt_list_line(line)
                if not parsed:
                    continue
                _, uri_index, tokens = parsed
                if len(tokens) <= uri_index + 1:
                    continue
                if not _is_rewritable_apt_uri(tokens[uri_index], family):
                    continue
                suite = tokens[uri_index + 1]
                if _is_security_suite(suite):
                    continue
                return suite
    return None


def _rewrite_apt_uri(token, family, new_base):
    if not _is_rewritable_apt_uri(token, family):
        return token
    parsed, _, _ = _apt_url_parts(token)
    base_path = "/debian" if family == "debian" else "/ubuntu"
    tail = (parsed.path or "")[len(base_path):]
    rewritten = new_base.rstrip("/") + tail
    if parsed.query:
        rewritten += "?" + parsed.query
    if parsed.fragment:
        rewritten += "#" + parsed.fragment
    return rewritten


def apt_fastest_mirror_readonly(family, suite):
    """Mide mirrors oficiales y devuelve el más rápido sin escribir nada."""
    best = apt_fastest_mirror(family, suite)
    if best:
        say("El mirror más rápido medido es %s." % best)
        say("No se modifica la configuración de APT: se mantienen los "
            "repositorios que ya tienes configurados.")
    else:
        warn("No se pudo medir ningún mirror; se mantiene la configuración "
             "actual.")
    return best


def _locale_country():
    for variable in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(variable, "")
        match = re.match(r"^[a-z]{2}_([A-Z]{2})", value)
        if match:
            return match.group(1)
    for path in ("/etc/locale.conf", "/etc/default/locale"):
        match = re.search(r"LANG=[\"']?[a-z]{2}_([A-Z]{2})",
                          read_text(path))
        if match:
            return match.group(1)
    return None


def _http_get(url, timeout=15):
    request = urllib.request.Request(
        url, headers={"User-Agent": "optimizador-sistema/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read().decode("utf-8", "replace")
    except Exception:
        return ""


def _mirror_urls(family):
    urls = []
    if family == "ubuntu":
        country = _locale_country()
        if country:
            text = _http_get("http://mirrors.ubuntu.com/%s.txt" % country)
            urls += [line.strip() for line in text.splitlines()
                     if line.strip().startswith(("http://", "https://"))]
        if len(urls) < 3:
            text = _http_get("http://mirrors.ubuntu.com/mirrors.txt")
            urls += [line.strip() for line in text.splitlines()
                     if line.strip().startswith(("http://", "https://"))]
    else:
        text = _http_get("https://www.debian.org/mirror/list")
        if not text:
            text = _http_get("http://www.debian.org/mirror/list")
        urls += re.findall(
            r'href="(https?://(?:deb|ftp\d*(?:\.[a-z]{2})?)\.debian\.org'
            r'/debian)/?"', text)
        urls += ["http://deb.debian.org/debian",
                 "http://ftp.debian.org/debian"]

    seen = set()
    clean = []
    for url in urls:
        url = url.rstrip("/")
        if not url or url in seen:
            continue
        seen.add(url)
        clean.append(url)
    return clean[:60]


def _probe_mirror(url, suite, timeout=4):
    target = "%s/dists/%s/Release" % (url.rstrip("/"), suite)
    request = urllib.request.Request(
        target, headers={"User-Agent": "optimizador-sistema/1.0",
                         "Range": "bytes=0-32767"})
    start = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read(32768)
            if getattr(response, "status", 200) >= 400:
                return None
            return time.monotonic() - start
    except Exception:
        return None


def apt_fastest_mirror(family, suite):
    if not suite:
        return None
    urls = _mirror_urls(family)
    if not urls:
        return None
    say("[mirror] Probando %d servidores para la suite «%s»…"
        % (len(urls), suite))
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as executor:
        futures = {executor.submit(_probe_mirror, url, suite): url
                   for url in urls}
        for future in concurrent.futures.as_completed(futures):
            elapsed = future.result()
            if elapsed is not None:
                results.append((elapsed, futures[future]))
    results.sort()
    for elapsed, url in results[:5]:
        say("  %7.0f ms  %s" % (elapsed * 1000, url))
    if not results:
        return None
    return results[0][1]


# --------------------------------------------------------------------------
#  Configuración de gestores de paquetes
# --------------------------------------------------------------------------
APT_OPT_FILE = "/etc/apt/apt.conf.d/99-optimizacion"
APT_OPT_TEXT = """// Generado por Optimizador del sistema
Acquire::http::Pipeline-Depth "10";
Acquire::https::Pipeline-Depth "10";
Acquire::http::No-Cache "true";
Acquire::https::No-Cache "true";
Acquire::Retries "3";
Acquire::http::Timeout "20";
Acquire::https::Timeout "20";
Acquire::Queue-Mode "host";
APT::Install-Suggests "false";
"""


def _set_ini_value(text, section, key, value, sep="=", uncomment=False):
    lines = text.splitlines()
    header = "[%s]" % section
    out = []
    in_section = False
    found = False
    inserted = False

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_section and not found and not inserted:
                out.append("%s%s%s" % (key, sep, value))
                inserted = True
            in_section = (stripped == header)
            out.append(line)
            continue
        if in_section:
            target = stripped
            if uncomment and target.startswith("#"):
                target = target.lstrip("#").strip()
            if target and not target.startswith("#") and "=" in target:
                current = target.split("=", 1)[0].strip()
                if current == key:
                    out.append("%s%s%s" % (key, sep, value))
                    found = True
                    continue
        out.append(line)

    if in_section and not found and not inserted:
        out.append("%s%s%s" % (key, sep, value))
        inserted = True

    if not any(line.strip() == header for line in lines):
        if out and out[-1].strip():
            out.append("")
        out.append(header)
        out.append("%s%s%s" % (key, sep, value))

    new_text = "\n".join(out).rstrip() + "\n"
    return new_text, new_text != text


def _pkgopt_apt(stamp):
    write_conf(APT_OPT_FILE, APT_OPT_TEXT, stamp)


def dnf_major():
    code, out = run(["dnf", "--version"])
    match = re.search(r"(\d+)\.", out)
    return int(match.group(1)) if match else 4


def _pkgopt_dnf(stamp):
    path = "/etc/dnf/dnf.conf"
    text = read_text(path) or "[main]\n"
    new_text, changed1 = _set_ini_value(
        text, "main", "max_parallel_downloads", "10")
    changed = changed1
    if dnf_major() < 5:
        new_text, changed2 = _set_ini_value(
            new_text, "main", "fastestmirror", "True")
        changed = changed or changed2
    if changed:
        write_conf(path, new_text, stamp)
        say("DNF configurado con descargas en paralelo%s."
            % (" y fastestmirror" if dnf_major() < 5 else ""))
    else:
        say("dnf.conf ya estaba optimizado.")


def _pkgopt_pacman(stamp):
    path = "/etc/pacman.conf"
    text = read_text(path)
    match = re.search(r"^\s*#?\s*ParallelDownloads\s*=\s*(\d+)",
                      text, re.M)
    if match:
        say("pacman.conf ya define ParallelDownloads = %s; no se modifica."
            % match.group(1))
    else:
        say("No se modifica /etc/pacman.conf. Si quieres descargas en "
            "paralelo, añade «ParallelDownloads = 10» en [options].")


ZYPP_OPT_FILE = "/etc/zypp/zypp.conf.d/99-optimizacion.conf"
ZYPP_OPT_TEXT = """[main]
## Generado por Optimizador del sistema
download.max_concurrent_connections = 10
download.max_silent_tries = 3
"""


def _pkgopt_zypper(stamp):
    write_conf(ZYPP_OPT_FILE, ZYPP_OPT_TEXT, stamp)
    say("Zypper configurado con descargas concurrentes y reintentos.")


# --------------------------------------------------------------------------
#  Repositorios
# --------------------------------------------------------------------------
def ensure_debian_repos(stamp):
    changed = enable_debian_components(stamp)
    if changed:
        say("Repositorio complementario preparado: " + ", ".join(changed))
    if not changed:
        return
    code = apt_update_report()
    if code != 0:
        warn("Los índices de APT no se actualizaron correctamente.")
        return
    check_code, _ = run(["apt-cache", "show", "ffmpeg"])
    if check_code != 0:
        warn("«ffmpeg» no aparece en los índices. Revisa que tus "
             "repositorios configurados tengan los componentes necesarios.")


def fedora_version():
    code, out = run(["rpm", "-E", "%fedora"])
    value = out.strip()
    if re.fullmatch(r"\d+", value):
        return value
    value = distro_version().split(".")[0]
    return value if re.fullmatch(r"\d+", value) else None


def ensure_fedora_repos(stamp):
    version = fedora_version()
    if not version:
        raise RuntimeError("No se pudo determinar la versión de Fedora.")
    needed = []
    if run(["rpm", "-q", "rpmfusion-free-release"])[0] != 0:
        needed.append(
            "https://mirrors.rpmfusion.org/free/fedora/"
            "rpmfusion-free-release-%s.noarch.rpm" % version)
    if run(["rpm", "-q", "rpmfusion-nonfree-release"])[0] != 0:
        needed.append(
            "https://mirrors.rpmfusion.org/nonfree/fedora/"
            "rpmfusion-nonfree-release-%s.noarch.rpm" % version)
    if needed:
        say("Añadiendo repositorios complementarios RPM Fusion "
            "(Fedora %s)…" % version)
        stream(["dnf", "install", "-y"] + needed)
    else:
        say("RPM Fusion ya está instalado; no se modifica.")
    # No se usa config-manager para habilitar/deshabilitar repositorios
    # configurados: RPM Fusion queda como lo haya dejado la distro.
    say("No se modifica ningún repositorio configurado. Si algún paquete "
        "necesita fedora-cisco-openh264 y está deshabilitado, actívalo "
        "manualmente.")
    if needed:
        stream(["dnf", "makecache", "--refresh"])


def _pacman_repo_status(text, repo):
    """Devuelve «enabled», «disabled» o «missing» sin modificar el texto."""
    lines = text.splitlines()
    pattern = re.compile(r"^\s*\[%s\]\s*$" % re.escape(repo))
    start = None
    disabled = False
    for index, line in enumerate(lines):
        if pattern.match(line.strip()):
            start = index
            break
        if re.match(r"^\s*#\s*\[%s\]\s*$" % re.escape(repo), line):
            disabled = True
    if start is None:
        return "disabled" if disabled else "missing"
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if re.match(r"^\s*#?\s*\[.+\]\s*$", lines[index]):
            end = index
            break
    for line in lines[start + 1:end]:
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if stripped.startswith(("Server", "Include")):
            return "enabled"
    return "disabled"


def ensure_arch_repos(stamp):
    path = "/etc/pacman.conf"
    text = read_text(path)
    status = _pacman_repo_status(text, "extra")
    if status == "enabled":
        say("El repositorio [extra] ya está activo; no se modifica "
            "pacman.conf.")
    else:
        warn("El repositorio [extra] no está activo en /etc/pacman.conf. "
             "No se modifica automáticamente; actívalo a mano si lo "
             "necesitas.")
    if not DRY_RUN:
        stream(["pacman", "-Sy", "--noconfirm"])


def _enable_arch_multilib(stamp):
    path = "/etc/pacman.conf"
    text = read_text(path)
    status = _pacman_repo_status(text, "multilib")
    if status == "enabled":
        say("El repositorio [multilib] ya está activo; no se modifica "
            "pacman.conf.")
    else:
        warn("El repositorio [multilib] no está activo en /etc/pacman.conf. "
             "No se modifica automáticamente; descoméntalo a mano si "
             "necesitas paquetes de 32 bits.")


def suse_repos():
    code, out = run(["zypper", "--non-interactive", "--xmlout", "lr"],
                    timeout=120)
    if code != 0:
        return {}
    start = out.find("<?xml")
    end = out.rfind("</stream>")
    if start < 0 or end < 0:
        return {}
    try:
        root = ET.fromstring(out[start:end + len("</stream>")])
    except ET.ParseError:
        return {}
    repos = {}
    for repo in root.iter("repo"):
        alias = repo.get("alias")
        if not alias:
            continue
        repos[alias] = {
            "name": repo.get("name") or "",
            "enabled": repo.get("enabled") == "1",
            "url": (repo.findtext("url") or "").strip(),
            "priority": repo.get("priority") or "",
        }
    return repos


def suse_repo_named(repos, base):
    base = base.lower()
    for alias, info in repos.items():
        alias_low = alias.lower()
        name_low = info["name"].lower()
        if alias_low == base or alias_low.endswith(":" + base):
            return alias, info
        if name_low == base or name_low.startswith(base + " ") \
                or name_low.startswith(base + "("):
            return alias, info
    return None


def suse_repo_alias(repos, needle):
    needle = needle.lower()
    for alias, info in repos.items():
        if needle in alias.lower() or needle in info["name"].lower():
            return alias
    return None


def packman_url():
    info = os_release()
    version = info.get("VERSION_ID") or ""
    distro = (info.get("ID") or "").lower()
    base = "https://ftp.gwdg.de/pub/linux/misc/packman/suse/"
    if distro == "opensuse-slowroll":
        return base + "openSUSE_Slowroll/"
    if distro in ("opensuse-tumbleweed",) or not version:
        return base + "openSUSE_Tumbleweed/"
    return base + "openSUSE_Leap_%s/" % version


def _suse_repo_add(url, alias, name):
    stream(["zypper", "--non-interactive", "ar", "-f", "-p", "90",
            "-n", name, url, alias])


def _suse_refresh(alias=None):
    cmd = ["zypper", "--non-interactive", "--gpg-auto-import-keys",
           "refresh"]
    if alias:
        cmd.append(alias)
    else:
        cmd.append("--force")
    stream(cmd, ok_codes=(0, 102, 103))


def ensure_suse_repos(stamp):
    repos = suse_repos()
    for base in ("repo-oss", "repo-non-oss", "repo-openh264"):
        found = suse_repo_named(repos, base)
        if not found:
            continue
        alias, info = found
        if info["enabled"]:
            say("Repositorio ya habilitado: %s" % alias)
        else:
            warn("El repositorio %s está deshabilitado; no se modifica."
                 % alias)

    legacy = suse_repo_alias(repos, "videolan")
    if legacy:
        say("Repositorio VideoLAN existente: %s (no se modifica)." % legacy)

    alias = suse_repo_alias(repos, "packman")
    url = packman_url()
    if alias:
        info = repos[alias]
        if info["url"].rstrip("/") != url.rstrip("/"):
            warn("El repositorio Packman existente usa otra URL (%s). "
                 "No se modifica." % info["url"])
        elif not info["enabled"]:
            warn("El repositorio Packman existente está deshabilitado; "
                 "no se modifica.")
        else:
            say("Packman ya está configurado.")
    else:
        _suse_repo_add(url, "packman", "Packman")
        say("Repositorio complementario Packman añadido: %s" % url)
        _suse_refresh("packman")


# --------------------------------------------------------------------------
#  Instalación de paquetes
# --------------------------------------------------------------------------
def apt_install(packages, extra=()):
    packages = list(packages)
    extra = list(extra)
    if not packages:
        return
    try:
        stream(["apt-get", "install", "-y"] + extra + packages,
               env=apt_env())
        return
    except RuntimeError:
        if len(packages) == 1:
            raise
        warn("La instalación conjunta falló; se prueba paquete a paquete.")
    failed = []
    for package in packages:
        try:
            stream(["apt-get", "install", "-y"] + extra + [package],
                   env=apt_env())
        except RuntimeError:
            failed.append(package)
    if failed:
        message = "No se pudieron instalar: " + ", ".join(failed)
        if len(failed) == len(packages):
            raise RuntimeError(message)
        warn(message)


def dnf_install(packages, extra=()):
    packages = list(packages)
    extra = list(extra)
    if not packages:
        return
    try:
        stream(["dnf", "install", "-y"] + extra + packages)
        return
    except RuntimeError:
        if len(packages) == 1:
            raise
        warn("La instalación conjunta falló; se prueba paquete a paquete.")
    failed = []
    for package in packages:
        try:
            stream(["dnf", "install", "-y"] + extra + [package])
        except RuntimeError:
            failed.append(package)
    if failed:
        message = "No se pudieron instalar: " + ", ".join(failed)
        if len(failed) == len(packages):
            raise RuntimeError(message)
        warn(message)


def pacman_install(packages, extra=()):
    packages = list(packages)
    extra = list(extra)
    if not packages:
        return
    try:
        stream(["pacman", "-S", "--needed", "--noconfirm"] + extra
               + packages)
        return
    except RuntimeError:
        if len(packages) == 1:
            raise
        warn("La instalación conjunta falló; se prueba paquete a paquete.")
    failed = []
    for package in packages:
        try:
            stream(["pacman", "-S", "--needed", "--noconfirm"] + extra
                   + [package])
        except RuntimeError:
            failed.append(package)
    if failed:
        message = "No se pudieron instalar: " + ", ".join(failed)
        if len(failed) == len(packages):
            raise RuntimeError(message)
        warn(message)


def zypper_install(packages, extra=()):
    packages = list(packages)
    extra = list(extra)
    if not packages:
        return
    base = ["zypper", "--non-interactive", "install", "-y", "-l"]
    try:
        stream(base + extra + packages, ok_codes=(0, 102, 103))
        return
    except RuntimeError:
        if len(packages) == 1:
            raise
        warn("La instalación conjunta falló; se prueba paquete a paquete.")
    failed = []
    for package in packages:
        try:
            stream(base + extra + [package], ok_codes=(0, 102, 103))
        except RuntimeError:
            failed.append(package)
    if failed:
        message = "No se pudieron instalar: " + ", ".join(failed)
        if len(failed) == len(packages):
            raise RuntimeError(message)
        warn(message)


def rpm_installed(name):
    return run(["rpm", "-q", name], timeout=30)[0] == 0


def zypper_search_names(query, repo=None):
    cmd = ["zypper", "--non-interactive", "--xmlout", "search"]
    if repo:
        cmd += ["--repo", repo]
    cmd.append(query)
    code, out = run(cmd, timeout=120)
    if code != 0:
        return set()
    start = out.find("<?xml")
    end = out.rfind("</stream>")
    if start < 0 or end < 0:
        return set()
    try:
        root = ET.fromstring(out[start:end + len("</stream>")])
    except ET.ParseError:
        return set()
    names = set()
    for solvable in root.iter("solvable"):
        name = solvable.get("name")
        kind = (solvable.get("kind") or "").lower()
        if not name or "src" in kind or "source" in kind:
            continue
        names.add(name)
    return names


FFMPEG_LIB_MAP = {
    "libavcodec57": "ffmpeg-3",
    "libavcodec58_134": "ffmpeg-4",
    "libavcodec60": "ffmpeg-6",
    "libavcodec61": "ffmpeg-7",
    "libavcodec62": "ffmpeg-8",
    "libavcodec63": "ffmpeg-9",
}


def _ffmpeg_major_for_lib(name):
    return FFMPEG_LIB_MAP.get(name)


def suse_ffmpeg_package():
    code, out = run(["rpm", "-qa", "--qf", "%{NAME}\n"], timeout=60)
    installed = []
    for name in out.split():
        candidate = _ffmpeg_major_for_lib(name)
        if candidate and candidate not in installed:
            installed.append(candidate)

    alias = suse_repo_alias(suse_repos(), "packman")
    for candidate in installed:
        if DRY_RUN or not alias:
            return candidate
        if candidate in zypper_search_names(candidate, alias):
            return candidate

    if alias:
        names = zypper_search_names("ffmpeg-*", alias)
        numbered = []
        for name in names:
            match = re.fullmatch(r"ffmpeg-(\d+)", name)
            if match:
                numbered.append((int(match.group(1)), name))
        if numbered:
            return max(numbered)[1]
        if "ffmpeg" in names:
            return "ffmpeg"

    if installed:
        return installed[0]
    return "ffmpeg-7"


# --------------------------------------------------------------------------
#  Componentes de escritorio y permisos de usuario
# --------------------------------------------------------------------------
WL_CLIPBOARD_PACKAGE = "wl-clipboard"
PIPEWIRE_ALSA_PACKAGE = "pipewire-alsa"


def wl_copy_installed():
    return bool(shutil.which("wl-copy"))


def pipewire_alsa_installed():
    if os.path.exists("/usr/share/alsa/alsa.conf.d/99-pipewire-default.conf"):
        return True
    patterns = (
        "/usr/lib/*/alsa-lib/libasound_module_pcm_pipewire.so",
        "/usr/lib/alsa-lib/libasound_module_pcm_pipewire.so",
        "/usr/lib64/*/alsa-lib/libasound_module_pcm_pipewire.so",
        "/usr/lib64/alsa-lib/libasound_module_pcm_pipewire.so",
    )
    return any(glob.glob(pattern) for pattern in patterns)


def user_account(user=None):
    """Devuelve (uid, gid, home) del usuario que lanzó la aplicación."""
    candidates = []
    if user:
        candidates.append(("name", user))
    pkexec_uid = os.environ.get("PKEXEC_UID", "")
    if pkexec_uid.isdigit():
        candidates.append(("uid", int(pkexec_uid)))
    candidates.append(("uid", os.getuid()))
    for kind, value in candidates:
        try:
            entry = (pwd.getpwnam(value) if kind == "name"
                     else pwd.getpwuid(value))
            return entry.pw_uid, entry.pw_gid, entry.pw_dir
        except KeyError:
            continue
    return os.getuid(), os.getgid(), os.path.expanduser("~")


def safe_user_directories(home):
    return [
        os.path.join(home, ".local", "bin"),
        os.path.join(home, ".local", "share", "applications"),
        os.path.join(home, ".config", "autostart"),
        os.path.join(home, ".config", "systemd", "user"),
    ]


def _safe_user_mode(mode, ensure_user_write=False):
    if ensure_user_write:
        mode |= 0o700
    return mode & ~0o022


def _is_inside_home(path, home):
    try:
        return os.path.commonpath([os.path.abspath(path), home]) == home
    except ValueError:
        return False


def ensure_safe_user_directories(user=None):
    """Crea y ajusta las carpetas de usuario a permisos seguros."""
    uid, gid, home = user_account(user)
    home = os.path.abspath(home)
    directories = safe_user_directories(home)
    for directory in directories:
        missing = []
        current = directory
        while not os.path.exists(current) and current != home:
            missing.append(current)
            parent = os.path.dirname(current)
            if parent == current or not _is_inside_home(parent, home):
                break
            current = parent
        if DRY_RUN:
            if missing:
                say("[simulación] Crearía la carpeta %s" % directory)
            try:
                info = os.stat(directory)
            except OSError:
                continue
            if info.st_uid != uid:
                say("[simulación] Asignaría %s al usuario %s"
                    % (directory, user or uid))
            mode = _safe_user_mode(info.st_mode & 0o7777, True)
            if (info.st_mode & 0o7777) != mode:
                say("[simulación] Ajustaría los permisos de %s a %o"
                    % (directory, mode))
            continue
        try:
            os.makedirs(directory, exist_ok=True)
            if os.geteuid() == 0:
                for path in dict.fromkeys([*reversed(missing), directory]):
                    os.chown(path, uid, gid)
            current = directory
            while current != home and _is_inside_home(current, home):
                info = os.stat(current)
                mode = _safe_user_mode(
                    info.st_mode & 0o7777, current == directory)
                if (info.st_mode & 0o7777) != mode:
                    os.chmod(current, mode)
                parent = os.path.dirname(current)
                if parent == current:
                    break
                current = parent
        except OSError as exc:
            raise RuntimeError("No se pudo preparar la carpeta %s: %s"
                               % (directory, exc))
    say("Carpetas de usuario con permisos seguros (%s)." % home)
    return directories


def step_components(ctx):
    packages = []
    if not wl_copy_installed():
        packages.append(WL_CLIPBOARD_PACKAGE)
    if not pipewire_alsa_installed():
        packages.append(PIPEWIRE_ALSA_PACKAGE)
    if packages:
        say("Instalando componentes que faltan: " + ", ".join(packages))
        if FAMILY in ("debian", "ubuntu"):
            apt_install(packages)
        elif FAMILY == "fedora":
            dnf_install(packages)
        elif FAMILY == "arch":
            pacman_install(packages)
        elif FAMILY == "suse":
            zypper_install(packages)
        else:
            raise RuntimeError("Distribución no soportada.")
        if not DRY_RUN:
            missing = []
            if WL_CLIPBOARD_PACKAGE in packages and not wl_copy_installed():
                missing.append(WL_CLIPBOARD_PACKAGE)
            if (PIPEWIRE_ALSA_PACKAGE in packages
                    and not pipewire_alsa_installed()):
                missing.append(PIPEWIRE_ALSA_PACKAGE)
            if missing:
                raise RuntimeError("No se pudieron verificar estos componentes: "
                                   + ", ".join(missing))
            say("Componentes verificados correctamente.")
    else:
        say("wl-clipboard y pipewire-alsa ya están instalados.")
    ensure_safe_user_directories(ctx.get("user"))


# --------------------------------------------------------------------------
#  Pasos de la aplicación
# --------------------------------------------------------------------------
DEBIAN_CODECS = [
    "ffmpeg",
    "gstreamer1.0-plugins-base",
    "gstreamer1.0-plugins-good",
    "gstreamer1.0-plugins-bad",
    "gstreamer1.0-plugins-ugly",
    "gstreamer1.0-libav",
    "gstreamer1.0-vaapi",
    "libavcodec-extra",
    "lame",
]

DEBIAN_VAAPI = [
    "vainfo",
    "intel-media-va-driver",
    "mesa-va-drivers",
    "libvdpau-va-gl1",
    "vdpauinfo",
    "libva2",
]

FEDORA_CODECS = [
    "gstreamer1-plugins-base",
    "gstreamer1-plugins-good",
    "gstreamer1-plugins-bad-free",
    "gstreamer1-plugins-bad-freeworld",
    "gstreamer1-plugins-ugly",
    "gstreamer1-libav",
    "gstreamer1-plugin-openh264",
    "lame",
    "lame-libs",
    "libheif-freeworld",
    "pipewire-codec-aptx",
    "ffmpeg",
]

FEDORA_VAAPI = [
    "intel-media-driver",
    "libva-utils",
    "mesa-va-drivers-freeworld",
    "mesa-vdpau-drivers-freeworld",
    "libvdpau-va-gl",
    "vdpauinfo",
]

ARCH_CODECS = [
    "ffmpeg",
    "gst-plugins-base",
    "gst-plugins-good",
    "gst-plugins-bad",
    "gst-plugins-ugly",
    "gst-libav",
    "gst-plugin-va",
    "lame",
    "libvpx",
    "x264",
    "x265",
    "aom",
    "opus",
    "flac",
    "libheif",
    "libavif",
    "dav1d",
]

ARCH_VAAPI = [
    "mesa",
    "intel-media-driver",
    "libva-intel-driver",
    "libva-utils",
    "libvdpau-va-gl",
    "vdpauinfo",
]

SUSE_CODECS_OSS = [
    "gstreamer-plugins-base",
    "gstreamer-plugins-good",
    "gstreamer-plugins-bad",
    "gstreamer-plugins-ugly",
    "gstreamer-plugins-libav",
    "lame",
]

SUSE_VAAPI = [
    "intel-media-driver",
    "libva-utils",
    "libva2",
    "libvdpau1",
    "libvdpau_va_gl1",
]


def step_repos(ctx):
    stamp = ctx["stamp"]
    if FAMILY in ("debian", "ubuntu"):
        ensure_debian_repos(stamp)
    elif FAMILY == "fedora":
        ensure_fedora_repos(stamp)
    elif FAMILY == "arch":
        ensure_arch_repos(stamp)
    elif FAMILY == "suse":
        ensure_suse_repos(stamp)
    else:
        raise RuntimeError("Distribución no soportada.")


def step_arch_multilib(ctx):
    _enable_arch_multilib(ctx["stamp"])


def step_mirror(ctx):
    if FAMILY in ("debian", "ubuntu"):
        suite = apt_main_suite(FAMILY)
        if not suite:
            warn("No se pudo determinar la suite de Debian/Ubuntu.")
            return
        apt_fastest_mirror_readonly(FAMILY, suite)
    elif FAMILY == "fedora":
        say("Fedora usa metalink y el mirror más cercano automáticamente; "
            "no se modifica su configuración.")
    elif FAMILY == "arch":
        say("Arch usa el archivo /etc/pacman.d/mirrorlist que ya tengas "
            "configurado; no se modifica (puedes usar «reflector» a mano).")
    elif FAMILY == "suse":
        say("openSUSE usa el redirector de download.opensuse.org, que "
            "selecciona un mirror cercano; no se modifica su configuración.")
        _suse_refresh()
    else:
        raise RuntimeError("Distribución no soportada.")


def step_pkgopt(ctx):
    stamp = ctx["stamp"]
    if FAMILY in ("debian", "ubuntu"):
        _pkgopt_apt(stamp)
    elif FAMILY == "fedora":
        _pkgopt_dnf(stamp)
    elif FAMILY == "arch":
        _pkgopt_pacman(stamp)
    elif FAMILY == "suse":
        _pkgopt_zypper(stamp)
    else:
        raise RuntimeError("Distribución no soportada.")


def _verify_debian(packages):
    missing = []
    for package in packages:
        code, out = run(["dpkg-query", "-W", "-f=${Status}", package])
        if code != 0 or "install ok installed" not in out:
            missing.append(package)
    return missing


def _verify_rpm(packages):
    return [package for package in packages if not rpm_installed(package)]


def _verify_pacman(packages):
    missing = []
    for package in packages:
        if run(["pacman", "-Q", package], timeout=30)[0] != 0:
            missing.append(package)
    return missing


def verify_codecs(packages):
    if DRY_RUN:
        return
    if FAMILY in ("debian", "ubuntu"):
        missing = _verify_debian(packages)
    elif FAMILY in ("fedora", "suse"):
        missing = _verify_rpm(packages)
    elif FAMILY == "arch":
        missing = _verify_pacman(packages)
    else:
        return
    if missing:
        raise RuntimeError("No se pudieron verificar estos códecs: "
                           + ", ".join(missing))
    say("Códecs verificados correctamente.")


def step_codecs(ctx):
    if FAMILY in ("debian", "ubuntu"):
        apt_install(DEBIAN_CODECS)
        verify_codecs(["ffmpeg", "gstreamer1.0-plugins-bad",
                       "gstreamer1.0-plugins-ugly", "libavcodec-extra"])
    elif FAMILY == "fedora":
        dnf_install(FEDORA_CODECS, extra=["--allowerasing"])
        verify_codecs(["ffmpeg", "gstreamer1-plugins-bad-freeworld",
                       "gstreamer1-plugins-ugly", "gstreamer1-libav"])
    elif FAMILY == "arch":
        pacman_install(ARCH_CODECS)
        verify_codecs(["ffmpeg", "gst-plugins-bad", "gst-plugins-ugly",
                       "gst-libav"])
    elif FAMILY == "suse":
        zypper_install(SUSE_CODECS_OSS)
        ffmpeg = suse_ffmpeg_package()
        alias = suse_repo_alias(suse_repos(), "packman")
        if not alias and DRY_RUN:
            alias = "packman"
        packman_packages = [
            "gstreamer-plugins-bad-codecs",
            "gstreamer-plugins-ugly-codecs",
            "libheif-ffmpeg",
            "pipewire-aptx",
        ]
        if ffmpeg:
            packman_packages.insert(0, ffmpeg)
        if rpm_installed("vlc"):
            packman_packages.append("vlc-codecs")
        else:
            say("VLC no está instalado; se omite «vlc-codecs».")
        if not alias:
            warn("No se encontró el repositorio Packman; no se instalan los "
                 "códecs completos.")
            return
        zypper_install(packman_packages,
                       extra=["--allow-vendor-change", "--from", alias])
        verify_codecs([ffmpeg] if ffmpeg else [])
        verify_codecs(["gstreamer-plugins-bad-codecs",
                       "gstreamer-plugins-ugly-codecs"])
    else:
        raise RuntimeError("Distribución no soportada.")


def step_vaapi(ctx):
    if FAMILY in ("debian", "ubuntu"):
        apt_install(DEBIAN_VAAPI)
        if FAMILY == "ubuntu":
            apt_install(["intel-media-va-driver-non-free"])
    elif FAMILY == "fedora":
        dnf_install(FEDORA_VAAPI, extra=["--allowerasing"])
    elif FAMILY == "arch":
        pacman_install(ARCH_VAAPI)
    elif FAMILY == "suse":
        zypper_install(SUSE_VAAPI)
    else:
        raise RuntimeError("Distribución no soportada.")

    if DRY_RUN:
        return
    if shutil.which("vainfo"):
        code, out = run(["vainfo"], timeout=30)
        if code == 0:
            for line in out.splitlines()[:12]:
                say(line.rstrip())
        else:
            warn("«vainfo» no pudo inicializar la aceleración por hardware. "
                 "Puede ser normal si no hay sesión gráfica o GPU compatible.")


@dataclass(frozen=True)
class Step:
    id: str
    group: str
    label: str
    default: bool
    families: tuple
    note: str
    func: object


STEPS = [
    Step(
        "repos", "Repositorios",
        "Repositorios complementarios", True, ALL_FAMILIES,
        "No modifica los repositorios configurados: añade un archivo APT "
        "complementario con los componentes que falten (Debian/Ubuntu), "
        "instala RPM Fusion para tu versión (Fedora) o añade Packman si no "
        "existe (openSUSE). En Arch solo comprueba [extra].",
        step_repos),
    Step(
        "componentes", "Sistema",
        "Componentes básicos y permisos de usuario", True, ALL_FAMILIES,
        "Instala wl-clipboard (wl-copy) y pipewire-alsa si faltan, "
        "necesarios para el portapapeles y el micrófono de aplicaciones de "
        "transcripción; además crea y asegura ~/.local/bin, "
        "~/.local/share/applications, ~/.config/autostart y "
        "~/.config/systemd/user.",
        step_components),
    Step(
        "mirror", "Repositorios",
        "Comprobar mirrors (solo lectura)", False, ALL_FAMILIES,
        "Mide mirrors en Debian/Ubuntu sin reescribir fuentes ni "
        "mirrorlist; en Fedora, Arch y openSUSE solo informa.",
        step_mirror),
    Step(
        "arch_multilib", "Repositorios",
        "Comprobar [multilib] (32 bits)", False, ("arch",),
        "Solo Arch: comprueba si [multilib] está activo sin modificar "
        "pacman.conf.",
        step_arch_multilib),
    Step(
        "pkgopt", "Mantenimiento",
        "Optimizar el gestor de paquetes", True, ALL_FAMILIES,
        "Descargas en paralelo, reintentos y caché para APT, DNF, pacman o "
        "Zypper.",
        step_pkgopt),
    Step(
        "codecs", "Multimedia",
        "Códecs de audio y vídeo", True, ALL_FAMILIES,
        "Instala FFmpeg, los complementos de GStreamer (good/bad/ugly), "
        "MP3, contenedores habituales y los códecs completos de Packman en "
        "openSUSE.",
        step_codecs),
    Step(
        "vaapi", "Multimedia",
        "Aceleración por hardware (VA-API/VDPAU)", True, ALL_FAMILIES,
        "Instala los controladores de vídeo por hardware para Intel/AMD y "
        "las herramientas vainfo/vdpauinfo.",
        step_vaapi),
]


def visible_steps():
    return [step for step in STEPS
            if FAMILY in step.families and FAMILY != "unknown"]


# --------------------------------------------------------------------------
#  Ejecución como root
# --------------------------------------------------------------------------
def root_run(user, ids, dry):
    global DRY_RUN
    DRY_RUN = bool(dry)
    if not DRY_RUN and os.geteuid() != 0:
        sys.exit("Este modo requiere privilegios de root (usa pkexec).")
    if FAMILY == "unknown":
        sys.exit("Distribución no soportada.")

    available = {step.id: step for step in visible_steps()}
    if ids == ["all"]:
        chosen = list(available.values())
    else:
        chosen = [available[step_id] for step_id in ids
                  if step_id in available]
        ignored = [step_id for step_id in ids if step_id not in available]
        if ignored:
            warn("Pasos no aplicables a esta distribución: "
                 + ", ".join(ignored))
    if not chosen:
        say("No hay pasos que ejecutar.")
        return 0

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    ctx = {"stamp": stamp, "user": user, "dry": DRY_RUN, "family": FAMILY}

    say("Optimizador del sistema")
    say("Sistema: %s" % distro_pretty())
    say("Familia: %s" % FAMILY_LABELS.get(FAMILY, FAMILY))
    say("Modo: %s" % ("simulación (sin cambios)" if DRY_RUN else "real"))
    say("Copias de seguridad: %s/%s" % (BACKUP_ROOT, stamp))
    say("")

    failures = []
    total = len(chosen)
    for index, step in enumerate(chosen, 1):
        print("@@PROGRESS %d %d" % (index, total), flush=True)
        say("=" * 72)
        say("[%d/%d] %s" % (index, total, step.label))
        say("=" * 72)
        try:
            step.func(ctx)
            say("[OK] %s" % step.label)
        except Exception as exc:  # noqa: BLE001 - se muestra al usuario
            failures.append((step.label, str(exc)))
            say("[FALLÓ] %s: %s" % (step.label, exc))
        say("")

    print("@@DONE", flush=True)
    say("=== RESUMEN ===")
    if failures:
        say("Fallaron %d de %d pasos:" % (len(failures), total))
        for label, error in failures:
            say("  - %s: %s" % (label, error))
        return 3
    say("Todos los pasos terminaron correctamente.")
    return 0


# --------------------------------------------------------------------------
#  Información y pruebas por línea de comandos
# --------------------------------------------------------------------------
def print_detect():
    say("Sistema: %s" % distro_pretty())
    say("Familia: %s (%s)" % (FAMILY_LABELS.get(FAMILY, FAMILY), FAMILY))
    say("Gestor: %s" % (pkg_manager() or "desconocido"))
    say("Kernel: %s" % kernel_release())
    say("Secure Boot: %s"
        % ("activado" if secure_boot_enabled() else "desactivado"))
    say("Copias de seguridad: %s" % BACKUP_ROOT)
    say("")
    steps = visible_steps()
    if not steps:
        say("No hay pasos disponibles para esta distribución.")
        return
    say("Pasos disponibles:")
    for step in steps:
        say("  [%s] %-14s %s" % ("x" if step.default else " ",
                                 step.id, step.label))


def print_list():
    steps = visible_steps()
    if not steps:
        say("No hay pasos disponibles para esta distribución.")
        return
    for step in steps:
        say("%s\t%s\t%s" % (step.id, "on" if step.default else "off",
                            step.label))


def print_check():
    say("Python: %s" % sys.version.split()[0])
    say("Ejecutable: %s" % sys.executable)
    say("Script: %s" % SCRIPT_PATH)
    say("pkexec: %s" % (shutil.which("pkexec") or "no encontrado"))
    for command in ("apt-get", "dnf", "pacman", "zypper"):
        path = shutil.which(command)
        if path:
            say("%s: %s" % (command, path))
    try:
        import PySide6  # noqa: F401
        say("Qt: PySide6")
    except ImportError:
        try:
            import PyQt6  # noqa: F401
            say("Qt: PyQt6")
        except ImportError:
            say("Qt: no instalado (la interfaz gráfica no arrancará)")
    say("Familia detectada: %s" % FAMILY_LABELS.get(FAMILY, FAMILY))
    say("wl-copy: %s" % ("instalado" if wl_copy_installed()
                         else "no instalado"))
    say("pipewire-alsa: %s" % ("instalado" if pipewire_alsa_installed()
                               else "no instalado"))


def run_self_tests():
    tests = []

    def check(name, condition):
        tests.append((name, bool(condition)))
        say(("[OK] " if condition else "[FALLO] ") + name)

    # --- Debian/Ubuntu: archivo complementario, sin tocar fuentes -------
    source = "deb http://deb.debian.org/debian bookworm main\n"
    plan = plan_debian_complementary(
        "debian", [("/etc/apt/sources.list", source)])
    check("Debian 12: plan complementario sin modificar fuentes",
          plan is not None
          and plan["suite"] == "bookworm"
          and plan["uri"] == "http://deb.debian.org/debian"
          and plan["components"]
          == ("contrib", "non-free", "non-free-firmware"))
    check("Debian 12: el texto original no cambia",
          source == "deb http://deb.debian.org/debian bookworm main\n")
    text = build_debian_complementary_text(plan)
    check("Debian 12: deb822 complementario válido",
          "Types: deb\n" in text
          and "URIs: http://deb.debian.org/debian\n" in text
          and "Suites: bookworm\n" in text
          and "Components: contrib non-free non-free-firmware\n" in text)

    full = ("deb http://deb.debian.org/debian trixie main contrib "
            "non-free non-free-firmware\n")
    check("Debian 13: sin archivo complementario si ya está completo",
          plan_debian_complementary(
              "debian", [("/etc/apt/sources.list", full)]) is None)

    plan = plan_debian_complementary(
        "debian",
        [("/etc/apt/sources.list.d/debian.sources",
          "Types: deb\n"
          "URIs: http://ftp.es.debian.org/debian\n"
          "Suites: testing\n"
          "Components: main\n")])
    check("Debian Testing: usa la suite y el mirror reales",
          plan is not None and plan["suite"] == "testing"
          and plan["uri"] == "http://ftp.es.debian.org/debian"
          and "non-free-firmware" in plan["components"])

    plan = plan_debian_complementary(
        "debian",
        [("/etc/apt/sources.list",
          "deb http://deb.debian.org/debian bullseye main\n")])
    check("Debian 11: no añade non-free-firmware",
          plan is not None and plan["suite"] == "bullseye"
          and "non-free" in plan["components"]
          and "non-free-firmware" not in plan["components"])

    plan = plan_debian_complementary(
        "debian",
        [("/etc/apt/sources.list",
          "deb http://deb.debian.org/debian trixie main\n"),
         ("/etc/apt/sources.list.d/security.list",
          "deb http://security.debian.org/debian-security "
          "trixie-security main\n")])
    check("Debian: la seguridad no se usa como suite principal",
          plan is not None and plan["suite"] == "trixie")

    plan = plan_debian_complementary(
        "ubuntu",
        [("/etc/apt/sources.list",
          "deb http://archive.ubuntu.com/ubuntu noble main restricted\n")])
    check("Ubuntu: añade universe y multiverse",
          plan is not None and plan["suite"] == "noble"
          and plan["components"] == ("universe", "multiverse"))

    full_ubuntu = ("deb http://archive.ubuntu.com/ubuntu noble main "
                   "restricted universe multiverse\n")
    check("Ubuntu: sin archivo si ya tiene los componentes",
          plan_debian_complementary(
              "ubuntu", [("/etc/apt/sources.list", full_ubuntu)]) is None)

    source = ("deb http://deb.debian.org/debian bookworm main\n"
              "deb https://download.docker.com/linux/debian "
              "bookworm stable\n")
    plan = plan_debian_complementary(
        "debian", [("/etc/apt/sources.list", source)])
    check("Debian: repositorio de terceros no aporta el mirror",
          plan is not None
          and "docker.com" not in plan["uri"])

    bad_hosts = [
        "http://deb.debian.org@evil.example/debian",
        "http://evil.example/debian.org",
        "http://debian.org.evil.example/debian",
        "http://ftp.es.debian.org.evil.example/debian",
        "http://notdebian.org/debian",
        "http://snapshot.debian.org/archive/debian/20240101T000000Z",
    ]
    check("Debian: hosts falsos rechazados",
          all(not _is_official_uri(url, "debian") for url in bad_hosts))
    official_debian = [
        "http://deb.debian.org/debian",
        "https://ftp.debian.org/debian",
        "http://ftp.es.debian.org/debian",
        "http://security.debian.org/debian-security",
    ]
    check("Debian: hosts oficiales aceptados",
          all(_is_official_uri(url, "debian") for url in official_debian))

    bad_ubuntu = [
        "http://notubuntu.com/ubuntu",
        "http://evilubuntu.com/ubuntu",
        "http://ubuntu.com.evil.example/ubuntu",
        "http://archive.ubuntu.com.evil.example/ubuntu",
        "http://evil.example@archive.ubuntu.com/ubuntu",
    ]
    check("Ubuntu: hosts falsos rechazados",
          all(not _is_official_uri(url, "ubuntu") for url in bad_ubuntu))
    official_ubuntu = [
        "http://archive.ubuntu.com/ubuntu",
        "http://es.archive.ubuntu.com/ubuntu",
        "http://security.ubuntu.com/ubuntu",
        "http://ports.ubuntu.com/ubuntu-ports",
    ]
    check("Ubuntu: hosts oficiales aceptados",
          all(_is_official_uri(url, "ubuntu") for url in official_ubuntu))

    third_party_error = (
        "Err:1 https://download.docker.com/linux/debian bookworm InRelease\n"
        "  Could not resolve host\n"
        "E: Some index files failed to download.\n")
    check("APT: un fallo de terceros no se confunde con fallo oficial",
          _apt_third_party_only_failure(third_party_error, "debian")
          and not _apt_third_party_only_failure(
              "Err:1 http://deb.debian.org/debian bookworm InRelease\n",
              "debian"))

    # --- pacman: solo lectura ------------------------------------------
    source = ("[options]\n"
              "#ParallelDownloads = 5\n"
              "\n"
              "#[extra]\n"
              "#Include = /etc/pacman.d/mirrorlist\n")
    check("pacman: [extra] comentado se detecta sin modificar",
          _pacman_repo_status(source, "extra") == "disabled"
          and "#[extra]" in source)
    source = ("[extra]\n"
              "Include = /etc/pacman.d/mirrorlist\n"
              "\n"
              "[multilib]\n"
              "Include = /etc/pacman.d/mirrorlist\n")
    check("pacman: [extra] y [multilib] activos",
          _pacman_repo_status(source, "extra") == "enabled"
          and _pacman_repo_status(source, "multilib") == "enabled")
    source = ("[extra]\n"
              "Server = https://mirror.example.invalid/$repo/os/$arch\n"
              "\n"
              "[custom]\n"
              "Server = https://repo.example.invalid/\n")
    check("pacman: [extra] con Server propio se detecta activo",
          _pacman_repo_status(source, "extra") == "enabled")
    source = "[main]\ngpgcheck=1\n# comentario\n"
    text, changed = _set_ini_value(
        source, "main", "max_parallel_downloads", "10")
    check("dnf: descargas en paralelo",
          changed and "max_parallel_downloads=10" in text)

    check("SUSE: ffmpeg-7 para libavcodec61",
          _ffmpeg_major_for_lib("libavcodec61") == "ffmpeg-7")
    check("SUSE: ffmpeg-4 para libavcodec58_134",
          _ffmpeg_major_for_lib("libavcodec58_134") == "ffmpeg-4")

    failed = [name for name, ok in tests if not ok]
    say("")
    say("%d pruebas, %d fallos" % (len(tests), len(failed)))
    return 1 if failed else 0


# --------------------------------------------------------------------------
#  Interfaz gráfica
# --------------------------------------------------------------------------
def offer_qt_install():
    say("Falta Qt para Python (PySide6 o PyQt6), necesario para abrir "
        "la interfaz gráfica.")
    say("Instala uno de estos:")
    if FAMILY in ("debian", "ubuntu"):
        say("  sudo apt install python3-pyqt6        "
            "# o python3-pyside6.qtwidgets")
    elif FAMILY == "fedora":
        say("  sudo dnf install python3-pyqt6        "
            "# o python3-pyside6")
    elif FAMILY == "arch":
        say("  sudo pacman -S python-pyqt6           # o pyside6")
    elif FAMILY == "suse":
        say("  sudo zypper install python3-PyQt6     "
            "# o python3-PySide6")
    else:
        say("  python3 -m pip install --user PySide6-Essentials")
    say("También puedes usar la línea de comandos: --detect, --list, "
        "--check y --self-test.")


def run_gui():
    try:
        from PySide6 import QtCore, QtGui, QtWidgets
    except ImportError:
        try:
            from PyQt6 import QtCore, QtGui, QtWidgets
        except ImportError:
            offer_qt_install()
            return

    W = QtWidgets

    class OptimizerWindow(W.QWidget):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("Optimizador de %s" % distro_pretty())
            self.resize(660, 620)
            self.setMinimumWidth(560)
            self.busy = False
            self.current = -1
            self.states = {}
            self.errors = {}
            self.buf = ""
            self.steps = [step for step in visible_steps() if step.default]

            self.proc = QtCore.QProcess(self)
            self.proc.setProcessChannelMode(
                QtCore.QProcess.ProcessChannelMode.MergedChannels)
            self.proc.readyReadStandardOutput.connect(self.on_output)
            self.proc.finished.connect(self.on_finished)
            self.proc.errorOccurred.connect(self.on_proc_error)

            root = W.QVBoxLayout(self)
            root.setContentsMargins(24, 24, 24, 18)
            root.setSpacing(12)

            title = W.QLabel("Optimizador de %s" % distro_pretty())
            title_font = title.font()
            title_font.setPointSize(18)
            title_font.setBold(True)
            title.setFont(title_font)
            root.addWidget(title)

            subtitle = W.QLabel(
                "Repositorios, gestor de paquetes y códecs. "
                "Pulsa «Iniciar» y se pedirá la contraseña de administrador.")
            subtitle.setWordWrap(True)
            subtitle.setStyleSheet("color: palette(mid);")
            root.addWidget(subtitle)

            self.headline = W.QLabel("Listo para comenzar")
            self.headline.setStyleSheet("color: palette(mid);")
            root.addWidget(self.headline)

            card = W.QFrame()
            card.setObjectName("card")
            card.setStyleSheet(
                "QFrame#card { border: 1px solid palette(mid);"
                " border-radius: 14px; }")
            card_layout = W.QVBoxLayout(card)
            card_layout.setContentsMargins(14, 14, 14, 14)
            card_layout.setSpacing(6)

            self.rows = {}
            for step in self.steps:
                row = W.QFrame()
                row.setObjectName("stepRow")
                row_layout = W.QHBoxLayout(row)
                row_layout.setContentsMargins(10, 8, 10, 8)
                row_layout.setSpacing(12)

                dot = W.QLabel()
                dot.setFixedSize(20, 20)
                effect = W.QGraphicsDropShadowEffect(dot)
                effect.setBlurRadius(16)
                effect.setOffset(0, 0)
                dot.setGraphicsEffect(effect)

                text_layout = W.QVBoxLayout()
                text_layout.setSpacing(2)
                label = W.QLabel("<b>%s</b>" % step.label)
                status = W.QLabel("Pendiente")
                status.setStyleSheet(
                    "color: palette(mid); font-size: 11px;")
                text_layout.addWidget(label)
                text_layout.addWidget(status)

                row_layout.addWidget(dot)
                row_layout.addLayout(text_layout, 1)
                card_layout.addWidget(row)

                self.rows[step.id] = {
                    "frame": row,
                    "dot": dot,
                    "effect": effect,
                    "status": status,
                }
                self.set_state(step.id, "pending")

            if not self.rows:
                card_layout.addWidget(W.QLabel(
                    "No hay pasos disponibles para esta distribución."))
            card_layout.addStretch(1)
            root.addWidget(card, 1)

            self.progress = W.QProgressBar()
            self.progress.setRange(0, max(1, len(self.steps)))
            self.progress.setValue(0)
            self.progress.setTextVisible(False)
            self.progress.setFixedHeight(6)
            self.progress.setStyleSheet(
                "QProgressBar { border: none; background-color:"
                " palette(midlight); border-radius: 3px; }"
                "QProgressBar::chunk { background-color: #34c759;"
                " border-radius: 3px; }")
            root.addWidget(self.progress)

            self.footer = W.QWidget()
            footer_layout = W.QHBoxLayout(self.footer)
            footer_layout.setContentsMargins(0, 0, 0, 0)
            self.footer_label = W.QLabel("")
            self.footer_label.setStyleSheet(
                "font-size: 15px; font-weight: 600;")
            footer_layout.addWidget(self.footer_label, 1)
            self.btn_start = W.QPushButton("Iniciar")
            self.btn_start.setDefault(True)
            self.btn_start.clicked.connect(self.start_all)
            footer_layout.addWidget(self.btn_start)
            self.btn_details = W.QPushButton("Detalles")
            self.btn_details.clicked.connect(self.show_details)
            self.btn_details.hide()
            footer_layout.addWidget(self.btn_details)
            self.btn_close = W.QPushButton("Cerrar")
            self.btn_close.clicked.connect(self.close)
            self.btn_close.hide()
            footer_layout.addWidget(self.btn_close)
            self.footer.hide()
            root.addWidget(self.footer)

            self.center()

            if not self.steps:
                self.headline.setText("Distribución no soportada")
                self.footer_label.setText(
                    "<span style='color:#b8bec6;'>●</span> "
                    "No hay pasos disponibles para este sistema")
                self.btn_start.hide()
                self.btn_close.show()
                self.footer.show()
            else:
                self.footer_label.setText(
                    "<span style='color:#b8bec6;'>●</span> "
                    "Listo para comenzar")
                self.btn_start.setFocus()
                self.footer.show()

        def center(self):
            screen = W.QApplication.primaryScreen()
            if not screen:
                return
            frame = self.frameGeometry()
            frame.moveCenter(screen.availableGeometry().center())
            self.move(frame.topLeft())

        def set_state(self, step_id, state):
            row = self.rows.get(step_id)
            if not row:
                return
            self.states[step_id] = state
            styles = {
                "pending": (
                    "#b8bec6", "#e3e7ec",
                    QtGui.QColor(184, 190, 198, 120),
                    "Pendiente", "palette(mid)"),
                "running": (
                    "#f5c542", "#ffe9a3",
                    QtGui.QColor(245, 197, 66, 200),
                    "En curso…", "#f5c542"),
                "done": (
                    "#34c759", "#b7f0c8",
                    QtGui.QColor(52, 199, 89, 190),
                    "Completado", "#34c759"),
                "error": (
                    "#e74c3c", "#ffb3aa",
                    QtGui.QColor(231, 76, 60, 190),
                    "Error", "#e74c3c"),
            }
            background, border, glow, text, frame_border = styles[state]
            row["dot"].setStyleSheet(
                "background-color: %s; border: 2px solid %s;"
                " border-radius: 10px;" % (background, border))
            row["effect"].setColor(glow)
            row["status"].setText(text)
            row["status"].setStyleSheet(
                "color: palette(mid); font-size: 11px;")
            row["frame"].setStyleSheet(
                "QFrame#stepRow { background-color: transparent;"
                " border: 1px solid %s; border-radius: 10px; }"
                % frame_border)

        def start_all(self):
            if self.busy or not self.steps:
                return
            self.busy = True
            self.current = -1
            self.errors = {}
            self.buf = ""
            self.footer.hide()
            self.btn_start.hide()
            self.btn_close.hide()
            self.btn_details.hide()
            self.headline.setText("Esperando permisos de administrador…")

            ids = [step.id for step in self.steps]
            args = [sys.executable, SCRIPT_PATH, "--root-run",
                    "--user", getpass.getuser(), "--steps", ",".join(ids)]

            if os.environ.get("OPTIMIZER_DRY_RUN") == "1":
                args.append("--dry-run")
                self.proc.start(args[0], args[1:])
            else:
                self.proc.start("pkexec", args)

        def on_output(self):
            data = bytes(self.proc.readAllStandardOutput()).decode(
                "utf-8", "replace")
            self.buf += data
            *lines, self.buf = self.buf.split("\n")
            for line in lines:
                self.handle_line(line.rstrip("\r"))

        def handle_line(self, line):
            line = line.rstrip("\r")
            if not line:
                return

            if line.startswith("@@PROGRESS "):
                parts = line.split()
                if len(parts) != 3:
                    return
                try:
                    index = int(parts[1])
                    total = int(parts[2])
                except ValueError:
                    return
                self.current = index - 1
                self.progress.setRange(0, total)
                self.progress.setValue(index - 1)
                if 0 <= self.current < len(self.steps):
                    step = self.steps[self.current]
                    self.set_state(step.id, "running")
                    self.headline.setText(
                        "Paso %d de %d · %s"
                        % (index, total, step.label))
                return

            if line.startswith("[OK]"):
                if 0 <= self.current < len(self.steps):
                    step = self.steps[self.current]
                    self.set_state(step.id, "done")
                    self.progress.setValue(self.current + 1)
                return

            if line.startswith("[FALLÓ]"):
                detail = line[len("[FALLÓ]"):].strip()
                if ": " in detail:
                    detail = detail.split(": ", 1)[1]
                if 0 <= self.current < len(self.steps):
                    step = self.steps[self.current]
                    self.errors[step.id] = detail
                    self.set_state(step.id, "error")
                return

        def mark_unfinished_as_error(self):
            for step in self.steps:
                if self.states.get(step.id) == "running":
                    self.set_state(step.id, "error")

        def on_proc_error(self, error):
            if error == QtCore.QProcess.ProcessError.FailedToStart:
                self.busy = False
                self.finish_error(
                    "No se pudo ejecutar pkexec. ¿Está instalado polkit?")

        def on_finished(self, code, status):
            if self.buf.strip():
                self.handle_line(self.buf.rstrip("\r\n"))
            self.buf = ""
            self.busy = False

            if status == QtCore.QProcess.ExitStatus.CrashExit:
                self.mark_unfinished_as_error()
                self.finish_error("El proceso se cerró inesperadamente.")
                return

            if code == 0:
                for step in self.steps:
                    self.set_state(step.id, "done")
                self.progress.setValue(len(self.steps))
                self.finish_success()
            elif code == 3:
                self.mark_unfinished_as_error()
                self.finish_warning()
            elif code == 126:
                self.finish_cancel()
            elif code == 127:
                self.finish_error(
                    "No se pudo ejecutar pkexec. ¿Está instalado polkit?")
            else:
                self.mark_unfinished_as_error()
                self.finish_error(
                    "El proceso terminó con código %d." % code)

        def finish_success(self):
            self.headline.setText("Todo listo")
            self.footer_label.setText(
                "<span style='color:#34c759;'>●</span> "
                "Optimización completada")
            self.btn_start.hide()
            self.btn_details.show()
            self.btn_close.show()
            self.btn_close.setFocus()
            self.footer.show()

        def finish_warning(self):
            self.headline.setText("Optimización terminada")
            self.footer_label.setText(
                "<span style='color:#f5c542;'>●</span> "
                "Optimización terminada con avisos")
            self.btn_start.hide()
            self.btn_details.show()
            self.btn_close.show()
            self.btn_close.setFocus()
            self.footer.show()

        def finish_cancel(self):
            self.headline.setText("Permiso cancelado")
            self.footer_label.setText(
                "<span style='color:#b8bec6;'>●</span> "
                "No se cambió nada")
            self.btn_start.hide()
            self.btn_details.hide()
            self.btn_close.show()
            self.btn_close.setFocus()
            self.footer.show()

        def finish_error(self, message):
            self.headline.setText("No se pudo completar")
            self.footer_label.setText(
                "<span style='color:#e74c3c;'>●</span> " + message)
            self.btn_start.hide()
            self.btn_details.show()
            self.btn_close.show()
            self.btn_close.setFocus()
            self.footer.show()

        def friendly_error(self, detail):
            text = (detail or "").lower()
            if "no se pudieron instalar" in text:
                return ("Algunos componentes no se pudieron descargar o no "
                        "estaban disponibles. Comprueba la conexión y vuelve "
                        "a intentarlo.")
            if "no se pudieron verificar" in text:
                return ("La instalación no se pudo confirmar del todo. Puede "
                        "que falte algún componente; vuelve a intentarlo.")
            if "índices" in text:
                return ("No se pudo consultar la lista de actualizaciones. "
                        "Revisa la conexión a Internet y vuelve a intentarlo.")
            if "tiempo de espera" in text:
                return ("La descarga tardó demasiado. Revisa la conexión y "
                        "vuelve a intentarlo.")
            if "espacio" in text:
                return ("Parece que falta espacio libre en el disco. Libera "
                        "algo de espacio y vuelve a intentarlo.")
            if "no se encontró el comando" in text:
                return ("Falta una herramienta necesaria en el sistema. "
                        "Vuelve a abrir la aplicación después de actualizar.")
            if "no se pudo ejecutar" in text:
                return ("El sistema no pudo iniciar una de las tareas. "
                        "Vuelve a intentarlo.")
            return ("Esta parte no se pudo completar. Vuelve a intentarlo; "
                    "si el problema continúa, revisa la conexión y el espacio "
                    "libre en disco.")

        def show_details(self):
            descriptions = {
                "repos": (
                    "Se han preparado los repositorios complementarios sin "
                    "modificar los que ya tenías configurados: los códecs y "
                    "los paquetes se descargan desde las fuentes "
                    "oficiales de tu versión."),
                "mirror": (
                    "Se han comprobado los servidores disponibles en modo "
                    "solo lectura, sin cambiar los repositorios ni los "
                    "mirrors configurados."),
                "pkgopt": (
                    "Se ha optimizado el gestor de paquetes (sin tocar "
                    "repositorios ni pacman.conf) para descargar varios "
                    "archivos a la vez y reintentar si una descarga falla."),
                "componentes": (
                    "Se han instalado los componentes que faltaban para el "
                    "escritorio: wl-clipboard (wl-copy) para el portapapeles "
                    "en Wayland y pipewire-alsa para que las aplicaciones "
                    "detecten el micrófono y el audio de PipeWire. También se "
                    "han dejado las carpetas de usuario con permisos seguros."),
                "codecs": (
                    "Se han instalado los códecs de audio y vídeo: FFmpeg, "
                    "los complementos de GStreamer, MP3 y los formatos "
                    "modernos. Con esto deberías poder reproducir la mayoría "
                    "de archivos multimedia y los vídeos de los juegos."),
                "vaapi": (
                    "Se ha instalado la aceleración por hardware para vídeo "
                    "en tarjetas Intel/AMD y las herramientas para "
                    "comprobarla. Ayuda a reproducir vídeo con menos esfuerzo "
                    "del procesador."),
                "arch_multilib": (
                    "Se ha comprobado el repositorio [multilib] de 32 bits "
                    "sin modificar /etc/pacman.conf."),
            }
            done = [step for step in self.steps
                    if self.states.get(step.id) == "done"]
            errors = [step for step in self.steps
                      if self.states.get(step.id) == "error"]
            pending = [step for step in self.steps
                       if self.states.get(step.id) not in ("done", "error")]

            if errors:
                if len(errors) == 1:
                    headline = ("La optimización terminó, pero 1 parte no se "
                                "pudo completar.")
                else:
                    headline = ("La optimización terminó, pero %d partes no "
                                "se pudieron completar." % len(errors))
                color = "#e74c3c"
            elif pending:
                headline = "La optimización no llegó a completarse."
                color = "#f5c542"
            else:
                headline = "¡Todo ha ido bien!"
                color = "#34c759"

            parts = [
                "<h2 style='color:%s;'>%s</h2>" % (color, headline),
                "<p>Se completaron <b>%d de %d</b> tareas.</p>"
                % (len(done), len(self.steps)),
            ]
            if pending:
                parts.append("<p>Algunas tareas no llegaron a ejecutarse.</p>")
            parts.append("<hr>")

            for step in self.steps:
                state = self.states.get(step.id, "pending")
                if state == "done":
                    status = "Correcto"
                    status_color = "#34c759"
                    explanation = descriptions.get(
                        step.id, "Esta tarea terminó correctamente.")
                elif state == "error":
                    status = "No se pudo completar"
                    status_color = "#e74c3c"
                    explanation = self.friendly_error(
                        self.errors.get(step.id))
                else:
                    status = "No se ejecutó"
                    status_color = "#b8bec6"
                    explanation = "Esta tarea no llegó a ejecutarse."
                parts.append(
                    "<p style='margin-bottom:2px;'>"
                    "<span style='color:%s;'>●</span> <b>%s</b> "
                    "<span style='color:%s;'>— %s</span></p>"
                    "<p style='margin-top:0px; color:#8a8f98;'>%s</p>"
                    % (status_color, step.label, status_color, status,
                       explanation))

            parts.append("<hr>")
            parts.append(
                "<p style='color:#8a8f98;'>No se ha añadido soporte "
                "para DVD comerciales porque no es necesario para reproducir "
                "archivos multimedia ni para juegos.</p>")

            dialog = W.QDialog(self)
            dialog.setWindowTitle("Detalles de la optimización")
            dialog.resize(680, 620)
            layout = W.QVBoxLayout(dialog)

            text = W.QTextBrowser()
            text.setOpenExternalLinks(False)
            text.setHtml("".join(parts))
            layout.addWidget(text, 1)

            buttons = W.QHBoxLayout()
            buttons.addStretch(1)
            close = W.QPushButton("Cerrar")
            close.clicked.connect(dialog.accept)
            close.setDefault(True)
            buttons.addWidget(close)
            layout.addLayout(buttons)
            dialog.exec()

        def closeEvent(self, event):
            if self.busy:
                W.QMessageBox.warning(
                    self, "Optimización en curso",
                    "Espera a que termine antes de cerrar la ventana.")
                event.ignore()
            else:
                event.accept()

    app = W.QApplication(sys.argv)
    window = OptimizerWindow()
    window.show()
    sys.exit(app.exec())



# --------------------------------------------------------------------------
#  Entrada principal
# --------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(
        description="Optimizador posterior a la instalación para Debian, "
                    "Ubuntu, Fedora, Arch y openSUSE.")
    parser.add_argument("--detect", action="store_true",
                        help="muestra el sistema detectado")
    parser.add_argument("--list", action="store_true",
                        help="lista los pasos disponibles")
    parser.add_argument("--check", action="store_true",
                        help="comprueba dependencias")
    parser.add_argument("--self-test", action="store_true",
                        help="ejecuta pruebas internas")
    parser.add_argument("--root-run", action="store_true",
                        help="uso interno: ejecuta los pasos como root")
    parser.add_argument("--dry-run", action="store_true",
                        help="simula sin cambiar el sistema")
    parser.add_argument("--user", default="",
                        help="usuario que lanzó la interfaz")
    parser.add_argument("--steps", default="",
                        help="lista de pasos separados por comas, o «all»")
    args = parser.parse_args()

    if args.self_test:
        sys.exit(run_self_tests())
    if args.detect:
        print_detect()
        return
    if args.list:
        print_list()
        return
    if args.check:
        print_check()
        return
    if args.root_run:
        step_ids = [item.strip() for item in args.steps.split(",")
                    if item.strip()]
        if not step_ids:
            sys.exit("Falta --steps para --root-run.")
        user = args.user or getpass.getuser()
        sys.exit(root_run(user, step_ids, args.dry_run))
    run_gui()


if __name__ == "__main__":
    main()
