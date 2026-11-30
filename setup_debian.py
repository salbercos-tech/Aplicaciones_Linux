#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gestor de sistema para Debian 13 (trixie) / testing
===================================================
Versión independiente de setup_manager.py, pensada para probar la ruta Debian
antes de integrarla en el fichero original.

  - Postinstalación de Debian: pasos opcionales (repos, códecs, apps, Flatpak,
    Timeshift, Plymouth, GRUB...).
  - Driver NVIDIA: lista las ramas disponibles en los repositorios (non-free),
    instala la elegida con DKMS y permite volver a Nouveau.

La GUI se ejecuta SIN privilegios; solo las operaciones de sistema se lanzan
con pkexec ejecutando este mismo script en modo root.

Dependencias:
  sudo apt install python3-pyqt6 pkexec polkitd
"""

import argparse
import os
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time

SCRIPT_PATH = os.path.abspath(__file__)
BACKUP_DIR = "/var/backups/debian-manager"
BRANCH_RE = re.compile(r"^(main|tesla-\d+|legacy-\d+xx)$")
DEBIAN_COMPONENTS = ["main", "contrib", "non-free", "non-free-firmware"]
DEFAULT_GRUB = "/etc/default/grub"
GRUB_CFG = "/boot/grub/grub.cfg"
DPKG_OPTS = ["-o", "Dpkg::Options::=--force-confdef",
             "-o", "Dpkg::Options::=--force-confold"]

# Parámetros que añadimos al arranque al instalar NVIDIA.
DEBIAN_KARGS = ["nouveau.modeset=0", "nvidia-drm.modeset=1"]

# Ajustes de GRUB.
# Solo se toca lo imprescindible para el fondo negro. Todo lo demás
# (tiempo de espera, entrada por defecto, submenús, gfxmode…) se deja como lo
# tenga Debian.
GRUB_BACKGROUND_VARS = {
    # Necesario para que GRUB pueda dibujar la imagen de fondo.
    "GRUB_TERMINAL_OUTPUT": '"gfxterm"',
}

# Variables que versiones anteriores de esta herramienta modificaban: se
# devuelven a su valor original antes de aplicar el fondo.
GRUB_REVERT_VARS = ["GRUB_TIMEOUT", "GRUB_TIMEOUT_STYLE", "GRUB_DEFAULT",
                    "GRUB_SAVEDEFAULT", "GRUB_DISABLE_RECOVERY",
                    "GRUB_DISABLE_SUBMENU", "GRUB_GFXMODE",
                    "GRUB_GFXPAYLOAD_LINUX", "GRUB_THEME"]

# Imagen negra que se usa como fondo del menú de GRUB.
GRUB_BLACK_PNG = "/boot/grub/black-background.png"


# --------------------------------------------------------------------------
#  Utilidades comunes
# --------------------------------------------------------------------------
def run(cmd, env=None):
    """Ejecuta un comando y devuelve (código, salida)."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, env=env)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except FileNotFoundError:
        return 127, ""


def apt_env():
    env = dict(os.environ)
    env["DEBIAN_FRONTEND"] = "noninteractive"
    env["APT_LISTCHANGES_FRONTEND"] = "none"
    return env


def os_release():
    data = {}
    try:
        with open("/etc/os-release") as f:
            for line in f:
                if "=" in line:
                    k, v = line.strip().split("=", 1)
                    data[k] = v.strip('"')
    except OSError:
        pass
    return data


def is_debian():
    info = os_release()
    ident = info.get("ID", "")
    like = info.get("ID_LIKE", "").split()
    if ident == "debian":
        return True
    # Derivadas (Kali, MX...), pero no Ubuntu, que tiene su propia ruta.
    return ident != "ubuntu" and "debian" in like


def release_codename():
    info = os_release()
    return info.get("VERSION_CODENAME") or info.get("DEBIAN_CODENAME") or ""


def kernel_release():
    return os.uname().release


def major_of(version):
    m = re.match(r"^(?:\d+:)?(\d+)", version or "")
    return int(m.group(1)) if m else 0


def apt_candidate(pkg):
    code, out = run(["apt-cache", "policy", pkg])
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
    code, out = run(["dpkg-query", "-W", "-f=${Status}", pkg])
    return code == 0 and "install ok installed" in out


def dpkg_known(pkg):
    """True si el paquete está en la base de datos (aunque no esté configurado)."""
    code, out = run(["dpkg-query", "-W", "-f=${Status}", pkg])
    return code == 0 and "not-installed" not in out and "config-files" not in out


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
    # Lectura directa del efivar (4 bytes de atributos + 1 byte de valor).
    try:
        for name in os.listdir("/sys/firmware/efi/efivars"):
            if name.startswith("SecureBoot-"):
                with open(os.path.join("/sys/firmware/efi/efivars", name), "rb") as f:
                    data = f.read()
                return len(data) >= 5 and data[4] == 1
    except OSError:
        pass
    return False


# --------------------------------------------------------------------------
#  Listado de versiones NVIDIA disponibles (non-free)
# --------------------------------------------------------------------------
def list_debian():
    code, out = run(["apt-cache", "pkgnames", "nvidia-"])
    names = sorted({n for n in out.split()
                    if re.match(r"^nvidia-(?:tesla-\d+-|legacy-\d+xx-)?driver$", n)})
    if not names:
        return []
    code, out = run(["apt-cache", "policy"] + names)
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
            kind = "Tesla / datacenter" if branch.startswith("tesla") else "Legacy"
        result.append({"branch": branch, "package": name, "version": ver,
                       "major": major_of(ver), "kind": kind})
    return result


def list_versions():
    items = list_debian()
    items.sort(key=lambda i: (i["branch"] != "main", -i["major"], i["branch"]))
    for it in items:
        it["installed"] = dpkg_installed(it["package"])
    return items


def packages_for(branch):
    if branch == "main":
        driver = "nvidia-driver"
        dkms = "nvidia-kernel-dkms"
    else:
        driver = "nvidia-%s-driver" % branch
        dkms = "nvidia-%s-kernel-dkms" % branch
    pkgs = [driver]
    # El meta ya lo arrastra, pero lo pedimos explícitamente si existe.
    if apt_has(dkms):
        pkgs.append(dkms)
    exact = "linux-headers-%s" % kernel_release()
    pkgs.append(exact)
    # Meta de cabeceras: así DKMS podrá compilar también para kernels futuros.
    arch = run(["dpkg", "--print-architecture"])[1].strip()
    meta = "linux-headers-%s" % arch
    if meta != exact and apt_has(meta):
        pkgs.append(meta)
    return pkgs


def preflight(branch):
    """Comprobaciones que deben pasar ANTES de tocar el sistema."""
    errors = []
    driver = "nvidia-driver" if branch == "main" else "nvidia-%s-driver" % branch
    if not apt_has(driver):
        errors.append(
            "No se encuentra el paquete %s. Activa los componentes «contrib», "
            "«non-free» y «non-free-firmware» en /etc/apt/sources.list.d/*.sources "
            "(o /etc/apt/sources.list) y ejecuta «apt update»." % driver)
    headers = "linux-headers-%s" % kernel_release()
    if not apt_has(headers) and not dpkg_installed(headers):
        errors.append(
            "No hay cabeceras para el kernel en uso (%s). Sin ellas DKMS no puede "
            "compilar el módulo. Actualiza el sistema, reinicia con el kernel más "
            "reciente y vuelve a intentarlo." % kernel_release())
    if not shutil.which("apt-get"):
        errors.append("No se encontró apt-get: esto no parece un sistema Debian.")
    return errors


# --------------------------------------------------------------------------
#  Modo root: instalación NVIDIA (se ejecuta mediante pkexec)
# --------------------------------------------------------------------------
def say(msg):
    print(msg, flush=True)


def step(msg):
    say("\n=== %s ===" % msg)


def stream(cmd, env=None, ok_codes=(0,)):
    say("$ " + " ".join(cmd))
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, env=env)
    except OSError as e:
        raise RuntimeError("No se pudo ejecutar %s: %s" % (cmd[0], e))
    for line in p.stdout:
        print(line.rstrip(), flush=True)
    p.wait()
    if p.returncode not in ok_codes:
        raise RuntimeError("El comando falló (código %d): %s"
                           % (p.returncode, " ".join(cmd)))
    return p.returncode


def backup(path, stamp):
    if os.path.exists(path):
        os.makedirs(BACKUP_DIR, exist_ok=True)
        dest = os.path.join(BACKUP_DIR, "%s.%s.bak"
                            % (path.strip("/").replace("/", "_"), stamp))
        shutil.copy2(path, dest)
        say("Copia de seguridad: %s -> %s" % (path, dest))


def write_conf(path, content, stamp):
    backup(path, stamp)
    with open(path, "w") as f:
        f.write(content)
    say("Escrito %s" % path)


