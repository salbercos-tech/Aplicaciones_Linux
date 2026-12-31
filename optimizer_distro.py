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
  - Repositorios base y complementarios:
      * Debian: activa contrib, non-free y non-free-firmware.
      * Ubuntu: activa main, restricted, universe y multiverse.
      * Fedora: instala RPM Fusion Free y Nonfree.
      * Arch: activa [extra] (y opcionalmente [multilib]).
      * openSUSE: activa los repositorios estándar y añade Packman.
  - Actualización del sistema con el gestor de cada distribución.
  - Optimización del gestor de paquetes:
      * APT: descargas en paralelo, reintentos y caché.
      * DNF: descargas en paralelo y selección de mirror (DNF4).
      * pacman: ParallelDownloads y reflector para elegir el mirror más rápido.
      * Zypper: conexiones concurrentes y reintentos.
  - Códecs de audio y vídeo (FFmpeg, GStreamer, MP3, VA-API/VDPAU).
  - Audio y micrófono con PipeWire/ALSA (pipewire-alsa, WirePlumber, UCM,
    topología y firmware SOF) en todas las distribuciones.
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
import os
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

CDROM_MARK = "cdrom desactivado por el optimizador: el CD ya no es necesario"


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


def _enable_deb822(text, components, family):
    chunks = re.split(r"(\n[ \t]*\n)", text)
    changed = False
    out = []
    for chunk in chunks:
        if not chunk:
            out.append(chunk)
            continue
        if re.fullmatch(r"\n[ \t]*\n", chunk):
            out.append(chunk)
            continue
        lines = chunk.splitlines()
        fields = _fold_deb822(lines)
        if not fields:
            out.append(chunk)
            continue
        keys = {field[0]: field for field in fields}
        uris = keys.get("uris", [None, "", 0, 0])[1]
        uri_tokens = uris.split()
        # Si la estrofa mezcla un host oficial con otro de terceros, no se toca.
        if not uri_tokens or not all(_is_official_uri(token, family)
                                     for token in uri_tokens):
            out.append(chunk)
            continue
        if family == "debian":
            suites = keys.get("suites", [None, "", 0, 0])[1].split()
            if any(_is_debian_security_uri(token) for token in uri_tokens) \
                    or any(_is_security_suite(suite) for suite in suites):
                out.append(chunk)
                continue
        enabled = keys.get("enabled", [None, "yes", 0, 0])[1]
        if not _deb822_enabled(enabled):
            out.append(chunk)
            continue
        types = keys.get("types", [None, "deb", 0, 0])[1].lower().split()
        if "deb" not in types:
            out.append(chunk)
            continue
        comp_field = keys.get("components")
        if comp_field:
            parts = comp_field[1].split()
            missing = [item for item in components if item not in parts]
            if missing:
                lines[comp_field[2]:comp_field[3]] = [
                    "Components: " + " ".join(parts + missing)]
                changed = True
        else:
            suites = keys.get("suites")
            index = suites[3] if suites else len(lines)
            lines.insert(index, "Components: " + " ".join(components))
            changed = True
        new_chunk = "\n".join(lines)
        if chunk.endswith("\n"):
            new_chunk += "\n"
        out.append(new_chunk)
    return "".join(out), changed


def _enable_list(text, components, family):
    out = []
    changed = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") \
                or line.startswith((" ", "\t")):
            out.append(line)
            continue
        tokens = stripped.split()
        if len(tokens) > 1 and tokens[0] in ("deb", "deb-src") \
                and tokens[1].startswith("cdrom:"):
            out.append("# %s   # %s" % (line.strip(), CDROM_MARK))
            changed = True
            continue
        parsed = _parse_apt_list_line(line)
        if not parsed:
            out.append(line)
            continue
        kind, uri_index, tokens = parsed
        if kind != "deb" or len(tokens) <= uri_index + 1:
            out.append(line)
            continue
        uri = tokens[uri_index]
        if not _is_official_uri(uri, family):
            out.append(line)
            continue
        if family == "debian" and (
                _is_debian_security_uri(uri)
                or _is_security_suite(tokens[uri_index + 1])):
            out.append(line)
            continue
        current = tokens[uri_index + 2:]
        missing = [item for item in components if item not in current]
        if missing:
            line = " ".join(tokens + missing)
            changed = True
        out.append(line)
    return "\n".join(out).rstrip() + "\n", changed


def debian_components_for_distro():
    info = os_release()
    is_ubuntu = (distro_id() == "ubuntu"
                 or "ubuntu" in (info.get("ID_LIKE") or "").lower().split())
    return (UBUNTU_COMPONENTS if is_ubuntu else DEBIAN_COMPONENTS), is_ubuntu


def enable_debian_components(stamp):
    components, is_ubuntu = debian_components_for_distro()
    family = "ubuntu" if is_ubuntu else "debian"
    changed = []
    for path in apt_source_files():
        text = read_text(path)
        if path.endswith(".sources"):
            new_text, modified = _enable_deb822(text, components, family)
        else:
            new_text, modified = _enable_list(text, components, family)
        if not modified:
            continue
        if DRY_RUN:
            say("[simulación] Activaría componentes en %s" % path)
        else:
            backup(path, stamp)
            _write_file(path, new_text)
            say("Componentes activados en %s" % path)
        changed.append(path)
    return changed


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


def _apt_text_has_rewritable(text, family, kind):
    if kind == "sources":
        for fields in _iter_deb822_entries(text):
            if not _deb822_enabled(fields.get("enabled", "yes")):
                continue
            types = fields.get("types", "deb").lower().split()
            if "deb" not in types and "deb-src" not in types:
                continue
            if any(_is_rewritable_apt_uri(token, family)
                   for token in fields.get("uris", "").split()):
                return True
        return False
    for line in text.splitlines():
        parsed = _parse_apt_list_line(line)
        if not parsed:
            continue
        _, uri_index, tokens = parsed
        if _is_rewritable_apt_uri(tokens[uri_index], family):
            return True
    return False


