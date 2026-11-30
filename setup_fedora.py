#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gestor de sistema (Fedora / Debian / Ubuntu)
============================================
Ventana principal con dos botones:
  - Postinstalación de Fedora: los pasos de Fedora_v9.sh como casillas opcionales.
  - Driver NVIDIA: elegir versión, instalarla y poder volver a Nouveau.

Gestor del driver NVIDIA
------------------------
Interfaz gráfica (Qt6) para listar las versiones del driver propietario de
NVIDIA disponibles en los repositorios de Debian, Ubuntu o Fedora (RPM Fusion) e
instalar la elegida de forma segura (Debian, Ubuntu y Fedora):

  - Instala el driver y los paquetes necesarios (cabeceras del kernel, DKMS/akmods).
  - Compila el módulo para el kernel en uso.
  - Desactiva (blacklist) el driver Nouveau y regenera el initramfs.
  - Hace copia de seguridad de los ficheros que toca.

La GUI se ejecuta SIN privilegios; solo la instalación se lanza con pkexec
ejecutando este mismo script en modo "--root-install".

Dependencias:
  Debian/Ubuntu: sudo apt install python3-pyqt6 policykit-1   (o python3-pyside6.qtwidgets)
  Fedora: sudo dnf install python3-pyside6 polkit                  (o python3-pyqt6)
"""

import argparse
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

SCRIPT_PATH = os.path.abspath(__file__)
BACKUP_DIR = "/var/backups/nvidia-manager"
BRANCH_RE = re.compile(r"^(main|tesla-\d+|legacy-\d+xx|\d+xx|\d+(-open|-server|-server-open)?)$")


def is_apt(family):
    return family in ("debian", "ubuntu")


# --------------------------------------------------------------------------
#  Utilidades comunes
# --------------------------------------------------------------------------
def run(cmd, check=False):
    """Ejecuta un comando y devuelve (código, salida)."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except FileNotFoundError:
        return 127, ""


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


def detect_family():
    """Devuelve 'debian', 'ubuntu', 'fedora' o None."""
    info = os_release()
    ident = info.get("ID", "")
    if ident == "ubuntu" or "ubuntu" in info.get("ID_LIKE", "").split():
        return "ubuntu"
    if ident == "debian":
        return "debian"
    if ident == "fedora":
        return "fedora"
    return None


def secure_boot_enabled():
    code, out = run(["mokutil", "--sb-state"])
    return code == 0 and "enabled" in out.lower()


def kernel_release():
    return os.uname().release


def major_of(version):
    m = re.match(r"^(?:\d+:)?(\d+)", version or "")
    return int(m.group(1)) if m else 0


def apt_has(pkg):
    code, out = run(["apt-cache", "policy", pkg])
    return code == 0 and "Candidate:" in out and "Candidate: (none)" not in out


def packages_for(family, branch):
    """Lista de paquetes a instalar para una rama. Se calcula también en el
    helper con privilegios, así no se confía en nada que venga de la GUI."""
    if family == "ubuntu":
        flavor = kernel_release().split("-")[-1]          # generic, lowlatency…
        pkgs = ["nvidia-driver-%s" % branch]
        exact = "linux-headers-%s" % kernel_release()
        pkgs.append(exact if apt_has(exact) else "linux-headers-%s" % flavor)
        # módulos precompilados y firmados (valen con Secure Boot) si existen
        signed = "linux-modules-nvidia-%s-%s" % (branch, flavor)
        if apt_has(signed):
            pkgs.append(signed)
        return pkgs
    if family == "debian":
        arch = run(["dpkg", "--print-architecture"])[1].strip() or "amd64"
        pkgs = []
        if branch == "main":
            pkgs.append("nvidia-driver")
        else:
            pkgs.append("nvidia-%s-driver" % branch)
        pkgs += ["nvidia-kernel-dkms" if branch == "main" else None,
                 "linux-headers-%s" % arch,
                 "firmware-misc-nonfree"]
        # cabeceras exactas del kernel en uso si existen en los repos
        exact = "linux-headers-%s" % kernel_release()
        code, out = run(["apt-cache", "policy", exact])
        if code == 0 and "Candidate:" in out and "(none)" not in out:
            pkgs.append(exact)
        return [p for p in pkgs if p]
    if family == "fedora":
        suffix = "" if branch == "main" else "-%s" % branch
        pkgs = ["akmod-nvidia%s" % suffix, "xorg-x11-drv-nvidia%s" % suffix,
                "kernel-devel", "akmods"]
        if branch == "main":
            pkgs.append("xorg-x11-drv-nvidia-cuda")  # nvidia-smi, NVENC, CUDA
        return pkgs
    return []


def is_installed(family, pkg):
    if is_apt(family):
        code, out = run(["dpkg-query", "-W", "-f=${Status}", pkg])
        return code == 0 and "install ok installed" in out
    code, _ = run(["rpm", "-q", pkg])
    return code == 0


# --------------------------------------------------------------------------
#  Listado de versiones disponibles en repositorios
# --------------------------------------------------------------------------
def list_debian():
    code, out = run(["apt-cache", "pkgnames", "nvidia-"])
    names = [n for n in out.split()
             if re.match(r"^nvidia-(?:tesla-\d+-|legacy-\d+xx-)?driver$", n)]
    if not names:
        return []
    code, out = run(["apt-cache", "policy"] + names)
    cands, cur = {}, None
    for line in out.splitlines():
        if line and not line.startswith(" "):
            cur = line.strip().rstrip(":")
        elif "Candidate:" in line and cur:
            v = line.split("Candidate:", 1)[1].strip()
            if v != "(none)":
                cands[cur] = v
    result = []
    for name, ver in cands.items():
        if name == "nvidia-driver":
            branch, kind = "main", "Rama actual"
        else:
            branch = name[len("nvidia-"):-len("-driver")]
            kind = "Tesla / datacenter" if branch.startswith("tesla") else "Legacy"
        result.append({"branch": branch, "package": name, "version": ver,
                       "major": major_of(ver), "kind": kind})
    return result