def read_text(path):
    try:
        with open(path, errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def configure_nouveau_and_modeset(stamp):
    write_conf("/etc/modprobe.d/blacklist-nouveau.conf",
               "# Generado por Gestor Debian\n"
               "blacklist nouveau\n"
               "options nouveau modeset=0\n", stamp)
    write_conf("/etc/modprobe.d/nvidia-drm-modeset.conf",
               "# Generado por Gestor Debian\n"
               "# Necesario para Wayland / PRIME\n"
               "options nvidia-drm modeset=1\n", stamp)


def update_initramfs():
    if shutil.which("update-initramfs"):
        stream(["update-initramfs", "-u", "-k", "all"])
    elif shutil.which("dracut"):
        stream(["dracut", "--force"])
    else:
        raise RuntimeError("No se encontró update-initramfs ni dracut.")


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


def update_grub():
    if shutil.which("update-grub"):
        stream(["update-grub"])
    elif shutil.which("grub-mkconfig"):
        stream(["grub-mkconfig", "-o", GRUB_CFG])
    else:
        raise RuntimeError("No se encontró update-grub.")


def apply_debian_kernel_args(stamp, add=(), remove=(), set_vars=None):
    """Aplica parámetros de kernel y comprueba que quedaron en grub.cfg."""
    add, remove = list(add), list(remove)
    warnings = []
    edit_default_grub(stamp, "GRUB_CMDLINE_LINUX_DEFAULT", add, remove, set_vars)
    if os.path.exists(GRUB_CFG):
        backup(GRUB_CFG, stamp)
    try:
        update_grub()
    except RuntimeError as e:
        warnings.append(str(e))
    cfg = read_text(GRUB_CFG)
    miss = [a for a in add if a not in cfg]
    left = [a for a in remove if a in cfg]
    if miss:
        warnings.append("GRUB no incluye: %s" % " ".join(miss))
    if left:
        warnings.append("GRUB todavía incluye: %s" % " ".join(left))
    if set_vars and "terminal_output gfxterm" not in cfg:
        warnings.append("grub.cfg no quedó en modo gráfico (gfxterm).")
    if warnings:
        for w in warnings:
            say("[AVISO] %s" % w)
    else:
        say("[OK] Parámetros de arranque aplicados y verificados en %s." % GRUB_CFG)
    return warnings


def install_firmware():
    """Firmware de NVIDIA si está disponible. Nunca hace fallar la instalación."""
    for pkg in ("firmware-nvidia-gsp", "firmware-misc-nonfree"):
        if apt_has(pkg):
            try:
                stream(["apt-get", "install", "-y", pkg], env=apt_env())
            except RuntimeError as e:
                say("[AVISO] No se pudo instalar %s: %s" % (pkg, e))
            return


GENERATED_MARK = "# Generado por Gestor Debian"
MANAGED_FILES = ["/etc/modprobe.d/blacklist-nouveau.conf",
                 "/etc/modprobe.d/nvidia-drm-modeset.conf"]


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
    for b in baks:  # la más antigua que no sea nuestra
        full = os.path.join(BACKUP_DIR, b)
        with open(full) as f:
            if GENERATED_MARK in f.read():
                continue
        shutil.copy2(full, path)
        say("Restaurado el original de %s desde %s" % (path, full))
        break


def is_nvidia_pkg(name):
    # Todos los paquetes del driver (incluidas las libs raras de Debian).
    return ("nvidia" in name) or name.startswith(("libcuda", "libnvcuvid", "libnvoptix"))


def installed_nvidia_packages():
    _, out = run(["dpkg-query", "-W", "-f=${Package} ${Status}\n"])
    return sorted({line.split()[0] for line in out.splitlines()
                   if "install ok installed" in line
                   and is_nvidia_pkg(line.split()[0])})


def restore_nouveau():
    """Vuelve a Nouveau: quita configuración, desinstala NVIDIA y regenera
    el initramfs. Cada paso es 'mejor esfuerzo' para no quedarse a medias."""
    errors = []

    def attempt(fn, *a, **kw):
        try:
            fn(*a, **kw)
        except RuntimeError as e:
            errors.append(str(e))
            say("[AVISO] %s (se continúa)" % e)

    step("Restaurando configuración (Nouveau vuelve a estar permitido)")
    for p in MANAGED_FILES:
        restore_managed_file(p)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    attempt(apply_debian_kernel_args, stamp, (), DEBIAN_KARGS, None)

    step("Desinstalando paquetes NVIDIA")
    pk = installed_nvidia_packages()
    if pk:
        attempt(stream, ["apt-get", "purge", "-y"] + pk, env=apt_env())
    else:
        say("No hay paquetes NVIDIA instalados.")

    step("Regenerando initramfs")
    attempt(update_initramfs)

    if errors:
        say("\n[AVISO] La restauración terminó con avisos. Si el sistema no arranca "
            "en modo gráfico, usa el parámetro de kernel 'nomodeset' en GRUB una vez.")
    else:
        say("\n[OK] Nouveau restaurado. Reinicia para volver al driver libre.")
    return not errors


def root_restore():
    if os.geteuid() != 0:
        sys.exit("Este modo requiere privilegios de root (usa pkexec).")
    if not is_debian():
        sys.exit("Esta herramienta es para Debian.")
    sys.exit(0 if restore_nouveau() else 1)


def root_install(branch, dry_run):
    if os.geteuid() != 0:
        sys.exit("Este modo requiere privilegios de root (usa pkexec).")
    if not BRANCH_RE.match(branch):
        sys.exit("Rama no válida: %r" % branch)
    if not is_debian():
        sys.exit("Esta herramienta es para Debian.")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    codename = release_codename()
    if codename and codename not in ("trixie", "forky", "sid"):
        say("[AVISO] Versión no probada (%s). Diseñado para Debian 13/testing."
            % codename)
    say("Distribución: Debian %s | Kernel: %s | Rama: %s"
        % (codename or "?", kernel_release(), branch))

    if dry_run:
        errors = preflight(branch)
        if errors:
            for e in errors:
                say("[ERROR] %s" % e)
            say("\nNo se ha modificado nada.")
            sys.exit(1)
        pkgs = packages_for(branch)
        say("Paquetes: " + " ".join(pkgs))
        step("SIMULACIÓN (no se cambia nada)")
        stream(["apt-get", "-s", "install"] + pkgs, env=apt_env())
        say("\nSimulación completada.")
        return

    step("1/6 Actualizando índices de paquetes")
    code, out = run(["apt-get", "update"])
    say(out.rstrip())
    if code != 0:
        # Un repo ajeno roto no debe provocar un rollback falso.
        say("[AVISO] 'apt-get update' devolvió errores; se continúa con las listas "
            "actuales. Revisa los repositorios si algo falla.")

    errors = preflight(branch)
    if errors:
        for e in errors:
            say("[ERROR] %s" % e)
        say("\nNo se ha modificado nada.")
        sys.exit(1)

    pkgs = packages_for(branch)
    say("Paquetes: " + " ".join(pkgs))
    sb = secure_boot_enabled()
    if sb:
        say("\n[AVISO] Secure Boot está ACTIVADO. Debian no firma el módulo DKMS: "
            "el kernel no lo cargará hasta que lo firmes/registres (MOK) o "
            "desactives Secure Boot. El sistema arrancará, pero sin NVIDIA.")

    installed = False
    try:
        step("2/6 Instalando driver, cabeceras y DKMS")
        stream(["apt-get", "install", "-y"] + pkgs, env=apt_env())
        installed = True
        install_firmware()

        step("3/6 Desactivando Nouveau y activando modeset")
        configure_nouveau_and_modeset(stamp)

        step("4/6 Añadiendo parámetros de arranque")
        warnings = apply_debian_kernel_args(stamp, DEBIAN_KARGS, ())
        if warnings:
            # No es crítico: /etc/modprobe.d ya bloquea Nouveau.
            say("[AVISO] Los parámetros de arranque pueden no haberse aplicado del "
                "todo; el driver funcionará igualmente.")

        step("5/6 Regenerando initramfs")
        update_initramfs()

        step("6/6 Comprobando módulo compilado")
        code, out = run(["dkms", "status"])
        for line in out.splitlines():
            if "nvidia" in line.lower():
                say(line)
        code, out = run(["modinfo", "-k", kernel_release(), "nvidia"])
        if code != 0:
            raise RuntimeError("El módulo 'nvidia' NO se encuentra para el kernel %s. "
                               "No reinicies hasta revisar el registro de arriba."
                               % kernel_release())
        say(out.splitlines()[0] if out else "")
        say("\n[OK] Instalación completada. Reinicia para cargar el driver NVIDIA.")
        say("Copias de seguridad en %s" % BACKUP_DIR)
        say("Tras reiniciar puedes comprobar los parámetros con:\n"
            "  grep -o 'nouveau[^ ]*\\|nvidia[^ ]*' /proc/cmdline")
        if sb:
            say("\n[AVISO] Recuerda: con Secure Boot activado el módulo no se cargará "
                "hasta que lo firmes/registres (MOK) o desactives Secure Boot.")
            sys.exit(4)
    except RuntimeError as e:
        say("\n[ERROR GRAVE] %s" % e)
        if installed:
            say("Se revierte automáticamente a Nouveau para no dejar el sistema sin "
                "driver gráfico funcional…")
            ok = restore_nouveau()
            say("\n[REVERTIDO] El sistema ha vuelto a Nouveau." if ok else
                "\n[REVERTIDO PARCIALMENTE] Revisa los avisos de arriba.")
        else:
            say("No se llegó a instalar nada.")
        sys.exit(2)


# --------------------------------------------------------------------------
#  Postinstalación de Debian (modo root, se lanza con pkexec)
# --------------------------------------------------------------------------
KDRIVE_URL = ("https://download.storage.infomaniak.com/drive/desktopclient/"
              "kDrive-3.8.5.2-amd64.AppImage")
APPIMAGELAUNCHER_DEB_URL = (
    "https://github.com/TheAssassin/AppImageLauncher/releases/download/"
    "v3.0.0-beta-3/appimagelauncher_3.0.0-beta-2-gha287.96cb937_amd64.deb")
GRUB_BTRFS_GIT = "https://github.com/Antynea/grub-btrfs.git"
JETBRAINS_API = ("https://data.services.jetbrains.com/products/releases"
                 "?code=TBA&latest=true&type=release")
SYSCTL_JETBRAINS = "/etc/sysctl.d/99-jetbrains.conf"
FLATHUB = "https://dl.flathub.org/repo/flathub.flatpakrepo"


def apt_install(pkgs, extra=()):
    """Instala paquetes. Si alguno no existe, instala el resto uno a uno y avisa
    de los que faltan en lugar de abortar todo el paso."""
    pkgs, extra = list(pkgs), list(extra)
    try:
        stream(["apt-get", "install", "-y"] + extra + pkgs, env=apt_env())
        return
    except RuntimeError:
        if len(pkgs) == 1:
            raise
        say("[AVISO] La instalación conjunta falló; se prueba paquete a paquete.")
    failed = []
    for p in pkgs:
        try:
            stream(["apt-get", "install", "-y"] + extra + [p], env=apt_env())
        except RuntimeError:
            failed.append(p)
    if failed:
        raise RuntimeError("No se pudieron instalar: " + " ".join(failed))


def apt_best(pkgs):
    """Instala lo que exista y avisa del resto, sin hacer fallar el paso."""
    failed = []
    for p in pkgs:
        if not (apt_has(p) or dpkg_installed(p)):
            failed.append(p)
            continue
        try:
            stream(["apt-get", "install", "-y", p], env=apt_env())
        except RuntimeError:
            failed.append(p)
    if failed:
        say("[AVISO] No disponibles o no instalables: " + " ".join(failed))


def _is_debian_uri(token):
    m = re.match(r"^(?:https?|ftp)://([^/\s]+)", token.strip())
    if not m:
        return False
    host = m.group(1).lower()
    return host == "deb.debian.org" or host.endswith(".debian.org")


def _enable_deb822(text):
    stanzas, cur = [], []
    for line in text.splitlines():
        if line.strip() == "":
            stanzas.append(cur)
            cur = []
        else:
            cur.append(line)
    stanzas.append(cur)

    changed = False
    for st in stanzas:
        if not st:
            continue
        keys = {}
        for i, line in enumerate(st):
            if line.startswith((" ", "\t")):
                continue
            m = re.match(r"^([A-Za-z-]+):\s*(.*)$", line)
            if m:
                keys.setdefault(m.group(1).lower(), (i, m.group(2)))
        uris = keys.get("uris", (None, ""))[1]
        if not any(_is_debian_uri(t) for t in uris.split()):
            continue
        # El repositorio de seguridad solo publica «main»: añadirle non-free
        # haría fallar apt update con 404.
        if "security" in uris:
            continue
        enabled = keys.get("enabled", (None, "yes"))[1].strip().lower()
        if enabled == "no":
            continue
        if "components" in keys:
            i, val = keys["components"]
            parts = val.split()
            missing = [c for c in DEBIAN_COMPONENTS if c not in parts]
            if missing:
                st[i] = "Components: " + " ".join(parts + missing)
                changed = True
        else:
            idx = keys.get("suites", (0, ""))[0] + 1
            st.insert(idx, "Components: " + " ".join(DEBIAN_COMPONENTS))
            changed = True
    return "\n\n".join("\n".join(s) for s in stanzas).rstrip() + "\n", changed


CDROM_MARK = "desactivado por Gestor Debian: el CD ya no es necesario"


def _enable_list(text):
    out, changed = [], False
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or line.startswith((" ", "\t")):
            out.append(line)
            continue
        toks = s.split()
        # «deb cdrom:…»: el CD de instalación ya no está y hace fallar apt update.
        if len(toks) > 1 and toks[0] in ("deb", "deb-src") \
                and toks[1].startswith("cdrom:"):
            out.append("# %s   # %s" % (line, CDROM_MARK))
            changed = True
            continue
        if "#" in line or not toks or toks[0] != "deb":
            out.append(line)
            continue
        uri_idx = None
        for i, t in enumerate(toks):
            if re.match(r"^(?:https?|ftp)://", t):
                uri_idx = i
                break
        if uri_idx is None or not _is_debian_uri(toks[uri_idx]):
            out.append(line)
            continue
        if "security" in line:
            out.append(line)
            continue
        comps = toks[uri_idx + 2:]
        missing = [c for c in DEBIAN_COMPONENTS if c not in comps]
        if missing:
            line = " ".join(toks + missing)
            changed = True
        out.append(line)
    return "\n".join(out).rstrip() + "\n", changed


def enable_debian_components(stamp):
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
            new, ch = _enable_deb822(txt)
        else:
            new, ch = _enable_list(txt)
        if ch:
            backup(path, stamp)
            with open(path, "w") as f:
                f.write(new)
            changed.append(path)
    return changed


def apt_update_report():
    """Ejecuta apt-get update sin abortar: informa de los repositorios con error."""
    code, out = run(["apt-get", "update"], env=apt_env())
    for line in out.splitlines():
        s = line.strip()
        if s.startswith(("E:", "W:", "Err:", "N:", "Ign:")):
            say(line.rstrip())
    if code != 0:
        say("[AVISO] «apt-get update» terminó con errores (código %d)." % code)
        say("[AVISO] Si el error es de una entrada «deb cdrom:», desactívala: el "
            "CD de instalación ya no hace falta.")
    return code


def st_sources(ctx):
    changed = enable_debian_components(ctx["stamp"])
    cdrom = [p for p in changed if CDROM_MARK in read_text(p)]
    comps = [p for p in changed if p not in cdrom]
    if comps:
        say("Componentes activados en: " + ", ".join(comps))
    for p in cdrom:
        say("Entrada «deb cdrom:» desactivada en %s (el CD ya no es necesario)." % p)
    if not changed:
        say("No se modificó ningún repositorio: o ya tenían los componentes, o el "
            "mirror no es *.debian.org (en ese caso actívalos a mano).")
    apt_update_report()
    if not apt_has("nvidia-driver"):
        raise RuntimeError(
            "Tras actualizar los índices sigue sin aparecer «nvidia-driver». "
            "Revisa los errores de arriba: normalmente es una línea «deb cdrom:» "
            "que ya no existe o un mirror sin «non-free».")


def st_upgrade(ctx):
    stream(["apt-get", "update"])
    stream(["apt-get", "full-upgrade", "-y"] + DPKG_OPTS, env=apt_env())
    # Sin «apt-get autoremove»: las dependencias que sobren no se tocan.


def st_codecs(ctx):
    apt_install(["ffmpeg",
                 "gstreamer1.0-plugins-base",
                 "gstreamer1.0-plugins-good",
                 "gstreamer1.0-plugins-bad",
                 "gstreamer1.0-plugins-ugly",
                 "gstreamer1.0-libav",
                 "gstreamer1.0-vaapi",
                 "lame"])


def st_dvd(ctx):
    apt_install(["libdvd-pkg"])
    try:
        # Descarga libdvdcss (necesita red); si falla, el resto sigue.
        stream(["dpkg-reconfigure", "-f", "noninteractive", "libdvd-pkg"],
               ok_codes=(0,))
    except RuntimeError as e:
        say("[AVISO] No se pudo descargar libdvdcss: %s" % e)


def st_gamepads(ctx):
    apt_best(["joystick", "jstest-gtk", "xboxdrv"])


def st_java(ctx):
    apt_install(["default-jdk"])


def st_inotify(ctx):
    path = SYSCTL_JETBRAINS
    write_conf(path, "fs.inotify.max_user_watches = 524288\n", ctx["stamp"])
    stream(["sysctl", "-p", path])


def st_netfix(ctx):
    apt_install(["iw", "network-manager"])


def st_okular(ctx):
    apt_install(["okular"])


def st_gwenview(ctx):
    apt_install(["gwenview"])


def st_kate(ctx):
    apt_install(["kate"])


def st_appimagelauncher(ctx):
    if apt_has("appimagelauncher"):
        apt_install(["appimagelauncher"])
        return
    arch = run(["dpkg", "--print-architecture"])[1].strip() or "amd64"
    if arch != "amd64":
        raise RuntimeError("El .deb oficial de AppImageLauncher es solo para amd64 "
                           "(este sistema es %s)." % arch)
    ensure_curl()
    say("appimagelauncher no está en los repositorios; se descarga el .deb oficial…")
    fd, tmp = tempfile.mkstemp(suffix=".deb")
    os.close(fd)
    try:
        stream(["curl", "-fL", "--retry", "3", "-o", tmp, APPIMAGELAUNCHER_DEB_URL])
        try:
            stream(["apt-get", "install", "-y", tmp], env=apt_env())
        except RuntimeError as e:
            # El postinst reinicia systemd-binfmt; en sistemas sin systemd
            # activo falla aunque el paquete quede instalado. No es un fallo real.
            if dpkg_known("appimagelauncher"):
                say("[AVISO] Paquete desplegado, pero su postinst devolvió un error: %s"
                    % e)
                try:
                    stream(["dpkg", "--configure", "-a"], env=apt_env())
                except RuntimeError:
                    say("[AVISO] Queda en estado «half-configured». Con systemd "
                        "activo, ejecuta: sudo dpkg --configure -a")
            else:
                raise
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def st_steam(ctx):
    _, arches = run(["dpkg", "--print-foreign-architectures"])
    if "i386" not in arches.split():
        stream(["dpkg", "--add-architecture", "i386"])
        stream(["apt-get", "update"])
    for name in ("steam-installer", "steam"):
        if apt_has(name):
            apt_install([name])
            return
    raise RuntimeError("Steam no está en los repositorios configurados (non-free).")


def ensure_flathub():
    if not shutil.which("flatpak"):
        apt_install(["flatpak"])
    stream(["flatpak", "remote-add", "--if-not-exists", "flathub", FLATHUB])


def flatpak_step(app_id):
    def f(ctx):
        ensure_flathub()
        stream(["flatpak", "install", "-y", "flathub", app_id])
    return f


def chown_tree(path, ctx):
    stream(["chown", "-R", "%d:%d" % (ctx["uid"], ctx["gid"]), path])


def ensure_curl():
    if not shutil.which("curl"):
        apt_install(["curl", "ca-certificates"])


def st_kdrive(ctx):
    # AppImage tipo 2: necesita libfuse2 (t64 en trixie).
    for lib in ("libfuse2t64", "libfuse2"):
        if apt_has(lib):
            apt_install([lib])
            break
    ensure_curl()
    apps = os.path.join(ctx["home"], "Applications")
    os.makedirs(apps, exist_ok=True)
    dest = os.path.join(apps, "kDrive.AppImage")
    stream(["curl", "-fL", "--retry", "3", "-o", dest, KDRIVE_URL])
    os.chmod(dest, 0o755)
    chown_tree(apps, ctx)


def st_jetbrains(ctx):
    ensure_curl()
    apps = os.path.join(ctx["home"], "Applications")
    dest = os.path.join(apps, "jetbrains-toolbox")
    code, out = run(["curl", "-fsL", JETBRAINS_API])
    m = re.search(r'"linux":\s*\{[^}]*?"link":\s*"(https://[^"]+\.tar\.gz)"', out)
    if code != 0 or not m:
        raise RuntimeError("No se pudo obtener la URL de JetBrains Toolbox")
    os.makedirs(dest, exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".tar.gz")
    os.close(fd)
    try:
        stream(["curl", "-fL", "--retry", "3", "-o", tmp, m.group(1)])
        stream(["tar", "-xzf", tmp, "-C", dest, "--strip-components=1"])
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    exe = os.path.join(dest, "jetbrains-toolbox")
    if os.path.exists(exe):
        os.chmod(exe, 0o755)
    chown_tree(apps, ctx)


def st_timeshift(ctx):
    apt_install(["timeshift"])
    if apt_has("grub-btrfs"):
        apt_install(["grub-btrfs"])
        try:
            update_grub()
        except RuntimeError as e:
            say("[AVISO] %s" % e)
        return
    # Debian 13 no trae grub-btrfs: se instala desde su repositorio oficial.
    say("grub-btrfs no está en los repositorios; se compila desde GitHub…")
    missing = [p for p in ("git", "make") if not shutil.which(p)]
    if missing:
        apt_install(missing)
    tmp = tempfile.mkdtemp(prefix="grub-btrfs-")
    try:
        stream(["git", "clone", "--depth", "1", GRUB_BTRFS_GIT, tmp])
        stream(["make", "-C", tmp, "install"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    try:
        update_grub()
    except RuntimeError as e:
        say("[AVISO] grub-btrfs instalado, pero no se pudo regenerar GRUB: %s" % e)


PLYMOUTH_CONF = "/etc/plymouth/plymouthd.conf"


def st_plymouth(ctx):
    """Fondo negro en GRUB + logo del firmware (bgrt) durante el arranque.

    Debian no necesita «splash» en la línea del kernel: su script de initramfs
    arranca Plymouth por defecto y solo lo desactiva con «nosplash» o
    «plymouth.enable=0».
    """
    apt_install(["plymouth", "plymouth-themes"])
    if not shutil.which("plymouth-set-default-theme"):
        raise RuntimeError("Plymouth no quedó instalado correctamente.")
    _, out = run(["plymouth-set-default-theme", "-l"])
    themes = out.split()
    if "bgrt" not in themes:
        raise RuntimeError("El tema «bgrt» no está disponible. Revisa que esté "
                           "instalado el paquete plymouth-themes.")

    # Quitar parámetros que apagan el splash, solo si existen.
    cmdline = read_text(DEFAULT_GRUB)
    if "nosplash" in cmdline or "plymouth.enable=0" in cmdline:
        try:
            if edit_default_grub(ctx["stamp"], "GRUB_CMDLINE_LINUX_DEFAULT", (),
                                 ("nosplash", "plymouth.enable=0")):
                update_grub()
        except RuntimeError as e:
            say("[AVISO] %s" % e)

    # -R fija el tema y reconstruye el initramfs para el kernel en uso.
    stream(["plymouth-set-default-theme", "-R", "bgrt"])
    if "Theme=bgrt" not in read_text(PLYMOUTH_CONF):
        raise RuntimeError("No se pudo fijar «Theme=bgrt» en %s" % PLYMOUTH_CONF)
    say("Tema de Plymouth: bgrt (logo del firmware) e initramfs reconstruido.")

    if os.path.exists("/sys/firmware/acpi/bgrt/image"):
        say("Imagen BGRT detectada: se verá el logo del firmware al arrancar.")
    else:
        say("[AVISO] Este firmware no publica la imagen BGRT "
            "(/sys/firmware/acpi/bgrt/image). El tema bgrt se verá como fondo "
            "liso con el indicador de progreso, sin logo.")

    # Comprobación: el initramfs debe llevar Plymouth dentro.
    initrd = "/boot/initrd.img-%s" % kernel_release()
    if os.path.exists(initrd) and shutil.which("lsinitramfs"):
        code, out = run(["lsinitramfs", initrd])
        if code == 0 and "plymouth" not in out:
            say("[AVISO] El initramfs %s no contiene Plymouth." % initrd)
        elif code == 0:
            say("[OK] Plymouth está dentro de %s." % initrd)


def st_bashrc(ctx):
    path = os.path.join(ctx["home"], ".bashrc")
    txt = read_text(path)
    if "120;220;170m" in txt:
        say("El prompt ya estaba configurado.")
        return
    line = r"export PS1='\[\e[1;38;2;120;220;170m\][\u@\h \W]\$ \[\e[0m\]'"
    with open(path, "a") as f:
        f.write(("" if not txt or txt.endswith("\n") else "\n") + line + "\n")
    os.chown(path, ctx["uid"], ctx["gid"])
    say("Prompt añadido a %s" % path)


def write_black_png(path, width=1920, height=1080):
    """Genera un PNG RGB negro (sin dependencias externas).

    GRUB lo escala a la resolución del menú, así que el fondo queda negro
    sólido aunque el modo gráfico acabe siendo otro.
    """
    import struct
    import zlib

    row = b"\x00" + b"\x00\x00\x00" * width  # filtro 0 + píxeles negros
    raw = row * height

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 9))
           + chunk(b"IEND", b""))
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "wb") as f:
        f.write(png)
    os.chmod(path, 0o644)
    say("Fondo negro de GRUB: %s (%dx%d)" % (path, width, height))