def apt_has_rewritable(family):
    for path in apt_source_files():
        kind = "sources" if path.endswith(".sources") else "list"
        if _apt_text_has_rewritable(read_text(path), family, kind):
            return True
    return False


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


def _rewrite_apt_text(text, family, new_base, kind="list"):
    """Reescribe solo URIs activos y oficiales; no toca comentarios ni terceros."""
    new_base = new_base.rstrip("/")
    if kind == "sources":
        chunks = re.split(r"(\n[ \t]*\n)", text)
        out = []
        for chunk in chunks:
            if not chunk or re.fullmatch(r"\n[ \t]*\n", chunk):
                out.append(chunk)
                continue
            lines = chunk.splitlines()
            fields = _fold_deb822(lines)
            keys = {field[0]: field for field in fields}
            enabled = keys.get("enabled")
            if enabled and not _deb822_enabled(enabled[1]):
                out.append(chunk)
                continue
            types = keys.get("types", [None, "deb", 0, 0])[1].lower().split()
            if "deb" not in types and "deb-src" not in types:
                out.append(chunk)
                continue
            uris_field = keys.get("uris")
            if not uris_field:
                out.append(chunk)
                continue
            tokens = uris_field[1].split()
            new_tokens = [_rewrite_apt_uri(token, family, new_base)
                          for token in tokens]
            if new_tokens == tokens:
                out.append(chunk)
                continue
            lines[uris_field[2]:uris_field[3]] = [
                "URIs: " + " ".join(new_tokens)]
            new_chunk = "\n".join(lines)
            if chunk.endswith("\n"):
                new_chunk += "\n"
            out.append(new_chunk)
        return "".join(out)

    out = []
    for line in text.splitlines():
        parsed = _parse_apt_list_line(line)
        if parsed:
            _, uri_index, tokens = parsed
            new_uri = _rewrite_apt_uri(tokens[uri_index], family, new_base)
            if new_uri != tokens[uri_index]:
                tokens = list(tokens)
                tokens[uri_index] = new_uri
                line = " ".join(tokens)
        out.append(line)
    result = "\n".join(out)
    if text.endswith("\n"):
        result += "\n"
    return result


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


def apt_apply_mirror(family, best, stamp):
    changed = []
    for path in apt_source_files():
        text = read_text(path)
        kind = "sources" if path.endswith(".sources") else "list"
        new_text = _rewrite_apt_text(text, family, best, kind)
        if new_text == text:
            continue
        say("%s -> %s" % (path, best))
        if DRY_RUN:
            say("[simulación] Reescribiría %s" % path)
            changed.append((path, None))
            continue
        saved = backup(path, stamp)
        _write_file(path, new_text)
        changed.append((path, saved))
    if not changed:
        say("Los archivos de APT ya usan ese mirror.")
        return
    if DRY_RUN:
        return
    code = apt_update_report()
    if code == 0:
        return
    warn("El mirror elegido no funciona; se restaura la configuración anterior.")
    for path, saved in changed:
        restore_backup(path, saved)
    apt_update_report()
    raise RuntimeError("No se pudo usar el mirror %s." % best)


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
    new_text, changed = _set_ini_value(
        text, "options", "ParallelDownloads", "10",
        sep=" = ", uncomment=True)
    if changed:
        write_conf(path, new_text, stamp)
        say("pacman.conf configurado con ParallelDownloads = 10.")
    else:
        say("pacman.conf ya estaba optimizado.")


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
        say("Componentes activados en: " + ", ".join(changed))
    else:
        say("Los repositorios ya tenían los componentes necesarios "
            "(o el mirror no es oficial).")
    code = apt_update_report()
    if code != 0:
        warn("Los índices de APT no se actualizaron correctamente.")
        return
    check_code, _ = run(["apt-cache", "show", "ffmpeg"])
    if check_code != 0:
        warn("«ffmpeg» no aparece en los índices. Revisa que el mirror "
             "tenga los componentes non-free/multiverse.")


def fedora_version():
    code, out = run(["rpm", "-E", "%fedora"])
    value = out.strip()
    if re.fullmatch(r"\d+", value):
        return value
    value = distro_version().split(".")[0]
    return value if re.fullmatch(r"\d+", value) else None


def _enable_repo_sections(text, sections):
    """Activa enabled=1 en las secciones indicadas de un archivo .repo."""
    wanted = set(sections)
    lines = text.splitlines()
    out = []
    found = set()
    in_section = None
    has_enabled = False
    changed = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_section and not has_enabled:
                out.append("enabled=1")
                changed = True
            name = stripped[1:-1].strip()
            in_section = name if name in wanted else None
            if in_section:
                found.add(in_section)
                has_enabled = False
            out.append(line)
            continue
        if in_section and stripped and not stripped.startswith(("#", ";")):
            if "=" in stripped:
                key, value = stripped.split("=", 1)
                if key.strip().lower() == "enabled":
                    has_enabled = True
                    if value.strip() != "1":
                        indent = line[:len(line) - len(line.lstrip())]
                        out.append(indent + "enabled=1")
                        changed = True
                        continue
        out.append(line)
    if in_section and not has_enabled:
        out.append("enabled=1")
        changed = True
    new_text = "\n".join(out)
    if text.endswith("\n") and new_text:
        new_text += "\n"
    return new_text, changed, found


FEDORA_REPO_OVERRIDE_FILE = "/etc/dnf/repos.override.d/99-optimizador.repo"


def fedora_repo_override_text(repo_ids):
    parts = ["# Generado por Optimizador del sistema"]
    for repo_id in repo_ids:
        parts += ["", "[%s]" % repo_id, "enabled=1"]
    return "\n".join(parts).rstrip() + "\n"