def list_ubuntu():
    code, out = run(["apt-cache", "pkgnames", "nvidia-driver-"])
    names = [n for n in out.split()
             if re.match(r"^nvidia-driver-\d+(-open|-server|-server-open)?$", n)]
    if not names:
        return []
    recommended = set()
    if shutil.which("ubuntu-drivers"):
        _, dev = run(["ubuntu-drivers", "devices"])
        for line in dev.splitlines():
            m = re.search(r"driver\s*:\s*(nvidia-driver-\S+).*recommended", line)
            if m:
                recommended.add(m.group(1))
    code, out = run(["apt-cache", "policy"] + names)
    cands, cur = {}, None
    for line in out.splitlines():
        if line and not line.startswith(" "):
            cur = line.strip().rstrip(":")
        elif "Candidate:" in line and cur:
            v = line.split("Candidate:", 1)[1].strip()
            if v != "(none)":
                cands[cur] = v
    result = []
    for name, ver in cands.items():
        branch = name[len("nvidia-driver-"):]
        variant = branch.split("-", 1)[1] if "-" in branch else ""
        kind = {"": "Propietario (DKMS/firmado)", "open": "Módulos open source",
                "server": "Servidor", "server-open": "Servidor · open source"}[variant]
        if name in recommended:
            kind = "Recomendado · " + kind
        result.append({"branch": branch, "package": name, "version": ver,
                       "major": major_of(branch), "kind": kind,
                       "rec": name in recommended})
    return result


def list_fedora():
    code, out = run(["dnf", "repoquery", "--quiet", "--latest-limit=1",
                     "--qf", "%{name}|%{version}\\n", "akmod-nvidia*"])
    result, seen = [], set()
    for line in out.splitlines():
        if "|" not in line:
            continue
        name, ver = line.strip().split("|", 1)
        m = re.match(r"^akmod-nvidia(?:-(\d+xx))?$", name)
        if not m or name in seen:
            continue
        seen.add(name)
        branch = m.group(1) or "main"
        result.append({"branch": branch, "package": name, "version": ver,
                       "major": major_of(ver),
                       "kind": "Rama actual" if branch == "main" else "Legacy"})
    return result


def list_versions(family):
    if family == "ubuntu":
        items = list_ubuntu()
    elif family == "debian":
        items = list_debian()
    else:
        items = list_fedora()
    # primero la rama actual/recomendada, luego el resto de mayor a menor
    items.sort(key=lambda i: (i["branch"] != "main" and not i.get("rec"),
                              -i["major"], i["branch"]))
    for it in items:
        it["installed"] = is_installed(family, it["package"])
    return items


# --------------------------------------------------------------------------
#  Modo root: instalación (se ejecuta mediante pkexec)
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
        dest = os.path.join(BACKUP_DIR, "%s.%s.bak" % (path.strip("/").replace("/", "_"), stamp))
        shutil.copy2(path, dest)
        say("Copia de seguridad: %s -> %s" % (path, dest))


def write_conf(path, content, stamp):
    backup(path, stamp)
    with open(path, "w") as f:
        f.write(content)
    say("Escrito %s" % path)


def configure_nouveau_and_modeset(stamp):
    write_conf("/etc/modprobe.d/blacklist-nouveau.conf",
               "# Generado por NVIDIA Driver Manager\n"
               "blacklist nouveau\n"
               "options nouveau modeset=0\n", stamp)
    write_conf("/etc/modprobe.d/nvidia-drm-modeset.conf",
               "# Generado por NVIDIA Driver Manager\n"
               "# Necesario para Wayland / PRIME\n"
               "options nvidia-drm modeset=1\n", stamp)


DEFAULT_GRUB = "/etc/default/grub"
FEDORA_KARGS = ["rd.driver.blacklist=nouveau", "modprobe.blacklist=nouveau",
                "nvidia-drm.modeset=1"]
# Arreglo opcional del splash (Plymouth) en negro: Plymouth descarta el
# framebuffer de la UEFI si es de 800x600 (lo que queda con GRUB en modo texto).
SPLASH_GRUB_VARS = {"GRUB_TERMINAL_OUTPUT": '"gfxterm"',
                    "GRUB_GFXMODE": "1920x1080,auto",
                    "GRUB_GFXPAYLOAD_LINUX": "keep"}


def grub_cfg_path():
    """grub.cfg real. En UEFI el de /boot/efi es solo un lanzador de pocos bytes."""
    best, size = "/boot/grub2/grub.cfg", -1
    for p in ("/boot/grub2/grub.cfg", "/boot/efi/EFI/fedora/grub.cfg"):
        try:
            sz = os.path.getsize(p)
        except OSError:
            continue
        if sz > size:
            best, size = p, sz
    return best