def oldest_backup_lines(path):
    """Líneas de la copia de seguridad más antigua de `path` (o None)."""
    prefix = path.strip("/").replace("/", "_") + "."
    try:
        names = sorted(n for n in os.listdir(BACKUP_DIR) if n.startswith(prefix))
    except OSError:
        return None
    for name in names:
        try:
            with open(os.path.join(BACKUP_DIR, name), errors="replace") as f:
                return f.read().splitlines()
        except OSError:
            continue
    return None


def revert_grub_vars(stamp):
    """Devuelve a su valor original las variables que tocaban versiones
    anteriores de esta herramienta. Sin copia de seguridad, no se toca nada."""
    orig = oldest_backup_lines(DEFAULT_GRUB)
    if orig is None:
        say("No hay copia original de %s: se deja tal cual y solo se añade el fondo."
            % DEFAULT_GRUB)
        return False
    try:
        with open(DEFAULT_GRUB) as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise RuntimeError("No se pudo leer %s: %s" % (DEFAULT_GRUB, e))
    original = list(lines)
    for name in GRUB_REVERT_VARS:
        prev = next((ln for ln in orig if ln.startswith(name + "=")), None)
        kept, placed = [], False
        for line in lines:
            if line.startswith(name + "="):
                if line.endswith(" # desactivado por Gestor Debian"):
                    line = line[:-len(" # desactivado por Gestor Debian")]
                if prev is not None and not placed:
                    kept.append(prev)
                    placed = True
                # si no existía originalmente, se elimina
            else:
                kept.append(line)
        if prev is not None and not placed:
            kept.append(prev)
        lines = kept
    if lines == original:
        return False
    backup(DEFAULT_GRUB, stamp)
    with open(DEFAULT_GRUB, "w") as f:
        f.write("\n".join(lines) + "\n")
    say("Variables de GRUB devueltas a su valor original (solo cambia el fondo).")
    return True