def _fedora_enable_repo_files(repo_ids, stamp, verbose=True):
    """Activa repositorios editando los .repo de /etc (DNF4 y DNF5)."""
    pending = set(repo_ids)
    found = set()
    for folder in ("/etc/yum.repos.d", "/etc/distro.repos.d"):
        if not os.path.isdir(folder) or not pending:
            continue
        for name in sorted(os.listdir(folder)):
            if not name.endswith(".repo") or not pending:
                continue
            path = os.path.join(folder, name)
            text = read_text(path)
            if not text:
                continue
            new_text, changed, found_here = _enable_repo_sections(
                text, pending)
            if not found_here:
                continue
            found |= found_here
            pending -= found_here
            if changed:
                write_conf(path, new_text, stamp)
                if verbose:
                    say("Repositorios habilitados en %s: %s"
                        % (path, ", ".join(sorted(found_here))))
            elif verbose:
                say("Repositorios ya habilitados: %s"
                    % ", ".join(sorted(found_here)))
    if pending and verbose:
        warn("No se encontraron definiciones de estos repositorios: "
             + ", ".join(sorted(pending)))
    return found


def _fedora_release_rpm_url(repo, version):
    return ("https://mirrors.rpmfusion.org/%s/fedora/"
            "rpmfusion-%s-release-%s.noarch.rpm"
            % (repo, repo, version))


def ensure_fedora_repos(stamp):
    version = fedora_version()
    if not version:
        raise RuntimeError("No se pudo determinar la versión de Fedora.")
    needed = []
    for repo in ("free", "nonfree"):
        package = "rpmfusion-%s-release" % repo
        code, out = run(["rpm", "-q", "--qf", "%{VERSION}", package])
        installed = out.strip() if code == 0 else ""
        if installed.split(".")[0] != version:
            needed.append(_fedora_release_rpm_url(repo, version))
    if needed:
        say("Instalando o actualizando RPM Fusion…")
        stream(["dnf", "install", "-y"] + needed)
    else:
        say("RPM Fusion ya está instalado y actualizado.")

    repo_ids = [
        "rpmfusion-free",
        "rpmfusion-free-updates",
        "rpmfusion-nonfree",
        "rpmfusion-nonfree-updates",
        "fedora-cisco-openh264",
    ]
    # DNF5 lee los overrides de /etc/dnf/repos.override.d sin depender de
    # dnf5-plugins y también cubre repos en /usr/share/dnf5/repos.d.
    if dnf_major() >= 5:
        write_conf(FEDORA_REPO_OVERRIDE_FILE,
                   fedora_repo_override_text(repo_ids), stamp)
    # DNF4 no lee repos.override.d; además sirve de respaldo en /etc.
    _fedora_enable_repo_files(repo_ids, stamp, verbose=dnf_major() < 5)

    stream(["dnf", "makecache", "--refresh"])


def _enable_pacman_repo(text, repo):
    lines = text.splitlines()
    changed = False
    start = None
    pattern = re.compile(r"^\s*#?\s*\[%s\]\s*$" % re.escape(repo))
    for index, line in enumerate(lines):
        if pattern.match(line):
            if line.lstrip().startswith("#"):
                lines[index] = "[%s]" % repo
                changed = True
            start = index
            break
    if start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines += ["[%s]" % repo, "Include = /etc/pacman.d/mirrorlist"]
        start = len(lines) - 2
        changed = True

    end = len(lines)
    for index in range(start + 1, len(lines)):
        if re.match(r"^\s*\[.+\]\s*$", lines[index]):
            end = index
            break

    include_index = None
    active_source = False
    for index in range(start + 1, end):
        active = lines[index].lstrip()
        if active.startswith(("Server", "Include")):
            active_source = True
        if re.match(r"^\s*#?\s*Include\s*=\s*/etc/pacman\.d/mirrorlist",
                    lines[index]):
            include_index = index
    if active_source:
        # La sección ya tiene su propia fuente (posible mirror personalizado):
        # no se añade ni se descomenta nada más.
        pass
    elif include_index is not None:
        if lines[include_index].lstrip().startswith("#"):
            lines[include_index] = "Include = /etc/pacman.d/mirrorlist"
            changed = True
    else:
        lines.insert(end, "Include = /etc/pacman.d/mirrorlist")
        changed = True
    return "\n".join(lines).rstrip() + "\n", changed


def ensure_arch_repos(stamp):
    path = "/etc/pacman.conf"
    text = read_text(path)
    new_text, changed = _enable_pacman_repo(text, "extra")
    if changed:
        write_conf(path, new_text, stamp)
        say("Repositorio [extra] activado.")
    else:
        say("El repositorio [extra] ya estaba activo.")
    stream(["pacman", "-Sy", "--noconfirm"])


def _enable_arch_multilib(stamp):
    path = "/etc/pacman.conf"
    text = read_text(path)
    new_text, changed = _enable_pacman_repo(text, "multilib")
    if changed:
        write_conf(path, new_text, stamp)
        say("Repositorio [multilib] activado.")
    else:
        say("El repositorio [multilib] ya estaba activo.")
    stream(["pacman", "-Sy", "--noconfirm"])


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


def _suse_repo_enable(alias):
    stream(["zypper", "--non-interactive", "mr", "-e", alias])