def read_text(path):
    try:
        with open(path, errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def grub_is_static():
    """True si grub.cfg lleva líneas 'linux ...' fijas y NO lee las entradas BLS
    (/boot/loader/entries). En ese caso 'grubby' por sí solo no cambia nada de
    lo que GRUB arranca: hay que editar /etc/default/grub y regenerar grub.cfg."""
    txt = read_text(grub_cfg_path())
    return bool(txt) and "blscfg" not in txt


def edit_default_grub(stamp, add=(), remove=(), set_vars=None):
    """Mantiene /etc/default/grub sincronizado (GRUB_CMDLINE_LINUX y variables
    sueltas). Devuelve True si cambió algo."""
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
        m = re.match(r'^GRUB_CMDLINE_LINUX=(["\'])(.*)\1\s*$', line)
        if not m:
            continue
        found = True
        toks = [t for t in m.group(2).split() if t not in remove]
        for a in add:
            if a in toks:
                continue
            toks = [t for t in toks if key(t) != key(a)] + [a]
        lines[i] = 'GRUB_CMDLINE_LINUX="%s"' % " ".join(toks)
        break
    if not found and add:
        lines.append('GRUB_CMDLINE_LINUX="%s"' % " ".join(add))
    for var, val in (set_vars or {}).items():
        for i, line in enumerate(lines):
            if re.match(r"^%s=" % re.escape(var), line):
                lines[i] = "%s=%s" % (var, val)
                break
        else:
            lines.append("%s=%s" % (var, val))
    if lines == original:
        return False
    backup(DEFAULT_GRUB, stamp)
    with open(DEFAULT_GRUB, "w") as f:
        f.write("\n".join(lines) + "\n")
    say("Actualizado %s" % DEFAULT_GRUB)
    return True


def regenerate_grub_cfg():
    tool = shutil.which("grub2-mkconfig") or shutil.which("grub-mkconfig")
    if not tool:
        raise RuntimeError("No se encontró grub2-mkconfig para regenerar grub.cfg")
    stream([tool, "-o", grub_cfg_path()])


def apply_fedora_kernel_args(stamp, add=(), remove=(), set_vars=None):
    """Aplica/quita parámetros de kernel por las dos vías que puede usar Fedora
    y COMPRUEBA el resultado. Devuelve la lista de avisos (vacía = todo bien)."""
    add, remove = list(add), list(remove)
    warnings = []
    static = grub_is_static()
    say("GRUB: %s" % ("grub.cfg con entradas fijas (no BLS)" if static
                       else "entradas BLS (/boot/loader/entries)"))
    # 1) entradas BLS existentes
    if shutil.which("grubby"):
        for flag, vals in (("--args=", add), ("--remove-args=", remove)):
            if vals:
                try:
                    stream(["grubby", "--update-kernel=ALL", flag + " ".join(vals)])
                except RuntimeError as e:
                    say("[AVISO] grubby: %s" % e)
    # 2) /etc/default/grub (lo leen grub2-mkconfig y los kernels nuevos)
    edit_default_grub(stamp, add, remove, set_vars)
    # 3) con grub.cfg fijo, o si cambian ajustes de pantalla, hay que regenerarlo
    if static or set_vars:
        backup(grub_cfg_path(), stamp)
        try:
            regenerate_grub_cfg()
        except RuntimeError as e:
            warnings.append(str(e))
        static = grub_is_static()  # con BLSCFG=false el grub.cfg pasa a ser fijo
    # 4) verificación: ¿lo que GRUB va a arrancar lleva realmente los cambios?
    cfg = read_text(grub_cfg_path())
    if static:
        text = cfg
    else:
        code, text = run(["grubby", "--info=ALL"])
        if code != 0:
            text = None
            warnings.append("No se pudo verificar con grubby si los parámetros "
                            "quedaron aplicados.")
    if text is not None:
        miss = [a for a in add if a not in text]
        left = [a for a in remove if a in text]
        if miss:
            warnings.append("GRUB no incluye: %s" % " ".join(miss))
        if left:
            warnings.append("GRUB todavía incluye: %s" % " ".join(left))
    if set_vars and "terminal_output gfxterm" not in cfg:
        warnings.append("grub.cfg no quedó en modo gráfico (gfxterm).")
    if warnings:
        for w in warnings:
            say("[AVISO] %s" % w)
        say("[AVISO] Los parámetros de arranque pueden no haberse aplicado. El driver "
            "funciona igualmente (Nouveau también se bloquea con /etc/modprobe.d), "
            "pero revisa /proc/cmdline tras reiniciar.")
    else:
        say("[OK] Parámetros de arranque aplicados y verificados en %s."
            % (grub_cfg_path() if static else "las entradas BLS"))
    return warnings


GENERATED_MARK = "# Generado por NVIDIA Driver Manager"
MANAGED_FILES = ["/etc/modprobe.d/blacklist-nouveau.conf",
                 "/etc/modprobe.d/nvidia-drm-modeset.conf"]


def restore_managed_file(path):
    """Quita el fichero que creamos y, si existía uno original antes de nuestra
    primera ejecución, lo recupera de la copia de seguridad más antigua."""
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


def restore_nouveau(family):
    """Vuelve a Nouveau: quita la configuración, desinstala NVIDIA y regenera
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
    if family == "fedora":
        attempt(apply_fedora_kernel_args, time.strftime("%Y%m%d-%H%M%S"),
                (), FEDORA_KARGS)

    step("Desinstalando paquetes NVIDIA")
    if is_apt(family):
        env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
        code, out = run(["dpkg-query", "-W", "-f=${Package} ${Status}\\n"])
        pk = sorted({l.split()[0] for l in out.splitlines()
                     if "install ok installed" in l and
                     re.match(r"^(nvidia-|libnvidia-|xserver-xorg-video-nvidia|"
                              r"glx-alternative-nvidia|firmware-nvidia|linux-modules-nvidia|"
                              r"linux-objects-nvidia|linux-signatures-nvidia)", l.split()[0])})
        if pk:
            attempt(stream, ["apt-get", "purge", "-y"] + pk, env=env)
        else:
            say("No hay paquetes NVIDIA instalados.")
    else:
        code, out = run(["rpm", "-qa", "--qf", "%{NAME}\\n"])
        pk = sorted({n for n in out.split()
                     if re.match(r"^(akmod-nvidia|kmod-nvidia|xorg-x11-drv-nvidia|"
                                 r"nvidia-)", n)})
        if pk:
            attempt(stream, ["dnf", "remove", "-y"] + pk)
        else:
            say("No hay paquetes NVIDIA instalados.")

    step("Regenerando initramfs")
    if is_apt(family):
        attempt(stream, ["update-initramfs", "-u", "-k", "all"])
    else:
        attempt(stream, ["dracut", "--force"])

    if errors:
        say("\n[AVISO] La restauración terminó con avisos. Si el sistema no arranca "
            "en modo gráfico, usa el parámetro de kernel 'nomodeset' en GRUB una vez.")
    else:
        say("\n[OK] Nouveau restaurado. Reinicia para volver al driver libre.")
    return not errors


def root_restore():
    if os.geteuid() != 0:
        sys.exit("Este modo requiere privilegios de root (usa pkexec).")
    family = detect_family()
    if not family:
        sys.exit("Distribución no soportada (solo Debian, Ubuntu y Fedora).")
    sys.exit(0 if restore_nouveau(family) else 1)


def root_install(branch, dry_run, splash_fix=False):
    if os.geteuid() != 0:
        sys.exit("Este modo requiere privilegios de root (usa pkexec).")
    if not BRANCH_RE.match(branch):
        sys.exit("Rama no válida: %r" % branch)
    family = detect_family()
    if not family:
        sys.exit("Distribución no soportada (solo Debian, Ubuntu y Fedora).")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    pkgs = packages_for(family, branch)
    say("Distribución: %s | Kernel: %s | Rama: %s" % (family, kernel_release(), branch))
    say("Paquetes: " + " ".join(pkgs))
    if secure_boot_enabled():
        say("\n[AVISO] Secure Boot está ACTIVADO. El módulo compilado no estará firmado "
            "y el kernel se negará a cargarlo hasta que lo firmes/registres (MOK). "
            "El sistema seguirá arrancando, pero sin NVIDIA.")

    try:
        if is_apt(family):
            env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
            if dry_run:
                step("SIMULACIÓN (no se cambia nada)")
                stream(["apt-get", "-s", "install"] + pkgs, env=env)
                say("\nSimulación completada.")
                return
            step("1/5 Actualizando índices de paquetes")
            stream(["apt-get", "update"], env=env)
            step("2/5 Instalando driver, cabeceras y DKMS")
            stream(["apt-get", "install", "-y"] + pkgs, env=env)
            step("3/5 Desactivando Nouveau y activando modeset")
            configure_nouveau_and_modeset(stamp)
            step("4/5 Regenerando initramfs")
            stream(["update-initramfs", "-u", "-k", "all"])
            step("5/5 Comprobando módulo compilado")
            stream(["dkms", "status"], ok_codes=(0, 1))
        else:
            if dry_run:
                step("SIMULACIÓN (no se cambia nada)")
                stream(["dnf", "install", "--assumeno"] + pkgs, ok_codes=(0, 1))
                say("\nSimulación completada.")
                return
            step("1/5 Instalando driver, kernel-devel y akmods")
            stream(["dnf", "install", "-y"] + pkgs)
            step("2/5 Compilando el módulo para el kernel en uso")
            stream(["akmods", "--force", "--kernels", kernel_release()])
            step("3/5 Desactivando Nouveau y activando modeset")
            configure_nouveau_and_modeset(stamp)
            apply_fedora_kernel_args(stamp, FEDORA_KARGS,
                                     set_vars=SPLASH_GRUB_VARS if splash_fix else None)
            step("4/5 Regenerando initramfs")
            stream(["dracut", "--force"])
            step("5/5 Comprobando módulo compilado")
        code, out = run(["modinfo", "-k", kernel_release(), "nvidia"])
        if code != 0:
            raise RuntimeError("El módulo 'nvidia' NO se encuentra para el kernel %s. "
                               "No reinicies hasta revisar el registro de arriba."
                               % kernel_release())
        say(out.splitlines()[0] if out else "")
        say("\n[OK] Instalación completada. Reinicia para cargar el driver NVIDIA.")
        say("Copias de seguridad en %s" % BACKUP_DIR)
        if family == "fedora":
            say("Tras reiniciar puedes comprobar los parámetros con:\n"
                "  grep -o 'nouveau[^ ]*\\|nvidia[^ ]*' /proc/cmdline")
    except RuntimeError as e:
        say("\n[ERROR GRAVE] %s" % e)
        say("Se revierte automáticamente a Nouveau para no dejar el sistema sin "
            "driver gráfico funcional…")
        ok = restore_nouveau(family)
        say("\n[REVERTIDO] El sistema ha vuelto a Nouveau." if ok else
            "\n[REVERTIDO PARCIALMENTE] Revisa los avisos de arriba.")
        sys.exit(2)


# --------------------------------------------------------------------------
#  Postinstalación de Fedora (modo root, se lanza con pkexec)
#  Equivale a los pasos del script Fedora_v9.sh, pero cada paso es opcional,
#  sigue con el siguiente si uno falla y al final resume qué salió mal.
# --------------------------------------------------------------------------
KDRIVE_URL = ("https://download.storage.infomaniak.com/drive/desktopclient/"
              "kDrive-3.8.5.2-amd64.AppImage")
APPIMAGELAUNCHER_URL = ("https://github.com/TheAssassin/AppImageLauncher/releases/download/"
                        "v3.0.0-beta-3/appimagelauncher_3.0.0-beta-2-gha287.96cb937_x86_64.rpm")
DNF_CONF = "/etc/dnf/dnf.conf"
SYSCTL_JETBRAINS = "/etc/sysctl.d/99-jetbrains.conf"
JETBRAINS_API = ("https://data.services.jetbrains.com/products/releases"
                 "?code=TBA&latest=true&type=release")
GRUB_POSTINSTALL_VARS = {
    "GRUB_TIMEOUT": "5",
    "GRUB_DISTRIBUTOR": '"$(sed \'s, release .*$,,g\' /etc/system-release)"',
    "GRUB_DEFAULT": "saved",
    "GRUB_SAVEDEFAULT": "true",
    "GRUB_DISABLE_SUBMENU": "false",
    "GRUB_TERMINAL_OUTPUT": '"gfxterm"',
    "GRUB_DISABLE_RECOVERY": '"true"',
    "GRUB_ENABLE_BLSCFG": "false",
    "GRUB_GFXMODE": "1920x1080,auto",
    "GRUB_GFXPAYLOAD_LINUX": "keep",
}


def first_ok(cmds, label):
    """Prueba comandos alternativos (DNF4 / DNF5) hasta que uno funcione."""
    last = None
    for c in cmds:
        try:
            stream(c)
            return
        except RuntimeError as e:
            last = e
            say("[AVISO] %s — se prueba la alternativa…" % e)
    raise RuntimeError("No se pudo completar «%s» (%s)" % (label, last))


def dnf_install(pkgs, extra=()):
    """Instala paquetes. Si alguno no existe en tu Fedora, instala el resto uno
    a uno y avisa de los que faltan en lugar de abortar todo el paso."""
    pkgs, extra = list(pkgs), list(extra)
    try:
        stream(["dnf", "install", "-y"] + extra + pkgs)
        return
    except RuntimeError:
        if len(pkgs) == 1:
            raise
        say("[AVISO] La instalación conjunta falló; se prueba paquete a paquete.")
    failed = []
    for p in pkgs:
        try:
            stream(["dnf", "install", "-y"] + extra + [p])
        except RuntimeError:
            failed.append(p)
    if failed:
        raise RuntimeError("No se pudieron instalar: " + " ".join(failed))


def pkgs_step(pkgs, extra=()):
    return lambda ctx: dnf_install(pkgs, extra)


def rpm_installed(pkg):
    return run(["rpm", "-q", pkg])[0] == 0


def ensure_flathub():
    if not shutil.which("flatpak"):
        dnf_install(["flatpak"])
    stream(["flatpak", "remote-add", "--if-not-exists", "flathub",
            "https://dl.flathub.org/repo/flathub.flatpakrepo"])


def flatpak_step(app_id):
    def f(ctx):
        ensure_flathub()
        stream(["flatpak", "install", "-y", "flathub", app_id])
    return f


def chown_tree(path, ctx):
    stream(["chown", "-R", "%d:%d" % (ctx["uid"], ctx["gid"]), path])


def st_dnf_conf(ctx):
    path = DNF_CONF
    txt = read_text(path)
    want = [("fastestmirror", "True"), ("max_parallel_downloads", "10"),
            ("defaultyes", "True")]
    add = ["%s=%s" % (k, v) for k, v in want
           if not re.search(r"^\s*%s\s*=" % k, txt, re.M)]
    if not add:
        say("dnf.conf ya estaba optimizado.")
        return
    backup(path, ctx["stamp"])
    with open(path, "a") as f:
        f.write(("" if not txt or txt.endswith("\n") else "\n") + "\n".join(add) + "\n")
    say("Añadido a %s: %s" % (path, ", ".join(add)))


def st_repos(ctx):
    rel = run(["rpm", "-E", "%fedora"])[1].strip()
    if not rel.isdigit():
        raise RuntimeError("No se pudo determinar la versión de Fedora")
    dnf_install([
        "https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-%s.noarch.rpm" % rel,
        "https://mirrors.rpmfusion.org/nonfree/fedora/rpmfusion-nonfree-release-%s.noarch.rpm" % rel])


def st_upgrade(ctx):
    stream(["dnf", "upgrade", "--refresh", "-y"])
    stream(["dnf", "makecache", "-y"])


def st_codecs(ctx):
    weak = ["--setopt=install_weak_deps=False", "--exclude=PackageKit-gstreamer-plugin"]
    first_ok([["dnf", "group", "install", "-y", "multimedia"] + weak,
              ["dnf", "groupupdate", "-y", "multimedia"] + weak], "grupo multimedia")
    first_ok([["dnf", "group", "install", "-y", "sound-and-video"],
              ["dnf", "groupupdate", "-y", "sound-and-video"]], "grupo sound-and-video")
    dnf_install(["gstreamer1-plugins-bad-freeworld", "gstreamer1-plugins-good",
                 "gstreamer1-plugins-base", "gstreamer1-plugin-openh264",
                 "gstreamer1-libav"], ["--exclude=gstreamer1-plugins-bad-free-devel"])
    dnf_install(["lame*"], ["--exclude=lame-devel"])
    dnf_install(["libdvbpsi", "libdvdcss", "libdvdread", "libdvdnav", "lsdvd"])
    # ffmpeg puede chocar con ffmpeg-free: solo entonces se permite reemplazarlo
    first_ok([["dnf", "install", "-y", "ffmpeg"],
              ["dnf", "install", "-y", "--allowerasing", "ffmpeg"]], "ffmpeg")


def st_inotify(ctx):
    path = SYSCTL_JETBRAINS
    with open(path, "w") as f:
        f.write("fs.inotify.max_user_watches = 524288\n")
    stream(["sysctl", "-p", path])


def st_remove_kde(ctx):
    present = [p for p in ("kwrite", "kdebugsettings", "krfb") if rpm_installed(p)]
    if not present:
        say("No hay nada que desinstalar.")
        return
    stream(["dnf", "remove", "-y"] + present)


def st_kdrive(ctx):
    apps = os.path.join(ctx["home"], "Applications")
    os.makedirs(apps, exist_ok=True)
    dest = os.path.join(apps, "kDrive.AppImage")
    stream(["curl", "-fL", "--retry", "3", "-o", dest, KDRIVE_URL])
    os.chmod(dest, 0o755)
    chown_tree(apps, ctx)


def st_jetbrains(ctx):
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
    dnf_install(["timeshift"])
    stream(["dnf", "copr", "enable", "-y", "kylegospo/grub-btrfs"])
    dnf_install(["grub-btrfs"])
    regenerate_grub_cfg()


def st_plymouth(ctx):
    dnf_install(["plymouth-theme-spinner", "rsms-inter-fonts"])
    stream(["plymouth-set-default-theme", "bgrt", "-R"])
    if shutil.which("kwriteconfig6"):
        try:
            stream(["runuser", "-u", ctx["user"], "--", "kwriteconfig6", "--file", "kdeglobals",
                    "--group", "General", "--key", "font", "Inter,10,-1,5,50,0,0,0,0,0"])
        except RuntimeError as e:
            say("[AVISO] No se pudo fijar la fuente de KDE: %s" % e)
    else:
        say("kwriteconfig6 no está disponible (no es KDE Plasma 6): se omite la fuente.")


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


def st_grub(ctx):
    add = ["rhgb", "quiet"]
    code, out = run(["rpm", "-qa", "akmod-nvidia*"])
    if out.strip():
        say("Driver NVIDIA detectado: se añaden los parámetros de arranque NVIDIA.")
        add += FEDORA_KARGS
    else:
        say("No hay driver NVIDIA instalado: no se añaden parámetros NVIDIA.")
    warnings = apply_fedora_kernel_args(ctx["stamp"], add, (), GRUB_POSTINSTALL_VARS)
    if warnings:
        raise RuntimeError("; ".join(warnings))


# (id, grupo, texto, activado por defecto, función, nota)
POST_STEPS = [
    ("dnf_conf", "Sistema", "Optimizar DNF (descargas paralelas, mirror más rápido)", True, st_dnf_conf, ""),
    ("repos", "Sistema", "Repositorios RPM Fusion (free y nonfree)", True, st_repos, ""),
    ("upgrade", "Sistema", "Actualizar el sistema", True, st_upgrade, "Puede tardar bastante."),
    ("codecs", "Multimedia", "Códecs multimedia (GStreamer, ffmpeg, DVD)", True, st_codecs, ""),
    ("gamepads", "Periféricos", "Soporte de mandos y periféricos", True,
     pkgs_step(["steam-devices", "linux-firmware", "joystick", "jstest-gtk", "xboxdrv"]),
     "Si algún paquete (p. ej. xboxdrv) no existe en tu Fedora, se omite y se avisa."),
    ("java", "Desarrollo", "Java (OpenJDK y herramientas de desarrollo)", True,
     pkgs_step(["java-latest-openjdk", "java-latest-openjdk-devel"]), ""),
    ("inotify", "Desarrollo", "Ajuste inotify para los IDE de JetBrains", True, st_inotify, ""),
    ("netfix", "Aplicaciones", "NetworkManager-wifi e iw", True, pkgs_step(["NetworkManager-wifi", "iw"]), ""),
    ("okular", "Aplicaciones", "Okular (visor de PDF)", True, pkgs_step(["okular"]), ""),
    ("gwenview", "Aplicaciones", "Gwenview (visor de imágenes)", True, pkgs_step(["gwenview"]), ""),
    ("kate", "Aplicaciones", "Kate (editor de texto)", True, pkgs_step(["kate"]), ""),
    ("appimagelauncher", "Aplicaciones", "AppImageLauncher", True, pkgs_step([APPIMAGELAUNCHER_URL]),
     "Descarga una versión beta fija desde GitHub; puede dejar de existir."),
    ("steam", "Juegos", "Steam", False, pkgs_step(["steam"]), ""),
    ("heroic", "Juegos", "Heroic Games Launcher", False, pkgs_step(["heroic-games-launcher"]),
     "No está en los repositorios base de Fedora; puede fallar sin un COPR."),
    ("remove_kde", "Desinstalar", "Quitar kwrite, kdebugsettings y krfb", True, st_remove_kde, ""),
    ("fp_onlyoffice", "Flatpak", "OnlyOffice", True, flatpak_step("org.onlyoffice.desktopeditors"), ""),
    ("fp_vlc", "Flatpak", "VLC", True, flatpak_step("org.videolan.VLC"), ""),
    ("fp_telegram", "Flatpak", "Telegram", True, flatpak_step("org.telegram.desktop"), ""),
    ("fp_bitwarden", "Flatpak", "Bitwarden", True, flatpak_step("com.bitwarden.desktop"), ""),
    ("fp_ente", "Flatpak", "Ente Auth", True, flatpak_step("io.ente.auth"), ""),
    ("fp_chrome", "Flatpak", "Google Chrome", True, flatpak_step("com.google.Chrome"), ""),
    ("fp_firefox", "Flatpak", "Firefox", True, flatpak_step("org.mozilla.firefox"), ""),
    ("kdrive", "Aplicaciones portables (~/Applications)", "kDrive (AppImage)", True, st_kdrive,
     "Versión fija 3.8.5.2: puede haber una más nueva."),
    ("jetbrains", "Aplicaciones portables (~/Applications)", "JetBrains Toolbox", True, st_jetbrains, ""),
    ("timeshift", "Copias de seguridad y arranque", "Timeshift y grub-btrfs", True, st_timeshift,
     "Habilita el COPR kylegospo/grub-btrfs."),
    ("plymouth", "Copias de seguridad y arranque", "Plymouth: tema bgrt y fuente Inter", True, st_plymouth, ""),
    ("bashrc", "Copias de seguridad y arranque", "Color del prompt del terminal", True, st_bashrc, ""),
    ("grub", "Copias de seguridad y arranque", "Configurar GRUB (modo gráfico y parámetros de arranque)", True,
     st_grub, "Reescribe /etc/default/grub (con copia de seguridad) y regenera grub.cfg. "
              "Incluye el arreglo del splash de Plymouth."),
]
POST_IDS = [s[0] for s in POST_STEPS]


def root_postinstall(user, ids):
    if os.geteuid() != 0:
        sys.exit("Este modo requiere privilegios de root (usa pkexec).")
    if detect_family() != "fedora":
        sys.exit("La postinstalación solo está disponible en Fedora.")
    try:
        pw = pwd.getpwnam(user)
    except KeyError:
        sys.exit("Usuario no válido: %r" % user)
    if pw.pw_uid < 1000:
        sys.exit("Usuario no válido (UID < 1000): %r" % user)
    unknown = [i for i in ids if i not in POST_IDS]
    if unknown:
        sys.exit("Pasos desconocidos: %s" % ", ".join(unknown))
    chosen = [s for s in POST_STEPS if s[0] in ids]
    if not chosen:
        sys.exit("No hay pasos seleccionados.")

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
def offer_qt_install():
    """Si falta Qt (doble clic sin dependencias), lo explica con un diálogo
    gráfico (zenity/kdialog) y ofrece instalarlo."""
    fam = detect_family()
    apt = ["apt-get", "install", "-y", "python3-pyqt6", "policykit-1"]
    cmd = {"debian": apt, "ubuntu": apt,
           "fedora": ["dnf", "install", "-y", "python3-pyqt6", "polkit"]}.get(fam)
    msg = ("Falta Qt para Python (PyQt6/PySide6), necesario para la interfaz.\n\n"
           "¿Instalar ahora python3-pyqt6? Se pedirá tu contraseña.")
    if cmd and shutil.which("zenity"):
        ask = subprocess.run(["zenity", "--question", "--title=NVIDIA Driver Manager",
                              "--text=" + msg]).returncode == 0
    elif cmd and shutil.which("kdialog"):
        ask = subprocess.run(["kdialog", "--title", "NVIDIA Driver Manager",
                              "--yesno", msg]).returncode == 0
    else:
        sys.exit(msg + "\n  Debian/Ubuntu: sudo apt install python3-pyqt6\n"
                       "  Fedora: sudo dnf install python3-pyqt6")
    if ask and subprocess.run(["pkexec"] + cmd).returncode == 0:
        os.execv(sys.executable, [sys.executable, SCRIPT_PATH])
    sys.exit(1)


def run_gui():
    # Qt6: PySide6 o PyQt6 (el que esté instalado)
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
    family = detect_family()

    class Loader(QtCore.QObject):
        done = Signal(list)

    class NvidiaWindow(W.QWidget):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("NVIDIA Driver Manager")
            self.resize(760, 680)
            self.busy = False
            self.buttons = []
            self.dry_run_current = False
            self.current_op = None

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

            self.splash = None
            if family == "fedora":
                self.splash = W.QCheckBox(
                    "Arreglar pantalla negra de arranque (Plymouth): GRUB gráfico 1920x1080")
                self.splash.setToolTip(
                    "Si el splash de arranque sale en negro con NVIDIA, suele ser porque la\n"
                    "UEFI deja el framebuffer en 800x600 y Plymouth lo descarta. Esto pone\n"
                    "GRUB en modo gráfico a 1920x1080 (o automático) y mantiene la resolución.\n"
                    "Opcional; no se deshace con 'Volver a Nouveau'.")
                root.addWidget(self.splash)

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

        # ---- registro --------------------------------------------------
        def log_add(self, text):
            self.log.appendPlainText(text.rstrip("\n"))

        # ---- carga de la lista -----------------------------------------
        def load(self):
            while self.rows_layout.count():
                w = self.rows_layout.takeAt(0).widget()
                if w:
                    w.deleteLater()
            self.buttons = []
            if not family:
                W.QMessageBox.warning(self, "Distribución no soportada",
                                      "Esta aplicación solo funciona en Debian, Ubuntu y Fedora.")
                return
            self.log_add("Consultando repositorios…")
            self.refresh.setEnabled(False)
            threading.Thread(target=lambda: self.loader.done.emit(list_versions(family)),
                             daemon=True).start()

        def fill(self, items):
            self.refresh.setEnabled(not self.busy)
            if not items:
                if family == "ubuntu":
                    hint = ("No se encontraron paquetes nvidia-driver-*. Activa el "
                            "componente 'restricted' (Software y actualizaciones → "
                            "Ubuntu Software) y ejecuta 'sudo apt update'.")
                elif family == "debian":
                    hint = ("No se encontraron paquetes NVIDIA. Activa el componente "
                            "'non-free' (y 'non-free-firmware') en /etc/apt/sources.list "
                            "y ejecuta 'sudo apt update'.")
                else:
                    hint = ("No se encontraron paquetes akmod-nvidia. Activa RPM Fusion "
                            "(free y nonfree): https://rpmfusion.org/Configuration")
                self.log_add(hint)
                W.QMessageBox.information(self, "Sin versiones disponibles", hint)
                return
            for it in items:
                self.rows_layout.addWidget(self.make_row(it))
            self.log_add("Se encontraron %d versiones." % len(items))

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

        # ---- instalación -----------------------------------------------
        def on_install(self, it):
            if self.busy:
                return
            dry = self.dry.isChecked()
            warn = ""
            if secure_boot_enabled() and not dry:
                warn = ("\n\n⚠ Secure Boot está activado: el módulo no estará firmado y no "
                        "se cargará hasta que lo registres con MOK.")
            SB = W.QMessageBox.StandardButton
            r = W.QMessageBox.question(
                self,
                "%s Driver v%d (%s)" % ("Simular" if dry else "Instalar",
                                        it["major"], it["version"]),
                "Se instalarán los paquetes necesarios, se compilará el módulo para el "
                "kernel %s y se desactivará Nouveau. Se pedirá tu contraseña.%s"
                % (kernel_release(), warn),
                SB.Ok | SB.Cancel)
            if r != SB.Ok:
                return
            args = [sys.executable, SCRIPT_PATH, "--root-install", "--branch", it["branch"]]
            if dry:
                args.append("--dry-run")
            if self.splash is not None and self.splash.isChecked() and not dry:
                args.append("--splash-fix")
            self.dry_run_current = dry
            self.current_op = "install"
            self.set_busy(True)
            self.log_add("\n>>> pkexec " + " ".join(args))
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
            self.log_add("\n>>> pkexec " + " ".join(args))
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
            self.log.insertPlainText(data)
            self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

        def on_proc_error(self, err):
            if err == QtCore.QProcess.ProcessError.FailedToStart:
                self.log_add("No se pudo ejecutar pkexec. ¿Está instalado polkit?")
                self.set_busy(False)

        def ask_reboot(self, title, text):
            SB = W.QMessageBox.StandardButton
            r = W.QMessageBox.question(self, title, text + "\n¿Reiniciar ahora?",
                                       SB.Yes | SB.No, SB.No)
            if r == SB.Yes:
                subprocess.Popen(["systemctl", "reboot"])

        def on_finished(self, code, _status):
            self.set_busy(False)
            dry = self.dry_run_current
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
            self.setWindowTitle("Postinstalación de Fedora")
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
                self.log.appendPlainText("No se pudo ejecutar pkexec. ¿Está instalado polkit?")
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
            self.setWindowTitle("Gestor de sistema")
            self.resize(540, 380)
            self.child = None
            root = W.QVBoxLayout(self)
            root.setContentsMargins(28, 24, 28, 24)
            root.setSpacing(14)

            title = W.QLabel("<h2>Gestor de sistema</h2>")
            root.addWidget(title)
            info = W.QLabel("%s · kernel %s" % (os_release().get("PRETTY_NAME", "Linux"),
                                                 kernel_release()))
            root.addWidget(info)

            self.btn_post = W.QPushButton("Postinstalación de Fedora\n\n"
                                          "Optimiza el sistema e instala lo habitual")
            self.btn_nv = W.QPushButton("Driver NVIDIA\n\n"
                                        "Elige la versión, instálala y desactiva Nouveau")
            for b in (self.btn_post, self.btn_nv):
                b.setMinimumHeight(100)
                root.addWidget(b)
            if family != "fedora":
                self.btn_post.setEnabled(False)
                self.btn_post.setToolTip("La postinstalación solo está disponible en Fedora.")
            self.btn_post.clicked.connect(lambda: self.open_child(PostInstallWindow))
            self.btn_nv.clicked.connect(lambda: self.open_child(NvidiaWindow))
            root.addStretch(1)

        def open_child(self, cls):
            w = cls()
            w.setWindowModality(Qt.WindowModality.ApplicationModal)
            self.child = w  # referencia para que no lo recoja el recolector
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
    ap.add_argument("--splash-fix", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--root-postinstall", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--user", default="", help=argparse.SUPPRESS)
    ap.add_argument("--steps", default="", help=argparse.SUPPRESS)
    ap.add_argument("--root-restore", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--list", action="store_true", help="Lista versiones por consola")
    args = ap.parse_args()

    if args.root_install:
        root_install(args.branch, args.dry_run, args.splash_fix)
    elif args.root_restore:
        root_restore()
    elif args.root_postinstall:
        root_postinstall(args.user, [x for x in args.steps.split(",") if x])
    elif args.list:
        fam = detect_family()
        for i in list_versions(fam) if fam else []:
            print("Driver v%d  [%s]  %s %s" % (i["major"], i["kind"], i["package"], i["version"]))
    else:
        run_gui()