def st_grub(ctx):
    # Solo el fondo negro: no se tocan tiempos, entrada por defecto, submenús
    # ni parámetros de arranque.
    write_black_png(GRUB_BLACK_PNG)
    revert_grub_vars(ctx["stamp"])
    vars_ = dict(GRUB_BACKGROUND_VARS)
    vars_["GRUB_BACKGROUND"] = '"%s"' % GRUB_BLACK_PNG
    warnings = apply_debian_kernel_args(ctx["stamp"], (), (), vars_)
    if warnings:
        raise RuntimeError("; ".join(warnings))

    cfg = read_text(GRUB_CFG)
    if "background_image" not in cfg:
        say("[AVISO] grub.cfg no referencia la imagen de fondo. Revisa que "
            "/etc/grub.d/05_debian_theme exista y que GRUB_TERMINAL_OUTPUT sea gfxterm.")
    else:
        say("[OK] Fondo negro aplicado en %s." % GRUB_CFG)


def st_remove_kde(ctx):
    present = [p for p in ("kwrite", "kdebugsettings", "krfb") if dpkg_installed(p)]
    if not present:
        say("No hay nada que desinstalar.")
        return
    stream(["apt-get", "remove", "-y"] + present, env=apt_env())


# Programas que quita el paso «Desinstalar».
REMOVE_APPS = [
    "akregator",
    "pim-data-exporter",
    "pim-sieve-editor",
    "kdepim-themeeditors",
    "kaddressbook",
    "kmail",
    "korganizer",
    "konqueror",
    "ktnef",
    "dragonplayer",
    "juk",
    "imagemagick",
    "imagemagick-6.q16",
    "imagemagick-7.q16",
    "kontrast",
    "libreoffice-calc",
    "libreoffice-draw",
    "libreoffice-impress",
    "libreoffice-math",
    "libreoffice-writer",
    "libreoffice-common",
    "okular",
    "gimp",
    "xterm",
    "kmag",
    "kmousetool",
    "kmouth",
    "kwrite",
]


