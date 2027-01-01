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

__version__ = "1.2.3"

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
    "Productividad": "Office",
    "Desarrollo": "Development",
    "Utilidades": "Utility",
    "Internet": "Network",
    "Oficina": "Office",
    "Multimedia": "AudioVideo",
    "Gráficos": "Graphics",
    "Sistema": "System",
}

UI_CATEGORY_ORDER = (
    "Productividad",
    "Desarrollo",
    "Sistema",
    "Utilidades",
    "Internet",
    "Oficina",
    "Multimedia",
    "Gráficos",
)


def ordered_ui_categories(categories: set[str]) -> list[str]:
    """Ordena las categorías visibles según el orden preferido de la interfaz."""
    known = [cat for cat in UI_CATEGORY_ORDER if cat in categories]
    extra = sorted(cat for cat in categories if cat and cat not in UI_CATEGORY_ORDER)
    return known + extra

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

_APP_INSTALLER_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256">
  <defs>
    <linearGradient id="fondo" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#26344a"/>
      <stop offset="1" stop-color="#121826"/>
    </linearGradient>
    <linearGradient id="brillo" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#ffffff" stop-opacity="0.14"/>
      <stop offset="1" stop-color="#ffffff" stop-opacity="0"/>
    </linearGradient>
    <linearGradient id="caja" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#a5b4fc"/>
      <stop offset="0.55" stop-color="#818cf8"/>
      <stop offset="1" stop-color="#6366f1"/>
    </linearGradient>
    <linearGradient id="tapa" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#c7d2fe"/>
      <stop offset="1" stop-color="#818cf8"/>
    </linearGradient>
  </defs>
  <rect x="8" y="8" width="240" height="240" rx="52" fill="url(#fondo)"/>
  <rect x="8" y="8" width="240" height="240" rx="52" fill="url(#brillo)"/>
  <path d="M128 46 V110" fill="none" stroke="#eef2ff" stroke-width="16" stroke-linecap="round"/>
  <path d="M100 84 L128 112 L156 84" fill="none" stroke="#eef2ff" stroke-width="16" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M64 148 L40 114 L100 130 L108 148 Z" fill="url(#tapa)"/>
  <path d="M192 148 L216 114 L156 130 L148 148 Z" fill="url(#caja)"/>
  <path d="M64 146 H192 V194 A16 16 0 0 1 176 210 H80 A16 16 0 0 1 64 194 Z" fill="url(#caja)"/>
  <path d="M128 146 V210" stroke="#4f46e5" stroke-opacity="0.45" stroke-width="4"/>
  <path d="M200 54 L205 67 L218 72 L205 77 L200 90 L195 77 L182 72 L195 67 Z" fill="#fde68a"/>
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

_BRAVE_ORIGIN_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24"><path fill="url(#a)" d="M0 9.366c0-3.278 0-4.918.638-6.17A5.85 5.85 0 0 1 3.196.638C4.448 0 6.088 0 9.366 0h5.268c3.279 0 4.918 0 6.17.638a5.85 5.85 0 0 1 2.558 2.558C24 4.448 24 6.088 24 9.366v5.268c0 3.279 0 4.918-.638 6.17a5.85 5.85 0 0 1-2.558 2.558c-1.252.638-2.891.638-6.17.638H9.366c-3.278 0-4.918 0-6.17-.638a5.85 5.85 0 0 1-2.558-2.558C0 19.552 0 17.913 0 14.634z"/><path fill="#fff" d="M17.892 2.907c-.91.18-2.814.485-3.162.525h-.017c-.185-.04-.601-.187-.876-.282q-.21-.075-.405-.141c-.696-.237-1.213-.277-1.398-.282h-.09c-.186 0-.702.045-1.399.282-.135.045-.27.095-.404.14-.281.096-.691.243-.876.283h-.017c-.349-.04-1.517-.254-2.455-.435l-.69-.135-.445.547C2.586 7.211 2.586 8.03 2.586 8.373c0 1.105.545 1.652.876 1.974l.017.017.135.135 2.112 2.29.04.04.033.034-.017.04c-.225.546-.69 1.68-.062 2.876.393.756 1.023 1.37 1.674 1.652l.045.017v.051s-.006.045-.006.068c-.01.49.236.964.669 1.28.213.158 2.207 1.743 2.404 1.912l.073.068c.314.288.792.728 1.427.728.634 0 1.112-.44 1.426-.728l.073-.068c.191-.169 2.191-1.754 2.404-1.912.427-.31.68-.79.663-1.274v-.113l.04-.017c.651-.282 1.28-.903 1.673-1.653.63-1.201.163-2.335-.061-2.882l-.017-.04.034-.034.027-.028.012-.017 2.106-2.29c.045-.045.084-.09.13-.13l.022-.022c.326-.327.876-.869.876-1.974 0-.35 0-1.162-3.078-4.964l-.416-.502zm-2.651 15.05c-.146.106-2.28 1.793-2.494 1.985l-.084.073c-.214.197-.472.44-.68.44s-.472-.243-.68-.434l-.084-.08a122 122 0 0 0-2.494-1.985c-.123-.09-.241-.254-.196-.406l.01-.034.035-.011c1.893-.677 2.87-1.422 3.364-1.93l.05-.05.051.05c.489.508 1.472 1.253 3.365 1.93l.034.011.01.034c.04.147-.072.316-.196.406zm5.044-9.584c0 .643-.253.897-.545 1.19-.062.056-.118.118-.18.186l-1.224 1.331c-.416.451-.792.863-.887.96l-.057.061-.01.011c-.22.226-.49.502-.287.993l.045.107c.247.587.55 1.315.157 2.06-.365.693-.994 1.223-1.472 1.234h-.017c-1.381-.507-2.92-1.325-3.269-2.013v-.023l-.005-1.382 2.117-.609-.309-3.469a.81.81 0 0 1 .64-.869l2.326-.44-.663-.958-3.516.688.382 4.253-1.421.406h-.011l-1.59-.418v-.056l.382-4.185-3.516-.688-.663.959 2.32.44c.404.084.68.456.64.868l-.314 3.48 2.123.553v1.45c-.354.682-1.893 1.5-3.27 2.008H8.17c-.483-.006-1.112-.536-1.477-1.23-.393-.744-.09-1.478.157-2.059l.045-.107c.202-.485-.067-.767-.286-.993l-.012-.01s-.039-.046-.061-.063L4.423 9.75c-.062-.068-.124-.124-.18-.186-.292-.293-.545-.547-.545-1.19 0-.767 2.713-4.123 2.831-4.264l.028-.034.05.01c.242.046 2.382.463 2.674.463.242 0 .725-.169 1.242-.35l.022-.01c.124-.046.247-.085.37-.13.585-.198 1-.22 1.074-.226h.022c.079 0 .489.023 1.079.226l.393.135c.511.18.994.35 1.241.35.292 0 2.427-.412 2.674-.463l.05-.011.029.034c.118.14 2.83 3.497 2.83 4.264z"/><defs><linearGradient id="a" x1="12" x2="12" y1="0" y2="24" gradientUnits="userSpaceOnUse"><stop stop-color="#1c1c1d"/><stop offset="1"/></linearGradient></defs></svg>
"""

_GITHUB_COPILOT_PNG_B64 = (
    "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"
)

_OPENCODE_PNG_B64 = (
    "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"
)

_ANTIGRAVITY_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAQAAAAEACAYAAABccqhmAABCO0lEQVR42u29eZBd133f+fmd2wAI"
    "gDsJ7qREivsiUSIpUbIlUqIYWZEtj+XIi7xI43IpHiuWt3Eqs5SdTNVUucqTSWYyScWOPXbicSzJ"
    "jiPJjmR5k2RttCRa3EmAJEBiXxsNoLfX793zmz9+55x77usGuKDf1jhf1MW7777X/e69r3/f89t/"
    "UFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQ"
    "UFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFAwVMioT2CtQ1VHfQoTDZHyJzpIlLv7EhiQAFfZvgvb"
    "qSDhZybl+1KgDo+ngg9bRL3aJ1II5NQodyfgZQr6WcA6YAOwHtgEbAbOA84OzzeF920M79mICe8m"
    "7H5L2HeYgEyF95/qu8h/ZhLggXlOTQAKLAK9cH35817Y98ACsBQeF8PvnQdmw3YsPO+G93XC4ym/"
    "0EIMhjPyLryEsEehvhi4ErgKuBy4NGwXABcCF2HCPYWRQhX2q2wrWD3U2dYLj92wPw9Mh+1I2PaF"
    "bXfYjgBz4b0r4kwkhTPmik8i9BVwPnA1cDtwE3ArcC0m9HE1Xz/q8y94VehimsMcsB/YDmwFngae"
    "Al4EjtI2Q4AzhwzW/FWuIPgbgNcCdwNvBe4CrsOIoAj6mYElYAYjhG8BXwe+DezCTIiEtU4Ea/Lq"
    "VhB6wVT5+4HvwQT/CowMCgoWMXPhIeDPgK9gZNDCWiSDNXdFfcK/DrgT+H7gB4DrKat8wanRAZ4F"
    "Pgv8EfAkZkoAa48E1szV9An+FHAP8GHg/Zg9X1DwSrEL+BzwO8DDZL6CtUIEE38VK6j7NwH/GPhR"
    "4LJRn1/BmsAu4FPA7wFP5C9MOhFM9Nn3Cf9FwI8BP4uRQEHBauMZ4N8BnwAOxYOTTAITeeZ9gu8w"
    "596vAA9gdn9BwaDQBb4M/Hp47MUXJpEIJu6M+4T/YuCjwMexJJ2CgmFhH/BbmEZwMB6cNBKYqLPt"
    "E/43Af8b8B7M6VdQMGzUwOeBf4HlEQCTRQITcaYrhPY+gAn/jaM+t4ICLGz4q8AfM2EmwdifYZ/w"
    "nwP8IvALWE5+QcG4YAb4l8C/xoqUgPEngbE+uz7hvwxTtT5CSeYpGE90gN/HtIF98eA4k8DYnlmf"
    "8F8D/AbwwXE+54KCgE9hUamd8cC4ksBYnlWf8L8G+L+xjL6CgknBZ7Ho1IvxwDiSwNidURH+gjWE"
    "sSeBsTqbPuG/Evi3WCFPQcGk4rPAzzGm5sC4tpi6HPOoFuEvmHS8H/NfjWVdytgQQLb6n43F+H94"
    "1OdUULBK+CAWwToHxqtT9FgQQHZDprAY/0+M+pwKClYRgoWvf5FQqzIuJDByAui7ET8I/DKlU0/B"
    "2sN6bHH7QDwwDiQwcm9EdhPuAv6AUspbsLaxDfhxrBfhyB2CI9UAMuG/BPjnFOEvWPu4Eftb3wKj"
    "1wJGRgB9dv/PAu8d6Z0oKBge/gHwMwT5GyUJjNwHANyH1fSXQRoFZwqmgI9hjWxGipEQQMZ4W4B/"
    "RmnaWXDm4VKsXuAiGJ0WMGoN4EcwDaCg4EzEA1gfy5Fh6ASQMd3tmO1fevgVnKlYR9bEdhRawFAJ"
    "ILtAhyVG3Dz0Ky4oGC/ENvZTMHwSGJUJcBfwQyP67IKIugu9DiwtQLcDdY+XmKpdMBj8KDbIZugY"
    "RTPNddjqf/UoLvhMhXaOoXMH0KMv4Kd3oicOwdxxWOpAp4u4DVBtRNafjZxzKXLBlcil1yLnXwKb"
    "zh316a91XIbJxLfJxpANA0NLQ8pUmzuBz2BdfgoGCO0cpT7yJL09X8fvexid3gnzc7C4CF1Feg5q"
    "QXoO6QG1QE8QPwXuLGT9uchF1+CufQNy0z24a2+FzYUMBoR9WPXrUDMER0EA/zvwPw/rc89E+MVD"
    "dHf/FUvP/1f8kWdgYRbpCVI7E/DaIT0x4a8Fei48Snif7VPTEMOGc3FX3YR74/24u++Hi8ayunXS"
    "8euYbOiaIoBM+K/Ghi3ePpSrO8Og3eN09nyezo7/Qn3ocXSpg6sd4oNw142ASy8IeSSEWqCHaQO1"
    "kUMkiEY7UJB1uCuvx93/3+He+iBsPmfUl72W8BQ2vn4XDEcLGDYBfAj4fynVfquOpemHmXv2t+ju"
    "/yosLSLeBFlqgkCD67mTEEB2rG4fIxKDzzUGD9UG3G1vpvr+n0Ruev2oL3+tYAn4aayz8FAIYJhO"
    "wA3A91KEf1WhvsP8ns8w+9xvUp94EfGCuCmcCiogAk4ABC+CiEPE/rhEBHGCekGz4/Rt4kDTLwOp"
    "Kqh7+O98DXZux33fj+He+b2wvny1p4n1mAbwKazF+MAxcIrJVv/rgb8Arh3GhZ0J8N0Zju34D8y+"
    "+IewNGertrfV2tUgNcGpJ7jWSk/b5g8qfttPQNIAoiZB+P348NwDPUXWbcQ98H6qD3wYzj1/1Ldl"
    "0rEDK4zbCoPXAoapAdxNyflfNfQ6hzjy3P/B3N7PIb0eQoWIIggCKNKs9AgqgosretIASFqAeAHn"
    "UAUXtAKERhNwICokPg8/r87BUof68/8FnZmh+vDHkAsuHvXtmWRcgcnK1mF82LASgRzwNuCsIX3e"
    "mkZv6RCHnv8Njh/4HLUqtVTUUuGlwjt7rMVR4+wx7uPwInhxeHGoVGE/Ppop4J1DnaDhEQEVwYdH"
    "4usSSMIZ5fiv/zX17/4/MH1k1LdokrEBeCtDqo4dlgZwPsZqBaeJunuMA8//K44f/AtQs+mdCCKK"
    "iq3+gppcBgtPsNVfHTgNtr84cGbf4xshN5+Bg/j7BCMBDftBK0j7Ln4CUCv+61+kFsH91M8j550/"
    "6ts1qbgLk5mBM+mwCOAa4LohfdaahfcdDu7+Txw9/JeoCiJTONTUfcg2DWo/LceehFdccACSHIHY"
    "pgLeVnpxEp4TnIeYsKuAaiIBpEkett+p+K99Ec67kOrHPgobimPwVeA6LGQ+2QSQOQDvoEzzPU0o"
    "hw98mgP7PoWqmvCrmpBDsv2Tye7MXnfhuQZhdxKIIfMLSNAgGn9A0OpFMlYRVDQQgQM1LnCRBBzG"
    "BGIEUf/Fn8JFl1B93wft/QWvBOdjMvOIfdeDcwQOSwO4mTLR97RwbOab7N3z/9GtO+bwU/CqiEoK"
    "9UkwAVwI27mkxjcOv0bNb2KE4vOoX7OyJ+1A4yZBC4ivN2aA+GgeYNrBUof6059ArnoN7q57R337"
    "Jg3rsd6BA8cwCGAjcMMwLmatotPZz85dv8NC5zAi68BrUvOdad14oj9OzDygUd1dJtyaaQEaNAMX"
    "Bd2b6u8ceCURg63ymkUF4odptAYMAuLUtAPnkJlp/B/+LnLFVcjlV436Nk4abgU2AfOD/JBh6Gab"
    "gdcN4XPWJFR77N73KWZmn6JmKvPsT2VbRY+KHlNhs+f23opapvBuCh/eaz9fNZuzqICPj9I8V1fZ"
    "cWcRBhWHioQogLNIQSCWdCzuO0f9/Dbqz/wRLC2N+lZOGq7FZGegGIYGcCFjOhdtEnB45hvsPfQF"
    "arWokCig5uGXtNrbwejk80RzQKkwgfQ0ZkJ0DiqNFqAuJBAFe14UnGLaRjQhgvovqrY5QaKjQdWS"
    "hOLP20mAePzf/jX+tjfg3v6uUd/OScLlwMXAoUF+yDAI4DXYvL+CV4jFpUPs2POHLPZmcVTJ3S6A"
    "R3AqSfUn2PUxNp+c9jgcNM4/c/Sbn8AbbURzIL7HRWefgDrFRTLQEDF0ilNNvoCUC6AER2GwSxwI"
    "Dl2Yo/fpT7LuxluRS8ta8DKxCZuQ/fQgP2RgBJBFAK7C/AAFrwCqnt2HPs/RuedQWYcPmX05CUj4"
    "5zL73gcCcGI+ABcEO3+MOQMaVmvVzB/g7Luz1d/eG9nEVn57JJCEiCYfQdQcWjHJkEOgO56n/sv/"
    "xtSH/vsSFXh5OAuTHQYZCRiGBnAZpfHnK8aJhR3sPPSXdBWEqZTSExnA5MtSfaKX3qkz04AQyw9O"
    "e4fggIrGFFAB7wSnUCWHIEkDsH1tOQAlCL0TDVqEgqppIaqBLMTUBQ1aAMF0qD31l/4S9+a34W68"
    "ZdS3dxKwniGkzg+aAGQYF7HW4LXLjoOf48TSYYSpxlgn2NrE3DvJNIEg6CqNZkCTwhv3nQPvwaHp"
    "mApUImjw6qsze16DR5+g7oto8PKbhuCD0EtGBvZCRgJRE3QOjhym/svP4a69HtaVNeFl4NJBf8Cg"
    "CWA9YfBBwcvH4RNPsWv66/Q0rN3B/o7hvfx/l8Q/7jfH4sofzQQL40swD2x1r1BL9fWSVv1m5Sek"
    "BCs+2P1Om2Miigs+Ah/27URpvIgakpCwuGL90Neo3nYf7o0lM/xl4DLMFFgc1AcMmgA2YJ7MgpeJ"
    "2i+x4/BfMd89AUw11XeZoJsn3iUhl753OFwSdBeTgwiOQ6IvQBMpVGr5/pUqXsGpUkVtQNVsUNVk"
    "CmgQ9hgN8E5X8AtoQxQuJCo4B7Mn6H3hz1h/822wsbiGXgIXYovoxBLAekoK8CvC4dln2D3zHXo6"
    "RVPWgxXjRDNALCsv+gCaoh+sOEgl2f4NKZgPoHEGqtn+wQkY0/wdJrRR0L2AEx/8AkYazhkpVE7x"
    "6m2xdx6Phn0N+4o435gEQTuoH3+E+olHqe4pGYIvgfMZcAbtoAlgHcZiBS8DtV/iucN/w3x3FqsG"
    "DQSgMcof/QBBsDN73/xtueqfmQBZiFCC7V9hclkF738Vvf+iVMEJ6MJKri6GCsJG86jqLCSI5QQ4"
    "p8k34Cy1MKofxCIDnZ+n99UvUd35JlhXMsRPgYuYcALYFLaCl4Ej89vZdexRekwBzsJn0fZPMTuC"
    "cy1EATQ6/iy0JtomgLj6O8RMAGm8/k40ywNor+5xvwomgIX5FFVvzx2gPmgLGlKKgxngFFETdlFL"
    "WzYNwhkxVFPUjz1C/fxzVDffOurbPs7YxICzAQdNAOcN4TPWBBTPC9N/x9zSLKoVqMMH4ScIeLMf"
    "VX5nvgClpRG4zDQwJ2BQ/8PzGAqMWoAPqn4lhNVfcQ4TfvGBMHx4zbWFPkYFQoTCyMPjnOBVcc6D"
    "V7zEMKHinSDHj9P78t9Q3XAjVOVP5CSogIG2XR70nT+bkgPwsnBscT/bjz5MLyjosdxHNZgB3qWV"
    "P/n71bXNAKIGULUjACgeoQopvZWEEGEKBeabrdbRF2BC76mC4FdOQwqhmQamDXhQh4o3gQ85AOJ8"
    "CB+GMCHePtMbEfT+/mHW7d2Lu7rMiDkJ1jHgLNphEMBQWhtNOl44+m2OdY5Q6xSqgldBNZoBKa2O"
    "5ANQU+xTREClcfqtYAZUYr8zRgOqbNVX1WRZ+Hz1DxqAC+p/RRR8xam3EKJ6VB1VWPWt7VAQ9NAw"
    "QNCspiCYDQ7q6Wm6D32dDYUAToaKCSeATUP4jInHQu84z01/m65XlCkr6AmCrxpV/6gBuIYAfOjw"
    "E3wBMTLQJASRSCCFAJNGYMLvs9Xfoy0zQAmrf/Lg+5ZWQHjU4OxT8agzQnCxq4hKUv1FfKgxCIVE"
    "vR69h7/F+ne/B7mgBItWwBQD9qENgwCKBvAS2HtiK4cW9lIzhVeXhF7VBNfa7VRBE2gIQDNtoFn5"
    "G23AaTxmgl8lEjBLwmNfTuj8lYjBiMCjwaPv8SlBqBJb3auwklfOo8EkgLDvrERJ1cqCXVatmHoW"
    "e49UU/R27ab31JOs+67vHvXXMI6omHACOItCAKdErT2enX6Yhd4SaEWtgnpL1PVhxVdceIxkEAjA"
    "R43Axn/FSgCHwymZUxCq4FSsaMwAe4xCH8yB6OnHHHdVzOjzHi/ejgUVvwoCX4kJvargnANq0wJc"
    "+M3qQXwaRkIyFwTfWWLpW99k6p43I+tLSLAPFQMupBs0AWykEMApMb2wjxePbaOnFarONABMuDXu"
    "RwIImkGy/5FkFiTxV4fTJgXIhQiBD2XBPvxkrAyM6frJDFBL6PGiTElsCwQen7QCVZ9UfxN+RbXG"
    "Oc9UaBEUTQGV2pqDhBZlEloMqVecE6SC7tNPU+/axdTrSt+YPlQMuJX+MDIBC06BHTNPcKxzjFqr"
    "oP4LXqtgAoRogOYEYKG/xidgBOAw8khRAW2bAl7NBPCaVwdaHoCXJhxYkdn/xNi/hfai0GtQ+9Nz"
    "USrnkvrv1FFJjYaIgEYNAY/Dho64FEYU9Nhxuo89VghgZUxeIlDWC6Ake58CnXqe52eeoqugiQBM"
    "kH3yA+RaQBVMANd04wyOP08FISnIRTMBSSXCLpYCE/wBMbGP0BQkmgKiQQPw5iBMpoBHpQ6r/cpk"
    "UDlT93PBV+dxwcgQrbMJReYIBEFqpfOdR9jw7nfjzinThvuwEQbXE2DQGkDp/HAK7Jt9kT2zO0Po"
    "z+EDCXgvDSEg4Ku0+tO/RStfqyYZKJCABM0ghQPVdEoXmoj51iZhxoBRgYUFm1CgF4/aFBHLFvSR"
    "BOpMEzCBr7QOxUU+ixKY3R/oxbSB0LRAnNDdvYfejhdY//o7Rv21jBsGakIPwwlYcBJsP/YMc91O"
    "EPaKOgi/rf6N0Gt4Tu74o7LkoJQNaMlCSfXXxiEoQf0XMFMgtBKrMOGPGoDDVproA/DaEEIVhFhj"
    "/D8JvzMtgMwscA6nHnW1OQrxmGNQQnjQo+F5MgMWOnQef4L1d9yetRkuYMKjACUH4CSY655g+8yz"
    "9IJw28rv8GTP+4gg+gGE3BSomozA6CAMjkCXnIbB9g8+AcX2laANaAj9oU1qME0egM/i/ZY2XONd"
    "+AnNNYA6Of8qVxMDi1UQ9ioShfdmBqTnNU5g8aln2HTsGNX554/66xknDJQNCwGMCHtnd3Jg/iBe"
    "LfZfa1v4o0mgPpKABC3AlHhb/asUAWjSgl1yCqYGYWrRAEdDBhUNAcTYf0wEalT/JiTYmAGxHsCH"
    "cuGoAVjoT71vRQDMeWjhQdU6lBZ7qmAOOCscRnEs7TvI0rPPs/Geu0b99YwTJpYABh7CmFQoynMz"
    "25jrLjV2f7bq+xQSrIIDsAoKejAFcCtoAMEc8OYcrKjwKTswJAV5MwUs9deSjCqNPoGw6quF/JIP"
    "IK76qfLPm9AHUsA5qD0qVTAJ6mQGKI6KoAmovVepUerQgSg6Ca3PsS71WHxqKxvvemNpHNogJtPV"
    "g/jlw+gJWNCHue4sz888T8+b914zwa+9Sz6B3P6Pq3/MCcg1AQ1agGieJVglk8BpMy1IYz2AWqtR"
    "FUn9/aqg9lcE73/MCYjCropSm2kRXxFnEQP1QTPIicCFrQ7qvxFRFYjA4al8HboXe5zAwjPPc+7M"
    "caoLzx/11zQuGCgTDpoA9PR/xdrDntndHFiYxjNl8X/f2Ps+PqdCfYXHZVGAuPpX5E5A1SpoAKkS"
    "IOQLBDIIKcWNKeCCJmDtwJw26cGKtzLkVkTAp32PazL/vAm+Tz4AF3wDIXSpbRJwEoTf1ziJuQIS"
    "zAAjiM7hoyxuf4HNF9456q9pXDBQGRokAcTytYI+PD+zg7luF9WK2lcttb/O1f+0ucb+zzQDCfuE"
    "fQk5A7FQKPUN9E2fAGvyG4uIzBxwhGzfqAmIVQdG1d+LT+HAtKnHUye/AFKb2u9jYVAYG0YdzA0r"
    "UraV30wDxVF51zgPEbTTY+HZHWy+6w0lGmAI3WEmzwQYeCHDJGK2O8e2o8/T89amw8J/TRRAQ0GQ"
    "7xN+1So5/jSaAOF10ZgHUIUwYDQFjATiFKGmx0AoCdZAACpJ7Vey1T96/2NHIPWZMzDY/TShP++b"
    "0KB3wawJcwYr8UkbcOE9latTNWPljUC8E+a2vcAFs3NU55SBUpgfbWALafEBDBl7Z/exf346eP8r"
    "vA9qP1Vb8L1DswShxgSokg/ASCEIfWz7qZK0ASOBMJ7LS3L8xfRgzaIBFhEIq79mW24KJGdgIIJg"
    "BqgER5/UYQ5BjAK45Aw0FT86BoNm4F3yBygOpzVVJSwcnGZx51423zaUCdnjjomNAhSsgO3HdjLb"
    "XcIz1ST/RNs/C/tZBCAzA7w59vKVP/oCJKQBk5yBVegg3LQL81mfAE0bYQUOXYNVQ4dg7fvnU0iw"
    "is5A8ajWlhwUBNzjmhBh9AX47FgghNwc0FDC7KipvKCVwy/2OPHM9kIAQ0AhgCFiobfIszM76XkT"
    "3tpHE0Dwvsq8/40fgKAlaHD6qU41EYBIAFlqcIoGkOcFmDmQTIBUod9u9pu0gNwJqMtJoDEHLLzn"
    "JeQBSIhapOdxXqHDuxofCoEqF5yXgSAsLyBoB1rjPczu2Es9v0i1qUSSB4lCAEPEwfkj7DxhyT+a"
    "bP9c9c/sf587ARtSMKGfykKBVSP82hZ+fGgPGlOFg182rv5NdmAM/TV+gCo+k4YIiPZ+aBJitQoW"
    "908mQHAEJhNAnIUAgyaAc3hf450zH4Sz1V99SBbyDlcJc3uPsLj/MJuvu2rUX9uaRiGAIWL78T0c"
    "X+rgdSoJvy6L/VdJG2hHAaZCU5BM+LUKkYCmPkB80zAkhQPDP1vpXdp3wQRoWv2HaUCZM7CKq78S"
    "0np94xzM1H8lE36pLeknqv9RGwjHYijQ+gT4EJ2w1T9FJ+aXOPH87kIAA0YhgCGh63tsPbqTpbrx"
    "/recgMnWr/CZ5z86ApPTLyMFIZJA7BgUTAAfqghjOnDKCWhmDMRwYJwqFEeCL9cGQuefpBfEBKBQ"
    "5Zdi+I02YEIfMgZdiG4koc+IIaYHB01AsxRmX/c49vxeLrmvi1tfGksPCoUAhoRjnVl2HDtoAo0J"
    "fqMFTGVqfzsHgGAutHMBmiIh8wE0TkCNdX/ehT4BTT1A00KckF4SnIFxejAakoAah6Ct/s5ag6mG"
    "1bohAVCc1hBJQKwK0GoCJK34JG2gSRPWEPqsAhGodzgXHYTC8V2H6EyfYONlZbjUoFAIYEjYcXw/"
    "RxcXlq38GqIBcSPTBujzAbS8/9qkBPfXB5i9H0KCklcKNmPE2rkAcfJwcA8Gc8DoxTXFQdapMFP7"
    "bZsSCR2D6/BaaAnmXSADF+oAHF5r63gcCKCiIQPFhzRj0wIW5pY4sevgmU4A0XkzEAySABylJRhg"
    "K+sz07uZ69bAOlOJ46ofnIG2+k+1bX9ftdT/JgzoMjJwjf2fmQLQOABjH8HYIZgQ+5eQZBpzAoTl"
    "yUDQTAg2c6DpLJhMAe3zB6g0r0XnIIJ3wpS3v2d13nofODESCA5FF8yFShy+12VmxwG23HVT6B50"
    "RmKgnbUHnQm4YYC/f2Iwu7TIc8cOJO9/y+GnFeqnXtLzH82B2BOAnAy8A2mcgaICEqsBo9Mvjhdr"
    "TxNODbtT/D90+Ibk/XeEBqEpJBimAKUqPw8+EAFW/ttqECJZ+FHiCu8zR2EdtIaQIhyKo1wlTO88"
    "RHdukfXnnLHd5eJ0t4GgmABDwL65o+ybO9FS9+OKn9v7Pjj8dAXVn1wboG0CNFpAEwaM7cJi2C/O"
    "FIz1/4TCoFhpIrErUIgCQMw/DZpAqBaMlIFKeCV8hvjMLJCWduAlGhd14xeItQDJH2DNRXyIBlSB"
    "6Gan55k9cJQLz1wCGCgKAQwBW4/u40Snh/dT7ZU/CX179fc+xvfteH/2X1MSnJkCufBnLcPje2Mi"
    "EMR5AYS5A3aOYWBPWvGjmRAbhiXBF5LX38aDxekCYnF+9aGIx2ekEGYFRC3AheYhGtqCxcrB6BPQ"
    "UDFYCdrxHN15hAuvv2LUX+OaRCGAAaNT99h69ABLXhCdCqW/bXu/iftPZR2A2iG/lsNvJSKgWfmV"
    "ttof5wtKvvrHYaKhVXj0NAlR1W+0A5dpAYqa4xCFIPCqkvYJMwgVGxSq3rcqAlshw5iZmBKF6sYx"
    "icNpha97HHnhCK9d6lGtL3+uq41yRweMo4tzbD92tLHzU6z/ZCTgMns/f+5oRwGqUPorKTW4aR+e"
    "2f4xExDSHAER8/pD8+i0IQDrGdiUoTfPYy9hGyCiYFODw/SfKNAVzroAx34A0SSgtlJh35+W7JNW"
    "YK3DKnMIao1DOLL/OPMz85xzybmj/jrXHAoBDBg7jh1heqGTOQDj/L+o+i+3+dPq74Ng65TF0bMV"
    "v3EECikdOLf949yAZApIKgyKj6iklT+aB5pUfntG2gvpwBLyBjTEDNQyD4xVglCLoqETMeLDJ9Th"
    "XPqcgsS+AiEpyDe+AhdMgvm5mqN7ZgoBDACFAAaMZ44eZK7rEaZQP5V5/qsVVH2LCMQhIKkVeBoO"
    "2jcZKKX6No8xuSfOEoydgmI7sFj9Zwu8a4LMGRlEKz83BRya4obWK8Alr390G6rEkF70CUj6zBQZ"
    "IIsUaGgzrkYMIKFvgA1EcaHgqK57HNp1lKvvvHogwzHOZBQCGCBmlzpsnT6C18oIoM8BGEkgOvx8"
    "IIh2jH+q5QNohoU2yT+arfz5BOHmMcT9g4h7jc5AiCLvaQhAtHH8NaHCWBAUdAQNlQIxCSi+U2Jk"
    "QFJlYBw9ooTZAr7OzIJoOoRjlTctQKxfoGJzAw7tPsHSQpcNm0pqyWqiEMAAsW/uBLtOzIZCnqkm"
    "x9/nCT9Nia+2Vv1+738U9nYr8DjrJ1/5474QJwpjx2IacDIRICT+WYhQwmvkmX+EJqJNJEDSHIEI"
    "aUqE1VyQSEwYknQ+VTATXFj9iWPFfMwRsOfO1UYqTmyqsThmjnY4fnieLdcUAlhNFAIYIJ6ZPsyx"
    "Ti/Z+ydL8e33+MfnErsC+zzVN1v5c7s/lvtmiT9K5vxbllEas/8kHfXaRAYkkUB6N7FpqCg4iRGD"
    "vIS4IYJoPjikbQ5I4yREaypxwa8QE4nqQCChSEgtPXi+4zmw6xhbrjl/1F/rmkIhgAGh62uenj7C"
    "Ui04plJab+7gO1WyT2Pz9wt/1BAkqf+iTbJP0gZSCbBkBABNfJ9UFdjQQ6wO1KQVaBDyqCFo0Cs0"
    "5A6rVNZIVH3IRtQmDwAJx+N5xZBgKDSKfgFpdwa2rkOha7C34SG11hzYO8stPU81VXrNrhYKAQwI"
    "xzodnp0+ZuE/+lZ5H/enaNX6Lyv1bUJ/EpuBtpKATNi9xnU8agVR7YZkDkij9sc1v/H1W1YgFqjD"
    "iUNC/r/lDmhWASCoMwdhHaYHmTi6tOpHB6QxR3D2oagELSHPFkxagYT3SpNCHEaMqXpEHAf2zjN3"
    "YolzLyhdglYLhQAGhO0zxzgwv9iK9dNS9adaaj8+VgPm2X3NKDDt8/w3JBCdfC7F+aNINra+teKK"
    "0Eztt3c1Lj9T/YMGIbEWwEggFg/Ziq0paahJDzZCSEaBWMpwSDwI5xnzBzKzRBqTpcKD1IFEwjAR"
    "8Tj1nJjzHN4/VwhgFVEIYEB46sg0c0uK6NTy1T+YBDGvX/3Kbb7zdl/Lsv6i8EenHy4s6a610mvu"
    "8EvOwSCXWRSgQcgWbPoI4TUZFCEpCBvrHd6ZyookjxQ0hFBpyAcIHYgarUCSeaBiBUVIJDRvSUYa"
    "xozjWejV7Ns7z3W3XDTqr3fNoBDAADDf7fLk4aN4Hzv2tlX/3LPf3+hDouCTZwDGkF4kBgk/3/T5"
    "S6upNkIfw3ESDf30WjzTLBIgTXWgaHyl30cQIwL2Yy5Y7vYrUp0gUcWP0QTTBKLNn//GoHOoNxPA"
    "NXkDsfGIC8lEqhao3Ldvgc5izYazBlYhe0ahEMAAcHB+kR0zs03lnm/s/WWFPZnwN6t+X2Zfrvpn"
    "qn4iAhpNoAnvRdWbRuiznICcBKLQR9GML0fHYEYNLX8AmE+gDsckZAH6+H7VkCgEauNKGwIQCdqC"
    "mQPRH1CF8KHNIoyDTCyE6Jxw6EiXYzNLXHJZqQ5cDRQCGACemZ7hWMe37Hz6Vvr+uH+c7JNX98XV"
    "vu0DyIW+LfiatACaCACkYy2CCE/j86DV0zBDox0QTPjGlx/DgtIijfj7nMT5gvF3xEChdRciTCeu"
    "UppwLCgKWYWaOQWTY9DIYXbBs3fvfCGAVUIhgFVGrcqTh2ZY7IKTGM5rOwBXWvkl1flLQxY0dn5s"
    "+Kmaqfoh5p+r/TEESMu+b8ggybjEKAF5OCA43drXFPMFSEq5ZmYClthDmBqksRWp4iQlHltEIRN4"
    "+2EXP7Sx/VUzYoik1mQU+lrYs6/D673iztwuQauGQgCrjOOdJZ46fHxZgk+LAHwc322pvnlpb5MH"
    "4JKQNyZAX6qvOlLrDo2qfa7mx9U9MwtyRE2BXMkPAi8xGpC7CSWl+kroIZi0fWkE38TXSKEOzkEn"
    "Sq0xhTh8eNrMdKhofASx2Ug85uKkI+fZs3+Jubmac84pf76ni3IHVxnPz8yyd7YDofsPrc2lAZ9W"
    "pGODX/OCnhWFP1f9MwLIV/22ir+C6h/QNAXJ3ACahQCRFCGIq34kgZgIJNqYCT7YBhJ9Dnh7PSUN"
    "0XIAakjyiW7DKtUPRCKIq7+m67HGIva7HcLRWc+hI0uFAFYB5Q6uMp48dJzjHe0T/GxLufyZ4y8r"
    "8Mmdes3ob5cJe9PgI/f8A20/QEK77j9Ck3iz7L3JRKBJFVbM+2+auoQkoaZOwEmMDgQtIJKENA5B"
    "EfDqTLtoaQBB6CW6GJuio2gGNCXGyvySZ9feDte9tgyfPl0UAlhFLPRqHj90HO+tm03K2fdZ8U6r"
    "r1/j7U/OwOjR71P9kwuuT/i1XwPI1f2w8uZS3p8E1H4tOgJB28zQ+hlNR9SyEMOLeXRAoq0PSCCT"
    "GsGFRKGUSBQTjCQGERti0GhitA0UvMILe5e4t+PZsKGkBZ8OCgGsIg7MLfLc9Dx5Lj8+W/nJNYEg"
    "2L7p5a+Z8Dfqf77KNwJvmgIs1wDisfwx248efcmFvHEQ9gt+9jK5OZC5FJN2AOY7IKj+PqQHh1Oz"
    "rkJZPb/JdmNotLWCLJOQmEpstomocOCIZ+ZEzaWFAE4LhQBWEU8eOsH0Qk0S/kzwVeMEn5PU9Pdn"
    "+2UefdF26C9G3VOMv9/WT+W/Aan9V7MZmuNgspm8B9JO/ok2fbTvyX5F9B54wowBCfth5fea9wjI"
    "VvU4oURcM69YM+EPPgObG9gccwjHFpSd+7pcenEZG3Y6KASwSqhVefzgCRa7UEmfwEcSSNX1/dN9"
    "VhL+POGnr9kHZAk+eajPHu11SSuzAJvWw+b1wiXnwKXnwoWbYNN64ax1DVV0esJsB47NK/uOw6FZ"
    "mOvA/JLJZSUm1JFZosmQdxqIRCBR1SCVKVmhUSszMZxvJtyIhnqEkEAkLh1Pw0rFU9ewfU+XN92q"
    "VFUJB75aFAJYJRxd6PLogVlyNV+1rfJLX7FP3tprJeGPAp9KemObL4A+4c81AB8Kf87fBDdsEe64"
    "Am69XLjuYjhvI5w1BeumTKDTzwfUHrpe6HTh2AK8MA1P74PH9yjbDtoxCDQmpGw+CRqChzCBSMM8"
    "AMUFIXZqFYHWmTiaA3kLcpJ2EGcStM2BxjkozrPzQI8T857zzylpwa8WhQBWCdum59g/200JPZJ5"
    "/GMtv4Zc/1TL3wrx5R18mpU/F/4UmMscf0qmAXhBHFx7EbzjBuHt1wvXb4FzXsF8psrZdtaUkcU1"
    "F8I7rofZjrDjMHz5Wfjqc8quaag1aATQVu2jBz82ESWQQxJ4wvE8JyAjMxQRF7SJbFiZRE+BmQHT"
    "s8reQ3UhgNNAIYBVwuMH55hbAscUSd2P4b5WN9+oxufmQLO6t9T+PuE3Z3nm6Y+deMPieM0F8N7b"
    "hffcIrzmwtW9vrM3wB1Xwu1XwAfeKPzNVvj0I7D7qAa/XqPaxzpBB9ZXAPBCM5UoIAb8fEYW7eSi"
    "WDAUCECz6kNR5rvK9r09br2utAl7tSgEsAo4sVTz2IE5C+3lVXvaJ/iZ2t+a2JM7+Fp5/o393zj2"
    "8ri+DfXYtE544CbhR+8Wbrp0sNcqAlecBz/+Zrj3tfDJbwt//Ywy37UQn9PGMollxS4s+pEE8o5A"
    "iRCaHOXMnEl5jsQCoqbAyKIDz+2tmV9UNp1V/ACvBoUAVgE7jy3y7HSnrf4vm+DbeP+bnIA8jh81"
    "ArJsPml77LMwn2KL5lXnCz91r/CeW82hN0xcfwn80oPw+quE3/872DWd0g+SnyIvDk7Ov8znkOcO"
    "2LVnt4Bo4ii56RDJwuHYP+M5cLTm2svLn/KrQblrq4Dv7J/l2KKnVcqbaQCSjexumnm2k3uigOfT"
    "fAxZxl94HvP877xS+Pg7hTdcObrVb+M6+L7Xw3Vb4N98UXhsd+4PiGiSDmJVso9PommQuQFSCpE2"
    "IUh7IZJBExk4sag8t6cQwKtFyaI4TSz2PI8emKeupfHqB5W/6defmwNBtffSaAFZtp9mNn6r8i+l"
    "xZqN/c4bhV97nxup8Oe47XL41ffBAzcHh5+2fPjp3C00KSli4MOjmQO21TT7PjvuNdvH4XH01PHM"
    "bs/ikr7qcz+TUQjgNLFvdolnDi0i0m7fJangJ2vkkdJqGs+/ZhpA4/Fv1/ZDngwrPHiz8E8fdFxz"
    "waivvo0rzoOff5eRAISko5jLT+7OIwl9PBb7B0ShT/u0jxtBOCMJcag49kwrh48XAng1KARwmnhk"
    "/zyH530I+/Ul+ZA7AJvQX4sQope/P+037/oTfAGK8K6bhF96l2PL2aO+8pVx8dnw8XfBu27OwoPQ"
    "cl7GfgWqTRQgkQKZwAdSrKNWoA0peGkeZxaE5/b6V3G2BYUATgOd2vPNPXMs1VG4myk9TcivLcyx"
    "xVY+xadB7ujLj5mw3Hml8PH7HBePqfBHXHw2fOx+uOu1koQ7CXpMD15h5Y8k55XMPGgmCUciUBxe"
    "hToQwlINW/d6ur1RX/nkoRDAaeDAbI+nDnVwybMv9If9UkVfX1uvlgaQSKKxl/P8fa/C9ZcIv/SA"
    "cOX5o77ql4fLzjUSuOESyy5MTYc0agGNVuBjrgBCrUHwM+0gEYE0RNB//PkDyuETxQx4pSgEcBp4"
    "ZP88B+fqNMKrv4ln9AFIqPZLYb88hZe2qr/M469w4SbhH3+X49bLxsPh93Jx4yXw0bfDRWc3JBCj"
    "AHH1z1f43Eeg0mgCOSnUmfMwOg5VhOlZ2FbMgFeMQgCvEku18s09Cyx1BZt305fbn8J5TUKPDd5q"
    "C/2yun5okn4U1lXCh+4R3nH9ZAl/xNuugw/dA+untIkMRC1AgwmQPcbrTqZBtPsjWWhbK7DXHEte"
    "eGqX0q1HfcWThUIArxJ7T3R5bP+ijdFqpfZKiwhU+xyBobw3Dwm2u/U0hODVBP+DbxSqCf2mROD9"
    "d8L9N0krLJiiAlm40JNrBdn7VGmGjId7A8kHECMFz+4v0YBXign9sxo9vrNvgUNzPhT3tMd1xWZZ"
    "os2KL1moT/tW+lZ1X7YyXr9F+Om3CWe/gmKeccTm9fCRt5pJ4H3j/bfLbmoZEglgfo9oAuQmgnn+"
    "m8rDRBgiTM/D03sKAbwSFAJ4FehE9b+Onv1+ez/a/JC3tu7v7tNu3tmk/irCpvXw4/cIN1wymap/"
    "P157EfzYW6yoKDkEaa/8iRjSfjsfoDELaOcHYO9fquHxnUqnRANeNgoBvArsOd7lyYNLLe+/JNU+"
    "r+BrCn7aKb25wGcFPtlnPHiz8O6b14bwR9x3AzxwS/QBaPIHxEKfXBNIeQHJbxAEX/sEH1JkQBG2"
    "7Vf2TBct4OVikARQA51RX+Ag8NCuBQ7O1rj+Ud2tjL9+J5/9rEQ3eEsTgBjv9yq85gLhQ3c7Nq6x"
    "blfrp+CH7jJtwKcZAbo8OkAj/C0SyDUB7XseXj86D0/uWlMEEHluIBgkAXhgaYC/fySYW/I8tGuB"
    "Xh0bdDTJPf1JP8sberpmtc/t4Kzib30FP/Qma+SxFnHtxfDBu2HDuqjuSzsykPbbwu9XIIGWNhBe"
    "73nhsV3WymyNYB5bTAeCYgK8Qmw7ssQzh7pU0tj9yfsf/4lriCH3/APLtQM7Fm3be14jvPe2taX6"
    "9+PBW+DNr41FQYZmiWtnQrYdg7oshNhKGAoVhdsPKdsPrhktIKuFXn0UAniFeGjXAscWlSTirTz/"
    "dh6/nsL2T4U+WcbfRZvhx9/sOPesUV/lYHH2BvjRe0KCUNaluNF125pAs+UZglkykbaTio4vwHde"
    "0JVbnBe0UAjgFeDgXM03dnVInn+i5z/+iyr+SUyCVviveRp3HrxZeNPVo77K4eCOK+G9t8VxYw0J"
    "5E7AJg9geQZhXnLcKj0ORPDITpieG/VVjj8KAbwCfGfvIi8c7YXhV9JK7ombLNvPkFpdhVfC6l97"
    "eN3Fwg/e6Zg6Q76RysH3vwFet6UZKtJ4/PvLiPuIgCwMmN7bmAoA+2aUx9aWM3AgOEP+3E4fiz3l"
    "yy8sstQNoq1Nam+M+4s2LkFWIIf+Vt7xfRsq+MCd1rb7TMJVF8APvNGiAydd9VvVhH0rfR4JoJ1a"
    "3OkJ33xe6XRHfZXjjUIALxPbp7s8tm8ppf5K37+T2flN7n9e+NuQQK3whquEf7DGYv4vF++6Ce66"
    "xrQgoNUnoMkLaHIEUghQlxNGdCpGonhmL+w4POorHG8UAngZ8Apf2rHA0QXfcv5Fu7/xCeQ2fz/6"
    "nX/2e889S/iRu4QLztBBt+dthA/eZY95aLQ/N2B5N6G+ZKG+VGKAmQX4+rOaTIyC5Rg0AayJW39g"
    "tsfXXly0rL6U9ru8yUe+38r+OwkhqMJ91wtvvfbMXP0j7n4N3H9TW/hTd+BsxW9nBrZNgSZBqO0P"
    "+PsXlH0zo77C08JAZWjQiUCLgzz5YeErLyyy55inkkzA+1f8tFydxOOfE0Godb/sXOGDbxLWn+EN"
    "bddV8IE3wpXnZw7BFbZ8CMoyUyBFBDTlCQDsmYFv7ZjodWiRvs7pq4lBE8DEl2UcW/T87QuL9HzT"
    "xWfFFT9P6SX0rl+mIZBsXCfwfXcIt1w26iscD9x0KfzD27OwIKRBwbFT0orOQPpMAZpJxR7oeXjo"
    "OZiZH/UVvmr0mFACgL7u8JOIb+3u8Oyhmoo+m19PRQL05fmT/oij6n/DFuH7Xy+4ib9Dq4f33QG3"
    "Xt44BHNHX0SroehJiMFr011JgGcPKt/cPrFawED/QgZNABPdo2l2yfPn2xZY7BK8/8H5pxkJrBDq"
    "i6ZBDPNpFvpTbPDmD90lXHbuqK9wvHDpufCP7rJR5jY6rN/Tb0Lcivv3VxDmzsDwOxZ78JVnJ7Y+"
    "YGJ9ADVWyDCxeHRfl6cP9mwCrq686gOtBJ/0POPt2PBDgu1677U2y69gOd5+Pdx7XUgRhr6cf0m3"
    "uj8xSLPXc1Lwal2Jtu5Xntgz6qt7VVhkgouBJlbvmu8qf75tgfklGocfy1f+PM7fIoJsP94Er3DJ"
    "2cKP3OXYXAbarohN6+GH74YtZ4P67DZCn3A38xIah6C2CSGLCsx14K+eVBYmrz51oH60QgAnwSN7"
    "l3hkbzdL9GlMgJVU/rzZZ2pykav+CohV+t151aivbrzx+ivhe++g8Y/0+QLyIp9WuvAK+QC5dvDI"
    "buWx3RP3JznRBDCRJsDskvKnTy8w18GafrRKe9tZgMtLeyEf6RXhFW7cAj945+Q2+BwWnFhY8ObL"
    "skKflbL/wvs1nxiUvbfJDzCSmF0UPv/4xPkCBhpKH/Sf4kQ2af7mrg6P7+/hZCVnX4ZWDkBbF8in"
    "+KrC5vXCD98lXHHeqK9uMnDpuVYyvHl925O8LBGotcnyyED2foBHd8E3nh/11b0iDNSRPhACEEmC"
    "sjDIkx8Eji54vrBtkU63WetPvurn/7eHYIY7kZ6/88a11+Nv0LjvxpAhmCUHRazoBMz6DLaTg5qf"
    "XejC5x9Xjk5OqfACtGRqVTFoDWDiXC5f2dHhyQO9JuzXZ9+vNLgz2formJeqcOV58CN3yZrr8Tdo"
    "bJgyLeA1Fy6v+Y9Y7g+QVqJQ/j6PRQS2HYAvbh311b1sDFSGBk0AC0xQNuCuYzWf39qh2zt1hV9S"
    "9tVCe4ZIAnmff1hfWbHPTZeO+uomEzdeYpOFNkw1mYEpPEhf/UDa6TcF2n0FurVpATuPjPrqXhI1"
    "E+4DGGhDw9VEz8N/e3qRF4966/eXbP+V23o3q0uf84+sIEXhu14nvO/2ovqfDr7nNrj/RtvPVfu8"
    "YCi9RuP8a0KE2mokisDuo/Bnj439KLGaAZvRgyaAgRYyrCYe39/ly9uXlqn4TZpv5uQLhT+5rZ+c"
    "gZEEPFx5nvDht0z+ZJ9RY9N6+Im3wDUXnqJYaFmocOVGIjkRfPEZ+PsXR311p8TAk+mGoQGMvQlw"
    "dMHzJ48vcnwRnOTqf1b2m+elZsk+qv0agf0xblwn/PibS7HPauHGS+En74VN/ZOFdDkJRMSqwJbf"
    "IOZpCBxfhD9+WDk8O+qrOyl6TDgBzDLmJoBX+MK2Dk/s72Ve/7y1V3znyu28IbdNmySgB29Z++29"
    "h4333GoVg3maRTQF8iSh/tW+nUOgTWRA4Im98NlHtelINF6oMRkaGAZNAMeAse7K9sT+Ll/Y2qH2"
    "YqEWjSt/M/KrX/BjVR8rPHoVbrscPvyW4vVfbWyYgp98C7zhyjBkNBzPSSBPFzY04dl8uEgk7Vrh"
    "C0/A3+8c9dWtiC4TTgAnGGMCODTn+eQjixydtz7/jd1PX4FPn8rfZ+9HeA+XnA0//TbhyvNHfXVr"
    "E5efBx/9bksUaoUGyRyDrdDgSmaCJg0B4Og8/Oe/U/YdG/XVLUMPW0QHhmGEAccyGajTUz79xCLP"
    "HKybGn/aDsD+Hn7LJ/qG48HhdNY64cfuEd7y2qL6DxJ3v9bGjW9clwm30EQFpM0DTaKQLCMMDyDw"
    "9D745LdgcbyWq3km3AfQBaYH/BmvGAr8zXNLfGl7l3ZFX1D/85l+yzSB8Lyv2k8Q3nebNfkYUNJW"
    "QYAA7389/MCd7cEiJ4sMQFT7tdU3MP22EDb84lbl80+0k4tGjGkGrEEPIxNw7AjgO3u6fPrJDp0u"
    "pOk+mq32fZV8rSq/SAqShZm88LZrhY+8VTir2P1DwYYp+PC91j9A+1R+VjINJJJANoY8Sx8GSxP+"
    "5LeUr49PrcA0E54JuAQcHfBnvCJsn6751KOLHJ0nFfs0jr/+Rh9x+k//b2mOeYXbLoePfrdw8eZR"
    "X92ZhYs2wz+5H26/glbr7zxJ6GTJQsu6DYfvfHoe/uM3lK0HRn11ABwBBlq7OIxEoPG4lcC+457f"
    "f3iBF4+qxfuzaT5AlvHX3m+IoNHt48p/zQXCx9/p1uw473HHay+CX34AXnex9RJcJuhkGoIoIm37"
    "P6UVB01AgBen4d9/WXlx9KnCR5hwDQDGhACm5z2feGSRbYd8u8AnNZ3IMvvifvIu5Y09mi40W86G"
    "n/lu4Y4rRn11ZzbuuNI0gUvP60s7bXn/dbntT14pKC3H4dP74Le/qhw8MdJL28cK+udqYhgEsI8R"
    "VwXOLHg+8egij+ztZTn+0bYPZkB/BEDzsl5D/CZM+IWfu094xw3F4zcOePv18AvvhEvOCZoAfVGA"
    "voIgiJmCYg1D+j1/Ag/vhN/825GRQBeTnYFiYASQ1S/vZoQDQmYWPJ94pMO3d9btxJ6k/vep+ys8"
    "5ok/XuHCTcL/8HbhXTctm/9bMEI8eAv84ruMBPonDtuTlU2E+DwVEQGxovAb2+E3v6IcGn668AIm"
    "OwPrBQDD0QD2MKLWYMcXlT96rMPDu3vEaT75ip+8wpm63wh7eE9e4KNw8WbhZ95euvqOKx68BX7x"
    "AUvI8pk90F75+1I70CxCEEw8mgajD22H3/2aDnu4yByBAAaJYRDAYYagyvSjW8Ofb+3w7V29zIG3"
    "PLTXH9NfabinqqmVF28W/sl9wntuKQM9xhmRBLYEc6C/qSis0EikP3Sobe3gK8/BH/29sjS8ypb9"
    "mBNwoBgGAcwBO4bwOS08tLPL118w4W+P6G57/lNnH816+EGK+Ss2x+/yc4WPvcNae5VEn/HHu2+B"
    "//FBuPqCYA5kJoHvMwtyNLUEkpGA/Q38xVPw1eeGdgnbMdkZKIZBAPPAU0P4nITdM56/2tal082m"
    "9GTZfZqF9UzY89AfSSOIM+dvvET4pw8K999YJH9SIMC7boJ//r2Wp5EPC0ncr+3VPg8ZtvMFFATm"
    "u/DpR4ZWM7CVIZjOw2pQvY0hRQK6NXxlR48jc6GsJ9j8sXefZvZ8u59f1tAzsb/w5muEX3m3486r"
    "ivBPIt5wFfyv74V3XE/KAYAVcgQytHxCGUmIWI7A3z478NNeAp4Zxv0ZKAFk3svHgZlhXNC+456n"
    "9tftgp48rXclf0C+8ocS0fWV8N5bhV9+QHjdxcM484JB4fpL4H/6HvjAnTaX0efNBDlJQxEhiwY0"
    "C0jt4dsvWjORAWIGeBIGGwEAGNZk+l2YTXPJoD9ox7TnxCK0A3R5957meWtyD3aoVrhos/CP3mgE"
    "UHL71wYuPhs+/k649mL4Tw/BwRNQ5T5gaPl2ck0hlodbCYiw/wQcnoVzzxrY6W4HhtKsbFgEMAM8"
    "DNw7yA9RhcNzSu3bDr6+ipAU2mt1ignHbr8cfvRu4Y1XFWffWsNZ6+CDb4JrL4Lf/ho8use+d5cp"
    "gEKj7sdj/TkDdW2FQwPEtxhSDc2wCKAGvgH8NDCwFpkiMOWWV/W1EkFof7OqgvewaR08cJPwA28Q"
    "Lj57SHelYCS4+zVw9YXwh9+Czz1h6nzlgvDLchIAEjuoWpPSCzYO7PQWga8zpGa6w5xS921g76A/"
    "5PqLHZvWxfROaQl6nuJr4T2L5998qfCxdzg+cm8R/jMFl55j9QP/y3vh9VeZFlBnFYKwcqagExtf"
    "fum5Azu1fZisDAUD1wBEUp71C5gWcO0gP+/GLY77r6/4m22e44v2pfrgza091N5iumdNwVVbrI7/"
    "3muFi0op7xmHKQf33QC3XgZf3AZffR6ePwSzHZsT4SQ0HBHTEC7aCO+8EX7wjQxywOtDmM9s4A5A"
    "WDbtcjDICi1+AvhtYP0gP6/nYesBzyN7lJ3TcGzBjm1cJ1y4Ga441yb1vG6LcE7p2V8QcKIDOw7D"
    "1gOw6yjMLJg2cPYGuPJ8uOsauH4LrKsGdgod4KeA/wxrkwCuBv4cuHUYn+sVFpagG+rEpxysn7Ju"
    "MgUFp4JXLO1XbbUfoNDneAL4hwxRAxiKKGRmwG7gvzIkAnACm8sKX/Aq4MTMxCHjswxR+GG4TkAw"
    "X8pnGEFxUEHBmGMX8EfD/tChEUDGaI8CfzrsCy0oGHN8jiFl/+UYtgYAluf8e1i5Y0FBga3+v8MI"
    "huiMggDAMp3+cESfXVAwbvgUlik7dAyVADLVpgf8JlbyWFBwJuMZTCO2IUVDzj8fugaQXeBW4N8x"
    "xrMDCwoGjC4mA0/A8IUfRmcCRPwB8NcjPoeCglHhy8AnRnkCIyGAjOmOAL/BmMwOKCgYIvYBvw4c"
    "gtGs/jB6DQDgS8C/wfwCBQVnAmrgtzANYKQYGQFkjOcxh+AXRn0zCgqGhM9jtn8PRrf6w5BqAU6F"
    "rE7gLqwI4sZRn1NBwQDxLPAhQsnvKIUfxsMEiHgY+FXGbJpwQcEqYgb7Gx9avf9LYeQE0MeAfwL8"
    "nwx4JHJBwQjQAf4l8MfxwKhXfxgDAoDWjegC/xr4jwx4KmpBwZDx+9jf9sjt/hzjcRYBmT/gMuD/"
    "An5o1OdUULAK+BTwC4Qq2HERfhgTDWAF7Ad+BauPLiiYZHwW+1seyxL4sSKAPmbcCXycQgIFk4vP"
    "Yn/DO+OBcVr9YcwIAJbdoBexG/iZUZ9XQcErRBT+NOBj3IQfxpAAYEUS+BjwyVGfV0HBy4BiNv/P"
    "MebCD2NKALDshu0BfhHrKFxChAXjiiXgPwA/zxir/TnG98wCtD2+9WzMm/rLwPmjPreCggxHsTDf"
    "vwJOxIPjLPwwAQQAy0hgCvhB4F8AN4363AoKgG1Yht+fkPW3GHfhhwkhgIg+Irgb+DXgvcBwurYX"
    "FLRRY3Mufo2spdckCH4611GfwCtFHwlcAvws8FHg8lGfW8EZhQPAvwX+PaGmHyZL+GECCQBWNAnu"
    "A/5ZeFw36vMrWNPoYl2sfgPrZZGm+E6a8MOEEkBEHxFsAX4E0whuHvW5FaxJxD6Wf4B1swImU/DT"
    "uY/6BE4XfSQAcDvwEayO4OpRn1/BmsB+rI39sk7Wkyz8sAYIIKKPCBzWYOQjwPcC14z6/AomEvuw"
    "KVa/h82ySG3rJl3w03WM+gRWG31EsA64Dfgg8H7gBqCMCy04FZaA57Ahtp/BRtktxRfXiuCn6xn1"
    "CQwCK5gFYObA2zGN4F4sanDWqM+1YCzQAfYC38DCel/CJlm3/pDWmvDDGiWAHCuQwQaMDO4Gvis8"
    "XgtcAKwf9fkWDAVLWHuu7Vj8/htYm64X6Es1X4tC37q+UZ/AsHASrcBhKcXXAHdg0YMbgNdhGsJm"
    "YCMltDipWAIWgXnMnt8BPIVl7j2ODeWcwRJ6Wljrgp+uc9QnMAqchAwiNmI1BxcBV4Xt8rBdFLYL"
    "w7YJy0NYh2UjToXHuBWsHups64XHbnicx8Jy01hO/oGw7cNU+T3AYWAuvHdFnClC37rmUZ/AuOAl"
    "SAHsXq3HTIj1mNBvAs7DCOPs8HwT5lvYGN63EdM0zsIIYirsC2Zj5s9P9dmbGOPqzT54TNBOdVMV"
    "W5174fryn9GwXwML2Eq+QLOazwOzYTuBCfYSpr53w/tOiTNR2FdCuQsvgZdBDK8GuXbgeGnBlvAz"
    "k/J9KSa8L3XzPFkmHSuo4qeLIuinRrk7A8aACOSMQRHggoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKC"
    "goKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKC"
    "goI1hf8fzNMZ5wt+tIUAAAAASUVORK5CYII="
)

_VISUAL_STUDIO_CODE_PNG_B64 = (
    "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"
)

_HEX_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAQAAAAEACAYAAABccqhmAAAAGnRFWHRDb21tZW50AFgtSGV4LU1hbmFnZWQ9dHJ1"
    "Zek9i0MAAIAASURBVHja7f13lFzXdSaOfufcULmqc0CjkYhEECCYM0gwSSQAEoFgVLAtDe0Zjyxp1vvZ8xut9976"
    "rRk/J1m2JVnBpmRZYhQDABLMERAJgCRIAmAESYDIjc6pct17z3l/3FA3VlWDaBAA66zV6EZXd3XVvWfvs/e3v/1t"
    "oL7qq77qq77qq77qq77qq77qq77qq77qq77qq77qq77qq77qq77qq77qq77qq77qq77qq77qq77qq77qq77qq77q"
    "q77qq77qq77qq77qq77qq77qq77qq77qq77qq77qq77qq77qq77qq77qq77qq76+wEXql+C4XY/6tTyxi39Bv1vf"
    "8Kf5e671cV43+pPKGZAajZvXncOXxwGQ4/y9+kl/6kYG/Dh/r+4ATpH3RHy+JlUet/5PCIH5Yf5fEARIkgRRFCEI"
    "AqGUmo9PfLdyPqm/U+vP1vJz1X7mRD7OOQfnHIwxzhiDpmlgjJmPcdfP8woG7fc1r2D8vO4ATu73EWTwDuMnhBBK"
    "KeLxOIlGoySRSJBoLEoICJVlGZRSoqoqFEVBsVjkhUIBpVKJqKrK0+PjyOXzzGfD1HPLE3u/7Z9pOByGIAhEEAQu"
    "ihJEUSCCIIBSCgBc0zQAYIqi8GKxyBVF4YqicMNx+N1LXqPDqDuAk8jwic/XRJZl0tzcTFpbW2k0GqXFYpEMDAzw"
    "w4cPawAYAA2Ayn2OIUIIBUBtzyc2NzXJ5553ntzR0SElEglBFEVKCCHuX6/8fw77f50nXHl/cXBrq7lPwcDHufF9"
    "29fl59S/5uU/VH4u6/e5+ZPmD+q/Yz6H+3Hrb/g9X/l9cs6t33G/Vm48p+9rMn/G+AZjjJVKipbNZpT+/v7SwYMH"
    "SwBUm+EyzjmDX0gHiAAEADQSDguxeJxIksRVVWX5fJ7l83muaRq3PddEnELdAXwBhu9r9I2NjXTatGlCKBSie/d+"
    "xoeGBhUAJXNjEEKkCy+8MHnVVVclZ82a1ZpIJFpFUUyGQqEOSmkz5zxMCIkTQpoIIUnOeYQxJnDOQyCIgCMKIMw5"
    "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"
)

_ARTCRAFT_PNG_B64 = (
    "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"
)

_HANDY_PNG_B64 = (
    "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"
    "rkJggg=="
)

_HELIUM_PNG_B64 = (
    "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"
    "TkSuQmCC"
)

_RUSTDESK_PNG_B64 = (
    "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"
)

BUILTIN_ICONS: dict[str, tuple[bytes, str]] = {
    "jetbrains-toolbox.svg": (_JETBRAINS_TOOLBOX_SVG, ".svg"),
    "grub-btrfs.svg": (_GRUB_BTRFS_SVG, ".svg"),
    "snapper.svg": (_SNAPPER_SVG, ".svg"),
    "app-installer.svg": (_APP_INSTALLER_SVG, ".svg"),
    "kdrive.png": (base64.b64decode(_KDRIVE_PNG_B64), ".png"),
    "github-copilot.png": (base64.b64decode(_GITHUB_COPILOT_PNG_B64), ".png"),
    "opencode.png": (base64.b64decode(_OPENCODE_PNG_B64), ".png"),
    "antigravity.png": (base64.b64decode(_ANTIGRAVITY_PNG_B64), ".png"),
    "visual-studio-code.png": (base64.b64decode(_VISUAL_STUDIO_CODE_PNG_B64), ".png"),
    "helium.png": (base64.b64decode(_HELIUM_PNG_B64), ".png"),
    "handy.png": (base64.b64decode(_HANDY_PNG_B64), ".png"),
    "hex.png": (base64.b64decode(_HEX_PNG_B64), ".png"),
    "artcraft.png": (base64.b64decode(_ARTCRAFT_PNG_B64), ".png"),
    "brave-origin.svg": (_BRAVE_ORIGIN_SVG, ".svg"),
    "rustdesk.png": (base64.b64decode(_RUSTDESK_PNG_B64), ".png"),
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
    install_kind: str = "package"  # "package" | "git_make_system" | "system_package" | "shell_script"
    fallback_url: str = ""
    builtin: bool = False
    extra_desktop_keys: dict[str, str] = field(default_factory=dict)
    shell_env: dict[str, str] = field(default_factory=dict)
    requires_root: bool = False
    system_deps: tuple[str, ...] = field(default_factory=tuple)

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
            shell_env=dict(data.get("shell_env", {})),
            requires_root=bool(data.get("requires_root", False)),
            system_deps=tuple(data.get("system_deps") or ()),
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
                "Cliente oficial de sincronización en la nube de Infomaniak kDrive"
            ),
            category="Productividad",
            desktop_category="Office",
            icon="kdrive.png",
            binary_name="kdrive",
            desktop_id="kdrive.desktop",
            startup_wm_class="kDrive",
            resolver_hint="infomaniak_kdrive",
            builtin=True,
        ),
        # Ocultos temporalmente porque se instalan con otra aplicación:
        # AppEntry(
        #     id="grub-btrfs",
        #     name="grub-btrfs",
        #     url="https://github.com/Antynea/grub-btrfs.git",
        #     description=(
        #         "Integra instantáneas Btrfs en el menú de arranque GRUB y activa el demonio "
        #         "grub-btrfsd. Genérico para Debian, Fedora, Arch y openSUSE."
        #     ),
        #     category="Sistema",
        #     desktop_category="System",
        #     icon="grub-btrfs.svg",
        #     binary_name="grub-btrfsd",
        #     desktop_id="grub-btrfs.desktop",
        #     install_kind="git_make_system",
        #     extra_desktop_keys={"Terminal": "true"},
        #     builtin=True,
        # ),
        # AppEntry(
        #     id="snapper",
        #     name="Snapper",
        #     url="http://snapper.io/",
        #     description=(
        #         "Herramienta de gestión de instantáneas Btrfs y LVM con soporte para "
        #         "Debian, Fedora, Arch y derivados."
        #     ),
        #     category="Sistema",
        #     desktop_category="System",
        #     icon="snapper.svg",
        #     binary_name="snapper",
        #     desktop_id="snapper.desktop",
        #     install_kind="system_package",
        #     extra_desktop_keys={"Terminal": "true"},
        #     builtin=True,
        # ),
        AppEntry(
            id="github-copilot",
            name="GitHub Copilot",
            url="https://gh.io/copilot-app-linux",
            fallback_url="https://github.com/github/app/releases/latest/download/GitHub-Copilot-linux-x64.AppImage",
            description=(
                "Aplicación de escritorio de GitHub Copilot para Linux "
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
        AppEntry(
            id="handy",
            name="Handy",
            url="https://github.com/cjpais/Handy/releases/latest",
            description="Dictado de voz para el escritorio.",
            category="Productividad",
            desktop_category="Utility",
            binary_name="handy",
            desktop_id="handy.desktop",
            startup_wm_class="handy",
            resolver_hint="handy_appimage",
            icon="handy.png",
            builtin=True,
            system_deps=("wl-clipboard",),
        ),
        AppEntry(
            id="hex",
            name="Hex",
            url="https://anoma.ly/hex/install-linux.sh",
            description=(
                "Dictado por voz local de Anomaly para el escritorio "
                ),
            category="Productividad",
            desktop_category="Office",
            icon="hex.png",
            binary_name="hex",
            desktop_id="anomaly.hex.desktop",
            startup_wm_class="anomaly.hex",
            install_kind="shell_script",
            builtin=True,
            system_deps=("wl-clipboard",),
        ),
        AppEntry(
            id="helium",
            name="Helium",
            url="https://github.com/imputnet/helium-linux/releases/latest",
            description="Navegador web Helium para Linux.",
            category="Internet",
            desktop_category="Network",
            icon="helium.png",
            binary_name="helium",
            desktop_id="helium.desktop",
            startup_wm_class="helium",
            resolver_hint="helium_appimage",
            builtin=True,
        ),
        AppEntry(
            id="brave-origin",
            name="Brave Origin",
            url="https://dl.brave.com/install.sh",
            description="Navegador web Brave Origin centrado en privacidad y rendimiento",
            category="Internet",
            desktop_category="Network",
            icon="brave-origin.svg",
            binary_name="brave-origin",
            desktop_id="brave-origin.desktop",
            startup_wm_class="Brave-origin",
            install_kind="shell_script",
            builtin=True,
            shell_env={"FLAVOR": "origin"},
            requires_root=True,
        ),
        AppEntry(
            id="artcraft",
            name="ArtCraft Launcher",
            url="https://github.com/storytold/craft-launcher/releases/latest",
            fallback_url=(
                "https://github.com/storytold/craft-launcher/releases/download/"
                "v0.21.2/artcraft-launcher-0.21.2-linux-x86_64.AppImage"
            ),
            description=(
                "Lanzador oficial de la suite creativa Craft (PhotoCraft, LightCraft, "
                "FilmCraft, DesignCraft y más)"
            ),
            category="Productividad",
            desktop_category="Office",
            icon="artcraft.png",
            binary_name="artcraft-launcher",
            desktop_id="ai.storyteller.artcraft-launcher.desktop",
            startup_wm_class="ai.storyteller.artcraft-launcher",
            resolver_hint="artcraft_appimage",
            builtin=True,
        ),
        AppEntry(
            id="rustdesk",
            name="RustDesk",
            url="https://github.com/rustdesk/rustdesk/releases/latest",
            fallback_url=(
                "https://github.com/rustdesk/rustdesk/releases/download/"
                "1.5.5/rustdesk-1.5.5-x86_64.AppImage"
            ),
            description="Escritorio remoto y acceso remoto de código abierto.",
            category="Internet",
            desktop_category="Network",
            icon="rustdesk.png",
            binary_name="rustdesk",
            desktop_id="rustdesk.desktop",
            startup_wm_class="rustdesk",
            resolver_hint="rustdesk_appimage",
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
    if lower.endswith((".asc", ".sig", ".zsync", ".sha256", ".sha512")):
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

    if resolver_hint == "helium_appimage":
        if platform.machine().lower() not in ("x86_64", "amd64"):
            raise ResolutionError("Este AppImage de Helium requiere una arquitectura x86_64.")
        client_helium = session or requests.Session()
        try:
            response = client_helium.get(
                "https://api.github.com/repos/imputnet/helium-linux/releases/latest",
                headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
                timeout=timeout,
            )
            response.raise_for_status()
            release = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise ResolutionError(f"No se pudo consultar la última versión de Helium: {exc}") from exc
        for asset in release.get("assets", []):
            name = str(asset.get("name") or "")
            match = re.fullmatch(r"helium-([0-9][0-9.]*)-x86_64[.]AppImage", name, re.IGNORECASE)
            url = str(asset.get("browser_download_url") or "")
            if match and url:
                return ResolvedDownload(
                    url=url,
                    filename=name,
                    version=str(release.get("tag_name") or match.group(1)),
                    package_kind="appimage",
                )
        raise ResolutionError("La última versión de Helium no ofrece un AppImage x86_64.")

    if resolver_hint == "handy_appimage":
        client_handy = session or requests.Session()
        api_url = "https://api.github.com/repos/cjpais/Handy/releases/latest"
        try:
            response = client_handy.get(
                api_url,
                headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
                timeout=timeout,
            )
            response.raise_for_status()
            release = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise ResolutionError(f"No se pudo consultar la última versión de Handy: {exc}") from exc
        arch = "aarch64" if _is_arm64() else "amd64"
        for asset in release.get("assets", []):
            name = str(asset.get("name") or "")
            if re.fullmatch(rf"Handy_[0-9][0-9A-Za-z.+_-]*_{arch}\.AppImage", name, re.IGNORECASE):
                url = str(asset.get("browser_download_url") or "")
                if url:
                    return ResolvedDownload(
                        url=url,
                        filename=name,
                        version=str(release.get("tag_name") or "").lstrip("v"),
                        package_kind="appimage",
                    )
        raise ResolutionError(f"La última versión de Handy no ofrece un AppImage para {arch}.")

    # Resolver específico para ArtCraft Launcher AppImage (última release de GitHub)
    if resolver_hint == "artcraft_appimage":
        client_gh = session or requests.Session()
        try:
            latest = _resolve_github_release_asset(source_url, client=client_gh, timeout=timeout)
        except Exception:
            latest = None
        if latest is not None and latest.filename.lower().endswith(".appimage"):
            return latest

        arch = "aarch64" if _is_arm64() else "x86_64"
        if fallback_url and arch in fallback_url.lower():
            fb = fallback_url
        else:
            fb = (
                "https://github.com/storytold/craft-launcher/releases/download/"
                f"v0.21.2/artcraft-launcher-0.21.2-linux-{arch}.AppImage"
            )
        fname = _filename_from_url(fb) or f"artcraft-launcher-linux-{arch}.AppImage"
        ver_m = re.search(r"-(\d+\.\d+[\d.]*)-linux-", fname)
        return ResolvedDownload(
            url=fb,
            filename=fname,
            version=ver_m.group(1) if ver_m else "",
            package_kind="appimage",
        )

    # Resolver específico para RustDesk AppImage (última release de GitHub)
    if resolver_hint == "rustdesk_appimage":
        client_rd = session or requests.Session()
        arch = "aarch64" if _is_arm64() else "x86_64"
        api_url = "https://api.github.com/repos/rustdesk/rustdesk/releases/latest"
        try:
            response = client_rd.get(
                api_url,
                headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
                timeout=timeout,
            )
            response.raise_for_status()
            release = response.json()
            tag = str(release.get("tag_name") or "").lstrip("v")
            for asset in release.get("assets", []):
                name = str(asset.get("name") or "")
                url = str(asset.get("browser_download_url") or "")
                match = re.fullmatch(
                    rf"rustdesk-([0-9][0-9A-Za-z.+_-]*)-{re.escape(arch)}\.AppImage",
                    name,
                    re.IGNORECASE,
                )
                if match and url:
                    return ResolvedDownload(
                        url=url,
                        filename=name,
                        version=tag or match.group(1),
                        package_kind="appimage",
                    )
        except (requests.RequestException, ValueError):
            pass
        if fallback_url and arch in fallback_url.lower():
            fname = _filename_from_url(fallback_url) or f"rustdesk-{arch}.AppImage"
            ver_m = re.search(r"rustdesk-([0-9][0-9A-Za-z.+_-]*)-", fname)
            return ResolvedDownload(
                url=fallback_url,
                filename=fname,
                version=ver_m.group(1) if ver_m else "",
                package_kind="appimage",
            )
        raise ResolutionError(f"La última versión de RustDesk no ofrece un AppImage para {arch}.")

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


def is_menu_entry_enabled(status: AppStatus) -> bool:
    """Indica si la aplicación tiene actualmente una entrada en el menú de inicio."""
    if status.state == "managed" and status.installed is not None:
        desktop_file = status.installed.desktop_file
        return bool(desktop_file) and Path(desktop_file).is_file()
    if status.state == "system":
        desktop_file = status.system_desktop_file
        return bool(desktop_file) and Path(desktop_file).is_file()
    return False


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


def build_system_deps_script(packages: tuple[str, ...], distro: DistroProfile) -> str:
    """Genera un script para instalar paquetes adicionales con el gestor del sistema."""
    pkgs = " ".join(shlex.quote(pkg) for pkg in packages)
    lines = ["#!/usr/bin/env bash", "set -euo pipefail"]
    if distro.family == "debian":
        lines.extend([
            "apt-get update",
            f"DEBIAN_FRONTEND=noninteractive apt-get install -y {pkgs}",
        ])
    elif distro.family == "fedora":
        lines.append(f"dnf install -y {pkgs}")
    elif distro.family == "arch":
        lines.append(f"pacman -S --noconfirm --needed {pkgs}")
    elif distro.family == "suse":
        lines.append(f"zypper --non-interactive install {pkgs}")
    else:
        raise RuntimeError(
            f"Distribución '{distro.pretty_name}' no soportada para instalar dependencias."
        )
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
    add_to_menu: bool = True,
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

    if not add_to_menu and desktop_file is not None:
        if desktop_file.is_symlink() or desktop_file.is_file():
            desktop_file.unlink()
        desktop_file = None
        refresh_system_menu_caches(paths)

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

    def _request_admin_permissions(
        self,
        app: AppEntry,
        report: Callable[[str, int | None], None],
    ) -> None:
        """Solicita permisos de administrador mediante pkexec antes de instalar cualquier app."""
        if os.geteuid() == 0:
            return
        if not shutil.which("pkexec"):
            raise InstallError(
                "No se encontró 'pkexec' para solicitar permisos de administrador."
            )
        report(f"Solicitando permisos de administrador para instalar {app.name}...", None)
        true_cmd = shutil.which("true") or "true"
        proc = subprocess.run(
            ["pkexec", true_cmd],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "permiso denegado").strip()
            raise InstallError(
                f"No se concedieron permisos de administrador para instalar {app.name}: {detail}"
            )

    def _install_system_deps(
        self,
        app: AppEntry,
        report: Callable[[str, int | None], None],
    ) -> None:
        """Instala paquetes del sistema necesarios para la aplicación (p. ej. wl-clipboard)."""
        if not app.system_deps:
            return
        dep_binary = {"wl-clipboard": "wl-copy"}
        missing = [
            dep
            for dep in app.system_deps
            if dep_binary.get(dep) and not shutil.which(dep_binary[dep])
        ]
        if not missing:
            return
        report(f"Instalando dependencias de {app.name}: {', '.join(missing)}...", None)
        distro = detect_distro()
        try:
            script = build_system_deps_script(tuple(missing), distro)
        except RuntimeError as exc:
            raise InstallError(str(exc)) from exc
        _run_privileged_script(script)

    def install(
        self,
        app: AppEntry,
        progress: ProgressCallback | None = None,
        session: requests.Session | None = None,
        add_to_menu: bool = True,
    ) -> InstalledApp:
        def report(msg: str, pct: int | None = None) -> None:
            if progress is not None:
                progress(msg, pct)

        self._request_admin_permissions(app, report)
        self._install_system_deps(app, report)

        if app.install_kind == "git_make_system":
            return self._install_git_make_system(app, report=report, add_to_menu=add_to_menu)
        if app.install_kind == "system_package":
            return self._install_system_package(app, report=report, add_to_menu=add_to_menu)
        if app.install_kind == "shell_script":
            return self._install_shell_script(
                app, report=report, add_to_menu=add_to_menu, session=session
            )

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
                    add_to_menu=add_to_menu,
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
                if add_to_menu:
                    report(f"{app.name} integrado en el sistema con Gear Lever.", 100)
                else:
                    report(f"{app.name} instalado con Gear Lever (sin entrada en el menú).", 100)
                return record

            install_dir = self.paths.apps_dir / app.id
            report(f"Instalando en {install_dir}...", None)
            _unpack_package(download_path, resolved, install_dir)

            exec_path = _locate_executable(install_dir, app)
            desktop_res: DesktopIntegrationResult | None = None
            if add_to_menu:
                report("Integrando en el menú de inicio...", None)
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
                desktop_file=str(desktop_res.desktop_file) if desktop_res else "",
                icon_file=str(desktop_res.icon_file) if desktop_res and desktop_res.icon_file else "",
                bin_symlink=str(desktop_res.bin_symlink) if desktop_res and desktop_res.bin_symlink else "",
                installed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            )
            self.registry.put(record)
            if add_to_menu:
                report(f"{app.name} instalado e integrado en el menú de inicio.", 100)
            else:
                report(f"{app.name} instalado sin entrada en el menú de inicio.", 100)
            return record
        finally:
            if not is_appimage and download_path.exists():
                download_path.unlink()

    def _install_git_make_system(
        self,
        app: AppEntry,
        report: Callable[[str, int | None], None],
        add_to_menu: bool = True,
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

        desktop_res: DesktopIntegrationResult | None = None
        if add_to_menu:
            report("Integrando en el menú de inicio...", None)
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
            desktop_file=str(desktop_res.desktop_file) if desktop_res else "",
            icon_file=str(desktop_res.icon_file) if desktop_res and desktop_res.icon_file else "",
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
        add_to_menu: bool = True,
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

        desktop_res: DesktopIntegrationResult | None = None
        if add_to_menu:
            report("Integrando en el menú de inicio...", None)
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
            desktop_file=str(desktop_res.desktop_file) if desktop_res else "",
            icon_file=str(desktop_res.icon_file) if desktop_res and desktop_res.icon_file else "",
            bin_symlink="",
            installed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        self.registry.put(record)
        report(f"{app.name} instalado e integrado correctamente.", 100)
        return record

    def _run_shell_installer(
        self,
        app: AppEntry,
        report: Callable[[str, int | None], None],
        action: str = "install",
        session: requests.Session | None = None,
    ) -> str:
        """Descarga el instalador oficial de la app y lo ejecuta como el usuario actual."""
        if not shutil.which("sh"):
            raise InstallError("No se encontró 'sh' para ejecutar el instalador oficial.")
        if app.id == "hex" and action == "install":
            # Hex rechaza instalar en directorios con permisos de escritura para grupo u otros
            # (~/.local/bin, ~/.local/share/applications, ~/.config/autostart y ~/.config/systemd/user).
            config_home = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
            hex_dirs = (
                self.paths.bin_dir,
                self.paths.applications_dir,
                self.paths.applications_dir.parent,
                config_home / "autostart",
                config_home / "systemd" / "user",
            )
            for target_dir in hex_dirs:
                target_dir.mkdir(parents=True, exist_ok=True)
                dir_mode = target_dir.stat().st_mode
                if dir_mode & (stat.S_IWGRP | stat.S_IWOTH):
                    target_dir.chmod(stat.S_IMODE(dir_mode) & ~(stat.S_IWGRP | stat.S_IWOTH))
            # Descargar por separado evita que sh oculte un fallo de descarga.
            self.paths.cache_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="hex-install-", dir=self.paths.cache_dir) as tmp:
                script_path = Path(tmp) / "install.sh"
                report("Descargando el instalador oficial de Hex...", None)
                try:
                    _download_file(app.url, script_path, session=session)
                except requests.RequestException as exc:
                    raise InstallError(f"No se pudo descargar el instalador de Hex: {exc}") from exc
                report("Ejecutando el instalador oficial de Hex...", None)
                env = os.environ.copy()
                env.update(app.shell_env)
                proc = subprocess.run(
                    ["sh", str(script_path)],
                    capture_output=True,
                    text=True,
                    check=False,
                    env=env,
                )
        elif action == "install":
            if not shutil.which("curl"):
                raise InstallError("No se encontró 'curl' para ejecutar el instalador oficial.")
            report(f"Ejecutando el instalador oficial de {app.name}...", None)
            env = os.environ.copy()
            env.update(app.shell_env)
            shell_cmd = f"curl -fsSL {shlex.quote(app.url)} | sh"
            if app.requires_root and os.geteuid() != 0:
                if not shutil.which("pkexec"):
                    raise InstallError("No se encontró 'pkexec' para solicitar permisos de administrador.")
                env_args = [f"{k}={v}" for k, v in app.shell_env.items()]
                cmd = ["pkexec", "env", *env_args, "sh", "-c", shell_cmd]
            else:
                cmd = ["sh", "-c", shell_cmd]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=False,
                env=env,
            )
        else:
            self.paths.cache_dir.mkdir(parents=True, exist_ok=True)
            script_path = self.paths.cache_dir / f"{app.id}-install.sh"
            try:
                report(f"Descargando el instalador oficial de {app.name}...", 0)
                _download_file(app.url, script_path, session=session)
                report(f"Ejecutando el instalador oficial de {app.name}...", None)
                proc = subprocess.run(
                    ["sh", str(script_path), action],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            finally:
                if script_path.exists():
                    script_path.unlink()
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or f"código {proc.returncode}").strip()
            raise InstallError(f"El instalador de {app.name} falló: {detail}")
        return (proc.stdout or "").strip()

    def _shell_script_exec_path(self, app: AppEntry) -> Path | None:
        """Localiza el ejecutable que deja el instalador oficial de la app."""
        binary = app.binary_name or app.id
        local_binary = self.paths.bin_dir / binary
        if local_binary.exists():
            return local_binary
        found = shutil.which(binary)
        return Path(found) if found else None

    def _install_shell_script(
        self,
        app: AppEntry,
        report: Callable[[str, int | None], None],
        add_to_menu: bool = True,
        session: requests.Session | None = None,
    ) -> InstalledApp:
        """Instala la app con su script oficial, que gestiona menú, icono y autostart."""
        output = self._run_shell_installer(app, report, action="install", session=session)
        exec_path = self._shell_script_exec_path(app)
        if exec_path is None:
            raise InstallError(
                f"El instalador de {app.name} terminó pero no se encontró el ejecutable "
                f"'{app.binary_name or app.id}'."
            )

        version = ""
        version_match = re.search(
            rf"{re.escape(app.name)}\s+([0-9][0-9A-Za-z.+_-]*)", output
        )
        if version_match:
            version = version_match.group(1)

        install_dir = self.paths.apps_dir / app.id
        install_dir.mkdir(parents=True, exist_ok=True)
        desktop_file = self.paths.applications_dir / _desktop_filename(app)
        if not add_to_menu and desktop_file.is_file():
            # El instalador oficial siempre crea la entrada; respetamos la preferencia.
            remove_desktop_integration(
                self.paths,
                desktop_file=desktop_file,
                icon_file=None,
                bin_symlink=None,
            )
        record = InstalledApp(
            app_id=app.id,
            name=app.name,
            version=version,
            source_url=app.url,
            resolved_url=app.url,
            install_dir=str(install_dir),
            exec_path=str(exec_path),
            desktop_file=str(desktop_file) if add_to_menu and desktop_file.is_file() else "",
            icon_file="",
            bin_symlink="",
            installed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        self.registry.put(record)
        if add_to_menu:
            report(f"{app.name} instalado e integrado en el menú de inicio.", 100)
        else:
            report(f"{app.name} instalado sin entrada en el menú de inicio.", 100)
        return record

    def set_menu_entry(
        self,
        app: AppEntry,
        enabled: bool,
        progress: ProgressCallback | None = None,
    ) -> None:
        """Añade o quita la entrada de la aplicación en el menú de inicio del sistema."""
        def report(msg: str, pct: int | None = None) -> None:
            if progress is not None:
                progress(msg, pct)

        status = self.get_status(app)

        if status.state == "managed" and status.installed is not None:
            record = status.installed
            if enabled:
                if record.desktop_file and Path(record.desktop_file).is_file():
                    return
                exec_path = Path(record.exec_path)
                if not exec_path.exists():
                    raise InstallError(
                        f"No se encontró el ejecutable de {app.name} para añadirlo al menú de inicio."
                    )
                install_dir = Path(record.install_dir) if record.install_dir else self.paths.apps_dir / app.id
                report(f"Añadiendo {app.name} al menú de inicio...", None)
                integration = integrate_desktop_entry(
                    self.paths,
                    app=app,
                    exec_path=exec_path,
                    install_dir=install_dir,
                    create_symlink=False,
                )
                record.desktop_file = str(integration.desktop_file)
                if integration.icon_file is not None:
                    record.icon_file = str(integration.icon_file)
                self.registry.put(record)
                report(f"{app.name} añadido al menú de inicio.", 100)
            else:
                report(f"Quitando {app.name} del menú de inicio...", None)
                remove_desktop_integration(
                    self.paths,
                    desktop_file=Path(record.desktop_file) if record.desktop_file else None,
                    icon_file=None,
                    bin_symlink=None,
                )
                record.desktop_file = ""
                self.registry.put(record)
                report(f"{app.name} quitado del menú de inicio.", 100)
            return

        if status.state == "system":
            if enabled:
                if status.system_desktop_file and Path(status.system_desktop_file).is_file():
                    return
                if not status.system_exec_path:
                    raise InstallError(
                        f"No se encontró el ejecutable de {app.name} para añadirlo al menú de inicio."
                    )
                exec_path = Path(status.system_exec_path)
                if not exec_path.exists():
                    raise InstallError(
                        f"No se encontró el ejecutable de {app.name} para añadirlo al menú de inicio."
                    )
                install_dir = self.paths.apps_dir / app.id
                install_dir.mkdir(parents=True, exist_ok=True)
                report(f"Añadiendo {app.name} al menú de inicio...", None)
                integrate_desktop_entry(
                    self.paths,
                    app=app,
                    exec_path=exec_path,
                    install_dir=install_dir,
                    create_symlink=False,
                )
                report(f"{app.name} añadido al menú de inicio.", 100)
            else:
                report(f"Quitando {app.name} del menú de inicio...", None)
                desktop_file = (
                    Path(status.system_desktop_file) if status.system_desktop_file else None
                )
                # Nunca borrar entradas del sistema ajenas al directorio del usuario.
                if desktop_file is not None and not _is_within(desktop_file, self.paths.applications_dir):
                    desktop_file = None
                remove_desktop_integration(
                    self.paths,
                    desktop_file=desktop_file,
                    icon_file=None,
                    bin_symlink=None,
                )
                report(f"{app.name} quitado del menú de inicio.", 100)
            return

        raise InstallError(f"{app.name} no está instalado.")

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
            if app.install_kind == "shell_script":
                report(f"Desinstalando {app.name} con su instalador oficial...", None)
                self._run_shell_installer(app, report, action="uninstall")
                if install_dir.exists() and _is_within(install_dir, self.paths.apps_dir):
                    shutil.rmtree(install_dir)
                self.registry.remove(app.id)
                report(f"{app.name} desinstalado correctamente.", 100)
                return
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
            if app.install_kind == "shell_script":
                report(f"Desinstalando {app.name} con su instalador oficial...", None)
                self._run_shell_installer(app, report, action="uninstall")
                report(f"{app.name} desinstalado del sistema.", 100)
                return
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
    font-size: 17px;
    font-weight: 700;
}
QLabel#HeaderSubtitle {
    font-size: 12px;
    color: palette(placeholder-text);
}
QToolBar#MainToolBar {
    border: none;
    border-bottom: 1px solid palette(mid);
    padding: 5px 10px;
    spacing: 8px;
}
QFrame#AppCard {
    background-color: palette(base);
    border: 1px solid palette(mid);
    border-radius: 9px;
}
QLabel#SectionHeader {
    font-size: 12px;
    font-weight: 700;
    color: palette(placeholder-text);
    padding: 4px 2px 0 2px;
}
QLabel#AppTitle {
    font-size: 14px;
    font-weight: 700;
}
QLabel#AppDesc {
    font-size: 12px;
}
QLabel#AppMeta {
    color: palette(placeholder-text);
    font-size: 11px;
}
QLabel#StatusBadge {
    border: 1px solid palette(mid);
    border-radius: 9px;
    padding: 2px 8px;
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
    padding: 4px 10px;
    font-size: 12px;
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
    padding: 5px 12px;
    font-size: 12px;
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
QLineEdit, QComboBox {
    font-size: 12px;
    padding: 3px 7px;
}
QCheckBox {
    font-size: 12px;
    spacing: 6px;
}
QTextEdit {
    font-size: 12px;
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

    def __init__(self, installer: AppInstaller, app: AppEntry, add_to_menu: bool = True) -> None:
        super().__init__()
        self.installer = installer
        self.app = app
        self.add_to_menu = add_to_menu

    @QtCore.Slot()
    def run(self) -> None:
        try:
            record = self.installer.install(
                self.app,
                progress=lambda msg, pct: self.progress.emit(msg, -1 if pct is None else pct),
                add_to_menu=self.add_to_menu,
            )
            ver = f" v{record.version}" if record.version else ""
            destino = "e integrado en el menú de inicio" if self.add_to_menu else "(sin entrada en el menú de inicio)"
            self.finished.emit(
                True,
                f"{self.app.name}{ver} instalado en {record.install_dir} {destino}.",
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


class MenuToggleWorker(QtCore.QObject):
    """Añade o quita una aplicación del menú de inicio sin bloquear la interfaz."""

    progress = QtCore.Signal(str, int)
    finished = QtCore.Signal(bool, str)

    def __init__(self, installer: AppInstaller, app: AppEntry, enabled: bool) -> None:
        super().__init__()
        self.installer = installer
        self.app = app
        self.enabled = enabled

    @QtCore.Slot()
    def run(self) -> None:
        try:
            self.installer.set_menu_entry(
                self.app,
                self.enabled,
                progress=lambda msg, pct: self.progress.emit(msg, -1 if pct is None else pct),
            )
            accion = "añadida al" if self.enabled else "quitada del"
            self.finished.emit(True, f"{self.app.name} {accion} menú de inicio.")
        except Exception as exc:
            self.finished.emit(False, str(exc))


class AddAppDialog(QtWidgets.QDialog):
    """Formulario modal para registrar una app con su URL y logotipo."""

    def __init__(self, paths: AppPaths, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.paths = paths
        self.setWindowTitle("Añadir aplicación externa")
        self.setMinimumWidth(440)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setSpacing(8)

        form = QtWidgets.QFormLayout()
        form.setSpacing(7)

        self.name_edit = QtWidgets.QLineEdit()
        self.name_edit.setPlaceholderText("Ej. JetBrains Toolbox, Obsidian, Bruno...")

        self.url_edit = QtWidgets.QLineEdit()
        self.url_edit.setPlaceholderText("https://... (.tar.gz, .zip, .AppImage, .git, .sh o página web)")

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
        self.desc_edit.setFixedHeight(60)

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
        lower_url = url.lower()
        if lower_url.endswith(".git"):
            install_kind = "git_make_system"
        elif lower_url.endswith(".sh"):
            install_kind = "shell_script"
        else:
            install_kind = "package"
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
        self.resize(560, 340)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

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
    menu_toggled = QtCore.Signal(object, bool)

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
        self._updating_menu_state = False
        self.setObjectName("AppCard")
        self.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(8)

        top = QtWidgets.QHBoxLayout()
        top.setSpacing(12)

        self.logo_label = QtWidgets.QLabel()
        self.logo_label.setFixedSize(44, 44)
        self.logo_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.logo_label.setObjectName("AppLogo")
        self.logo_label.setPixmap(render_app_pixmap(app, paths, size=42))
        top.addWidget(self.logo_label, 0, QtCore.Qt.AlignmentFlag.AlignTop)

        info_col = QtWidgets.QVBoxLayout()
        info_col.setSpacing(3)

        title_row = QtWidgets.QHBoxLayout()
        title_row.setSpacing(8)

        self.name_label = QtWidgets.QLabel(app.name)
        self.name_label.setObjectName("AppTitle")
        title_row.addWidget(self.name_label)

        self.status_badge = QtWidgets.QLabel()
        self.status_badge.setObjectName("StatusBadge")
        title_row.addWidget(self.status_badge)
        title_row.addStretch(1)
        info_col.addLayout(title_row)

        domain = urlparse(app.url).netloc or app.url
        self.category_badge = QtWidgets.QLabel(f"{app.category} · {domain}")
        self.category_badge.setObjectName("AppMeta")
        info_col.addWidget(self.category_badge)

        self.desc_label = QtWidgets.QLabel(app.description or "Aplicación externa fuera de repositorios.")
        self.desc_label.setWordWrap(True)
        self.desc_label.setObjectName("AppDesc")
        self.desc_label.setToolTip(f"Fuente: {app.url}")
        info_col.addWidget(self.desc_label)

        top.addLayout(info_col, 1)
        root.addLayout(top)
        root.addStretch(1)

        btn_row = QtWidgets.QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.setAlignment(QtCore.Qt.AlignmentFlag.AlignVCenter)

        self.menu_checkbox = QtWidgets.QCheckBox("Menú de inicio")
        self.menu_checkbox.setToolTip(
            "Añadir esta aplicación al menú de inicio del sistema. "
            "Al instalar, se activa por defecto."
        )
        self.menu_checkbox.setChecked(True)
        self.menu_checkbox.toggled.connect(self._on_menu_checkbox_toggled)
        btn_row.addWidget(self.menu_checkbox)
        btn_row.addStretch(1)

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

        root.addLayout(btn_row)

        self.progress_bar = QtWidgets.QProgressBar()
        self.progress_bar.setFixedHeight(4)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.hide()
        root.addWidget(self.progress_bar)

        self.progress_label = QtWidgets.QLabel()
        self.progress_label.setObjectName("ProgressText")
        # Conserva el espacio del progreso para que la tarjeta no salte al instalar.
        for widget in (self.progress_bar, self.progress_label):
            policy = widget.sizePolicy()
            policy.setRetainSizeWhenHidden(True)
            policy.setHorizontalPolicy(QtWidgets.QSizePolicy.Policy.Ignored)
            widget.setSizePolicy(policy)
        self.progress_label.setMinimumWidth(0)
        self.progress_label.setFixedHeight(self.progress_label.fontMetrics().height() + 4)
        self.progress_label.hide()
        root.addWidget(self.progress_label)

        self.apply_status(status)

    def _on_menu_checkbox_toggled(self, checked: bool) -> None:
        if not self._updating_menu_state:
            self.menu_toggled.emit(self.app, checked)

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
                or self.app.install_kind in ("git_make_system", "shell_script")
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

        # Por defecto, al instalar la app se añadirá al menú de inicio.
        self._updating_menu_state = True
        try:
            checked = True if status.state == "not_installed" else is_menu_entry_enabled(status)
            self.menu_checkbox.setChecked(checked)
        finally:
            self._updating_menu_state = False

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
                    or self.app.install_kind in ("git_make_system", "shell_script")
                )
            )
        )
        can_open = not busy and self.status.state != "not_installed"
        self.uninstall_btn.setEnabled(can_uninstall)
        self.launch_btn.setEnabled(can_open and self.launch_btn.isVisible())
        self.menu_checkbox.setEnabled(not busy)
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
        self.resize(1120, 700)
        self.setStyleSheet(STYLESHEET)
        self._grid_columns = 2
        self._grid_rows = 0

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
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

        header = QtWidgets.QHBoxLayout()
        header_text = QtWidgets.QVBoxLayout()
        header_text.setSpacing(2)
        title = QtWidgets.QLabel("Aplicaciones externas")
        title.setObjectName("HeaderTitle")
        subtitle = QtWidgets.QLabel(
            "Instala y desinstala software fuera de los repositorios integrándolo en tu menú de inicio."
        )
        subtitle.setObjectName("HeaderSubtitle")
        header_text.addWidget(title)
        header_text.addWidget(subtitle)
        header.addLayout(header_text, 1)

        self.search_edit = QtWidgets.QLineEdit()
        self.search_edit.setPlaceholderText("Buscar...")
        self.search_edit.setFixedWidth(200)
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
        self.cards_grid = QtWidgets.QGridLayout(self.cards_container)
        self.cards_grid.setContentsMargins(0, 0, 4, 0)
        self.cards_grid.setHorizontalSpacing(12)
        self.cards_grid.setVerticalSpacing(8)
        self.cards_grid.setColumnStretch(0, 1)
        self.cards_grid.setColumnStretch(1, 1)
        self.scroll.setWidget(self.cards_container)
        self.scroll.viewport().installEventFilter(self)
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
        categories = ["Todas"] + ordered_ui_categories(
            {app.category for app in apps if app.category}
        )

        self.category_filter.blockSignals(True)
        self.category_filter.clear()
        self.category_filter.addItems(categories)
        idx = self.category_filter.findText(current_cat)
        self.category_filter.setCurrentIndex(idx if idx >= 0 else 0)
        self.category_filter.blockSignals(False)

        old_cards = list(self.cards.values())
        self._clear_grid()
        for old_card in old_cards:
            old_card.hide()
            old_card.deleteLater()
        self.cards.clear()

        for app in apps:
            card = AppCard(app=app, status=self.installer.get_status(app), paths=self.paths)
            card.install_requested.connect(self._on_install_requested)
            card.uninstall_requested.connect(self._on_uninstall_requested)
            card.launch_requested.connect(self._on_launch_requested)
            card.remove_catalog_requested.connect(self._on_remove_catalog_requested)
            card.menu_toggled.connect(self._on_menu_toggled)
            card.hide()
            self.cards[app.id] = card

        self._apply_filters()

    def _clear_grid(self, delete_cards: bool = False) -> None:
        """Vacía la rejilla de tarjetas y cabeceras de sección."""
        while self.cards_grid.count():
            item = self.cards_grid.takeAt(0)
            widget = item.widget()
            if widget is None:
                continue
            if delete_cards or widget.objectName() == "SectionHeader":
                widget.hide()
                widget.deleteLater()
        for row in range(self._grid_rows + 1):
            self.cards_grid.setRowStretch(row, 0)
        self._grid_rows = 0

    def _apply_filters(self) -> None:
        """Filtra las tarjetas y las recoloca en secciones de 2 por fila."""
        query = self.search_edit.text().strip().lower()
        cat = self.category_filter.currentText()

        visible_cards: list[AppCard] = []
        for card in self.cards.values():
            matches_cat = cat == "Todas" or card.app.category == cat
            matches_query = (
                not query
                or query in card.app.name.lower()
                or query in card.app.description.lower()
                or query in card.app.url.lower()
            )
            card.hide()
            if matches_cat and matches_query:
                visible_cards.append(card)

        self._clear_grid()

        columns = self._target_columns()
        self._grid_columns = columns
        self.cards_grid.setColumnStretch(0, 1)
        self.cards_grid.setColumnStretch(1, 1 if columns == 2 else 0)

        groups: dict[str, list[AppCard]] = {}
        for card in visible_cards:
            groups.setdefault(card.app.category or "Otras", []).append(card)

        row = 0
        for category in ordered_ui_categories(set(groups)):
            cards = groups[category]
            header = QtWidgets.QLabel(f"{category} · {len(cards)}")
            header.setObjectName("SectionHeader")
            self.cards_grid.addWidget(header, row, 0, 1, columns)
            row += 1
            for index, card in enumerate(cards):
                self.cards_grid.addWidget(card, row + index // columns, index % columns)
                card.show()
            row += (len(cards) + columns - 1) // columns

        self.cards_grid.setRowStretch(row, 1)
        self._grid_rows = row

    def _target_columns(self) -> int:
        """Devuelve el número de columnas según el ancho disponible."""
        width = self.scroll.viewport().width()
        if width < 120:
            width = self.width() - 60
        return 2 if width >= 820 else 1

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        """Recoloca la rejilla cuando cambia el tamaño del área visible."""
        if (
            watched is self.scroll.viewport()
            and event.type() == QtCore.QEvent.Type.Resize
            and hasattr(self, "cards_grid")
            and hasattr(self, "cards")
        ):
            columns = self._target_columns()
            if columns != self._grid_columns:
                self._apply_filters()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        if not hasattr(self, "cards_grid") or not hasattr(self, "cards"):
            return
        if self._target_columns() != self._grid_columns:
            self._apply_filters()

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

        self._launch_install_worker(app, card, add_to_menu=card.menu_checkbox.isChecked())

    def _launch_install_worker(self, app: AppEntry, card: AppCard, add_to_menu: bool = True) -> None:
        """Lanza el worker de instalación directamente."""
        card.set_busy(True, "Preparando descarga...", -1)
        self.log(f"Iniciando instalación de {app.name} desde {app.url}...")
        self._start_worker(InstallWorker(self.installer, app, add_to_menu=add_to_menu))

    def _on_menu_toggled(self, app: AppEntry, enabled: bool) -> None:
        """Añade o quita la entrada del menú de inicio de una app ya instalada."""
        card = self.cards.get(app.id)
        if card is None:
            return

        status = self.installer.get_status(app)
        if status.state == "not_installed":
            if enabled:
                self.log(f"{app.name} se añadirá al menú de inicio al instalarla.")
            else:
                self.log(f"{app.name} no se añadirá al menú de inicio al instalarla.")
            return

        card.set_busy(True, "Actualizando menú de inicio...", -1)
        self.log(
            f"{'Añadiendo' if enabled else 'Quitando'} {app.name} "
            f"{'al' if enabled else 'del'} menú de inicio..."
        )
        self._start_worker(MenuToggleWorker(self.installer, app, enabled))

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

        if status.state == "system" and app.install_kind not in ("git_make_system", "system_package", "shell_script"):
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
        if not isinstance(worker, (InstallWorker, UninstallWorker, MenuToggleWorker)):
            self.log("Error interno: no se pudo identificar la operación en curso.")
            return

        card = self.cards.get(worker.app.id)
        if card is not None:
            card.set_busy(True, message, percent)

    @QtCore.Slot(bool, str)
    def _on_worker_finished(self, ok: bool, message: str) -> None:
        worker = self.sender()
        if not isinstance(worker, (InstallWorker, UninstallWorker, MenuToggleWorker)):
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
