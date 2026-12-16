# docrag - https://github.com/nozem79/docrag
# Copyright (C) 2026 Daniel Vos
# SPDX-License-Identifier: GPL-3.0-or-later
"""Translations for docrag.

The source texts are Dutch. i18n/en.json maps each Dutch text to English.
Texts may contain placeholders such as {name}; tr() fills them in after translating.
The same catalogue is served to the web interface (/api/i18n).
"""
import json
import os
from pathlib import Path

LANGUAGES = {"nl": "Nederlands", "en": "English"}
_HERE = Path(__file__).resolve().parent
_catalogs = {}
_lang = "nl"


def system_language():
    """Language of the desktop session: Dutch for nl_*, otherwise English."""
    for var in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        v = os.environ.get(var, "")
        if v and v not in ("C", "POSIX", "C.UTF-8"):
            return "nl" if v.lower().startswith("nl") else "en"
    return "en"


def resolve(setting):
    """Setting '' (automatic), 'nl' or 'en' -> 'nl' or 'en'."""
    return setting if setting in LANGUAGES else system_language()


def catalog(lang):
    if lang == "nl":
        return {}
    if lang not in _catalogs:
        try:
            _catalogs[lang] = json.loads((_HERE / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _catalogs[lang] = {}
    return _catalogs[lang]


def set_lang(setting):
    global _lang
    _lang = resolve(setting)
    return _lang


def get_lang():
    return _lang


def tr(_s, /, **kw):
    """Translate a Dutch text to the current language and fill in {placeholders}."""
    text = catalog(_lang).get(_s, _s) if _lang != "nl" else _s
    return text.format(**kw) if kw else text