def st_remove_apps(ctx):
    """Quita los programas de REMOVE_APPS. Nunca ejecuta «apt autoremove»."""
    present = [p for p in REMOVE_APPS if dpkg_installed(p)]
    absent = [p for p in REMOVE_APPS if p not in present]
    if absent:
        say("No están instalados (se omiten): " + ", ".join(absent))
    if not present:
        say("No hay nada que desinstalar.")
        return
    say("Se quitan %d paquetes: %s" % (len(present), ", ".join(present)))
    try:
        stream(["apt-get", "remove", "-y"] + present, env=apt_env())
    except RuntimeError:
        if len(present) == 1:
            raise
        say("[AVISO] La desinstalación conjunta falló; se prueba paquete a paquete.")
        for p in present:
            if not dpkg_installed(p):
                continue
            try:
                stream(["apt-get", "remove", "-y", p], env=apt_env())
            except RuntimeError as e:
                say("[AVISO] No se pudo quitar %s: %s" % (p, e))
    left = [p for p in present if dpkg_installed(p)]
    if left:
        raise RuntimeError("Siguen instalados: " + ", ".join(left))
    say("[OK] Programas desinstalados. No se ha ejecutado «apt autoremove»: "
        "las dependencias que ya no se usan se quedan en el sistema.")


# (id, grupo, texto, activado por defecto, función, nota)
POST_STEPS = [
    ("sources", "Sistema", "Activar contrib/non-free y actualizar índices", True,
     st_sources, "Necesario para el driver NVIDIA y algunos códecs."),
    ("upgrade", "Sistema", "Actualizar el sistema completo", True, st_upgrade,
     "Puede tardar bastante."),
    ("codecs", "Multimedia", "Códecs multimedia (GStreamer, ffmpeg, lame)", True,
     st_codecs, ""),
    ("dvd", "Multimedia", "Soporte DVD (libdvdcss)", False, st_dvd,
     "Descarga libdvdcss desde Internet; puede fallar sin red."),
    ("gamepads", "Periféricos", "Soporte de mandos y periféricos", True,
     st_gamepads, "xboxdrv se omite si no existe en tu versión."),
    ("java", "Desarrollo", "Java (OpenJDK por defecto)", True, st_java, ""),
    ("inotify", "Desarrollo", "Ajuste inotify para los IDE de JetBrains", True,
     st_inotify, ""),
    ("netfix", "Aplicaciones", "iw y NetworkManager", True, st_netfix, ""),
    ("okular", "Aplicaciones", "Okular (visor de PDF)", False, st_okular,
     "Desactivado porque el paso «Desinstalar» quita Okular."),
    ("gwenview", "Aplicaciones", "Gwenview (visor de imágenes)", True,
     st_gwenview, ""),
    ("kate", "Aplicaciones", "Kate (editor de texto)", True, st_kate, ""),
    ("appimagelauncher", "Aplicaciones", "AppImageLauncher", True,
     st_appimagelauncher, "Si no está en los repos, descarga el .deb oficial beta-3."),
    ("steam", "Juegos", "Steam", False, st_steam,
     "Añade la arquitectura i386 y usa el paquete de non-free."),
    ("heroic", "Juegos", "Heroic Games Launcher (Flatpak)", False,
     flatpak_step("com.heroicgameslauncher.hgl"), ""),
    ("remove_kde", "Desinstalar", "Quitar kwrite, kdebugsettings y krfb", True,
     st_remove_kde, ""),
    ("remove_apps", "Desinstalar",
     "Quitar PIM, LibreOffice, GIMP, Okular, ImageMagick, etc.", True,
     st_remove_apps,
     "Quita la lista de programas indicada. No ejecuta «apt autoremove»: las "
     "dependencias que sobren se quedan instaladas."),
    ("fp_onlyoffice", "Flatpak", "OnlyOffice", True,
     flatpak_step("org.onlyoffice.desktopeditors"), ""),
    ("fp_vlc", "Flatpak", "VLC", True, flatpak_step("org.videolan.VLC"), ""),
    ("fp_telegram", "Flatpak", "Telegram", True,
     flatpak_step("org.telegram.desktop"), ""),
    ("fp_bitwarden", "Flatpak", "Bitwarden", True,
     flatpak_step("com.bitwarden.desktop"), ""),
    ("fp_ente", "Flatpak", "Ente Auth", True, flatpak_step("io.ente.auth"), ""),
    ("fp_chrome", "Flatpak", "Google Chrome", True,
     flatpak_step("com.google.Chrome"), ""),
    ("fp_firefox", "Flatpak", "Firefox", True,
     flatpak_step("org.mozilla.firefox"), ""),
    ("kdrive", "Aplicaciones portables (~/Applications)", "kDrive (AppImage)", True,
     st_kdrive, "Versión fija 3.8.5.2: puede haber una más nueva."),
    ("jetbrains", "Aplicaciones portables (~/Applications)", "JetBrains Toolbox",
     True, st_jetbrains, ""),
    ("timeshift", "Copias de seguridad y arranque", "Timeshift y grub-btrfs", True,
     st_timeshift, "Si grub-btrfs no está en los repos, se compila desde GitHub."),
    ("plymouth", "Copias de seguridad y arranque",
     "Plymouth con el tema bgrt (logo del firmware al arrancar)", True,
     st_plymouth,
     "Fija «Theme=bgrt», reconstruye el initramfs y comprueba que Plymouth "
     "quedó dentro."),
    ("bashrc", "Copias de seguridad y arranque", "Color del prompt del terminal",
     True, st_bashrc, ""),
    ("grub", "Copias de seguridad y arranque",
     "Fondo negro en GRUB (el resto se deja como está)", True, st_grub,
     "Solo añade la imagen de fondo. Devuelve a su valor original las variables "
     "que tocaban versiones anteriores y ejecuta update-grub."),
]
POST_IDS = [s[0] for s in POST_STEPS if s[4] is not None]


