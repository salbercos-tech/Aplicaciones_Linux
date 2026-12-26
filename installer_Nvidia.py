#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
NVIDIA Installer
================
Aplicación independiente extraída del apartado «Driver NVIDIA» del gestor
de sistema. Detecta la distribución y prepara los repositorios necesarios:

  - Debian/Ubuntu : contrib, non-free y non-free-firmware (o multiverse).
  - Fedora        : RPM Fusion Free y Nonfree.
  - Arch          : multilib (los drivers están en «extra»).
  - openSUSE      : repositorio NVIDIA (download.nvidia.com).

Después muestra las ramas de driver disponibles en esos repositorios, indica
cuáles están instaladas y permite instalar, simular o volver a Nouveau.

La GUI se ejecuta SIN privilegios. Las operaciones de sistema se lanzan con
pkexec ejecutando este mismo script en modo root.

Dependencias:
  - PySide6 o PyQt6 (Qt 6)
  - pkexec / polkit
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET

# --------------------------------------------------------------------------
#  Constantes
# --------------------------------------------------------------------------
SCRIPT_PATH = os.path.abspath(__file__)
BACKUP_DIR = "/var/backups/nvidia-installer"

GENERATED_MARK = "# Generado por NVIDIA Installer"
MANAGED_FILES = [
    "/etc/modprobe.d/blacklist-nouveau.conf",
    "/etc/modprobe.d/nvidia-drm-modeset.conf",
]

# Parámetros recomendados al arrancar con NVIDIA.
NVIDIA_KARGS = [
    "nouveau.modeset=0",
    "nvidia-drm.modeset=1",
]
FEDORA_KARGS = [
    "rd.driver.blacklist=nouveau",
    "modprobe.blacklist=nouveau",
    "nvidia-drm.modeset=1",
]

DEBIAN_COMPONENTS = ["main", "contrib", "non-free", "non-free-firmware"]
UBUNTU_COMPONENTS = ["main", "restricted", "universe", "multiverse"]
DEFAULT_GRUB = "/etc/default/grub"
GRUB_CFG = "/boot/grub/grub.cfg"
GRUB2_CFG = "/boot/grub2/grub.cfg"
DPKG_OPTS = [
    "-o", "Dpkg::Options::=--force-confdef",
    "-o", "Dpkg::Options::=--force-confold",
]

FAMILY_LABELS = {
    "debian": "Debian / Ubuntu",
    "fedora": "Fedora",
    "arch": "Arch Linux",
    "suse": "openSUSE / SUSE",
    "unknown": "Distribución no reconocida",
}


# --------------------------------------------------------------------------
#  Utilidades comunes
# --------------------------------------------------------------------------
def _env(lang_c=False):
    env = dict(os.environ)
    if lang_c:
        env["LANG"] = "C"
        env["LC_ALL"] = "C"
    return env