def _suse_repo_remove(alias):
    stream(["zypper", "--non-interactive", "removerepo", alias])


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
            _suse_repo_enable(alias)
            say("Repositorio habilitado: %s" % alias)

    legacy = suse_repo_alias(repos, "videolan")
    if legacy:
        legacy_url = repos[legacy]["url"].rstrip("/") + "/"
        if legacy_url.startswith(
                "https://download.videolan.org/pub/videolan/vlc/SuSE/") \
                or legacy_url.startswith(
                    "http://download.videolan.org/pub/videolan/vlc/SuSE/"):
            try:
                _suse_repo_remove(legacy)
                say("Repositorio VideoLAN retirado: ya no es necesario "
                    "para los códecs ni para los juegos.")
                repos.pop(legacy, None)
            except RuntimeError as exc:
                warn("No se pudo retirar el repositorio VideoLAN: %s" % exc)

    alias = suse_repo_alias(repos, "packman")
    url = packman_url()
    if alias:
        info = repos[alias]
        if not info["enabled"]:
            _suse_repo_enable(alias)
        if info["url"].rstrip("/") != url.rstrip("/"):
            warn("El repositorio Packman existente usa otra URL (%s). "
                 "No se modifica." % info["url"])
        else:
            say("Packman ya está configurado.")
    else:
        _suse_repo_add(url, "packman", "Packman")
        say("Repositorio Packman añadido: %s" % url)

    _suse_refresh()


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
#  Pasos de la aplicación
# --------------------------------------------------------------------------
DEBIAN_CODECS = [
    "ffmpeg",
    "gstreamer1.0-plugins-base",
    "gstreamer1.0-plugins-good",
    "gstreamer1.0-plugins-bad",
    "gstreamer1.0-plugins-ugly",
    "gstreamer1.0-libav",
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
    "gstreamer1.0-vaapi",
]

DEBIAN_AUDIO = [
    "pipewire",
    "pipewire-alsa",
    "pipewire-pulse",
    "wireplumber",
    "pipewire-audio",
    "gstreamer1.0-pipewire",
    "alsa-utils",
    "alsa-ucm-conf",
    "alsa-topology-conf",
    "libasound2-plugins",
    "firmware-sof-signed",
    "libspa-0.2-bluetooth",
    "pavucontrol",
]


def fedora_major_version(version=None):
    value = fedora_version() if version is None else version
    major = str(value or "").split(".")[0]
    return int(major) if major.isdigit() else None


def fedora_libav_package(version=None):
    major = fedora_major_version(version)
    if major is not None and major < 43:
        return "gstreamer1-libav"
    return "gstreamer1-plugin-libav"


def fedora_codecs_packages(version=None):
    packages = [
        "gstreamer1-plugins-base",
        "gstreamer1-plugins-good",
        "gstreamer1-plugins-good-extras",
        "gstreamer1-plugins-bad-free",
        "gstreamer1-plugins-bad-free-extras",
        "gstreamer1-plugins-bad-freeworld",
        "gstreamer1-plugins-ugly-free",
        "gstreamer1-plugins-ugly",
        fedora_libav_package(version),
        "gstreamer1-plugin-openh264",
        "lame",
        "lame-libs",
        "libheif-freeworld",
        "pipewire-codec-aptx",
        "ffmpeg",
    ]
    return packages


FEDORA_AUDIO = [
    "pipewire",
    "pipewire-alsa",
    "pipewire-pulseaudio",
    "wireplumber",
    "pipewire-utils",
    "pipewire-gstreamer",
    "pipewire-jack-audio-connection-kit",
    "alsa-utils",
    "alsa-ucm",
    "alsa-topology",
    # En Fedora «alsa-sof-firmware» y «alsa-firmware» son excluyentes:
    # se instala el firmware SOF, habitual en portátiles modernos.
    "alsa-sof-firmware",
    "alsa-plugins-pulseaudio",
    "pavucontrol",
]


def fedora_vaapi_packages(version=None):
    major = fedora_major_version(version)
    packages = [
        "intel-media-driver",
        "libva-intel-driver",
        "libva-utils",
        "mesa-va-drivers-freeworld",
        "vdpauinfo",
        "gstreamer1-vaapi",
    ]
    if major is None or major <= 43:
        packages += ["mesa-vdpau-drivers-freeworld", "libvdpau-va-gl"]
    return packages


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