def root_postinstall(user, ids):
    if os.geteuid() != 0:
        sys.exit("Este modo requiere privilegios de root (usa pkexec).")
    if not is_debian():
        sys.exit("La postinstalación solo está disponible en Debian.")
    try:
        pw = pwd.getpwnam(user)
    except KeyError:
        sys.exit("Usuario no válido: %r" % user)
    if pw.pw_uid < 1000:
        sys.exit("Usuario no válido (UID < 1000): %r" % user)
    unknown = [i for i in ids if i not in POST_IDS]
    if unknown:
        sys.exit("Pasos desconocidos: %s" % ", ".join(unknown))
    chosen = [s for s in POST_STEPS if s[0] in ids and s[4] is not None]
    if not chosen:
        sys.exit("No hay pasos seleccionados.")

    codename = release_codename()
    if codename and codename not in ("trixie", "forky", "sid"):
        say("[AVISO] Versión no probada (%s). Diseñado para Debian 13/testing."
            % codename)

    ctx = {"user": user, "home": pw.pw_dir, "uid": pw.pw_uid, "gid": pw.pw_gid,
           "stamp": time.strftime("%Y%m%d-%H%M%S")}
    say("Usuario: %s | Pasos: %d" % (user, len(chosen)))
    failed = []
    for i, (_sid, _group, label, _default, fn, _note) in enumerate(chosen, 1):
        say("@@STEP %d/%d %s" % (i, len(chosen), label))
        step("%d/%d %s" % (i, len(chosen), label))
        try:
            fn(ctx)
            say("[OK] %s" % label)
        except Exception as e:  # un paso roto no debe impedir los demás
            failed.append(label)
            say("[FALLÓ] %s: %s" % (label, e))
    say("@@DONE %d %d" % (len(chosen) - len(failed), len(failed)))
    if failed:
        say("\nTerminado con %d fallo(s):" % len(failed))
        for f in failed:
            say("  - %s" % f)
        say("Copias de seguridad en %s" % BACKUP_DIR)
        sys.exit(3)
    say("\n[OK] Postinstalación completada. Reinicia el equipo.")
    say("Copias de seguridad en %s" % BACKUP_DIR)


# --------------------------------------------------------------------------
#  Interfaz gráfica (Qt6)
# --------------------------------------------------------------------------
BOOTSTRAP_PKGS = ["python3-pyqt6", "pkexec", "polkitd"]
BOOTSTRAP_ENV = "GESTOR_DEBIAN_REEXEC"

# Emuladores de terminal por orden de preferencia (Debian/KDE/GNOME/XFCE...).
TERMINALS = ["konsole", "gnome-terminal", "xfce4-terminal", "mate-terminal",
             "tilix", "kgx", "ptyxis", "terminator", "alacritty", "kitty",
             "foot", "x-terminal-emulator", "xterm"]


def ask_yes_no(title, msg):
    """Pregunta sí/no. Si no hay interfaz, pregunta por consola; si tampoco
    hay terminal, sigue adelante (mejor intentarlo que salir sin hacer nada)."""
    if shutil.which("zenity"):
        return subprocess.run(["zenity", "--question", "--title", title,
                               "--width", "460", "--text", msg]).returncode == 0
    if shutil.which("kdialog"):
        return subprocess.run(["kdialog", "--title", title,
                               "--yesno", msg]).returncode == 0
    if sys.stdin.isatty():
        print(msg)
        try:
            return input("¿Continuar? [s/N] ").strip().lower() in (
                "s", "si", "sí", "y", "yes")
        except EOFError:
            return False
    return True


def _terminal_argv(path, shell_cmd):
    name = os.path.basename(os.path.realpath(path))
    if name in ("gnome-terminal", "kgx", "ptyxis", "mate-terminal", "tilix"):
        return [path, "--", "bash", "-c", shell_cmd]
    if name in ("terminator", "xfce4-terminal"):
        return [path, "-x", "bash", "-c", shell_cmd]
    if name == "kitty":
        return [path, "bash", "-c", shell_cmd]
    return [path, "-e", "bash", "-c", shell_cmd]


def launch_in_terminal(shell_cmd):
    """Abre una terminal visible y espera a que termine. True si se pudo."""
    for name in TERMINALS:
        path = shutil.which(name)
        if not path:
            continue
        try:
            code = subprocess.run(_terminal_argv(path, shell_cmd)).returncode
        except OSError:
            continue
        # La terminal se abrió (aunque el comando interno falle: el mensaje
        # queda visible para el usuario).
        say("Terminal: %s (código %d)" % (name, code))
        return True
    return False


def install_bootstrap():
    """Instala las dependencias que faltan. Devuelve True si quedaron puestas."""
    pkgs = [p for p in BOOTSTRAP_PKGS if not dpkg_installed(p)] or BOOTSTRAP_PKGS
    inner = "apt-get update; apt-get install -y " + " ".join(pkgs)

    if os.geteuid() == 0:
        return subprocess.run(["sh", "-c", inner], env=apt_env()).returncode == 0

    if shutil.which("pkexec"):
        say("Pidiendo la contraseña con pkexec…")
        code = subprocess.run(["pkexec", "sh", "-c", inner], env=apt_env()).returncode
        if code == 0 and all(dpkg_installed(p) for p in pkgs):
            return True
        say("[AVISO] pkexec no completó la instalación (código %d)." % code)

    # Sin pkexec (o si falló, p. ej. sin agente polkit) se usa una terminal.
    quoted = "sh -c %s" % shlex.quote(inner)
    if shutil.which("sudo"):
        shell_cmd = ("sudo %s; echo; read -rp 'Pulsa Intro para cerrar esta "
                     "ventana…' _" % quoted)
    else:
        shell_cmd = ("su -c %s; echo; read -rp 'Pulsa Intro para cerrar esta "
                     "ventana…' _" % shlex.quote(inner))
    say("Abriendo una terminal para instalar: %s" % " ".join(pkgs))
    if launch_in_terminal(shell_cmd):
        return all(dpkg_installed(p) for p in pkgs)
    say("[AVISO] No se encontró un emulador de terminal para instalarlos.")
    return False


def bootstrap_hint(pkgs):
    return ("sudo apt update && sudo apt install -y " + " ".join(pkgs))


def ensure_privilege_tools():
    """Comprueba pkexec/polkitd antes de usar la GUI (si Qt ya está)."""
    if not is_debian() or not shutil.which("apt-get"):
        return
    missing = [p for p in ("pkexec", "polkitd") if not dpkg_installed(p)]
    if not missing:
        return
    msg = ("Faltan estos componentes para ejecutar las tareas de administrador:\n"
           "  " + ", ".join(missing) + "\n\n"
           "¿Instalarlos ahora? Se pedirá tu contraseña.")
    if not ask_yes_no("Gestor Debian", msg):
        return
    if install_bootstrap():
        say("[OK] Componentes instalados.")
    else:
        say("[AVISO] No se pudieron instalar. Ejecuta a mano:\n  " + bootstrap_hint(missing))