def run(cmd, env=None, timeout=None):
    """Ejecuta un comando y devuelve (código, salida combinada)."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, env=env,
                           timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except FileNotFoundError:
        return 127, ""
    except subprocess.TimeoutExpired:
        return 124, "Tiempo de espera agotado: %s" % " ".join(cmd)


def apt_env():
    # APT traduce etiquetas como «Candidate:» / «Installed:» si el locale no
    # es C. El código que interpreta su salida (apt-cache policy, etc.) debe
    # ejecutarse siempre en inglés para no confundir «Candidato:» con ausencia
    # de paquete.
    env = _env(lang_c=True)
    env["DEBIAN_FRONTEND"] = "noninteractive"
    env["APT_LISTCHANGES_FRONTEND"] = "none"
    return env


def os_release():
    data = {}
    try:
        with open("/etc/os-release") as f:
            for line in f:
                line = line.strip()
                if "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    data[k] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return data


def distro_family():
    """Devuelve debian, fedora, arch, suse o unknown."""
    info = os_release()
    ident = (info.get("ID") or "").lower()
    like = (info.get("ID_LIKE") or "").lower().split()
    tokens = {ident} | set(like)

    if tokens & {"debian", "ubuntu", "linuxmint", "pop", "neon", "kali",
                 "mx", "raspbian", "elementary", "zorin"}:
        return "debian"
    if tokens & {"fedora", "rhel", "centos", "rocky", "almalinux", "ol"}:
        return "fedora"
    if tokens & {"arch", "manjaro", "endeavouros", "cachyos", "garuda",
                 "artix"}:
        return "arch"
    if tokens & {"opensuse", "opensuse-leap", "opensuse-tumbleweed",
                 "suse", "sles", "sled", "opensuse-microos"}:
        return "suse"
    return "unknown"


def distro_id():
    return (os_release().get("ID") or "").lower()


def distro_version():
    return os_release().get("VERSION_ID", "")


def distro_pretty():
    return os_release().get("PRETTY_NAME", "Linux")


def pkg_manager():
    family = distro_family()
    return {
        "debian": "apt-get",
        "fedora": "dnf",
        "arch": "pacman",
        "suse": "zypper",
    }.get(family, "")


def kernel_release():
    return os.uname().release


def major_of(version):
    m = re.match(r"^(?:\d+:)?(\d+)", version or "")
    return int(m.group(1)) if m else 0


def secure_boot_enabled():
    """True si Secure Boot está activo. No depende de que exista mokutil."""
    if shutil.which("mokutil"):
        code, out = run(["mokutil", "--sb-state"])
        if code == 0:
            low = out.lower()
            if "enabled" in low:
                return True
            if "disabled" in low:
                return False
    try:
        for name in os.listdir("/sys/firmware/efi/efivars"):
            if name.startswith("SecureBoot-"):
                with open(os.path.join("/sys/firmware/efi/efivars", name),
                          "rb") as f:
                    data = f.read()
                return len(data) >= 5 and data[4] == 1
    except OSError:
        pass
    return False


def say(msg):
    print(msg, flush=True)


def step(msg):
    say("\n=== %s ===" % msg)


def stream(cmd, env=None, ok_codes=(0,)):
    """Ejecuta mostrando la salida en tiempo real; lanza RuntimeError si falla."""
    say("$ " + " ".join(cmd))
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, env=env)
    except OSError as e:
        raise RuntimeError("No se pudo ejecutar %s: %s" % (cmd[0], e))
    assert p.stdout is not None
    for line in p.stdout:
        print(line.rstrip(), flush=True)
    p.wait()
    if p.returncode not in ok_codes:
        raise RuntimeError("El comando falló (código %d): %s"
                           % (p.returncode, " ".join(cmd)))
    return p.returncode


def read_text(path):
    try:
        with open(path, errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def backup(path, stamp):
    if os.path.exists(path):
        os.makedirs(BACKUP_DIR, exist_ok=True)
        dest = os.path.join(BACKUP_DIR, "%s.%s.bak"
                            % (path.strip("/").replace("/", "_"), stamp))
        shutil.copy2(path, dest)
        say("Copia de seguridad: %s -> %s" % (path, dest))


def write_conf(path, content, stamp):
    backup(path, stamp)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)
    say("Escrito %s" % path)


def _tail(out, lines=12):
    return "\n".join(out.splitlines()[-lines:])


# --------------------------------------------------------------------------
#  Listado de drivers por distribución
# --------------------------------------------------------------------------
def version_item(branch, title, kind, package, version, packages,
                 installed=False):
    return {
        "branch": branch,
        "title": title,
        "kind": kind,
        "package": package,
        "version": version,
        "major": major_of(version),
        "packages": list(packages),
        "installed": bool(installed),
    }


# ------------------------------- Debian -----------------------------------
def apt_candidate(pkg):
    code, out = run(["apt-cache", "policy", pkg], env=apt_env())
    if code != 0:
        return None
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("Candidate:"):
            v = s.split(":", 1)[1].strip()
            return None if v in ("", "(none)") else v
    return None


def apt_has(pkg):
    return apt_candidate(pkg) is not None


def dpkg_installed(pkg):
    code, out = run(["dpkg-query", "-W", "-f=${Status}", pkg],
                    env=_env(lang_c=True))
    return code == 0 and "install ok installed" in out


def dpkg_known(pkg):
    code, out = run(["dpkg-query", "-W", "-f=${Status}", pkg],
                    env=_env(lang_c=True))
    return code == 0 and "not-installed" not in out and "config-files" not in out


def list_debian():
    code, out = run(["apt-cache", "pkgnames", "nvidia-"], env=apt_env())
    names = sorted({n for n in out.split()
                    if re.match(r"^nvidia-(?:tesla-\d+-|legacy-\d+xx-)?driver$",
                                n)})
    if not names:
        return []
    code, out = run(["apt-cache", "policy"] + names, env=apt_env())
    cands, cur = {}, None
    for line in out.splitlines():
        if line and not line[0].isspace():
            cur = line.strip().rstrip(":")
        elif "Candidate:" in line and cur:
            v = line.split("Candidate:", 1)[1].strip()
            if v not in ("", "(none)"):
                cands[cur] = v
    result = []
    for name, ver in cands.items():
        if name == "nvidia-driver":
            branch, kind = "main", "Rama actual (non-free)"
        else:
            branch = name[len("nvidia-"):-len("-driver")]
            kind = ("Tesla / datacenter" if branch.startswith("tesla")
                    else "Legacy")
        result.append(version_item(
            branch, "Driver v%d" % major_of(ver), kind, name, ver,
            packages_for_debian(branch), dpkg_installed(name)))
    return result


def packages_for_debian(branch):
    if branch == "main":
        driver = "nvidia-driver"
        dkms = "nvidia-kernel-dkms"
    else:
        driver = "nvidia-%s-driver" % branch
        dkms = "nvidia-%s-kernel-dkms" % branch
    pkgs = [driver]
    if apt_has(dkms):
        pkgs.append(dkms)
    exact = "linux-headers-%s" % kernel_release()
    pkgs.append(exact)
    arch = run(["dpkg", "--print-architecture"], env=_env(lang_c=True))[1].strip()
    meta = "linux-headers-%s" % arch
    if meta != exact and apt_has(meta):
        pkgs.append(meta)
    return pkgs


# ------------------------------- Fedora -----------------------------------
def _rpmfusion_repo_ids():
    """Devuelve solo secciones .repo que apuntan de verdad a rpmfusion.org."""
    ids = []
    d = "/etc/yum.repos.d"
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return ids
    for name in names:
        if not name.endswith(".repo"):
            continue
        sections = {}
        current = None
        for line in read_text(os.path.join(d, name)).splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith(("#", ";")):
                continue
            m = re.match(r"^\[([^\]]+)\]\s*$", stripped)
            if m:
                current = m.group(1).strip()
                sections.setdefault(current, [])
                continue
            if current is not None and re.match(
                    r"^(?:baseurl|metalink|mirrorlist)\s*=", stripped,
                    re.IGNORECASE):
                sections[current].append(stripped)
        for section, lines in sections.items():
            if any(re.search(
                    r"(?:https?:)?//(?:[A-Za-z0-9-]+\.)*rpmfusion\.org"
                    r"(?:[/\s]|$)", value, re.IGNORECASE)
                   for value in lines):
                if section not in ids:
                    ids.append(section)
    return ids


def _dnf_query(pattern, available=True):
    """Devuelve {nombre: versión} usando repoquery, con reserva a dnf list."""
    extra = []
    for repo in _rpmfusion_repo_ids():
        extra += ["--enablerepo", repo]
    if available:
        cmd = (["dnf", "-q", "repoquery", "--available",
                "--latest-limit", "1", "--qf", "%{name}|%{evr}"]
               + extra + [pattern])
    else:
        cmd = (["dnf", "-q", "repoquery", "--installed",
                "--qf", "%{name}|%{evr}"] + [pattern])
    code, out = run(cmd, env=_env(lang_c=True))
    result = {}
    if code == 0:
        for line in out.splitlines():
            line = line.strip()
            if "|" in line:
                name, ver = line.split("|", 1)
                if name and ver:
                    result[name] = ver
        if result:
            return result

    # Reserva: salida de «dnf list».
    cmd = ["dnf", "-q", "list"]
    cmd += ["--available"] if available else ["--installed"]
    cmd += extra + [pattern]
    code, out = run(cmd, env=_env(lang_c=True))
    if code != 0:
        return result
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[0] in ("Installed", "Available"):
            continue
        name_arch = parts[0]
        m = re.match(r"^(.+)\.(x86_64|i686|aarch64|noarch)$", name_arch)
        if not m:
            continue
        result[m.group(1)] = parts[1]
    return result


def list_fedora():
    akmods = _dnf_query("akmod-nvidia*")
    kmods = _dnf_query("kmod-nvidia*")

    # Si no hay akmods, al menos intentar listar los kmod disponibles.
    if not akmods and not kmods:
        return []

    xorg = _dnf_query("xorg-x11-drv-nvidia*")
    settings = _dnf_query("nvidia-settings")

    candidates = {}
    for name, ver in akmods.items():
        suffix = name[len("akmod-nvidia"):].lstrip("-")
        candidates[suffix or "main"] = ver

    if not candidates:
        for name, ver in kmods.items():
            suffix = name[len("kmod-nvidia"):].lstrip("-")
            # kmod-nvidia-<versión_kernel> no interesa como rama.
            if re.match(r"^\d+\.\d+", suffix):
                suffix = ""
            candidates[suffix or "main"] = ver

    result = []
    for branch, ver in candidates.items():
        suffix = "" if branch == "main" else branch
        if branch == "main":
            title, kind = "Driver v%d" % major_of(ver), "Rama actual (RPM Fusion)"
        elif branch == "open":
            title, kind = "Driver abierto v%d" % major_of(ver), "Open kernel module (Turing+)"
        elif re.match(r"^\d+xx$", branch):
            title, kind = "Driver v%d" % major_of(ver), "Legacy %s" % branch
        else:
            title, kind = branch, "Rama RPM Fusion"

        pkgs = []
        if akmods:
            pkgs.append("akmod-nvidia" + ("-" + suffix if suffix else ""))
        else:
            pkgs.append("kmod-nvidia" + ("-" + suffix if suffix else ""))

        # Paquete de espacio de usuario que acompaña a la rama.
        xbase = "xorg-x11-drv-nvidia"
        if suffix and suffix != "open":
            xbase += "-" + suffix
        if xbase in xorg:
            pkgs.append(xbase)
        if xbase + "-cuda" in xorg:
            pkgs.append(xbase + "-cuda")
        if "nvidia-settings" in settings:
            pkgs.append("nvidia-settings")

        representative = pkgs[0]
        result.append(version_item(
            branch, title, kind, representative, ver, pkgs,
            _rpm_package_installed(representative)))
    return result


def _rpm_package_installed(name):
    code, out = run(["rpm", "-q", name])
    return code == 0


# -------------------------------- Arch ------------------------------------
def _pacman_info(name):
    code, out = run(["pacman", "-Si", name], env=_env(lang_c=True))
    if code != 0:
        return None
    data = {}
    for line in out.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            data[k.strip().lower()] = v.strip()
    if not data.get("name"):
        return None
    return data


def _pacman_installed(name):
    code, _ = run(["pacman", "-Q", name])
    return code == 0


def list_arch():
    branches = [
        ("main", "NVIDIA propietario (kernel linux)", "Propietario · kernel actual",
         ["nvidia", "nvidia-settings"]),
        ("main-dkms", "NVIDIA propietario (DKMS)", "Propietario · DKMS",
         ["nvidia-dkms", "nvidia-settings"]),
        ("open", "NVIDIA abierto (kernel linux)", "Open kernel · kernel actual",
         ["nvidia-open", "nvidia-settings"]),
        ("open-dkms", "NVIDIA abierto (DKMS)", "Open kernel · DKMS",
         ["nvidia-open-dkms", "nvidia-settings"]),
        ("lts", "NVIDIA propietario (kernel LTS)", "Propietario · kernel LTS",
         ["nvidia-lts", "nvidia-settings"]),
        ("open-lts", "NVIDIA abierto (kernel LTS)", "Open kernel · kernel LTS",
         ["nvidia-open-lts", "nvidia-settings"]),
    ]
    result = []
    for branch, title, kind, pkgs in branches:
        info = _pacman_info(pkgs[0])
        if not info:
            continue
        real_pkgs = [p for p in pkgs if _pacman_info(p)]
        installed = any(_pacman_installed(p) for p in real_pkgs)
        result.append(version_item(
            branch, title, kind, pkgs[0], info.get("version", ""),
            real_pkgs, installed))
    return result


# ------------------------------- openSUSE ---------------------------------
def _zypper_nvidia_packages():
    """Devuelve {nombre: (versión, repositorio, instalado)} de zypper."""
    code, out = run(["zypper", "--non-interactive", "search", "-s", "nvidia"],
                    env=_env(lang_c=True), timeout=180)
    if code != 0:
        return {}
    result = {}
    for line in out.splitlines():
        if "|" not in line:
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 6:
            continue
        status, name, _typ, ver, _arch, repo = parts[:6]
        if not re.match(r"^(?:i\+?|v| |)$", status):
            continue
        if not name.startswith(("nvidia-", "libnvidia-")):
            continue
        if name in result:
            continue
        result[name] = (ver, repo, status.startswith("i"))
    return result


def list_suse():
    avail = _zypper_nvidia_packages()
    groups = {}
    for name in avail:
        m = re.match(r"^nvidia-(?:video|gl|compute)-G(\d+)$", name)
        if m:
            groups.setdefault(m.group(1), None)

    result = []
    for g in sorted(groups):
        video = "nvidia-video-G%s" % g
        if video not in avail:
            continue
        ver = avail[video][0]
        pkgs = [video]
        for p in ("nvidia-gl-G%s" % g, "nvidia-compute-G%s" % g):
            if p in avail:
                pkgs.append(p)
        kmp = None
        for cand in ("nvidia-driver-G%s-kmp-default" % g,
                     "nvidia-open-driver-G%s-signed-kmp-default" % g,
                     "nvidia-gfxG%s-kmp-default" % g):
            if cand in avail:
                kmp = cand
                break
        if kmp:
            pkgs.append(kmp)

        installed = any(avail.get(p, ("", "", False))[2] for p in pkgs)
        if int(g) <= 6:
            kind = "Propietario · GeForce 700+"
        else:
            kind = "Open kernel module · GeForce 16+"
        result.append(version_item(
            "G%s" % g, "Driver %s" % ("G%s" % g), kind, video, ver,
            pkgs, installed))
    return result


# ------------------------------ Dispatcher --------------------------------
def list_drivers():
    family = distro_family()
    if family == "debian":
        items = list_debian()
    elif family == "fedora":
        items = list_fedora()
    elif family == "arch":
        items = list_arch()
    elif family == "suse":
        items = list_suse()
    else:
        return []
    items.sort(key=lambda i: (0 if i["branch"] in ("main", "G06") else 1,
                              -i["major"], i["branch"]))
    return items


def find_driver(branch, items=None):
    for it in (items if items is not None else list_drivers()):
        if it["branch"] == branch:
            return it
    return None


# --------------------------------------------------------------------------
#  Preparación de repositorios
# --------------------------------------------------------------------------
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
        if not chunk or re.fullmatch(r"\n[ \t]*\n", chunk):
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


CDROM_MARK = "desactivado por NVIDIA Installer: el CD ya no es necesario"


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
    return UBUNTU_COMPONENTS if is_ubuntu else DEBIAN_COMPONENTS, is_ubuntu


def enable_debian_components(stamp):
    components, is_ubuntu = debian_components_for_distro()
    family = "ubuntu" if is_ubuntu else "debian"

    files = []
    p = "/etc/apt/sources.list"
    if os.path.isfile(p) and os.path.getsize(p) > 0:
        files.append(p)
    d = "/etc/apt/sources.list.d"
    if os.path.isdir(d):
        for n in sorted(os.listdir(d)):
            if n.endswith((".list", ".sources")):
                files.append(os.path.join(d, n))

    changed = []
    for path in files:
        txt = read_text(path)
        if path.endswith(".sources"):
            new, ch = _enable_deb822(txt, components, family)
        else:
            new, ch = _enable_list(txt, components, family)
        if ch:
            backup(path, stamp)
            with open(path, "w") as f:
                f.write(new)
            changed.append(path)
    return changed


LAST_APT_UPDATE = {"code": None, "raw_code": None, "output": "",
                   "errors": []}


def _list_component_gaps(text, components, family):
    entries = 0
    missing = set()
    for line in text.splitlines():
        if line.startswith((" ", "\t")):
            continue
        parsed = _parse_apt_list_line(line)
        if not parsed:
            continue
        kind, uri_index, tokens = parsed
        if kind != "deb" or len(tokens) <= uri_index + 1:
            continue
        uri = tokens[uri_index]
        suite = tokens[uri_index + 1]
        if not _is_official_uri(uri, family):
            continue
        if family == "debian" and (
                _is_debian_security_uri(uri)
                or _is_security_suite(suite)):
            continue
        entries += 1
        present = set(tokens[uri_index + 2:])
        missing.update(item for item in components if item not in present)
    return entries, missing


def _deb822_component_gaps(text, components, family):
    entries = 0
    missing = set()
    for chunk in re.split(r"(\n[ \t]*\n)", text):
        if not chunk or re.fullmatch(r"\n[ \t]*\n", chunk):
            continue
        fields = _fold_deb822(chunk.splitlines())
        if not fields:
            continue
        keys = {field[0]: field for field in fields}
        uri_tokens = keys.get("uris", [None, "", 0, 0])[1].split()
        if not uri_tokens or not all(_is_official_uri(token, family)
                                     for token in uri_tokens):
            continue
        if family == "debian":
            suites = keys.get("suites", [None, "", 0, 0])[1].split()
            if any(_is_debian_security_uri(token) for token in uri_tokens) \
                    or any(_is_security_suite(suite) for suite in suites):
                continue
        enabled = keys.get("enabled", [None, "yes", 0, 0])[1]
        if not _deb822_enabled(enabled):
            continue
        types = keys.get("types", [None, "deb", 0, 0])[1].lower().split()
        if "deb" not in types:
            continue
        entries += 1
        present = set(keys.get("components", [None, "", 0, 0])[1].split())
        missing.update(item for item in components if item not in present)
    return entries, missing


def debian_component_report():
    """Estado de solo lectura de los componentes en repos oficiales."""
    components, is_ubuntu = debian_components_for_distro()
    family = "ubuntu" if is_ubuntu else "debian"
    files = []
    p = "/etc/apt/sources.list"
    if os.path.isfile(p) and os.path.getsize(p) > 0:
        files.append(p)
    d = "/etc/apt/sources.list.d"
    if os.path.isdir(d):
        for n in sorted(os.listdir(d)):
            if n.endswith((".list", ".sources")):
                files.append(os.path.join(d, n))

    entries = 0
    missing = set()
    for path in files:
        txt = read_text(path)
        if path.endswith(".sources"):
            count, gaps = _deb822_component_gaps(txt, components, family)
        else:
            count, gaps = _list_component_gaps(txt, components, family)
        entries += count
        missing.update(gaps)
    return {
        "family": family,
        "components": components,
        "files": files,
        "entries": entries,
        "missing": [item for item in components if item in missing],
    }


def apt_index_report(components, family):
    """Comprueba qué índices oficiales de componentes hay en APT."""
    d = "/var/lib/apt/lists"
    try:
        names = os.listdir(d)
    except OSError:
        names = []
    official = []
    for name in names:
        if "_Packages" not in name:
            continue
        host = name.split("_", 1)[0].lower()
        if _is_official_uri("http://%s/" % host, family):
            official.append(name)
    present = []
    missing = []
    for comp in components:
        needle = "_%s_" % comp
        if any(needle in name for name in official):
            present.append(comp)
        else:
            missing.append(comp)
    return {"official_files": official, "present": present,
            "missing": missing}


def _apt_update_error_lines(limit=12):
    errors = LAST_APT_UPDATE.get("errors") or []
    result = []
    for line in errors:
        if line not in result:
            result.append(line)
        if len(result) >= limit:
            break
    return result


def debian_no_drivers_diagnosis():
    """Explica por qué Debian/Ubuntu no muestran drivers NVIDIA."""
    rep = debian_component_report()
    comps = rep["components"]
    family = rep["family"]
    lines = []
    if rep["entries"] == 0:
        lines.append("No se encontraron repositorios oficiales activos en "
                     "/etc/apt/sources.list ni en sources.list.d.")
    elif rep["missing"]:
        lines.append("Faltan los componentes «%s» en los repositorios "
                     "oficiales." % "», «".join(rep["missing"]))
        lines.append("Pulsa «Preparar repositorios» o añádelos a mano en "
                     "/etc/apt/sources.list (y sources.list.d).")
    else:
        lines.append("Los componentes oficiales ya están activos (%s)."
                     % ", ".join(comps))
        idx = apt_index_report(comps, family)
        code = LAST_APT_UPDATE.get("code")
        if code not in (None, 0):
            raw = LAST_APT_UPDATE.get("raw_code")
            lines.append("«apt-get update» falló (código %s)." % raw)
            errors = _apt_update_error_lines()
            if errors:
                lines.append("Errores relevantes:")
                lines.extend("  " + e for e in errors)
            else:
                lines.append("Ejecuta «sudo apt-get update» para ver el error "
                             "completo.")
        elif not idx["official_files"]:
            lines.append("APT no tiene índices oficiales descargados "
                         "(/var/lib/apt/lists está vacío).")
            lines.append("Ejecuta «sudo apt-get update» o pulsa «Preparar "
                         "repositorios».")
        elif idx["missing"]:
            lines.append("Faltan los índices de APT de: «%s»."
                         % "», «".join(idx["missing"]))
            lines.append("Ejecuta «sudo apt-get update» o pulsa «Preparar "
                         "repositorios».")
        else:
            lines.append("Los índices de APT existen, pero no ofrecen ningún "
                         "paquete de driver NVIDIA.")
            lines.append("Comprueba los repositorios y vuelve a actualizar los "
                         "índices.")
    lines.append("Para comprobarlo a mano:")
    lines.append("  apt-cache pkgnames nvidia-")
    lines.append("  apt-cache policy nvidia-driver")
    return lines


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
    return not any(_is_official_uri(url, family) for url in failed)


def apt_update_report():
    code, out = run(["apt-get", "update"], env=apt_env())
    errors = []
    capture_detail = False
    for line in out.splitlines():
        s = line.strip()
        if s.startswith(("E:", "W:", "Err:", "N:", "Ign:")):
            say(line.rstrip())
            if s.startswith(("E:", "W:", "Err:", "N:")):
                errors.append(s)
                capture_detail = s.startswith("Err:")
            else:
                capture_detail = False
        elif capture_detail and line.startswith((" ", "\t")) and s:
            say(line.rstrip())
            errors.append(s)
    effective = code
    if code != 0:
        _, is_ubuntu = debian_components_for_distro()
        family = "ubuntu" if is_ubuntu else "debian"
        if _apt_third_party_only_failure(out, family):
            say("[AVISO] Fallaron algunos repositorios de terceros, pero los "
                "índices oficiales sí se actualizaron.")
            effective = 0
        else:
            say("[AVISO] «apt-get update» terminó con errores (código %d)."
                % code)
    LAST_APT_UPDATE.update({
        "code": effective,
        "raw_code": code,
        "output": out,
        "errors": errors,
    })
    return effective


def ensure_debian_repos(stamp):
    changed = enable_debian_components(stamp)
    if changed:
        say("Componentes activados en: " + ", ".join(changed))
    else:
        say("Los repositorios ya tenían los componentes necesarios "
            "(o el mirror no es oficial).")
    apt_update_report()


def ensure_fedora_repos(stamp):
    if distro_id() != "fedora":
        say("[AVISO] La familia Fedora detectada no es Fedora Linux; RPM Fusion "
            "puede necesitar EPEL. Se intentará de todos modos.")
    if shutil.which("rpm-ostree") and not shutil.which("dnf"):
        raise RuntimeError("Fedora Silverblue/Kinoite usa rpm-ostree. Instala "
                           "RPM Fusion y los drivers con rpm-ostree.")

    rel = run(["rpm", "-E", "%fedora"])[1].strip()
    if not rel.isdigit():
        rel = "40"
    have_free = _rpm_package_installed("rpmfusion-free-release")
    have_nonfree = _rpm_package_installed("rpmfusion-nonfree-release")
    urls = []
    if not have_free:
        urls.append("https://mirrors.rpmfusion.org/free/fedora/"
                    "rpmfusion-free-release-%s.noarch.rpm" % rel)
    if not have_nonfree:
        urls.append("https://mirrors.rpmfusion.org/nonfree/fedora/"
                    "rpmfusion-nonfree-release-%s.noarch.rpm" % rel)
    if urls:
        failed = []
        for url in urls:
            try:
                stream(["dnf", "install", "-y", url])
            except RuntimeError as e:
                failed.append(str(e))
                say("[AVISO] %s" % e)
        if failed:
            raise RuntimeError("No se pudieron instalar todos los repositorios "
                               "de RPM Fusion.")
    else:
        say("RPM Fusion ya está instalado.")

    # Asegurar que los repos de Nonfree están habilitados.
    ids = [i for i in _rpmfusion_repo_ids() if "nonfree" in i.lower()]
    for repo in ids:
        run(["dnf", "config-manager", "--set-enabled", repo],
            env=_env(lang_c=True))
    if not ids:
        say("[AVISO] No se encontraron archivos de repositorio de RPM Fusion.")
    run(["dnf", "-y", "makecache", "--refresh"], env=_env(lang_c=True))


def _enable_pacman_repo(text, repo):
    """Activa [repo] en pacman.conf sin tocar secciones personalizadas."""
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


def _pacman_repo_active(text, repo):
    return bool(re.search(r"^\s*\[%s\]\s*$" % re.escape(repo), text,
                          re.MULTILINE))


def ensure_arch_repos(stamp):
    conf = "/etc/pacman.conf"
    text = read_text(conf)
    if not text:
        raise RuntimeError("No se encontró %s." % conf)

    changed = False
    for repo in ("extra", "multilib"):
        text, ch = _enable_pacman_repo(text, repo)
        if ch:
            changed = True
            say("Repositorio «%s» activado en %s." % (repo, conf))
        else:
            say("El repositorio «%s» ya está habilitado." % repo)

    if changed:
        backup(conf, stamp)
        with open(conf, "w") as f:
            f.write(text)

    stream(["pacman", "-Sy", "--noconfirm"])


def _suse_repos():
    """Devuelve {alias: {name, enabled, url}} de los repositorios de zypper."""
    code, out = run(["zypper", "--non-interactive", "--xmlout", "lr"],
                    env=_env(lang_c=True), timeout=120)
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
        }
    return repos


def _is_official_nvidia_repo_url(url):
    """Solo el repositorio oficial de openSUSE en download.nvidia.com."""
    try:
        parsed = urllib.parse.urlsplit((url or "").strip())
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").lower().rstrip(".")
        if scheme not in ("http", "https"):
            return False
        if parsed.username is not None or parsed.password is not None:
            return False
    except ValueError:
        return False
    if host != "download.nvidia.com":
        return False
    path = parsed.path or ""
    return path == "/opensuse" or path.startswith("/opensuse/")


def _suse_nvidia_repo_state(repos=None):
    """Devuelve (alias, habilitado) del repositorio NVIDIA oficial, o (None, False)."""
    if repos is None:
        repos = _suse_repos()
    matches = [(alias, info) for alias, info in repos.items()
               if _is_official_nvidia_repo_url(info.get("url", ""))]
    for alias, info in matches:
        if info.get("enabled"):
            return alias, True
    if matches:
        return matches[0][0], False
    return None, False


def _suse_nvidia_repo_present():
    alias, enabled = _suse_nvidia_repo_state()
    return bool(alias) and enabled


def _unique_suse_alias(repos, base):
    alias = base
    index = 1
    while alias in repos:
        alias = ("%s-official" % base if index == 1
                 else "%s-official-%d" % (base, index))
        index += 1
    return alias


def _suse_repo_candidates():
    ident = distro_id()
    ver = distro_version()
    if "tumbleweed" in ident:
        return ["https://download.nvidia.com/opensuse/tumbleweed"]
    if "microos" in ident:
        return ["https://download.nvidia.com/opensuse/tumbleweed"]
    if ver:
        candidates = ["https://download.nvidia.com/opensuse/leap/%s" % ver]
        # Leap 16.x puede no tener carpeta propia todavía.
        if ver.startswith("16"):
            candidates.append("https://download.nvidia.com/opensuse/leap/16.0")
        return candidates
    return ["https://download.nvidia.com/opensuse/tumbleweed"]


def ensure_suse_repos(stamp):
    if not shutil.which("zypper"):
        raise RuntimeError("No se encontró zypper.")
    repos = _suse_repos()
    alias, enabled = _suse_nvidia_repo_state(repos)
    if alias:
        if enabled:
            say("El repositorio NVIDIA ya está configurado y habilitado.")
        else:
            say("Habilitando el repositorio NVIDIA existente (%s)…" % alias)
            stream(["zypper", "--non-interactive", "modifyrepo", "-e", alias],
                   env=_env(lang_c=True))
    else:
        new_alias = _unique_suse_alias(repos, "nvidia")
        errors = []
        for url in _suse_repo_candidates():
            say("Añadiendo repositorio NVIDIA: %s" % url)
            code, out = run(["zypper", "--non-interactive", "--gpg-auto-import-keys",
                             "addrepo", "--refresh", "--name", "NVIDIA", url,
                             new_alias], env=_env(lang_c=True), timeout=180)
            if code == 0:
                break
            errors.append(_tail(out, 6))
            run(["zypper", "--non-interactive", "removerepo", new_alias],
                env=_env(lang_c=True))
        else:
            raise RuntimeError("No se pudo añadir el repositorio NVIDIA:\n"
                               + "\n".join(errors))

    stream(["zypper", "--non-interactive", "--gpg-auto-import-keys", "refresh"],
           env=_env(lang_c=True))


def ensure_repos():
    family = distro_family()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if family == "debian":
        ensure_debian_repos(stamp)
    elif family == "fedora":
        ensure_fedora_repos(stamp)
    elif family == "arch":
        ensure_arch_repos(stamp)
    elif family == "suse":
        ensure_suse_repos(stamp)
    else:
        raise RuntimeError("Distribución no soportada: %s" % distro_pretty())


# --------------------------------------------------------------------------
#  Configuración del sistema (Nouveau, GRUB, initramfs)
# --------------------------------------------------------------------------
def configure_nouveau_and_modeset(stamp):
    write_conf("/etc/modprobe.d/blacklist-nouveau.conf",
               GENERATED_MARK + "\n"
               "blacklist nouveau\n"
               "options nouveau modeset=0\n", stamp)
    write_conf("/etc/modprobe.d/nvidia-drm-modeset.conf",
               GENERATED_MARK + "\n"
               "# Necesario para Wayland / PRIME\n"
               "options nvidia-drm modeset=1\n", stamp)


def update_initramfs():
    family = distro_family()
    if family == "debian":
        if shutil.which("update-initramfs"):
            stream(["update-initramfs", "-u", "-k", "all"])
            return
        if shutil.which("dracut"):
            stream(["dracut", "--force"])
            return
        raise RuntimeError("No se encontró update-initramfs ni dracut.")
    if family == "arch":
        if shutil.which("mkinitcpio"):
            stream(["mkinitcpio", "-P"])
            return
        raise RuntimeError("No se encontró mkinitcpio.")
    if shutil.which("dracut"):
        stream(["dracut", "--force"])
        return
    raise RuntimeError("No se encontró dracut.")


def edit_default_grub(stamp, var, add=(), remove=(), set_vars=None):
    """Mantiene /etc/default/grub sincronizado. Devuelve True si cambió algo."""
    try:
        with open(DEFAULT_GRUB) as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise RuntimeError("No se pudo leer %s: %s" % (DEFAULT_GRUB, e))
    original = list(lines)

    def key(tok):
        return tok.split("=", 1)[0]

    found = False
    for i, line in enumerate(lines):
        m = re.match(r'^%s=(["\'])(.*)\1\s*$' % re.escape(var), line)
        if not m:
            continue
        found = True
        toks = [t for t in m.group(2).split() if t not in remove]
        for a in add:
            if a in toks:
                continue
            toks = [t for t in toks if key(t) != key(a)] + [a]
        lines[i] = '%s="%s"' % (var, " ".join(toks))
        break
    if not found and add:
        lines.append('%s="%s"' % (var, " ".join(add)))
    for name, val in (set_vars or {}).items():
        for i, line in enumerate(lines):
            if re.match(r"^%s=" % re.escape(name), line):
                lines[i] = "%s=%s" % (name, val)
                break
        else:
            lines.append("%s=%s" % (name, val))
    if lines == original:
        return False
    backup(DEFAULT_GRUB, stamp)
    with open(DEFAULT_GRUB, "w") as f:
        f.write("\n".join(lines) + "\n")
    say("Actualizado %s" % DEFAULT_GRUB)
    return True


def _grub_update_cmd():
    if shutil.which("update-grub"):
        return ["update-grub"]
    if shutil.which("grub2-mkconfig") and os.path.exists(GRUB2_CFG):
        return ["grub2-mkconfig", "-o", GRUB2_CFG]
    if shutil.which("grub-mkconfig") and os.path.exists(GRUB_CFG):
        return ["grub-mkconfig", "-o", GRUB_CFG]
    if shutil.which("grub-mkconfig"):
        return ["grub-mkconfig", "-o", GRUB_CFG]
    return None


def _apply_grub_kargs(stamp, add, remove):
    if not os.path.exists(DEFAULT_GRUB):
        return False
    edit_default_grub(stamp, "GRUB_CMDLINE_LINUX_DEFAULT", add, remove, None)
    cmd = _grub_update_cmd()
    if cmd:
        stream(cmd)
    else:
        say("[AVISO] No se encontró la herramienta para regenerar GRUB.")
    return True


def _edit_cmdline(stamp, add, remove):
    path = "/etc/kernel/cmdline"
    text = read_text(path)
    if not text:
        return False
    toks = text.split()
    toks = [t for t in toks if t not in remove]
    for a in add:
        if a not in toks:
            toks = [t for t in toks if t.split("=", 1)[0] != a.split("=", 1)[0]]
            toks.append(a)
    new = " ".join(toks) + "\n"
    if new != text:
        backup(path, stamp)
        with open(path, "w") as f:
            f.write(new)
        say("Actualizado %s" % path)
    return True


def apply_kernel_args(stamp, add=NVIDIA_KARGS, remove=()):
    family = distro_family()
    add, remove = list(add), list(remove)
    step("Añadiendo parámetros de arranque")

    if family == "fedora":
        if shutil.which("grubby"):
            stream(["grubby", "--update-kernel=ALL",
                    "--args=" + " ".join(add)])
            if remove:
                stream(["grubby", "--update-kernel=ALL",
                        "--remove-args=" + " ".join(remove)])
            say("[OK] Parámetros añadidos con grubby.")
            return
        say("[AVISO] No se encontró grubby; se omite la edición del arranque.")
        return

    if family == "arch":
        if os.path.exists(DEFAULT_GRUB) and shutil.which("grub-mkconfig"):
            _apply_grub_kargs(stamp, add, remove)
            return
        if os.path.exists("/etc/kernel/cmdline"):
            _edit_cmdline(stamp, add, remove)
            update_initramfs()
            return
        say("[AVISO] No se reconoció el gestor de arranque. Añade a mano: "
            + " ".join(add))
        return

    # Debian y openSUSE usan GRUB con /etc/default/grub.
    if _apply_grub_kargs(stamp, add, remove):
        return
    say("[AVISO] No se encontró %s. Añade a mano: %s"
        % (DEFAULT_GRUB, " ".join(add)))


def remove_kernel_args(stamp):
    apply_kernel_args(stamp, add=(), remove=NVIDIA_KARGS + FEDORA_KARGS)


def install_firmware_debian():
    """Firmware de NVIDIA si está disponible. Nunca hace fallar la instalación."""
    for pkg in ("firmware-nvidia-gsp", "firmware-misc-nonfree"):
        if apt_has(pkg):
            try:
                stream(["apt-get", "install", "-y", pkg], env=apt_env())
            except RuntimeError as e:
                say("[AVISO] No se pudo instalar %s: %s" % (pkg, e))
            return


def verify_nvidia_module():
    krel = kernel_release()
    # En Debian/Ubuntu el paquete nvidia-kernel-dkms instala los módulos
    # como «nvidia-current» (y «nvidia-current-*»); «nvidia» solo existe
    # como alias de modprobe, que modinfo no resuelve.
    for name in ("nvidia", "nvidia-current"):
        code, out = run(["modinfo", "-k", krel, name])
        if code == 0:
            say(out.splitlines()[0] if out else
                "[OK] Módulo %s encontrado." % name)
            return
    dkms_dir = "/lib/modules/%s/updates/dkms" % krel
    try:
        candidates = sorted(os.listdir(dkms_dir))
    except OSError:
        candidates = []
    for name in candidates:
        if name.startswith("nvidia") and ".ko" in name:
            path = os.path.join(dkms_dir, name)
            code, out = run(["modinfo", "-k", krel, path])
            if code == 0:
                say(out.splitlines()[0] if out else
                    "[OK] Módulo %s encontrado." % name)
                return
    raise RuntimeError("El módulo «nvidia» NO se encuentra para el kernel %s. "
                       "No reinicies hasta revisar el registro." % krel)


def build_akmods_if_needed():
    if shutil.which("akmods"):
        stream(["akmods", "--force"])


# --------------------------------------------------------------------------
#  Instalación y restauración
# --------------------------------------------------------------------------
def preflight_install(item):
    """Comprobaciones específicas antes de tocar el sistema."""
    errors = []
    family = distro_family()
    if family == "debian":
        if not apt_has(item["package"]):
            errors.append(
                "No se encuentra el paquete %s. Revisa los componentes "
                "«non-free»/«non-free-firmware» y ejecuta «apt update»."
                % item["package"])
        headers = "linux-headers-%s" % kernel_release()
        if not (apt_has(headers) or dpkg_installed(headers)):
            errors.append(
                "No hay cabeceras para el kernel en uso (%s). Sin ellas DKMS "
                "no puede compilar el módulo. Actualiza el sistema, reinicia "
                "con el kernel más reciente y vuelve a intentarlo."
                % kernel_release())
        if not shutil.which("apt-get"):
            errors.append("No se encontró apt-get: esto no parece Debian.")
    return errors


def refresh_metadata():
    family = distro_family()
    step("Actualizando índices de paquetes")
    if family == "debian":
        apt_update_report()
    elif family == "fedora":
        code, out = run(["dnf", "-y", "makecache", "--refresh"],
                        env=_env(lang_c=True))
        say(_tail(out))
        if code != 0:
            say("[AVISO] dnf makecache terminó con errores; se continúa.")
    elif family == "arch":
        stream(["pacman", "-Sy", "--noconfirm"])
    elif family == "suse":
        stream(["zypper", "--non-interactive", "--gpg-auto-import-keys",
                "refresh"], env=_env(lang_c=True))


def install_packages(packages, dry_run=False):
    family = distro_family()
    if family == "debian":
        if dry_run:
            stream(["apt-get", "-s", "install"] + packages, env=apt_env())
        else:
            stream(["apt-get", "install", "-y"] + packages, env=apt_env())
    elif family == "fedora":
        extra = []
        for repo in _rpmfusion_repo_ids():
            extra += ["--enablerepo", repo]
        if dry_run:
            code, out = run(["dnf", "install", "-y",
                             "--setopt=tsflags=test"] + extra + packages,
                            env=_env(lang_c=True))
            say(_tail(out, 40))
            if code != 0:
                say("[AVISO] La simulación de dnf no pudo completarse.")
        else:
            stream(["dnf", "install", "-y"] + extra + packages,
                   env=_env(lang_c=True))
    elif family == "arch":
        if dry_run:
            stream(["pacman", "-Sp", "--print-format", "%n %v"] + packages)
        else:
            stream(["pacman", "-S", "--noconfirm"] + packages)
    elif family == "suse":
        cmd = ["zypper", "--non-interactive", "install",
               "--auto-agree-with-licenses"]
        if dry_run:
            cmd.append("--dry-run")
        stream(cmd + packages, env=_env(lang_c=True))
    else:
        raise RuntimeError("Distribución no soportada.")


def restore_managed_file(path):
    try:
        if os.path.exists(path):
            with open(path) as f:
                ours = GENERATED_MARK in f.read()
            if ours:
                os.remove(path)
                say("Eliminado %s" % path)
            else:
                say("Se conserva %s (no lo creó esta aplicación)" % path)
                return
    except OSError as e:
        say("No se pudo tocar %s: %s" % (path, e))
        return
    prefix = path.strip("/").replace("/", "_") + "."
    try:
        baks = sorted(b for b in os.listdir(BACKUP_DIR) if b.startswith(prefix))
    except OSError:
        baks = []
    for b in baks:
        full = os.path.join(BACKUP_DIR, b)
        with open(full) as f:
            if GENERATED_MARK in f.read():
                continue
        shutil.copy2(full, path)
        say("Restaurado el original de %s desde %s" % (path, full))
        break


def _installed_debian_nvidia():
    code, out = run(["dpkg-query", "-W", "-f=${Package} ${Status}\n"],
                    env=_env(lang_c=True))
    result = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 4 or "install ok installed" not in line:
            continue
        name = parts[0]
        if ("nvidia" in name
                or name.startswith(("libcuda", "libnvcuvid", "libnvoptix"))):
            result.append(name)
    return sorted(set(result))


def _installed_fedora_nvidia():
    code, out = run(["rpm", "-qa", "--qf", "%{NAME}\n"],
                    env=_env(lang_c=True))
    if code != 0:
        return []
    prefixes = ("akmod-nvidia", "kmod-nvidia", "xorg-x11-drv-nvidia",
                "nvidia-settings", "nvidia-persistenced", "nvidia-kmod")
    return sorted({n for n in out.splitlines() if n.startswith(prefixes)})


def _installed_arch_nvidia():
    code, out = run(["pacman", "-Qq"], env=_env(lang_c=True))
    if code != 0:
        return []
    return sorted({n for n in out.splitlines()
                   if re.match(r"^(?:lib32-)?nvidia(?:-|$)|^opencl-nvidia",
                               n)})


def _installed_suse_nvidia():
    pkgs = _zypper_nvidia_packages()
    skip = ("kernel-firmware-nvidia", "libnvidia-egl-wayland",
            "libnvidia-egl-gbm", "libnvidia-egl-x11", "nvidia-texture-tools")
    result = []
    for name, (_ver, _repo, installed) in pkgs.items():
        if installed and not name.startswith(skip):
            result.append(name)
    return sorted(result)


def restore_nouveau():
    family = distro_family()
    errors = []

    def attempt(fn, *a, **kw):
        try:
            fn(*a, **kw)
        except RuntimeError as e:
            errors.append(str(e))
            say("[AVISO] %s (se continúa)" % e)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    step("Restaurando configuración (Nouveau vuelve a estar permitido)")
    for p in MANAGED_FILES:
        restore_managed_file(p)
    attempt(remove_kernel_args, stamp)

    step("Desinstalando paquetes NVIDIA")
    if family == "debian":
        pkgs = _installed_debian_nvidia()
        if pkgs:
            attempt(stream, ["apt-get", "purge", "-y"] + pkgs, env=apt_env())
        else:
            say("No hay paquetes NVIDIA instalados.")
    elif family == "fedora":
        pkgs = _installed_fedora_nvidia()
        if pkgs:
            attempt(stream, ["dnf", "remove", "-y"] + pkgs,
                    env=_env(lang_c=True))
        else:
            say("No hay paquetes NVIDIA instalados.")
    elif family == "arch":
        pkgs = _installed_arch_nvidia()
        if pkgs:
            attempt(stream, ["pacman", "-Rns", "--noconfirm"] + pkgs)
        else:
            say("No hay paquetes NVIDIA instalados.")
    elif family == "suse":
        pkgs = _installed_suse_nvidia()
        if pkgs:
            attempt(stream, ["zypper", "--non-interactive", "remove"] + pkgs,
                    env=_env(lang_c=True))
        else:
            say("No hay paquetes NVIDIA instalados.")

    step("Regenerando initramfs")
    attempt(update_initramfs)

    if errors:
        say("\n[AVISO] La restauración terminó con avisos. Si el sistema no "
            "arranca en modo gráfico, usa el parámetro de kernel 'nomodeset' "
            "en GRUB una vez.")
    else:
        say("\n[OK] Nouveau restaurado. Reinicia para volver al driver libre.")
    return not errors


def root_prepare_repos():
    if os.geteuid() != 0:
        sys.exit("Este modo requiere privilegios de root (usa pkexec).")
    family = distro_family()
    if family == "unknown":
        sys.exit("Distribución no soportada: %s" % distro_pretty())
    say("Distribución: %s | Familia: %s | Kernel: %s"
        % (distro_pretty(), FAMILY_LABELS.get(family, family), kernel_release()))
    try:
        ensure_repos()
    except RuntimeError as e:
        say("[ERROR] %s" % e)
        sys.exit(1)
    items = list_drivers()
    say("")
    if items:
        say("[OK] Repositorios preparados. Drivers detectados: %d." % len(items))
        for it in items:
            say("  - %s: %s %s" % (it["title"], it["package"], it["version"]))
        sys.exit(0)
    say("[AVISO] No se detectaron drivers NVIDIA disponibles.")
    if family == "debian":
        for line in debian_no_drivers_diagnosis():
            say(line)
    sys.exit(1)


def root_install(branch, dry_run):
    if os.geteuid() != 0:
        sys.exit("Este modo requiere privilegios de root (usa pkexec).")
    family = distro_family()
    if family == "unknown":
        sys.exit("Distribución no soportada: %s" % distro_pretty())

    say("Distribución: %s | Familia: %s | Kernel: %s | Rama: %s"
        % (distro_pretty(), FAMILY_LABELS.get(family, family),
           kernel_release(), branch))

    stamp = time.strftime("%Y%m%d-%H%M%S")
    if not dry_run:
        try:
            ensure_repos()
        except RuntimeError as e:
            say("[ERROR] No se pudieron preparar los repositorios: %s" % e)
            sys.exit(1)
        refresh_metadata()
    else:
        say("[SIMULACIÓN] No se modifican repositorios ni el sistema.")

    items = list_drivers()
    item = find_driver(branch, items)
    if not item:
        say("[ERROR] La rama %r no está disponible en los repositorios." % branch)
        sys.exit(1)

    errors = preflight_install(item)
    if errors:
        for e in errors:
            say("[ERROR] %s" % e)
        say("\nNo se ha modificado nada.")
        sys.exit(1)

    packages = item["packages"]
    say("Paquetes: " + " ".join(packages))
    sb = secure_boot_enabled()
    if sb and not dry_run:
        say("\n[AVISO] Secure Boot está ACTIVADO. Si el módulo no está firmado "
            "por la distribución tendrás que registrarlo con MOK o desactivar "
            "Secure Boot. El sistema arrancará, pero puede que sin NVIDIA.")

    if dry_run:
        step("SIMULACIÓN (no se cambia nada)")
        try:
            install_packages(packages, dry_run=True)
        except RuntimeError as e:
            say("[ERROR] %s" % e)
            sys.exit(1)
        say("\nSimulación completada. No se ha modificado nada.")
        return

    installed = False
    try:
        step("1/6 Instalando driver y dependencias")
        install_packages(packages, dry_run=False)
        installed = True
        if family == "debian":
            install_firmware_debian()

        step("2/6 Desactivando Nouveau y activando modeset")
        configure_nouveau_and_modeset(stamp)

        step("3/6 Añadiendo parámetros de arranque")
        apply_kernel_args(stamp)

        if family == "fedora":
            step("4/6 Compilando el módulo con akmods")
            build_akmods_if_needed()
        else:
            step("4/6 Preparando el módulo")

        step("5/6 Regenerando initramfs")
        update_initramfs()

        step("6/6 Comprobando módulo")
        verify_nvidia_module()

        say("\n[OK] Instalación completada. Reinicia para cargar NVIDIA.")
        say("Copias de seguridad en %s" % BACKUP_DIR)
        if sb:
            say("\n[AVISO] Recuerda: con Secure Boot activado el módulo debe estar "
                "firmado/registrado (MOK) o no se cargará.")
            if family == "fedora":
                say("  Fedora: sudo mokutil --import "
                    "/etc/pki/akmods/certs/public_key.der")
            sys.exit(4)
    except RuntimeError as e:
        say("\n[ERROR GRAVE] %s" % e)
        if installed:
            say("Se revierte automáticamente a Nouveau para no dejar el sistema "
                "sin driver gráfico funcional…")
            ok = restore_nouveau()
            say("\n[REVERTIDO] El sistema ha vuelto a Nouveau." if ok else
                "\n[REVERTIDO PARCIALMENTE] Revisa los avisos de arriba.")
        else:
            say("No se llegó a instalar nada.")
        sys.exit(2)


def root_restore():
    if os.geteuid() != 0:
        sys.exit("Este modo requiere privilegios de root (usa pkexec).")
    family = distro_family()
    if family == "unknown":
        sys.exit("Distribución no soportada: %s" % distro_pretty())
    sys.exit(0 if restore_nouveau() else 1)


# --------------------------------------------------------------------------
#  Diagnóstico por consola
# --------------------------------------------------------------------------
def print_check():
    family = distro_family()
    print("Sistema:         %s" % distro_pretty())
    print("Familia:         %s (%s)" % (FAMILY_LABELS.get(family, family),
                                        family))
    print("Gestor:          %s" % (pkg_manager() or "desconocido"))
    print("Kernel:          %s" % kernel_release())
    print("Secure Boot:     %s"
          % ("activado" if secure_boot_enabled() else "desactivado"))

    if family == "debian":
        comps, _is_ubuntu = debian_components_for_distro()
        print("Componentes:     %s" % ", ".join(comps))
        print("nvidia-driver:   %s"
              % ("sí" if apt_has("nvidia-driver") else "NO"))
    elif family == "fedora":
        print("RPM Fusion free: %s"
              % ("sí" if _rpm_package_installed("rpmfusion-free-release")
                 else "NO"))
        print("RPM Fusion nonfree: %s"
              % ("sí" if _rpm_package_installed("rpmfusion-nonfree-release")
                 else "NO"))
    elif family == "arch":
        text = read_text("/etc/pacman.conf")
        print("extra:           %s"
              % ("sí" if _pacman_repo_active(text, "extra") else "NO"))
        print("multilib:        %s"
              % ("sí" if _pacman_repo_active(text, "multilib") else "NO"))
    elif family == "suse":
        print("Repo NVIDIA:     %s"
              % ("sí" if _suse_nvidia_repo_present() else "NO"))

    print("")
    items = list_drivers()
    if not items:
        print("Drivers NVIDIA:  ninguno detectado.")
        if family == "debian":
            print("Diagnóstico:")
            for line in debian_no_drivers_diagnosis():
                print("  " + line)
            print("También puedes usar «Preparar repositorios» en la aplicación.")
        else:
            print("Usa «Preparar repositorios» en la aplicación o:")
            if family == "fedora":
                print("  sudo dnf install rpmfusion-free-release "
                      "rpmfusion-nonfree-release")
            elif family == "arch":
                print("  habilita [extra] y [multilib] en /etc/pacman.conf")
            elif family == "suse":
                print("  se añadirá el repositorio NVIDIA desde la aplicación")
        return
    print("Drivers NVIDIA disponibles: %d" % len(items))
    for it in items:
        print("  %-24s %-10s %-42s %s%s"
              % (it["title"], it["branch"], it["package"], it["version"],
                 "  [instalado]" if it["installed"] else ""))
    print("\nDiagnóstico terminado. No se ha modificado nada.")


# --------------------------------------------------------------------------
#  Interfaz gráfica
# --------------------------------------------------------------------------
def offer_qt_install():
    family = distro_family()
    hints = {
        "debian": "sudo apt install python3-pyqt6",
        "fedora": "sudo dnf install python3-pyside6",
        "arch": "sudo pacman -S pyside6",
        "suse": "sudo zypper install python3-qt6  "
                "(o: python3 -m pip install --user PySide6-Essentials)",
    }
    print("Falta Qt para Python (PySide6 o PyQt6), necesario para abrir la "
          "ventana.\n\nInstálalo con:\n  %s"
          % hints.get(family, "el gestor de paquetes de tu distribución"))
    sys.exit(1)


def run_gui():
    try:
        from PySide6 import QtCore, QtWidgets
        Signal = QtCore.Signal
    except ImportError:
        try:
            from PyQt6 import QtCore, QtWidgets
            Signal = QtCore.pyqtSignal
        except ImportError:
            offer_qt_install()
            return

    W = QtWidgets
    Qt = QtCore.Qt

    class Loader(QtCore.QObject):
        done = Signal(object)

    class NvidiaWindow(W.QWidget):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("Instalador NVIDIA · %s" % distro_pretty())
            self.resize(820, 720)
            self.busy = False
            self.buttons = []
            self.dry_run_current = False
            self.current_op = None
            self.buf = ""

            self.loader = Loader()
            self.loader.done.connect(self.fill)

            self.proc = QtCore.QProcess(self)
            self.proc.setProcessChannelMode(
                QtCore.QProcess.ProcessChannelMode.MergedChannels)
            self.proc.readyReadStandardOutput.connect(self.on_output)
            self.proc.finished.connect(self.on_finished)
            self.proc.errorOccurred.connect(self.on_proc_error)

            root = W.QVBoxLayout(self)

            family = distro_family()
            sb = "activado ⚠" if secure_boot_enabled() else "desactivado"
            info = W.QLabel(
                "<b>Sistema:</b> %s<br>"
                "<b>Familia:</b> %s · <b>Gestor:</b> %s<br>"
                "<b>Kernel:</b> %s<br>"
                "<b>Secure Boot:</b> %s"
                % (distro_pretty(), FAMILY_LABELS.get(family, family),
                   pkg_manager() or "desconocido", kernel_release(), sb))
            root.addWidget(info)

            head = W.QHBoxLayout()
            title = W.QLabel("<h3>Drivers NVIDIA disponibles en los "
                             "repositorios</h3>")
            head.addWidget(title, 1)
            self.repos = W.QPushButton("Preparar repositorios")
            self.repos.setToolTip("Activa non-free, RPM Fusion, multilib o el "
                                  "repositorio NVIDIA según la distribución")
            self.repos.clicked.connect(self.on_repos)
            head.addWidget(self.repos)
            self.refresh = W.QPushButton("Actualizar lista")
            self.refresh.clicked.connect(self.load)
            head.addWidget(self.refresh)
            self.restore = W.QPushButton("Volver a Nouveau")
            self.restore.setToolTip("Desinstala el driver NVIDIA y reactiva "
                                    "Nouveau")
            self.restore.clicked.connect(self.on_restore)
            head.addWidget(self.restore)
            root.addLayout(head)

            self.rows_layout = W.QVBoxLayout()
            self.rows_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
            holder = W.QWidget()
            holder.setLayout(self.rows_layout)
            scroll = W.QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(holder)
            scroll.setMinimumHeight(220)
            root.addWidget(scroll, 1)

            self.dry = W.QCheckBox("Solo simular (no cambia nada en el sistema)")
            root.addWidget(self.dry)

            self.progress = W.QProgressBar()
            self.progress.setTextVisible(False)
            self.progress.setRange(0, 1)
            self.progress.setValue(0)
            root.addWidget(self.progress)

            self.log = W.QPlainTextEdit()
            self.log.setReadOnly(True)
            self.log.setLineWrapMode(W.QPlainTextEdit.LineWrapMode.NoWrap)
            font = self.log.font()
            font.setFamily("monospace")
            font.setStyleHint(font.StyleHint.Monospace)
            self.log.setFont(font)
            root.addWidget(self.log, 1)

            self.load()

        def closeEvent(self, ev):
            if self.busy:
                W.QMessageBox.warning(self, "Operación en curso",
                                      "Espera a que termine antes de cerrar la "
                                      "ventana.")
                ev.ignore()
            else:
                ev.accept()

        def log_add(self, text):
            self.log.appendPlainText(text.rstrip("\n"))

        def load(self):
            while self.rows_layout.count():
                w = self.rows_layout.takeAt(0).widget()
                if w:
                    w.deleteLater()
            self.buttons = []
            self.log_add("Consultando repositorios…")
            self.refresh.setEnabled(False)

            def worker():
                try:
                    items = list_drivers()
                    err = ""
                except Exception as e:  # noqa: BLE001 - se muestra al usuario
                    items, err = [], str(e)
                self.loader.done.emit((items, err))

            threading.Thread(target=worker, daemon=True).start()

        def fill(self, payload):
            items, err = payload
            self.refresh.setEnabled(not self.busy)
            if err:
                self.log_add("[AVISO] No se pudo consultar: %s" % err)
            if not items:
                family = distro_family()
                if family == "debian":
                    hint = "\n".join(debian_no_drivers_diagnosis())
                else:
                    hints = {
                        "fedora": "Falta RPM Fusion Free/Nonfree o sus "
                                  "metadatos.",
                        "arch": "Los drivers están en «extra»; para 32 bits "
                                "hace falta «multilib».",
                        "suse": "Falta el repositorio NVIDIA de openSUSE.",
                    }
                    hint = hints.get(family, "Distribución no soportada.")
                hint += ("\n\n¿Quieres preparar los repositorios ahora? Se "
                         "pedirá tu contraseña.")
                self.log_add(hint)
                box = W.QMessageBox(self)
                box.setWindowTitle("Sin drivers disponibles")
                box.setIcon(W.QMessageBox.Icon.Information)
                box.setText(hint)
                up = box.addButton("Preparar repositorios",
                                   W.QMessageBox.ButtonRole.AcceptRole)
                box.addButton("Cerrar", W.QMessageBox.ButtonRole.RejectRole)
                box.exec()
                if box.clickedButton() is up:
                    self.on_repos()
                return
            for it in items:
                self.rows_layout.addWidget(self.make_row(it))
            self.log_add("Se encontraron %d ramas de driver." % len(items))

        def make_row(self, it):
            frame = W.QFrame()
            frame.setFrameShape(W.QFrame.Shape.StyledPanel)
            h = W.QHBoxLayout(frame)
            extra = " · instalado" if it["installed"] else ""
            lab = W.QLabel("<b>%s</b> <small>(%s)</small><br>"
                           "<small>%s · versión %s%s</small>"
                           % (it["title"], it["kind"], it["package"],
                              it["version"], extra))
            h.addWidget(lab, 1)
            btn = W.QPushButton("Reinstalar" if it["installed"] else "Instalar")
            btn.setMinimumWidth(110)
            btn.clicked.connect(lambda _=False, it=it: self.on_install(it))
            btn.setEnabled(not self.busy)
            h.addWidget(btn)
            self.buttons.append(btn)
            return frame

        def on_repos(self):
            if self.busy:
                return
            SB = W.QMessageBox.StandardButton
            r = W.QMessageBox.question(
                self, "Preparar repositorios",
                "Se activarán los repositorios necesarios para tu distribución "
                "y se actualizarán los índices de paquetes. Se pedirá tu "
                "contraseña.\n\n¿Continuar?", SB.Ok | SB.Cancel)
            if r != SB.Ok:
                return
            self.current_op = "repos"
            self.dry_run_current = False
            self.set_busy(True)
            args = [sys.executable, SCRIPT_PATH, "--root-repos"]
            self.log_add(">>> pkexec " + " ".join(args))
            self.proc.start("pkexec", args)

        def on_install(self, it):
            if self.busy:
                return
            dry = self.dry.isChecked()
            warn = ""
            if secure_boot_enabled() and not dry:
                warn = ("\n\n⚠ Secure Boot está activado: si el módulo no está "
                        "firmado, no se cargará hasta que lo registres con MOK "
                        "o desactives Secure Boot.")
            SB = W.QMessageBox.StandardButton
            r = W.QMessageBox.question(
                self,
                "%s %s" % ("Simular" if dry else "Instalar", it["title"]),
                "Se instalarán los paquetes necesarios, se desactivará Nouveau "
                "y se añadirán parámetros de arranque. Se pedirá tu "
                "contraseña.%s" % warn,
                SB.Ok | SB.Cancel)
            if r != SB.Ok:
                return
            args = [sys.executable, SCRIPT_PATH, "--root-install",
                    "--branch", it["branch"]]
            if dry:
                args.append("--dry-run")
            self.dry_run_current = dry
            self.current_op = "install"
            self.set_busy(True)
            self.log_add(">>> pkexec " + " ".join(args))
            self.proc.start("pkexec", args)

        def on_restore(self):
            if self.busy:
                return
            SB = W.QMessageBox.StandardButton
            r = W.QMessageBox.question(
                self, "Volver a Nouveau",
                "Se desinstalarán los paquetes NVIDIA, se quitará la "
                "configuración que desactivaba Nouveau y se regenerará el "
                "initramfs. Después hay que reiniciar.\n\n¿Continuar?",
                SB.Yes | SB.No, SB.No)
            if r != SB.Yes:
                return
            self.current_op = "restore"
            self.dry_run_current = False
            self.set_busy(True)
            args = [sys.executable, SCRIPT_PATH, "--root-restore"]
            self.log_add(">>> pkexec " + " ".join(args))
            self.proc.start("pkexec", args)

        def set_busy(self, busy):
            self.busy = busy
            for b in self.buttons:
                b.setEnabled(not busy)
            self.refresh.setEnabled(not busy)
            self.repos.setEnabled(not busy)
            self.restore.setEnabled(not busy)
            if busy:
                self.progress.setRange(0, 0)
            else:
                self.progress.setRange(0, 1)
                self.progress.setValue(0)

        def on_output(self):
            data = bytes(self.proc.readAllStandardOutput()).decode(
                "utf-8", "replace")
            self.buf += data
            *lines, self.buf = self.buf.split("\n")
            for line in lines:
                self.log.appendPlainText(line.rstrip("\r"))
            sb = self.log.verticalScrollBar()
            sb.setValue(sb.maximum())

        def on_proc_error(self, err):
            if err == QtCore.QProcess.ProcessError.FailedToStart:
                self.log_add("No se pudo ejecutar pkexec. ¿Está instalado "
                             "pkexec/polkit?")
                self.set_busy(False)

        def ask_reboot(self, title, text):
            SB = W.QMessageBox.StandardButton
            r = W.QMessageBox.question(self, title, text + "\n¿Reiniciar ahora?",
                                       SB.Yes | SB.No, SB.No)
            if r == SB.Yes:
                subprocess.Popen(["systemctl", "reboot"])

        def on_finished(self, code, _status):
            if self.buf.strip():
                self.log.appendPlainText(self.buf.rstrip("\r\n"))
            self.buf = ""
            self.set_busy(False)
            dry = self.dry_run_current
            if self.current_op == "repos":
                if code == 0:
                    self.log_add("[OK] Repositorios preparados. Volviendo a "
                                 "consultar…")
                elif code in (126, 127):
                    self.log_add("[AVISO] No se concedieron los permisos.")
                else:
                    self.log_add("[AVISO] No se completó la preparación de los "
                                 "repositorios; revisa el diagnóstico y el "
                                 "registro.")
                self.current_op = None
                self.load()
                return
            if self.current_op == "restore":
                if code == 0:
                    self.ask_reboot("Nouveau restaurado",
                                    "Hay que reiniciar para volver al driver "
                                    "libre.")
                elif code in (126, 127):
                    W.QMessageBox.warning(self, "Cancelado",
                                          "No se concedieron los permisos "
                                          "necesarios.")
                else:
                    W.QMessageBox.warning(self, "Restauración con avisos",
                                          "Revisa el registro. Si el sistema no "
                                          "arranca en modo gráfico, añade "
                                          "'nomodeset' en GRUB una vez.")
                self.load()
                return
            if code == 2:
                W.QMessageBox.critical(
                    self, "Error en la instalación",
                    "La instalación falló. Si se llegó a instalar el driver, "
                    "la aplicación revirtió el sistema a Nouveau "
                    "automáticamente. Revisa el registro; puedes reiniciar con "
                    "seguridad.")
                self.load()
                return
            if code == 4:
                W.QMessageBox.warning(
                    self, "Instalado, pero Secure Boot puede bloquearlo",
                    "El driver se instaló correctamente, pero Secure Boot está "
                    "activado y el módulo debe estar firmado/registrado (MOK). "
                    "Revisa el registro para más detalles.")
                self.ask_reboot("Secure Boot activado",
                                "Puedes reiniciar, pero el driver podría no "
                                "cargarse todavía.")
                self.load()
                return
            if code == 0 and not dry:
                self.ask_reboot("Instalación completada",
                                "Hay que reiniciar para cargar el driver "
                                "NVIDIA.")
                self.load()
            elif code == 0:
                W.QMessageBox.information(self, "Simulación completada",
                                          "No se ha modificado nada.")
            elif code in (126, 127):
                W.QMessageBox.warning(self, "Cancelado",
                                      "No se concedieron los permisos "
                                      "necesarios.")
            else:
                W.QMessageBox.critical(self, "Error en la instalación",
                                       "Revisa el registro. No reinicies hasta "
                                       "resolverlo.")

    app = W.QApplication(sys.argv)
    win = NvidiaWindow()
    win.show()
    sys.exit(app.exec())


# --------------------------------------------------------------------------
if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Instalador de drivers NVIDIA")
    ap.add_argument("--root-install", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--root-restore", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--root-repos", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--branch", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--dry-run", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--list", action="store_true",
                    help="Lista los drivers disponibles por consola")
    ap.add_argument("--check", action="store_true",
                    help="Diagnóstico del sistema (sin cambiar nada)")
    args = ap.parse_args()

    if args.root_install:
        if not args.branch:
            sys.exit("Falta --branch.")
        root_install(args.branch, args.dry_run)
    elif args.root_restore:
        root_restore()
    elif args.root_repos:
        root_prepare_repos()
    elif args.check:
        print_check()
    elif args.list:
        items = list_drivers()
        for i in items:
            print("%-24s [%-10s] %-42s %s%s"
                  % (i["title"], i["branch"], i["package"], i["version"],
                     "  [instalado]" if i["installed"] else ""))
        if not items:
            print("No se detectaron drivers NVIDIA en los repositorios.")
    else:
        run_gui()