ARCH_AUDIO = [
    "pipewire",
    "pipewire-audio",
    "pipewire-alsa",
    "pipewire-pulse",
    "wireplumber",
    "gst-plugin-pipewire",
    "alsa-utils",
    "alsa-ucm-conf",
    "alsa-topology-conf",
    "alsa-plugins",
    "alsa-firmware",
    "sof-firmware",
    "pavucontrol",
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


def suse_packman_gstreamer_codecs(info=None):
    info = os_release() if info is None else info
    distro = (info.get("ID") or "").lower()
    version = info.get("VERSION_ID") or ""
    if distro == "opensuse-leap":
        major = version.split(".")[0]
        if major.isdigit() and int(major) < 16:
            # Packman no publica gstreamer-plugins-*-codecs para Leap 15.x.
            return False
    return True


def suse_audio_packages(info=None):
    info = os_release() if info is None else info
    distro = (info.get("ID") or "").lower()
    version = info.get("VERSION_ID") or ""
    packages = [
        "pipewire",
        "pipewire-alsa",
        "pipewire-pulseaudio",
        "wireplumber",
        "pipewire-tools",
        "pipewire-spa-plugins-0_2",
        "gstreamer-plugin-pipewire",
        "alsa-utils",
        "alsa-ucm-conf",
        "alsa-firmware",
        "sof-firmware",
        "pavucontrol",
    ]
    major = version.split(".")[0]
    # Leap 16 no publica alsa-topology-conf (Tumbleweed y Leap 15 sí).
    if not (distro == "opensuse-leap" and major.isdigit()
            and int(major) >= 16):
        packages.append("alsa-topology-conf")
    return packages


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
    stamp = ctx["stamp"]
    if FAMILY in ("debian", "ubuntu"):
        if not apt_has_rewritable(FAMILY):
            warn("Las fuentes de APT no usan un mirror oficial reescribible; "
                 "no se modifica la configuración.")
            return
        suite = apt_main_suite(FAMILY)
        if not suite:
            warn("No se pudo determinar la suite de Debian/Ubuntu.")
            return
        best = apt_fastest_mirror(FAMILY, suite)
        if not best:
            warn("No se pudo medir ningún mirror; se mantiene la "
                 "configuración actual.")
            return
        say("Mirror más rápido: %s" % best)
        apt_apply_mirror(FAMILY, best, stamp)
    elif FAMILY == "fedora":
        say("Fedora usa metalink y el mirror más cercano automáticamente.")
        stream(["dnf", "makecache", "--refresh"])
    elif FAMILY == "arch":
        if not shutil.which("reflector"):
            pacman_install(["reflector"])
        mirrorlist = "/etc/pacman.d/mirrorlist"
        saved = backup(mirrorlist, stamp)
        try:
            stream(["reflector", "--latest", "20", "--protocol", "https",
                    "--sort", "rate", "--save", mirrorlist])
        except RuntimeError:
            warn("No se pudo ordenar por velocidad con HTTPS; se prueba "
                 "sin restringir el protocolo.")
            try:
                stream(["reflector", "--latest", "20", "--sort", "rate",
                        "--save", mirrorlist])
            except RuntimeError:
                restore_backup(mirrorlist, saved)
                raise
        stream(["pacman", "-Sy", "--noconfirm"])
    elif FAMILY == "suse":
        say("openSUSE usa el redirector de download.opensuse.org, que "
            "selecciona un mirror cercano.")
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


def step_upgrade(ctx):
    if FAMILY in ("debian", "ubuntu"):
        code = apt_update_report()
        if code != 0:
            raise RuntimeError("No se pudieron actualizar los índices de APT.")
        stream(["apt-get", "upgrade", "-y"], env=apt_env())
    elif FAMILY == "fedora":
        stream(["dnf", "upgrade", "--refresh", "-y"])
    elif FAMILY == "arch":
        stream(["pacman", "-Syu", "--noconfirm"])
    elif FAMILY == "suse":
        info = os_release()
        command = "dup" if (info.get("ID") or "").lower() in (
            "opensuse-tumbleweed", "opensuse-slowroll") else "update"
        args = ["zypper", "--non-interactive", command, "-y", "-l"]
        if command == "dup":
            args.append("--allow-vendor-change")
        stream(args, ok_codes=(0, 102, 103))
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


def verify_packages(packages, kind="paquetes"):
    packages = list(packages)
    if DRY_RUN or not packages:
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
        raise RuntimeError("No se pudieron verificar estos %s: %s"
                           % (kind, ", ".join(missing)))
    say("%s verificados correctamente." % kind.capitalize())


def verify_codecs(packages):
    verify_packages(packages, "códecs")


def step_codecs(ctx):
    if FAMILY in ("debian", "ubuntu"):
        apt_install(DEBIAN_CODECS)
        verify_codecs(["ffmpeg", "gstreamer1.0-plugins-bad",
                       "gstreamer1.0-plugins-ugly", "libavcodec-extra"])
    elif FAMILY == "fedora":
        dnf_install(fedora_codecs_packages(), extra=["--allowerasing"])
        verify_codecs(["ffmpeg", "gstreamer1-plugins-bad-freeworld",
                       "gstreamer1-plugins-ugly", fedora_libav_package(),
                       "gstreamer1-plugin-openh264"])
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
        gst_codecs = []
        if suse_packman_gstreamer_codecs():
            gst_codecs = [
                "gstreamer-plugins-bad-codecs",
                "gstreamer-plugins-ugly-codecs",
            ]
        else:
            say("Esta versión de openSUSE no tiene códecs de GStreamer en "
                "Packman; se usan los de OSS.")
        packman_packages = list(gst_codecs) + ["libheif-ffmpeg"]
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
        verify_codecs(([ffmpeg] if ffmpeg else [])
                      + gst_codecs + ["libheif-ffmpeg"])
    else:
        raise RuntimeError("Distribución no soportada.")


def step_audio(ctx):
    if FAMILY in ("debian", "ubuntu"):
        apt_install(DEBIAN_AUDIO)
        verify_packages(DEBIAN_AUDIO, "paquetes de audio")
    elif FAMILY == "fedora":
        dnf_install(FEDORA_AUDIO, extra=["--allowerasing"])
        verify_packages(FEDORA_AUDIO, "paquetes de audio")
    elif FAMILY == "arch":
        pacman_install(ARCH_AUDIO)
        verify_packages(ARCH_AUDIO, "paquetes de audio")
    elif FAMILY == "suse":
        packages = suse_audio_packages()
        zypper_install(packages, extra=["--force-resolution"])
        verify_packages(packages, "paquetes de audio")
    else:
        raise RuntimeError("Distribución no soportada.")


def apt_package_available(package):
    code, out = run(["apt-cache", "show", package], timeout=30)
    return code == 0 and "Package:" in out


def _filter_available_apt(packages):
    if DRY_RUN:
        return list(packages)
    available = [package for package in packages
                 if apt_package_available(package)]
    if not available:
        return list(packages)
    for package in packages:
        if package not in available:
            warn("No está disponible «%s» en los repositorios de APT; "
                 "se omite." % package)
    return available


def step_vaapi(ctx):
    verify = []
    if FAMILY in ("debian", "ubuntu"):
        packages = _filter_available_apt(DEBIAN_VAAPI)
        apt_install(packages)
        verify += packages
        if FAMILY == "ubuntu":
            extra = _filter_available_apt(
                ["intel-media-va-driver-non-free"])
            apt_install(extra)
            verify += extra
    elif FAMILY == "fedora":
        packages = fedora_vaapi_packages()
        dnf_install(packages, extra=["--allowerasing"])
        verify += packages
    elif FAMILY == "arch":
        packages = ARCH_VAAPI
        pacman_install(packages)
        verify += packages
    elif FAMILY == "suse":
        packages = SUSE_VAAPI
        zypper_install(packages)
        verify += packages
    else:
        raise RuntimeError("Distribución no soportada.")
    verify_packages(verify, "paquetes de VA-API")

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
        "Repositorios base y complementarios", True, ALL_FAMILIES,
        "Activa non-free/multiverse (Debian/Ubuntu), RPM Fusion (Fedora), "
        "[extra] (Arch) o Packman y los repositorios estándar (openSUSE).",
        step_repos),
    Step(
        "mirror", "Repositorios",
        "Usar los servidores más rápidos", True, ALL_FAMILIES,
        "Mide mirrors oficiales y elige el más rápido en Debian/Ubuntu, "
        "configura reflector en Arch y actualiza los índices en Fedora y "
        "openSUSE.",
        step_mirror),
    Step(
        "arch_multilib", "Repositorios",
        "Activar [multilib] (32 bits)", False, ("arch",),
        "Solo Arch: habilita los paquetes de 32 bits para Steam, Wine y "
        "códecs de 32 bits.",
        step_arch_multilib),
    Step(
        "pkgopt", "Mantenimiento",
        "Optimizar el gestor de paquetes", True, ALL_FAMILIES,
        "Descargas en paralelo, reintentos y caché para APT, DNF, pacman o "
        "Zypper.",
        step_pkgopt),
    Step(
        "upgrade", "Mantenimiento",
        "Actualizar el sistema", True, ALL_FAMILIES,
        "Actualiza todos los paquetes instalados. Puede tardar bastante y "
        "requerir un reinicio.",
        step_upgrade),
    Step(
        "codecs", "Multimedia",
        "Códecs de audio y vídeo", True, ALL_FAMILIES,
        "Instala FFmpeg, los complementos de GStreamer (good/bad/ugly), "
        "MP3, contenedores habituales y los códecs completos de Packman en "
        "openSUSE.",
        step_codecs),
    Step(
        "audio", "Multimedia",
        "Audio y micrófono (PipeWire/ALSA)", True, ALL_FAMILIES,
        "Instala PipeWire con soporte ALSA (pipewire-alsa), WirePlumber, "
        "perfiles UCM/topología, plugins de ALSA y firmware SOF para "
        "altavoces y micrófonos. Si había PulseAudio, se sustituye por "
        "PipeWire (puede requerir cerrar sesión).",
        step_audio),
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
    reboot_hint()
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