def offer_qt_install():
    """Si falta Qt, ofrece instalarlo (pkexec o una terminal con sudo)."""
    qt_pkgs = ["python3-pyqt6"] + [p for p in ("pkexec", "polkitd")
                                   if not dpkg_installed(p)]

    if not is_debian() or not shutil.which("apt-get"):
        sys.exit("Falta PyQt6 y este programa solo puede instalarlo en Debian.\n"
                 "  Instálalo con el gestor de paquetes de tu distribución.")

    msg = ("Falta Qt para Python (PyQt6/PySide6), necesario para abrir la ventana.\n\n"
           "¿Instalar ahora %s?\nSe pedirá tu contraseña." % ", ".join(qt_pkgs))
    if not ask_yes_no("Gestor Debian", msg):
        sys.exit("Instalación cancelada.\n  " + bootstrap_hint(qt_pkgs))

    if os.environ.get(BOOTSTRAP_ENV) == "1":
        sys.exit("Qt sigue sin estar disponible tras la instalación.\n  "
                 + bootstrap_hint(qt_pkgs))

    if not install_bootstrap():
        sys.exit("No se pudo instalar lo necesario.\n  " + bootstrap_hint(qt_pkgs))

    say("Dependencias instaladas. Abriendo el programa…")
    env = dict(os.environ)
    env[BOOTSTRAP_ENV] = "1"
    os.execve(sys.executable, [sys.executable, SCRIPT_PATH], env)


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

    ensure_privilege_tools()

    W = QtWidgets
    Qt = QtCore.Qt

    class Loader(QtCore.QObject):
        done = Signal(list)

    class NvidiaWindow(W.QWidget):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("NVIDIA Driver Manager · Debian")
            self.resize(760, 680)
            self.busy = False
            self.buttons = []
            self.dry_run_current = False
            self.current_op = None
            self.buf = ""

            self.loader = Loader()
            self.loader.done.connect(self.fill)

            self.proc = QtCore.QProcess(self)
            self.proc.setProcessChannelMode(QtCore.QProcess.ProcessChannelMode.MergedChannels)
            self.proc.readyReadStandardOutput.connect(self.on_output)
            self.proc.finished.connect(self.on_finished)
            self.proc.errorOccurred.connect(self.on_proc_error)

            root = W.QVBoxLayout(self)

            distro = os_release().get("PRETTY_NAME", "Desconocida")
            sb = "activado ⚠" if secure_boot_enabled() else "desactivado"
            info = W.QLabel("<b>Sistema:</b> %s<br><b>Kernel:</b> %s<br>"
                            "<b>Secure Boot:</b> %s" % (distro, kernel_release(), sb))
            root.addWidget(info)

            head = W.QHBoxLayout()
            title = W.QLabel("<h3>Versiones disponibles en los repositorios</h3>")
            head.addWidget(title, 1)
            self.refresh = W.QPushButton("Actualizar lista")
            self.refresh.clicked.connect(self.load)
            head.addWidget(self.refresh)
            self.restore = W.QPushButton("Volver a Nouveau")
            self.restore.setToolTip("Desinstala el driver NVIDIA y reactiva Nouveau")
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
            scroll.setMinimumHeight(200)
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
                                      "Espera a que termine antes de cerrar la ventana.")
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
            threading.Thread(target=lambda: self.loader.done.emit(list_versions()),
                             daemon=True).start()

        def fill(self, items):
            self.refresh.setEnabled(not self.busy)
            if not items:
                hint = ("No se encontraron paquetes nvidia-*-driver. Suele ser porque "
                        "los índices de apt están desactualizados o falta «non-free».\n\n"
                        "¿Quieres ejecutar «apt update» ahora? Se pedirá tu contraseña.")
                self.log_add(hint)
                box = W.QMessageBox(self)
                box.setWindowTitle("Sin versiones disponibles")
                box.setIcon(W.QMessageBox.Icon.Information)
                box.setText(hint)
                up = box.addButton("Ejecutar apt update",
                                   W.QMessageBox.ButtonRole.AcceptRole)
                box.addButton("Cerrar", W.QMessageBox.ButtonRole.RejectRole)
                box.exec()
                if box.clickedButton() is up:
                    self.run_apt_update()
                return
            for it in items:
                self.rows_layout.addWidget(self.make_row(it))
            self.log_add("Se encontraron %d versiones." % len(items))

        def run_apt_update(self):
            if self.busy:
                return
            self.current_op = "aptupdate"
            self.dry_run_current = False
            self.set_busy(True)
            self.log_add(">>> pkexec apt-get update")
            self.proc.start("pkexec", ["apt-get", "update"])

        def make_row(self, it):
            frame = W.QFrame()
            frame.setFrameShape(W.QFrame.Shape.StyledPanel)
            h = W.QHBoxLayout(frame)
            extra = " · instalado" if it["installed"] else ""
            lab = W.QLabel("<b>Driver v%d</b> <small>(%s)</small><br>"
                           "<small>%s · versión %s%s</small>"
                           % (it["major"], it["kind"], it["package"], it["version"], extra))
            h.addWidget(lab, 1)
            btn = W.QPushButton("Reinstalar" if it["installed"] else "Instalar")
            btn.setMinimumWidth(110)
            btn.clicked.connect(lambda _=False, it=it: self.on_install(it))
            btn.setEnabled(not self.busy)
            h.addWidget(btn)
            self.buttons.append(btn)
            return frame

        def on_install(self, it):
            if self.busy:
                return
            dry = self.dry.isChecked()
            warn = ""
            if secure_boot_enabled() and not dry:
                warn = ("\n\n⚠ Secure Boot está activado: el módulo no estará firmado "
                        "y no se cargará hasta que lo registres con MOK o desactives "
                        "Secure Boot.")
            SB = W.QMessageBox.StandardButton
            r = W.QMessageBox.question(
                self,
                "%s Driver v%d (%s)" % ("Simular" if dry else "Instalar",
                                        it["major"], it["version"]),
                "Se instalarán los paquetes necesarios, se compilará el módulo para el "
                "kernel %s, se desactivará Nouveau y se añadirán parámetros de arranque. "
                "Se pedirá tu contraseña.%s" % (kernel_release(), warn),
                SB.Ok | SB.Cancel)
            if r != SB.Ok:
                return
            args = [sys.executable, SCRIPT_PATH, "--root-install", "--branch", it["branch"]]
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
                "Se desinstalarán los paquetes NVIDIA, se quitará la configuración que "
                "desactivaba Nouveau y se regenerará el initramfs. Después hay que "
                "reiniciar.\n\n¿Continuar?", SB.Yes | SB.No, SB.No)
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
            self.restore.setEnabled(not busy)
            self.progress.setRange(0, 0) if busy else self.progress.setRange(0, 1)

        def on_output(self):
            data = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
            self.buf += data
            *lines, self.buf = self.buf.split("\n")
            for line in lines:
                self.log.appendPlainText(line.rstrip("\r"))
            sb = self.log.verticalScrollBar()
            sb.setValue(sb.maximum())

        def on_proc_error(self, err):
            if err == QtCore.QProcess.ProcessError.FailedToStart:
                self.log_add("No se pudo ejecutar pkexec. ¿Está instalado pkexec?")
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
            if self.current_op == "aptupdate":
                if code == 0:
                    self.log_add("[OK] Índices actualizados. Volviendo a consultar…")
                elif code in (126, 127):
                    self.log_add("[AVISO] No se concedieron los permisos; ejecuta "
                                 "«sudo apt update» a mano.")
                else:
                    self.log_add("[AVISO] apt update terminó con errores; revisa el "
                                 "registro. Si aparece una línea «deb cdrom:», "
                                 "desactívala.")
                self.current_op = None
                self.load()
                return
            if self.current_op == "restore":
                if code == 0:
                    self.ask_reboot("Nouveau restaurado",
                                    "Hay que reiniciar para volver al driver libre.")
                elif code in (126, 127):
                    W.QMessageBox.warning(self, "Cancelado",
                                          "No se concedieron los permisos necesarios.")
                else:
                    W.QMessageBox.warning(self, "Restauración con avisos",
                                          "Revisa el registro. Si el sistema no arranca en "
                                          "modo gráfico, añade 'nomodeset' en GRUB una vez.")
                self.load()
                return
            if code == 2:
                W.QMessageBox.critical(
                    self, "Error grave: se volvió a Nouveau",
                    "La instalación falló y la aplicación revirtió el sistema a Nouveau "
                    "automáticamente. Revisa el registro; puedes reiniciar con seguridad.")
                self.load()
                return
            if code == 4:
                W.QMessageBox.warning(
                    self, "Instalado, pero Secure Boot bloquea el módulo",
                    "El driver se instaló correctamente, pero Secure Boot está activado "
                    "y Debian no firma el módulo. Al reiniciar NO se cargará NVIDIA "
                    "hasta que lo firmes/registres con MOK o desactives Secure Boot.\n\n"
                    "Revisa el registro para más detalles.")
                self.ask_reboot("Secure Boot activado",
                                "Puedes reiniciar, pero el driver no se cargará todavía.")
                self.load()
                return
            if code == 0 and not dry:
                self.ask_reboot("Instalación completada",
                                "Hay que reiniciar para cargar el driver NVIDIA.")
                self.load()
            elif code == 0:
                W.QMessageBox.information(self, "Simulación completada",
                                          "No se ha modificado nada.")
            elif code in (126, 127):
                W.QMessageBox.warning(self, "Cancelado",
                                      "No se concedieron los permisos necesarios.")
            else:
                W.QMessageBox.critical(self, "Error en la instalación",
                                       "Revisa el registro. No reinicies hasta resolverlo.")

    class PostInstallWindow(W.QWidget):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("Postinstalación de Debian")
            self.resize(800, 780)
            self.busy = False
            self.total = 0
            self.buf = ""
            self.failed = []
            self.checks = {}

            self.proc = QtCore.QProcess(self)
            self.proc.setProcessChannelMode(QtCore.QProcess.ProcessChannelMode.MergedChannels)
            self.proc.readyReadStandardOutput.connect(self.on_output)
            self.proc.finished.connect(self.on_finished)
            self.proc.errorOccurred.connect(self.on_proc_error)

            root = W.QVBoxLayout(self)
            intro = W.QLabel("Marca lo que quieras hacer. Los pasos se ejecutan en orden con "
                             "una sola petición de contraseña, y si uno falla se sigue con "
                             "el siguiente. El driver NVIDIA se gestiona aparte, desde el "
                             "botón «Driver NVIDIA» de la ventana principal.")
            intro.setWordWrap(True)
            root.addWidget(intro)

            holder = W.QWidget()
            lay = W.QVBoxLayout(holder)
            groups = {}
            for sid, group, label, default, _fn, note in POST_STEPS:
                if _fn is None:
                    continue
                if group not in groups:
                    box = W.QGroupBox(group)
                    groups[group] = W.QVBoxLayout(box)
                    lay.addWidget(box)
                cb = W.QCheckBox(label + ("   ⓘ" if note else ""))
                cb.setChecked(default)
                if note:
                    cb.setToolTip(note)
                groups[group].addWidget(cb)
                self.checks[sid] = cb
            lay.addStretch(1)
            scroll = W.QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(holder)
            scroll.setMinimumHeight(260)
            root.addWidget(scroll, 3)

            row = W.QHBoxLayout()
            self.btn_all = W.QPushButton("Marcar todo")
            self.btn_none = W.QPushButton("Desmarcar todo")
            self.btn_all.clicked.connect(lambda: self.set_all(True))
            self.btn_none.clicked.connect(lambda: self.set_all(False))
            self.btn_start = W.QPushButton("Iniciar postinstalación")
            self.btn_start.setDefault(True)
            self.btn_start.clicked.connect(self.on_start)
            row.addWidget(self.btn_all)
            row.addWidget(self.btn_none)
            row.addStretch(1)
            row.addWidget(self.btn_start)
            root.addLayout(row)

            self.step_label = W.QLabel("")
            root.addWidget(self.step_label)
            self.progress = W.QProgressBar()
            self.progress.setRange(0, 1)
            self.progress.setValue(0)
            self.progress.setFormat("%v / %m")
            root.addWidget(self.progress)

            self.log = W.QPlainTextEdit()
            self.log.setReadOnly(True)
            self.log.setLineWrapMode(W.QPlainTextEdit.LineWrapMode.NoWrap)
            font = self.log.font()
            font.setFamily("monospace")
            font.setStyleHint(font.StyleHint.Monospace)
            self.log.setFont(font)
            root.addWidget(self.log, 2)

        def closeEvent(self, ev):
            if self.busy:
                W.QMessageBox.warning(self, "Operación en curso",
                                      "Espera a que termine antes de cerrar la ventana.")
                ev.ignore()
            else:
                ev.accept()

        def set_all(self, value):
            for cb in self.checks.values():
                cb.setChecked(value)

        def set_busy(self, busy):
            self.busy = busy
            for cb in self.checks.values():
                cb.setEnabled(not busy)
            for b in (self.btn_all, self.btn_none, self.btn_start):
                b.setEnabled(not busy)

        def on_start(self):
            if self.busy:
                return
            ids = [sid for sid, cb in self.checks.items() if cb.isChecked()]
            if not ids:
                W.QMessageBox.information(self, "Nada seleccionado",
                                          "Marca al menos un paso.")
                return
            SB = W.QMessageBox.StandardButton
            r = W.QMessageBox.question(
                self, "Iniciar postinstalación",
                "Se ejecutarán %d pasos con permisos de administrador. Algunos descargan "
                "bastante y pueden tardar. Se hacen copias de seguridad de los ficheros de "
                "configuración que se modifiquen.\n\n¿Continuar?" % len(ids),
                SB.Ok | SB.Cancel)
            if r != SB.Ok:
                return
            try:
                user = pwd.getpwuid(os.getuid()).pw_name
            except KeyError:
                user = os.environ.get("USER", "")
            args = [sys.executable, SCRIPT_PATH, "--root-postinstall",
                    "--user", user, "--steps", ",".join(ids)]
            self.total = len(ids)
            self.failed = []
            self.buf = ""
            self.progress.setRange(0, self.total)
            self.progress.setValue(0)
            self.step_label.setText("Esperando autorización…")
            self.set_busy(True)
            self.log.appendPlainText(">>> pkexec " + " ".join(args))
            self.proc.start("pkexec", args)

        def handle_line(self, line):
            m = re.match(r"^@@STEP (\d+)/(\d+) (.*)$", line)
            if m:
                i, n = int(m.group(1)), int(m.group(2))
                self.progress.setRange(0, n)
                self.progress.setValue(i - 1)
                self.step_label.setText("Paso %d de %d: %s" % (i, n, m.group(3)))
                return
            if line.startswith("@@DONE"):
                self.progress.setValue(self.progress.maximum())
                return
            if line.startswith("[FALLÓ]"):
                self.failed.append(line[len("[FALLÓ]"):].strip())
            self.log.appendPlainText(line)

        def on_output(self):
            data = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
            self.buf += data
            *lines, self.buf = self.buf.split("\n")
            for line in lines:
                self.handle_line(line.rstrip("\r"))
            sb = self.log.verticalScrollBar()
            sb.setValue(sb.maximum())

        def on_proc_error(self, err):
            if err == QtCore.QProcess.ProcessError.FailedToStart:
                self.log.appendPlainText("No se pudo ejecutar pkexec. ¿Está instalado pkexec?")
                self.set_busy(False)

        def on_finished(self, code, _status):
            if self.buf.strip():
                self.handle_line(self.buf.rstrip("\r\n"))
            self.buf = ""
            self.set_busy(False)
            SB = W.QMessageBox.StandardButton
            if code == 0:
                self.step_label.setText("Completado.")
                r = W.QMessageBox.question(
                    self, "Postinstalación completada",
                    "Todo salió bien. Se recomienda reiniciar.\n\n"
                    "Si quieres el driver NVIDIA, usa el botón «Driver NVIDIA» de la "
                    "ventana principal.\n\n¿Reiniciar ahora?", SB.Yes | SB.No, SB.No)
                if r == SB.Yes:
                    subprocess.Popen(["systemctl", "reboot"])
            elif code == 3:
                self.step_label.setText("Terminó con fallos.")
                W.QMessageBox.warning(
                    self, "Terminó con fallos",
                    "Estos pasos fallaron:\n\n- " + "\n- ".join(self.failed or ["(ver registro)"])
                    + "\n\nEl resto se aplicó. Revisa el registro para ver el motivo.")
            elif code in (126, 127):
                self.step_label.setText("Cancelado.")
                W.QMessageBox.warning(self, "Cancelado",
                                      "No se concedieron los permisos necesarios.")
            else:
                self.step_label.setText("Error.")
                W.QMessageBox.critical(self, "Error",
                                       "La postinstalación no pudo ejecutarse. Revisa el registro.")

    class Launcher(W.QWidget):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("Gestor de sistema · Debian")
            self.resize(540, 380)
            self.child = None
            root = W.QVBoxLayout(self)
            root.setContentsMargins(28, 24, 28, 24)
            root.setSpacing(14)

            title = W.QLabel("<h2>Gestor de sistema · Debian</h2>")
            root.addWidget(title)
            info = W.QLabel("%s · kernel %s" % (os_release().get("PRETTY_NAME", "Linux"),
                                                 kernel_release()))
            root.addWidget(info)

            self.btn_post = W.QPushButton("Postinstalación de Debian\n\n"
                                          "Optimiza el sistema e instala lo habitual")
            self.btn_nv = W.QPushButton("Driver NVIDIA\n\n"
                                        "Elige la versión, instálala y desactiva Nouveau")
            for b in (self.btn_post, self.btn_nv):
                b.setMinimumHeight(100)
                root.addWidget(b)
            if not is_debian():
                self.btn_post.setEnabled(False)
                self.btn_nv.setEnabled(False)
                self.btn_post.setToolTip("Solo disponible en Debian.")
                self.btn_nv.setToolTip("Solo disponible en Debian.")
            self.btn_post.clicked.connect(lambda: self.open_child(PostInstallWindow))
            self.btn_nv.clicked.connect(lambda: self.open_child(NvidiaWindow))
            root.addStretch(1)

        def open_child(self, cls):
            w = cls()
            w.setWindowModality(Qt.WindowModality.ApplicationModal)
            self.child = w
            w.show()

    app = W.QApplication(sys.argv)
    win = Launcher()
    win.show()
    sys.exit(app.exec())