def run_self_tests():
    tests = []

    def check(name, condition):
        tests.append((name, bool(condition)))
        say(("[OK] " if condition else "[FALLO] ") + name)

    source = "deb http://deb.debian.org/debian bookworm main\n"
    text, changed = _enable_list(source, DEBIAN_COMPONENTS, "debian")
    check("Debian: componentes añadidos",
          changed and "contrib" in text and "non-free-firmware" in text)

    source = ("deb http://security.debian.org/debian-security "
              "bookworm-security main\n")
    text, changed = _enable_list(source, DEBIAN_COMPONENTS, "debian")
    check("Debian: seguridad intacta", not changed and text == source)

    source = "deb cdrom:[Debian GNU/Linux]/ bookworm main\n"
    text, changed = _enable_list(source, DEBIAN_COMPONENTS, "debian")
    check("Debian: cdrom desactivado",
          changed and text.lstrip().startswith("#"))

    source = ("Types: deb\n"
              "URIs: http://deb.debian.org/debian\n"
              "Suites: bookworm bookworm-updates\n"
              "Components: main\n")
    text, changed = _enable_deb822(source, DEBIAN_COMPONENTS, "debian")
    check("Debian deb822: componentes",
          changed and "Components: main contrib non-free non-free-firmware"
          in text)

    source = ("Types: deb\n"
              "URIs: http://security.debian.org/debian-security\n"
              "Suites: bookworm-security\n"
              "Components: main\n")
    text, changed = _enable_deb822(source, DEBIAN_COMPONENTS, "debian")
    check("Debian deb822: seguridad intacta", not changed)

    source = "deb http://archive.ubuntu.com/ubuntu noble main\n"
    text, changed = _enable_list(source, UBUNTU_COMPONENTS, "ubuntu")
    check("Ubuntu: multiverse añadido",
          changed and "multiverse" in text)

    source = "deb http://security.ubuntu.com/ubuntu noble-security main\n"
    text, changed = _enable_list(source, UBUNTU_COMPONENTS, "ubuntu")
    check("Ubuntu: componentes también en seguridad",
          changed and "multiverse" in text)

    source = "deb http://notubuntu.com/ubuntu noble main\n"
    text, changed = _enable_list(source, UBUNTU_COMPONENTS, "ubuntu")
    check("Ubuntu: dominio parecido no se confunde con oficial",
          not changed and text == source)

    source = ("deb [arch=amd64 signed-by=/usr/share/keyrings/docker.gpg] "
              "https://download.docker.com/linux/debian bookworm stable\n")
    text, changed = _enable_list(source, DEBIAN_COMPONENTS, "debian")
    check("Debian: repositorio de terceros intacto",
          not changed and text == source)

    source = ("deb http://deb.debian.org/debian bookworm main\n"
              "deb https://download.docker.com/linux/debian "
              "bookworm stable\n")
    text, changed = _enable_list(source, DEBIAN_COMPONENTS, "debian")
    lines = text.splitlines()
    check("Debian: solo se amplía la línea oficial",
          changed and "non-free-firmware" in lines[0]
          and lines[1] == ("deb https://download.docker.com/linux/debian "
                           "bookworm stable"))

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

    source = ("Types: deb\n"
              "URIs: http://deb.debian.org/debian "
              "https://download.docker.com/linux/debian\n"
              "Suites: bookworm\n"
              "Components: main\n")
    text, changed = _enable_deb822(source, DEBIAN_COMPONENTS, "debian")
    check("Debian deb822: estrofa mixta intacta",
          not changed and text == source)

    source = ("Types: deb\n"
              "URIs: http://deb.debian.org/debian\n"
              "Suites: bookworm\n"
              "Components: main\n"
              "\n"
              "Types: deb\n"
              "URIs: https://download.docker.com/linux/debian\n"
              "Suites: bookworm\n"
              "Components: stable\n")
    text, changed = _enable_deb822(source, DEBIAN_COMPONENTS, "debian")
    first, second = text.split("\n\n")
    check("Debian deb822: solo se toca la estrofa oficial",
          changed and "non-free-firmware" in first
          and second == source.split("\n\n")[1])

    source = ("Types: deb\n"
              "URIs: http://deb.debian.org/debian-security\n"
              "Suites: trixie-security\n"
              "Components: main\n")
    text, changed = _enable_deb822(source, DEBIAN_COMPONENTS, "debian")
    check("Debian deb822: seguridad en deb.debian.org intacta",
          not changed and text == source)

    check("APT: detección de mirror ignora comentarios y terceros",
          not _apt_text_has_rewritable(
              "# deb http://deb.debian.org/debian bookworm main\n"
              "deb https://download.docker.com/linux/debian "
              "bookworm stable\n", "debian", "list")
          and _apt_text_has_rewritable(
              "deb http://deb.debian.org/debian bookworm main\n",
              "debian", "list"))

    source = ("# deb http://deb.debian.org/debian bookworm main\n"
              "deb http://deb.debian.org/debian bookworm main\n"
              "deb https://download.docker.com/linux/debian "
              "bookworm stable\n")
    text = _rewrite_apt_text(source, "debian",
                             "http://ftp.es.debian.org/debian")
    lines = text.splitlines()
    check("Debian: mirror no toca comentarios ni terceros",
          lines[0] == "# deb http://deb.debian.org/debian bookworm main"
          and "ftp.es.debian.org" in lines[1]
          and lines[2] == ("deb https://download.docker.com/linux/debian "
                           "bookworm stable"))

    source = ("Types: deb\n"
              "URIs: http://deb.debian.org/debian\n"
              "Suites: bookworm\n"
              "Components: main\n"
              "# http://deb.debian.org/debian\n"
              "\n"
              "Types: deb\n"
              "URIs: https://download.docker.com/linux/debian\n"
              "Suites: bookworm\n"
              "Components: stable\n")
    text = _rewrite_apt_text(source, "debian",
                             "http://ftp.es.debian.org/debian", "sources")
    check("Debian deb822: mirror solo en la estrofa oficial",
          "URIs: http://ftp.es.debian.org/debian" in text
          and "# http://deb.debian.org/debian" in text
          and "URIs: https://download.docker.com/linux/debian" in text)

    source = ("Types: deb\n"
              "URIs: http://deb.debian.org/debian "
              "https://download.docker.com/linux/debian\n"
              "Suites: bookworm\n"
              "Components: main\n")
    text = _rewrite_apt_text(source, "debian",
                             "http://ftp.es.debian.org/debian", "sources")
    check("Debian deb822: mirror respeta el URI de terceros",
          "URIs: http://ftp.es.debian.org/debian "
          "https://download.docker.com/linux/debian" in text)

    text = _rewrite_apt_text(
        "deb http://security.ubuntu.com/ubuntu noble-security main\n",
        "ubuntu", "http://es.archive.ubuntu.com/ubuntu")
    check("Ubuntu: reescritura no toca seguridad",
          "security.ubuntu.com" in text
          and "es.archive.ubuntu.com" not in text)

    text = _rewrite_apt_text(
        "deb http://deb.debian.org/debian bookworm main\n",
        "debian", "http://ftp.es.debian.org/debian")
    check("Debian: reescritura de mirror", "ftp.es.debian.org" in text)

    text = _rewrite_apt_text(
        "deb http://security.debian.org/debian-security "
        "bookworm-security main\n",
        "debian", "http://ftp.es.debian.org/debian")
    check("Debian: reescritura no toca seguridad",
          "security.debian.org" in text)

    text = _rewrite_apt_text(
        "deb http://archive.ubuntu.com/ubuntu noble main\n",
        "ubuntu", "http://es.archive.ubuntu.com/ubuntu")
    check("Ubuntu: reescritura de mirror",
          "es.archive.ubuntu.com" in text)

    third_party_error = (
        "Err:1 https://download.docker.com/linux/debian bookworm InRelease\n"
        "  Could not resolve host\n"
        "E: Some index files failed to download.\n")
    check("APT: un fallo de terceros no se confunde con fallo oficial",
          _apt_third_party_only_failure(third_party_error, "debian")
          and not _apt_third_party_only_failure(
              "Err:1 http://deb.debian.org/debian bookworm InRelease\n",
              "debian"))

    source = ("[options]\n"
              "#ParallelDownloads = 5\n"
              "\n"
              "#[extra]\n"
              "#Include = /etc/pacman.d/mirrorlist\n")
    text, changed = _set_ini_value(
        source, "options", "ParallelDownloads", "10",
        sep=" = ", uncomment=True)
    check("pacman: ParallelDownloads",
          changed and "ParallelDownloads = 10" in text)
    text, changed = _enable_pacman_repo(text, "extra")
    check("pacman: [extra] activado", changed and "[extra]" in text
          and "\n[extra]\nInclude = /etc/pacman.d/mirrorlist" in text)

    source = ("[extra]\n"
              "Server = https://mirror.example.invalid/$repo/os/$arch\n"
              "\n"
              "[custom]\n"
              "Server = https://repo.example.invalid/\n")
    text, changed = _enable_pacman_repo(source, "extra")
    check("pacman: [extra] con Server propio no se modifica",
          not changed and text == source)

    source = "[main]\ngpgcheck=1\n# comentario\n"
    text, changed = _set_ini_value(
        source, "main", "max_parallel_downloads", "10")
    check("dnf: descargas en paralelo",
          changed and "max_parallel_downloads=10" in text)

    check("SUSE: ffmpeg-7 para libavcodec61",
          _ffmpeg_major_for_lib("libavcodec61") == "ffmpeg-7")
    check("SUSE: ffmpeg-4 para libavcodec58_134",
          _ffmpeg_major_for_lib("libavcodec58_134") == "ffmpeg-4")

    check("Fedora 43+: gstreamer1-plugin-libav",
          "gstreamer1-plugin-libav" in fedora_codecs_packages("45")
          and "gstreamer1-libav" not in fedora_codecs_packages("45"))
    check("Fedora antiguo: gstreamer1-libav",
          "gstreamer1-libav" in fedora_codecs_packages("42"))
    check("Fedora: extras de GStreamer incluidos",
          "gstreamer1-plugins-bad-free-extras" in
          fedora_codecs_packages("45")
          and "gstreamer1-plugins-ugly-free" in
          fedora_codecs_packages("45"))
    check("Fedora 43: VAAPI con paquetes antiguos",
          "mesa-vdpau-drivers-freeworld" in fedora_vaapi_packages("43")
          and "libvdpau-va-gl" in fedora_vaapi_packages("43"))
    check("Fedora 44+: VAAPI sin paquetes retirados",
          "mesa-vdpau-drivers-freeworld" not in fedora_vaapi_packages("44")
          and "libvdpau-va-gl" not in fedora_vaapi_packages("44"))
    check("Fedora: override de repositorios",
          "[rpmfusion-free]\nenabled=1\n" in
          fedora_repo_override_text(["rpmfusion-free"]))
    source = ("[rpmfusion-free]\nname=Free\nenabled=0\n\n"
              "[rpmfusion-free-updates]\nenabled=0\n")
    text, changed, found = _enable_repo_sections(
        source, ["rpmfusion-free"])
    check("Fedora: habilitar repositorio en .repo",
          changed and found == {"rpmfusion-free"}
          and "[rpmfusion-free]\nname=Free\nenabled=1\n" in text
          and "[rpmfusion-free-updates]\nenabled=0\n" in text)
    check("Audio: pipewire-alsa en todas las familias",
          all("pipewire-alsa" in packages for packages in (
              DEBIAN_AUDIO, FEDORA_AUDIO, ARCH_AUDIO,
              suse_audio_packages({"ID": "opensuse-tumbleweed",
                                   "VERSION_ID": "20261231"}),
              suse_audio_packages({"ID": "opensuse-leap",
                                   "VERSION_ID": "15.6"}),
              suse_audio_packages({"ID": "opensuse-leap",
                                   "VERSION_ID": "16.0"}))))
    check("Audio: sin conflictos en openSUSE",
          "alsa-plugins-pulse" not in
          suse_audio_packages({"ID": "opensuse-tumbleweed"}))
    check("Audio: alsa-topology-conf según versión openSUSE",
          "alsa-topology-conf" in
          suse_audio_packages({"ID": "opensuse-tumbleweed"})
          and "alsa-topology-conf" not in
          suse_audio_packages({"ID": "opensuse-leap",
                               "VERSION_ID": "16.0"}))
    check("Audio: Fedora no mezcla firmware incompatible",
          "alsa-sof-firmware" in FEDORA_AUDIO
          and "alsa-firmware" not in FEDORA_AUDIO)
    check("SUSE: códecs GStreamer de Packman según versión",
          not suse_packman_gstreamer_codecs(
              {"ID": "opensuse-leap", "VERSION_ID": "15.6"})
          and suse_packman_gstreamer_codecs(
              {"ID": "opensuse-leap", "VERSION_ID": "16.0"})
          and suse_packman_gstreamer_codecs(
              {"ID": "opensuse-tumbleweed", "VERSION_ID": "20261231"}))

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
                "Repositorios, actualizaciones, gestor de paquetes, códecs y "
                "audio. Pulsa «Iniciar» y se pedirá la contraseña de "
                "administrador.")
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
                    "Se han preparado los repositorios de software. Así el "
                    "equipo puede descargar códecs y actualizaciones desde "
                    "las fuentes correctas."),
                "mirror": (
                    "Se han actualizado las listas de servidores para que las "
                    "descargas se hagan desde una fuente rápida y disponible."),
                "pkgopt": (
                    "Se ha configurado el gestor de paquetes para descargar "
                    "varios archivos a la vez y reintentar si una descarga "
                    "falla."),
                "upgrade": (
                    "Se han actualizado los paquetes del sistema a sus "
                    "versiones más recientes. Si se actualizó el kernel, es "
                    "recomendable reiniciar el equipo."),
                "codecs": (
                    "Se han instalado los códecs de audio y vídeo: FFmpeg, "
                    "los complementos de GStreamer, MP3 y los formatos "
                    "modernos. Con esto deberías poder reproducir la mayoría "
                    "de archivos multimedia y los vídeos de los juegos."),
                "audio": (
                    "Se han instalado PipeWire con soporte ALSA "
                    "(pipewire-alsa), WirePlumber, los perfiles UCM y de "
                    "topología, los plugins de ALSA y el firmware SOF para "
                    "altavoces y micrófonos. Si había PulseAudio, se ha "
                    "sustituido por PipeWire; si el sonido no aparece, cierra "
                    "sesión y vuelve a entrar."),
                "vaapi": (
                    "Se ha instalado la aceleración por hardware para vídeo "
                    "en tarjetas Intel/AMD y las herramientas para "
                    "comprobarla. Ayuda a reproducir vídeo con menos esfuerzo "
                    "del procesador."),
                "arch_multilib": (
                    "Se han activado los paquetes de 32 bits para "
                    "aplicaciones y juegos que todavía los necesitan."),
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