# --------------------------------------------------------------------------
if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--root-install", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--branch", default="main", help=argparse.SUPPRESS)
    ap.add_argument("--dry-run", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--root-postinstall", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--user", default="", help=argparse.SUPPRESS)
    ap.add_argument("--steps", default="", help=argparse.SUPPRESS)
    ap.add_argument("--root-restore", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--list", action="store_true", help="Lista versiones por consola")
    ap.add_argument("--check", action="store_true",
                    help="Diagnóstico del sistema (sin cambiar nada)")
    args = ap.parse_args()

    if args.root_install:
        root_install(args.branch, args.dry_run)
    elif args.root_restore:
        root_restore()
    elif args.root_postinstall:
        root_postinstall(args.user, [x for x in args.steps.split(",") if x])
    elif args.check:
        print("Debian:          %s" % ("sí" if is_debian() else "NO"))
        print("Versión:         %s" % (release_codename() or "desconocida"))
        print("Kernel:          %s" % kernel_release())
        print("Secure Boot:     %s" % ("activado" if secure_boot_enabled() else "desactivado"))
        print("apt-get:         %s" % (shutil.which("apt-get") or "NO"))
        items = list_versions()
        if not items:
            print("Drivers NVIDIA:  ninguno (¿faltan non-free / non-free-firmware?)")
        for it in items:
            print("Driver v%-3d      %s %s%s"
                  % (it["major"], it["package"], it["version"],
                     " [instalado]" if it["installed"] else ""))
        for br in ("main",) + tuple(i["branch"] for i in items if i["branch"] != "main"):
            errs = preflight(br)
            if errs:
                print("\nAvisos para la rama %s:" % br)
                for e in errs:
                    print("  - %s" % e)
        print("\nDiagnóstico terminado. No se ha modificado nada.")
    elif args.list:
        for i in list_versions():
            print("Driver v%d  [%s]  %s %s"
                  % (i["major"], i["kind"], i["package"], i["version"]))
    else:
        run_gui()
